from __future__ import annotations

from pathlib import Path

import pytest

from claude.core.config import ClaudeConfig
from claude.core.events.bus import EventBus
from claude.core.llm.types import LlmResponse, UsageStats
from claude.core.runner import AgentRunner
from claude.core.session.model import Session
from claude.core.session.store import SessionStore


class _CompactThenEndProvider:
    # 第一步 tool_use 且 context_pct 超阈值触发 compact；第二步 end_turn
    def __init__(self) -> None:
        self._n = 0

    async def chat(
        self,
        messages: list[dict[str, object]],
        tool_schemas: list[dict[str, object]],
        bus: EventBus,
        run_id: str,
        *,
        step: int = 0,
        system: str | None = None,
    ) -> LlmResponse:
        self._n += 1
        if run_id == "compact":
            return LlmResponse(
                stop_reason="end_turn",
                text="## Summary\ncompressed handoff",
                usage=UsageStats(input_tokens=10, output_tokens=5),
            )
        if self._n == 1:
            from claude.core.llm.types import ToolCallBlock

            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[
                    ToolCallBlock(id="t1", name="list_dir", input={"path": "."})
                ],
                text="",
                usage=UsageStats(
                    input_tokens=100,
                    output_tokens=20,
                    context_pct=0.95,
                ),
            )
        return LlmResponse(
            stop_reason="end_turn",
            text="continued after compact",
            usage=UsageStats(input_tokens=10, output_tokens=5, context_pct=0.1),
        )


# 功能：验证自动 compact 后 thread 被写成摘要对 + 压缩后新步骤，而不是按旧 prefill_len 切丢
# 设计：session 预填多条历史，auto_threshold=0.5；断言 thread 含 summary 且含最终回答
@pytest.mark.asyncio
async def test_auto_compact_rewrites_thread(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    sid = "sess-compact"
    session = Session(
        id=sid,
        mode="chat",
        status="active",
        title="t",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        run_ids=[],
    )
    store.write_meta(session)
    for i in range(8):
        store.append_message(sid, "user", f"old user {i} " + "x" * 50)
        store.append_message(sid, "assistant", f"old asst {i} " + "y" * 50)
    store.append_message(sid, "user", "please continue")

    cfg = ClaudeConfig()
    cfg.compaction.auto_threshold = 0.5
    cfg.agent.max_steps = 5
    runner = AgentRunner(
        cfg,
        provider=_CompactThenEndProvider(),  # type: ignore[arg-type]
        runs_dir=tmp_path / "runs",
    )
    await runner.run_and_capture(
        "please continue",
        run_id="run-c1",
        session=session,
        store=store,
    )

    messages = store.read_messages(sid)
    texts = [str(m.get("content", "")) for m in messages]
    joined = "\n".join(texts)
    assert "compressed handoff" in joined or "Summary" in joined
    assert "continued after compact" in joined
    # 旧长历史不应整段残留
    assert "old user 0" not in joined
