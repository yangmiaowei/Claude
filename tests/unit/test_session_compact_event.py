from __future__ import annotations

from pathlib import Path
from typing import Any

from claude.core.events.bus import EventBus
from claude.core.llm.types import LlmResponse, UsageStats
from claude.core.session.manager import SessionManager
from claude.core.session.store import SessionStore


class _FakeProvider:
    # 返回固定摘要文本，供手动 compact 使用
    async def chat(self, *args: Any, **kwargs: Any) -> LlmResponse:
        return LlmResponse(
            text="## 1. Original Goal\nsummarized",
            stop_reason="end_turn",
            tool_calls=[],
            usage=UsageStats(input_tokens=10, output_tokens=20, cache_read_input_tokens=0),
        )


class _Runner:
    # 占位 runner，本用例不走 send_message
    async def run_and_capture(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("run_and_capture should not be called")


# 功能：验证手动 compact 成功后发布 context.compacted，且 thread 被摘要覆盖
# 设计：注入假 provider，先造一段 thread，再 compact；用 EventBus 收集事件，断言类型与 token 字段
async def test_manual_compact_publishes_context_compacted(tmp_path: Path) -> None:
    events: list[object] = []
    bus = EventBus()

    async def collect(event: object) -> None:
        events.append(event)

    bus.subscribe(collect)
    store = SessionStore(tmp_path)
    manager = SessionManager(
        store,
        lambda: _Runner(),  # type: ignore[arg-type, return-value]
        bus,
        provider=_FakeProvider(),  # type: ignore[arg-type]
    )
    session = await manager.create("chat", "compact-me")
    store.append_message(session.id, "user", "long conversation " * 50)
    store.append_message(session.id, "assistant", "reply " * 50, run_id="run-1")
    session.run_ids.append("run-1")
    store.write_meta(session)

    result = await manager.compact(session.id)

    assert result.summary_tokens == 20
    assert result.saved_tokens >= 0
    types = [e.type for e in events]  # type: ignore[attr-defined]
    assert "context.compacted" in types
    compacted = next(e for e in events if getattr(e, "type", None) == "context.compacted")
    assert compacted.session_id == session.id  # type: ignore[attr-defined]
    assert compacted.run_id == "run-1"  # type: ignore[attr-defined]
    assert compacted.summary_tokens == 20  # type: ignore[attr-defined]
    messages = store.read_messages(session.id)
    assert messages[0]["role"] == "user"
    assert "summarized" in str(messages[0]["content"])
