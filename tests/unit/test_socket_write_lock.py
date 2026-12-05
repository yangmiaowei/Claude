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


# 功能：验证同连接并发 handler 返回时 NDJSON 行仍完整可解析
# 设计：两个 handler 同时 drain；客户端读两行都能 json.loads，无半截交错
@pytest.mark.asyncio
async def test_concurrent_sends_remain_line_framed() -> None:
    release = asyncio.Event()
    started = asyncio.Event()
    count = 0

    async def both(_params: dict[str, object]) -> dict[str, str]:
        nonlocal count
        count += 1
        if count == 2:
            started.set()
        await release.wait()
        return {"payload": "x" * 200}

    port = _free_port()
    server = SocketServer("127.0.0.1", port)
    server.register("both", both)
    await server.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        for i in (1, 2):
            writer.write(
                (
                    json.dumps(
                        {"jsonrpc": "2.0", "id": str(i), "method": "both", "params": {}}
                    )
                    + "\n"
                ).encode()
            )
        await writer.drain()
        await asyncio.wait_for(started.wait(), timeout=2.0)
        release.set()

        lines = [
            await asyncio.wait_for(reader.readline(), timeout=2.0),
            await asyncio.wait_for(reader.readline(), timeout=2.0),
        ]
        parsed = [json.loads(line) for line in lines]
        ids = {p["id"] for p in parsed}
        assert ids == {"1", "2"}
        for p in parsed:
            assert p["result"]["payload"] == "x" * 200

        writer.close()
        await writer.wait_closed()
    finally:
        release.set()
        await server.stop()
