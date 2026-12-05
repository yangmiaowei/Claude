from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from claude.cli.commands import core
from claude.core.config import ClaudeConfig


class _FakeProc:
    def __init__(self, exit_code: int | None, out: Any, output: bytes = b"") -> None:
        self.pid = 4242
        self._exit_code = exit_code
        out.write(output)

    def poll(self) -> int | None:
        return self._exit_code


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    pid_file = tmp_path / "claude-core.pid"
    out_file = tmp_path / "claude-core.out"
    monkeypatch.setattr(core, "_PID_FILE", pid_file)
    monkeypatch.setattr(core, "_OUT_FILE", out_file)
    return pid_file, out_file


def _fake_popen(monkeypatch: pytest.MonkeyPatch, exit_code: int | None, output: bytes = b"") -> None:
    monkeypatch.setattr(
        core.subprocess,
        "Popen",
        lambda *a, **kw: _FakeProc(exit_code, kw["stdout"], output),
    )


# 功能：验证守护进程启动即退出时，core start 以退出码 1 结束、打印子进程输出、且不留 PID 文件
# 设计：假 Popen 往 stdout 文件写入报错并报告已退出，模拟配置非法导致 claude-core 立即 exit 的场景；
#       端口探测始终失败，保证走"进程提前退出"分支而不是"已在运行"分支
def test_start_reports_early_exit(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pid_file, _ = paths

    async def refused(config: ClaudeConfig) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr(core, "_ping_check", refused)
    _fake_popen(monkeypatch, exit_code=1, output=b"unknown config key: foo\n")

    with pytest.raises(SystemExit) as exc:
        core.cmd_core_start(ClaudeConfig())

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "exited during startup (code 1)" in err
    assert "unknown config key: foo" in err
    assert not pid_file.exists()


# 功能：验证端口就绪后 core start 才打印 started 并写入 PID 文件
# 设计：端口探测第一次（启动前的"是否已在运行"检查）失败、之后成功，模拟守护进程稍后就绪
def test_start_waits_until_ready(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pid_file, _ = paths
    calls = {"n": 0}

    async def ping(config: ClaudeConfig) -> None:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionRefusedError

    monkeypatch.setattr(core, "_ping_check", ping)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    _fake_popen(monkeypatch, exit_code=None)

    core.cmd_core_start(ClaudeConfig())

    assert "started  pid=4242" in capsys.readouterr().out
    assert pid_file.read_text() == "4242"


# 功能：验证没有 PID 文件但端口可连时，core stop 明确提示守护进程不是由 core start 启动的，而不是误报 not running
# 设计：端口探测成功 + 无 PID 文件，对应用 claude-core 前台启动后执行 core stop 的场景
def test_stop_without_pid_file_but_running(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def ok(config: ClaudeConfig) -> None:
        return None

    monkeypatch.setattr(core, "_ping_check", ok)

    with pytest.raises(SystemExit) as exc:
        core.cmd_core_stop(ClaudeConfig())

    assert exc.value.code == 1
    assert "no pid file" in capsys.readouterr().err
