from __future__ import annotations

from pathlib import Path

from claude.core.events.bus import EventBus
from claude.core.runner import RunOutcome
from claude.core.session.manager import SessionManager
from claude.core.session.model import Session
from claude.core.session.store import SessionStore, default_sessions_root


class _Runner:
    async def run_and_capture(self, *_a: object, **_k: object) -> RunOutcome:
        return RunOutcome(status="success", result="done", reason=None)


# 功能：验证 load_from_store 能把磁盘上的 waiting session 装回内存并可 get_history
# 设计：先用一个 manager 写盘，再 new 一个空 manager 从同一 store 加载，模拟守护进程重启
async def test_load_from_store_restores_waiting_session(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    first = SessionManager(store, lambda: _Runner(), EventBus())  # type: ignore[arg-type]
    session = await first.create("chat", "t")
    store.write_meta(
        Session(
            id=session.id,
            mode="chat",
            status="waiting_for_input",
            title="t",
            created_at=session.created_at,
            updated_at=session.updated_at,
            run_ids=["run-1"],
        )
    )
    store.append_message(session.id, "user", "hello")

    second = SessionManager(store, lambda: _Runner(), EventBus())  # type: ignore[arg-type]
    assert second.load_from_store() == 1
    messages = await second.get_history(session.id)
    assert messages == [{"role": "user", "content": "hello"}]


# 功能：验证重启时 active 的 chat session 被回收为 waiting_for_input
# 设计：直接写一条 active meta，加载后断言状态被改写并落盘
def test_load_from_store_recovers_active_chat(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.write_meta(
        Session(
            id="sess-active",
            mode="chat",
            status="active",
            title="",
            created_at="t0",
            updated_at="t0",
            run_ids=["run-1"],
        )
    )
    manager = SessionManager(store, lambda: _Runner(), EventBus())  # type: ignore[arg-type]
    assert manager.load_from_store() == 1
    loaded = store.read_meta("sess-active")
    assert loaded.status == "waiting_for_input"


# 功能：验证重启时 active 的 one_shot session 被回收为 closed
# 设计：与 chat 对称，one_shot 中断后不应再接受消息
def test_load_from_store_recovers_active_one_shot(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.write_meta(
        Session(
            id="sess-os",
            mode="one_shot",
            status="active",
            title="",
            created_at="t0",
            updated_at="t0",
            run_ids=[],
        )
    )
    manager = SessionManager(store, lambda: _Runner(), EventBus())  # type: ignore[arg-type]
    assert manager.load_from_store() == 1
    assert store.read_meta("sess-os").status == "closed"


# 功能：验证 CLAUDE_SESSIONS_DIR 能覆盖默认 session 根目录
# 设计：monkeypatch 环境变量，断言 default_sessions_root 指向该路径
def test_default_sessions_root_respects_env(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "custom"))  # type: ignore[attr-defined]
    assert default_sessions_root() == (tmp_path / "custom")
