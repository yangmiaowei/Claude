from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from claude.core.tools.builtin.bash import BashTool


# 读取 pid 文件并判断该进程是否仍然存活
def _pid_alive(pid_file: Path) -> bool:
    pid = int(pid_file.read_text().strip())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# 功能：验证超时后立即返回，不会等 shell 派生的子进程自己结束
# 设计：`sleep 6; echo done` 里 sleep 是 shell 的子进程并持有 stdout；只杀 shell 时要 6 秒才返回
@pytest.mark.asyncio
async def test_bash_timeout_returns_promptly_with_child_process() -> None:
    start = time.monotonic()
    result = await BashTool().invoke({"command": "sleep 6; echo done", "timeout": 1})
    elapsed = time.monotonic() - start
    assert result.error_type == "timeout"
    assert elapsed < 3


# 功能：验证超时后 shell 派生的后台子进程也被杀掉，不会成为孤儿
# 设计：子进程把自己的 pid 写进文件，超时返回后检查该 pid 是否还活着
@pytest.mark.asyncio
async def test_bash_timeout_kills_child_processes(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    command = f"sh -c 'echo $$ > {pid_file}; exec sleep 30' & wait"
    result = await BashTool().invoke({"command": command, "timeout": 1})
    assert result.error_type == "timeout"
    await asyncio.sleep(0.2)
    assert not _pid_alive(pid_file)


# 功能：验证 invoke 被外层取消（invoke_tool 总超时）时子进程同样被杀掉
# 设计：用 wait_for 模拟外层超时取消，随后检查子进程 pid
@pytest.mark.asyncio
async def test_bash_cancel_kills_child_processes(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    command = f"sh -c 'echo $$ > {pid_file}; exec sleep 30' & wait"
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            BashTool().invoke({"command": command, "timeout": 60}), timeout=1
        )
    await asyncio.sleep(0.2)
    assert not _pid_alive(pid_file)
