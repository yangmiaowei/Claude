from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from pydantic import BaseModel

from claude.core.bus.envelope import INVALID_PARAMS, INVALID_REQUEST
from claude.core.transport import socket_server
from claude.core.transport.socket_server import SocketServer

_SMALL_LIMIT = 1024


class _NeedsName(BaseModel):
    name: str


# 校验 params 中必须带 name 字段的测试 handler
async def _strict_handler(params: dict[str, Any]) -> dict[str, str]:
    cmd = _NeedsName.model_validate(params)
    return {"hello": cmd.name}


# 在进程内启动帧上限被调小的 SocketServer，测试结束后关闭
@pytest.fixture
async def server(
    free_port: int, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[SocketServer, None]:
    monkeypatch.setattr(socket_server, "_MAX_LINE_BYTES", _SMALL_LIMIT)
    srv = SocketServer("127.0.0.1", free_port)
    srv.register("test.strict", _strict_handler)
    await srv.start()
    yield srv
    await srv.stop()


# 发送一行原始字节并读回一行 JSON 响应
async def _roundtrip(port: int, payload: bytes) -> dict[str, Any]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(payload)
    await writer.drain()
    line = await asyncio.wait_for(reader.readline(), timeout=5.0)
    writer.close()
    await writer.wait_closed()
    result: dict[str, Any] = json.loads(line)
    return result


# 功能：验证超过帧上限的请求会收到 -32600 Request too large，而不是连接被直接关闭
# 设计：上限调成 1KB 免发大包；readline 超限抛 ValueError 而非 LimitOverrunError，锁住该行为
async def test_oversized_frame_returns_request_too_large(
    server: SocketServer, free_port: int
) -> None:
    payload = b'{"pad":"' + b"x" * (_SMALL_LIMIT * 4) + b'"}\n'
    resp = await _roundtrip(free_port, payload)
    assert resp["id"] is None
    assert resp["error"]["code"] == INVALID_REQUEST
    assert resp["error"]["message"] == "Request too large"


# 功能：验证 handler 内参数校验失败返回 -32602 Invalid params，并带回原请求 id
# 设计：handler 内用真实 pydantic 模型触发 ValidationError，覆盖服务器统一异常转换路径
async def test_handler_validation_error_returns_invalid_params(
    server: SocketServer, free_port: int
) -> None:
    req = {"jsonrpc": "2.0", "id": "t-1", "method": "test.strict", "params": {}}
    resp = await _roundtrip(free_port, (json.dumps(req) + "\n").encode())
    assert resp["id"] == "t-1"
    assert resp["error"]["code"] == INVALID_PARAMS
    assert resp["error"]["message"] == "Invalid params"
