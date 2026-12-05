from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest

from claude.core.bus.commands import AgentRunResult
from claude.core.trace.record import TraceRecord
from claude.core.trace.writer import TraceWriter
from claude.core.transport.socket_server import SocketServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# 功能：验证 agent.run 的 IPC command/response 埋点都带上 run_id
# 设计：假 handler 立即返回固定 run_id；TraceWriter 写到临时文件，断言两条记录的 run_id
@pytest.mark.asyncio
async def test_agent_run_ipc_trace_includes_run_id(tmp_path: Path) -> None:
    trace_path = tmp_path / "daemon.jsonl"
    trace = TraceWriter(trace_path)
    await trace.start()

    port = _free_port()
    server = SocketServer("127.0.0.1", port, trace=trace)

    async def _fake_run(_params: dict[str, object]) -> AgentRunResult:
        return AgentRunResult(run_id="20261205-093000-abc123")

    server.register("agent.run", _fake_run)
    await server.start()

    try:
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        req = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "agent.run",
            "params": {"type": "agent.run", "goal": "hi"},
        }
        writer.write((json.dumps(req) + "\n").encode())
        await writer.drain()
        await asyncio.wait_for(_reader.readline(), timeout=2.0)
        writer.close()
        await writer.wait_closed()
    finally:
        await server.stop()
        await trace.stop()

    records = [
        TraceRecord.model_validate(json.loads(line))
        for line in trace_path.read_text().splitlines()
        if line.strip()
    ]
    by_kind = {r.kind: r for r in records}
    assert by_kind["command"].run_id == "20261205-093000-abc123"
    assert by_kind["response"].run_id == "20261205-093000-abc123"
    assert by_kind["command"].data["method"] == "agent.run"
