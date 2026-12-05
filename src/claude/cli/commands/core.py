from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from claude.core.config import ClaudeConfig

_PID_FILE = Path.home() / ".claude" / "claude-core.pid"
_OUT_FILE = Path.home() / ".claude" / "claude-core.out"
_READY_TIMEOUT_S = 5.0


# 尝试连接 daemon，成功则正常返回，失败则抛出 ConnectionRefusedError/OSError
async def _ping_check(config: ClaudeConfig) -> None:
    _r, w = await asyncio.open_connection(config.host, config.port)
    w.close()
    await w.wait_closed()


# 读取 PID 文件并确认进程存活，进程已消失则删除文件并返回 None
def _running_pid() -> int | None:
    if not _PID_FILE.exists():
        return None
    try:
        pid = int(_PID_FILE.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (ValueError, ProcessLookupError, PermissionError):
        _PID_FILE.unlink(missing_ok=True)
        return None


# 打印 daemon 当前状态（running / not running）
def cmd_core_status(config: ClaudeConfig) -> None:
    try:
        asyncio.run(_ping_check(config))
        print(f"running  ({config.host}:{config.port})")
    except (ConnectionRefusedError, OSError):
        print("not running")


# 在后台启动 daemon，若已在运行则提示并退出
def cmd_core_start(config: ClaudeConfig) -> None:
    try:
        asyncio.run(_ping_check(config))
        print(f"already running  ({config.host}:{config.port})")
        return
    except (ConnectionRefusedError, OSError):
        pass

    _PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(_OUT_FILE, "ab") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "claude.core"],
            start_new_session=True,
            stdout=out,
            stderr=out,
        )

    if not _wait_ready(config, proc):
        code = proc.poll()
        if code is None:
            _PID_FILE.write_text(str(proc.pid))
            print(
                f"starting  pid={proc.pid}  "
                f"(not ready after {_READY_TIMEOUT_S:.0f}s, see {_OUT_FILE})"
            )
            return
        print(f"error: core exited during startup (code {code}), see {_OUT_FILE}", file=sys.stderr)
        tail = _OUT_FILE.read_text(errors="replace").splitlines()[-10:]
        for line in tail:
            print(f"  {line}", file=sys.stderr)
        sys.exit(1)

    _PID_FILE.write_text(str(proc.pid))
    print(f"started  pid={proc.pid}  ({config.host}:{config.port})")


# 轮询端口直到 daemon 可连接；进程提前退出或超时返回 False
def _wait_ready(config: ClaudeConfig, proc: subprocess.Popen[bytes]) -> bool:
    deadline = time.monotonic() + _READY_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            asyncio.run(_ping_check(config))
            return True
        except (ConnectionRefusedError, OSError):
            time.sleep(0.1)
    return False


# 向 daemon 发送 SIGTERM 停止进程，若未运行则提示
def cmd_core_stop(config: ClaudeConfig) -> None:
    pid = _running_pid()
    if pid is None:
        try:
            asyncio.run(_ping_check(config))
        except (ConnectionRefusedError, OSError):
            print("not running")
            return
        print(
            f"running at {config.host}:{config.port} but not started by `claude core start` "
            "(no pid file); stop it where it was launched",
            file=sys.stderr,
        )
        sys.exit(1)
    os.kill(pid, signal.SIGTERM)
    _PID_FILE.unlink(missing_ok=True)
    print(f"stopped  pid={pid}")