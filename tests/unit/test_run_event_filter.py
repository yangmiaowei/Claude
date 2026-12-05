from __future__ import annotations

from typing import Any

from claude.cli.commands.run import RunEventFilter


def _collector() -> tuple[list[dict[str, Any]], RunEventFilter]:
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> None:
        got.append(event)

    return got, RunEventFilter(deliver)


# 功能：验证 agent.run 响应到达前收到的事件先缓存，bind 后只补发本 run 的事件且保持到达顺序
# 设计：run.started 可能比 agent.run 的响应先到；混入其它 run 的事件，断言补发结果既无别人的事件也不乱序
async def test_events_before_bind_are_buffered_and_filtered() -> None:
    got, f = _collector()
    await f.on_event({"type": "run.started", "run_id": "mine"})
    await f.on_event({"type": "run.started", "run_id": "other"})
    await f.on_event({"type": "step.started", "run_id": "mine", "step": 1})
    assert got == []

    await f.bind("mine")

    assert [(e["type"], e["run_id"]) for e in got] == [
        ("run.started", "mine"),
        ("step.started", "mine"),
    ]


# 功能：验证 bind 之后其它 run 的事件（包括它的 run.finished）被丢弃，本 run 的事件直接转交
# 设计：这正是旧实现的问题场景——别人的 run.finished 会让 claude run 提前退出
async def test_other_runs_ignored_after_bind() -> None:
    got, f = _collector()
    await f.bind("mine")
    await f.on_event({"type": "run.finished", "run_id": "other", "status": "failed"})
    await f.on_event({"type": "run.finished", "run_id": "mine", "status": "success"})

    assert got == [{"type": "run.finished", "run_id": "mine", "status": "success"}]


# 功能：验证本 run 派生的子 agent 事件也会转交，其它 run 的子 agent 不会
# 设计：subagent.started 带 parent_run_id，过滤器据此登记子 run_id；用另一个父 run 的子 agent 做反例
async def test_subagent_events_of_own_run_are_kept() -> None:
    got, f = _collector()
    await f.bind("mine")
    await f.on_event({"type": "subagent.started", "run_id": "child", "parent_run_id": "mine"})
    await f.on_event({"type": "step.started", "run_id": "child", "step": 1})
    await f.on_event({"type": "subagent.started", "run_id": "x", "parent_run_id": "other"})
    await f.on_event({"type": "step.started", "run_id": "x", "step": 1})

    assert [(e["type"], e["run_id"]) for e in got] == [
        ("subagent.started", "child"),
        ("step.started", "child"),
    ]
