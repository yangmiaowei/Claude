from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from claude.core.app import CoreApp
from claude.core.permissions.manager import PermissionManager, _PendingRequest
from claude.core.permissions.storage import default_policy_path


# 功能：验证 session.close 会 cancel 该 session 上挂起的审批 Future
# 设计：手动往 PermissionManager 塞一个 pending Future，走 close handler，断言 Future 得到 deny_once
@pytest.mark.asyncio
async def test_session_close_cancels_pending_permission() -> None:
    app = CoreApp()
    manager = PermissionManager(timeout_s=0)
    app._permission_manager = manager

    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()
    manager._pending["tc-close"] = _PendingRequest(
        future=future, session_id="sess-1", tool_name="bash"
    )

    class _Sessions:
        async def close(self, sid: str) -> None:
            assert sid == "sess-1"

    app._sessions = _Sessions()  # type: ignore[assignment]
    await app._session_close_handler({"type": "session.close", "session_id": "sess-1"})
    assert future.done()
    assert future.result() == "deny_once"
    assert "tc-close" not in manager._pending


# 功能：验证断线 hook 会按连接绑定的 session 取消审批
# 设计：用 object 充当 writer；bind 后调用 _on_client_disconnect
@pytest.mark.asyncio
async def test_disconnect_cancels_bound_session_permissions() -> None:
    app = CoreApp()
    manager = PermissionManager(timeout_s=0)
    app._permission_manager = manager
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()
    manager._pending["tc-disc"] = _PendingRequest(
        future=future, session_id="sess-2", tool_name="bash"
    )
    writer = object()
    app._writer_sessions[id(writer)] = {"sess-2"}
    app._on_client_disconnect(writer)  # type: ignore[arg-type]
    assert future.result() == "deny_once"
    assert id(writer) not in app._writer_sessions


# 功能：验证 CLAUDE_POLICY_FILE 覆盖默认策略路径
# 设计：monkeypatch 环境变量后断言 default_policy_path
def test_default_policy_path_respects_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "policy.toml"
    monkeypatch.setenv("CLAUDE_POLICY_FILE", str(target))
    assert default_policy_path() == target
