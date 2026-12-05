from __future__ import annotations

import asyncio
from typing import Any

import pytest

from claude.cli.commands.run import StdoutPrinter, _wait_finished_with_permissions


class _FakeClient:
    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []

    async def send_command(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.commands.append((method, params))
        if method == "permission.respond":
            return {}
        raise AssertionError(f"unexpected method {method}")


# 功能：验证 claude run 等待 run.finished 期间能处理 permission.requested
# 设计：假 client + 注入 pending；stdin 回 y；断言发出 permission.respond 后 finished 可结束
@pytest.mark.asyncio
async def test_run_waits_and_responds_to_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient()
    printer = StdoutPrinter()
    finished = asyncio.Event()

    async def fake_readline(prompt: str) -> str:
        assert "[y/a/n/d]" in prompt
        return "y"

    monkeypatch.setattr("claude.cli.commands.run._readline", fake_readline)

    async def inject() -> None:
        await asyncio.sleep(0.05)
        printer.pending_permission_id = "tc-run-1"
        for _ in range(50):
            if any(m == "permission.respond" for m, _ in client.commands):
                finished.set()
                return
            await asyncio.sleep(0.02)
        finished.set()
        raise AssertionError("permission.respond was not sent")

    injector = asyncio.create_task(inject())
    await _wait_finished_with_permissions(client, printer, finished)  # type: ignore[arg-type]
    await injector

    assert ("permission.respond", {"tool_use_id": "tc-run-1", "decision": "allow_once"}) in [
        (m, p) for m, p in client.commands
    ]
    assert printer.pending_permission_id is None
