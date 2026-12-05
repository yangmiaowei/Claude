from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from claude.core.bus.events import RunStartedEvent, StepStartedEvent
from claude.core.config import ClaudeConfig
from claude.core.events.bus import EventBus
from claude.core.events.writer import EventWriter
from claude.core.llm.types import LlmResponse
from claude.core.runner import AgentRunner

_TS = "2026-01-01T00:00:00Z"


class _ChildStarted(BaseModel):
    type: str = "subagent.started"
    run_id: str
    parent_run_id: str


class _SlowProvider:
    """每次调用先让出控制权，让两个并发 run 的事件在同一条 bus 上交错。"""

    async def chat(
        self,
        messages: list[dict[str, object]],
        tool_schemas: list[dict[str, object]],
        bus: EventBus,
        run_id: str,
        **kwargs: Any,
    ) -> LlmResponse:
        await asyncio.sleep(0.05)
        return LlmResponse(stop_reason="end_turn", text="ok")


def _run_ids(path: Path) -> list[str]:
    return [json.loads(line)["run_id"] for line in path.read_text().splitlines()]


# 功能：验证 unsubscribe 后订阅者不再收到事件，重复退订或退订未注册的 handler 不报错
# 设计：用 bound method 注册再退订，覆盖 EventWriter 的真实用法（每次取 self.handle 都是新对象，靠 == 匹配）
async def test_bus_unsubscribe_stops_delivery() -> None:
    bus = EventBus()
    received: list[BaseModel] = []

    class _Sink:
        async def handle(self, event: BaseModel) -> None:
            received.append(event)

    sink = _Sink()
    bus.subscribe(sink.handle)
    bus.unsubscribe(sink.handle)
    bus.unsubscribe(sink.handle)

    await bus.publish(RunStartedEvent(run_id="r1", goal="g", ts=_TS))
    assert received == []


# 功能：验证订阅者在 publish 过程中退订自己，不会导致同一轮里排在后面的订阅者被跳过
# 设计：直接遍历 list 时删除当前元素会让下一个元素被跳过；第一个订阅者自我退订正好触发这个边界
async def test_bus_unsubscribe_during_publish_keeps_others() -> None:
    bus = EventBus()
    calls: list[str] = []

    async def first(event: BaseModel) -> None:
        calls.append("first")
        bus.unsubscribe(first)

    async def second(event: BaseModel) -> None:
        calls.append("second")

    bus.subscribe(first)
    bus.subscribe(second)
    await bus.publish(RunStartedEvent(run_id="r1", goal="g", ts=_TS))

    assert calls == ["first", "second"]


# 功能：验证带 run_id 的 EventWriter 只写本 run 的事件和本 run 派生子 run 的生命周期事件
# 设计：同一条 bus 上发三类事件（本 run、其它 run、子 run 启动），读文件断言只留下前者和子 run 启动
async def test_writer_filters_by_run_id(tmp_path: Path) -> None:
    bus = EventBus()
    path = tmp_path / "events.jsonl"
    async with EventWriter(path, run_id="mine") as writer:
        writer.subscribe(bus)
        await bus.publish(StepStartedEvent(run_id="mine", step=1, ts=_TS))
        await bus.publish(StepStartedEvent(run_id="other", step=1, ts=_TS))
        await bus.publish(_ChildStarted(run_id="child", parent_run_id="mine"))

    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(e["type"], e["run_id"]) for e in lines] == [
        ("step.started", "mine"),
        ("subagent.started", "child"),
    ]


# 功能：验证 EventWriter 退出 async with 后自动从 bus 退订，长生命周期的共享 bus 上订阅者不会累积
# 设计：直接检查 bus 的订阅者列表长度，这是泄漏的直接证据；连续跑两轮确认每轮都能清理干净
async def test_writer_unsubscribes_on_exit(tmp_path: Path) -> None:
    bus = EventBus()
    for i in range(2):
        async with EventWriter(tmp_path / f"{i}.jsonl", run_id=str(i)) as writer:
            writer.subscribe(bus)
            assert len(bus._subscribers) == 1
        assert bus._subscribers == []


# 功能：验证两个 run 共享同一条 bus 并发执行时，各自的 events.jsonl 只包含自己的事件
# 设计：模拟守护进程的真实结构（全局 bus + 多个 AgentRunner）；provider 先 sleep 再返回，确保两个 run 的事件交错发布
async def test_concurrent_runs_on_shared_bus_do_not_cross_write(tmp_path: Path) -> None:
    bus = EventBus()
    cfg = ClaudeConfig()
    runners = [
        AgentRunner(cfg, bus=bus, provider=_SlowProvider(), runs_dir=tmp_path, trace=None)
        for _ in range(2)
    ]

    await asyncio.gather(
        runners[0].run("A", run_id="run-A"),
        runners[1].run("B", run_id="run-B"),
    )

    for run_id in ("run-A", "run-B"):
        ids = _run_ids(tmp_path / run_id / "events.jsonl")
        assert ids and set(ids) == {run_id}
    assert bus._subscribers == []
