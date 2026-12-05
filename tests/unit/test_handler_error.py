from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import pytest

from claude.core.app import CoreApp
from claude.core.bus.envelope import APPLICATION_ERROR, HandlerError
from claude.core.config import ClaudeConfig
from claude.core.transport.socket_server import SocketServer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# 功能：验证 handler 抛出 HandlerError 时，客户端收到其指定的错误码和原始消息，而不是笼统的 -32603 Internal error
# 设计：起真实 SocketServer 走完整的读帧 → 分发 → 写回链路，断言线上 JSON 而不是直接调 _handle_line
async def test_handler_error_becomes_structured_response() -> None:
    port = _free_port()
    server = SocketServer("127.0.0.1", port)

    async def busy(params: dict[str, Any]) -> None:
        raise HandlerError(APPLICATION_ERROR, "a run is already in progress", {"hint": "wait"})

    server.register("agent.run", busy)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b'{"jsonrpc":"2.0","id":"1","method":"agent.run","params":{}}\n')
        await writer.drain()
        resp = json.loads(await asyncio.wait_for(reader.readline(), timeout=2.0))
        writer.close()
    finally:
        await server.stop()

    assert resp["error"] == {
        "code": APPLICATION_ERROR,
        "message": "a run is already in progress",
        "data": {"hint": "wait"},
    }


# 功能：验证已有 run 在执行时 agent.run 抛出 -32000 的 HandlerError
# 设计：用一个永不完成的 Future 充当当前 run task，不需要真的启动 AgentRunner
async def test_agent_run_rejects_concurrent_run() -> None:
    app = CoreApp()
    app._config = ClaudeConfig()
    pending: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    app._current_run_task = pending  # type: ignore[assignment]

    with pytest.raises(HandlerError) as exc:
        await app._agent_run_handler({"goal": "x"})

    assert exc.value.code == APPLICATION_ERROR
    pending.cancel()
