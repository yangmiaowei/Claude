from __future__ import annotations

import asyncio
from typing import Any

import pytest

from claude.cli.commands.chat import ChatPrinter, _send_message_with_permissions


class _FakeClient:
    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self._send_started = asyncio.Event()
        self._allow_send = asyncio.Event()

    async def send_command(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.commands.append((method, params))
        if method == "session.send_message":
            self._send_started.set()
            await self._allow_send.wait()
            return {"run_id": "run-1"}
        if method == "permission.respond":
            return {}
        raise AssertionError(f"unexpected method {method}")


# 功能：验证 send_message 等待期间出现审批时能发出 permission.respond 并完成发送
# 设计：假 client 卡住 send_message；后台协程在看到启动后注入 pending 并模拟 stdin 输入 y
@pytest.mark.asyncio
async def test_send_message_with_permissions_responds_while_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient()
    printer = ChatPrinter()

    async def fake_readline(prompt: str) -> str:
        assert "[y/a/n/d]" in prompt
        return "y"

    monkeypatch.setattr(
        "claude.cli.commands.chat._readline",
        fake_readline,
    )

    async def inject_permission() -> None:
        await client._send_started.wait()
        printer.pending_permission_id = "tc-1"
        # 给驱动循环一点时间发现 pending 并 readline
        await asyncio.sleep(0.05)
        # respond 发出后放行 send_message
        for _ in range(50):
            if any(m == "permission.respond" for m, _ in client.commands):
                client._allow_send.set()
                return
            await asyncio.sleep(0.02)
        client._allow_send.set()
        raise AssertionError("permission.respond was not sent")

    injector = asyncio.create_task(inject_permission())
    result = await _send_message_with_permissions(client, printer, "sess-1", "hello")  # type: ignore[arg-type]
    await injector

    assert result == {"run_id": "run-1"}
    assert client.commands[0][0] == "session.send_message"
    assert ("permission.respond", {"tool_use_id": "tc-1", "decision": "allow_once"}) in [
        (m, p) for m, p in client.commands
    ]
    assert printer.pending_permission_id is None
