from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from claude.core.config import ClaudeConfig
from claude.core.context import ExecutionContext
from claude.core.runner import AgentRunner
from claude.core.subagent.registry import BackgroundTaskRegistry


# 功能：验证注入同一 registry 的两个 AgentRunner 能互相查到对方注册的后台任务
# 设计：直接 register 假 task，不跑完整 spawn；覆盖「每条消息新建 runner 仍共享 registry」
@pytest.mark.asyncio
async def test_shared_registry_visible_across_runners(tmp_path: Path) -> None:
    shared = BackgroundTaskRegistry()
    cfg = ClaudeConfig()
    r1 = AgentRunner(cfg, runs_dir=tmp_path / "a", task_registry=shared)
    r2 = AgentRunner(cfg, runs_dir=tmp_path / "b", task_registry=shared)

    async def _noop() -> None:
        return None

    task = asyncio.create_task(_noop())
    await task
    ctx = ExecutionContext(run_id="bg-1", goal="x", max_steps=1)
    r1._task_registry.register("bg-1", task, ctx)

    assert r2._task_registry.get("bg-1") is not None
    assert r2._task_registry.get("bg-1")[1] is ctx


# 功能：验证 cancel_all 会取消未完成任务并等待结束
# 设计：挂起的 Future 包装成 task，cancel_all 后断言 cancelled
@pytest.mark.asyncio
async def test_cancel_all_cancels_pending() -> None:
    registry = BackgroundTaskRegistry()
    gate = asyncio.Event()

    async def _hang() -> None:
        await gate.wait()

    task = asyncio.create_task(_hang())
    ctx = ExecutionContext(run_id="bg-hang", goal="x", max_steps=1)
    registry.register("bg-hang", task, ctx)

    await registry.cancel_all()
    assert task.cancelled() or task.done()
