from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from claude.core.app import CoreApp
from claude.core.bus.events import RunStartedEvent, StepStartedEvent
from claude.core.transport.ipc_broadcaster import IpcEventBroadcaster
from claude.core.transport.socket_server import _writer_var

_TS = "2026-01-01T00:00:00Z"


# 功能：验证回放期间（drain 让出控制权时）发布的实时事件不会丢失，且排在回放的历史事件之后
# 设计：在 drain 里发布一个新事件，精确落在旧实现"回放完才订阅"的空档里；
#       直接调用 broadcaster.handle 而不经 bus，避免依赖 CoreApp.run() 里的接线
async def test_events_published_during_replay_are_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(
        RunStartedEvent(run_id="r1", goal="g", ts=_TS).model_dump_json() + "\n"
    )

    app = CoreApp()
    app._broadcaster = IpcEventBroadcaster()
    broadcaster = app._broadcaster
    writer = MagicMock(spec=asyncio.StreamWriter)
    writer.is_closing.return_value = False
    writer.transport.get_write_buffer_size.return_value = 0

    async def drain() -> None:
        await broadcaster.handle(StepStartedEvent(run_id="r1", step=1, ts=_TS))

    writer.drain = AsyncMock(side_effect=drain)
    _writer_var.set(cast(asyncio.StreamWriter, writer))

    result = await app._subscribe_handler({"topics": ["*"], "replay_from_run": "r1"})

    assert result.replayed_count == 1
    pushed = [json.loads(c.args[0])["event"]["type"] for c in writer.write.call_args_list]
    assert pushed == ["run.started", "step.started"]
