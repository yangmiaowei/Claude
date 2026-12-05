from __future__ import annotations

import asyncio
import json
import socket

import pytest

from claude.core.transport.socket_server import SocketServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# 功能：验证长耗时 handler 不会堵住同连接上后续请求的处理
# 设计：slow 等到 release 才返回；在它开始后发 fast，若读循环被阻塞则 fast 永远等不到响应
@pytest.mark.asyncio
async def test_long_handler_does_not_block_sibling_request() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(_params: dict[str, object]) -> dict[str, bool]:
        started.set()
        await release.wait()
        return {"ok": True}

    async def fast(_params: dict[str, object]) -> dict[str, str]:
        return {"ok": "fast"}

    port = _free_port()
    server = SocketServer("127.0.0.1", port)
    server.register("slow", slow)
    server.register("fast", fast)
    await server.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            (json.dumps({"jsonrpc": "2.0", "id": "1", "method": "slow", "params": {}}) + "\n").encode()
        )
        await writer.drain()
        await asyncio.wait_for(started.wait(), timeout=2.0)

        writer.write(
            (json.dumps({"jsonrpc": "2.0", "id": "2", "method": "fast", "params": {}}) + "\n").encode()
        )
        await writer.drain()

        line = await asyncio.wait_for(reader.readline(), timeout=2.0)
        resp = json.loads(line)
        assert resp["id"] == "2"
        assert resp["result"]["ok"] == "fast"

        release.set()
        line2 = await asyncio.wait_for(reader.readline(), timeout=2.0)
        assert json.loads(line2)["id"] == "1"

        writer.close()
        await writer.wait_closed()
    finally:
        release.set()
        await server.stop()
