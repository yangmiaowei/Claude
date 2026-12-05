from __future__ import annotations

from pathlib import Path
from typing import Any

from claude.core.events.bus import EventBus
from claude.core.runner import RunOutcome
from claude.core.session.manager import SessionManager
from claude.core.session.model import Session
from claude.core.session.store import SessionStore
from claude.core.skills.loader import Skill


class _CaptureRunner:
    last_goal: str | None = None
    last_override: str | None = None
    last_whitelist: list[str] | None = None

    # 记录 skill 展开后传给 runner 的参数，不真正跑 agent
    async def run_and_capture(
        self,
        goal: str,
        *,
        run_id: str | None = None,
        session: Session | None = None,
        store: SessionStore | None = None,
        system_prompt_override: str | None = None,
        tool_whitelist: list[str] | None = None,
    ) -> RunOutcome:
        type(self).last_goal = goal
        type(self).last_override = system_prompt_override
        type(self).last_whitelist = tool_whitelist
        assert session is not None and store is not None and run_id is not None
        store.append_messages(
            session.id,
            [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]}],
            run_id,
        )
        return RunOutcome(status="success", result="ok", reason=None)


# 功能：验证 /skill 把替换后的模板注入 system_prompt_override，且 thread/goal 保留斜杠原文
# 设计：stub SkillLoader.resolve，捕获 runner 入参；断言 override 无 $ARGUMENTS、含实参，goal 仍是原命令
async def test_skill_slash_renders_into_system_override(
    tmp_path: Path, monkeypatch: Any
) -> None:
    store = SessionStore(tmp_path)
    bus = EventBus()
    manager = SessionManager(store, lambda: _CaptureRunner(), bus)  # type: ignore[arg-type]
    skill = Skill(
        name="demo",
        description="demo skill",
        system_prompt_template="Do this carefully: $ARGUMENTS",
        allowed_tools=["read_file", "list_dir"],
    )
    monkeypatch.setattr(manager._skill_loader, "resolve", lambda _name: skill)

    session = await manager.create("chat")
    await manager.send_message(session.id, "/demo build the thing")

    assert _CaptureRunner.last_goal == "/demo build the thing"
    assert _CaptureRunner.last_override is not None
    assert "$ARGUMENTS" not in _CaptureRunner.last_override
    assert "build the thing" in _CaptureRunner.last_override
    assert _CaptureRunner.last_whitelist == ["read_file", "list_dir"]
    history = store.read_messages(session.id)
    assert history[0] == {"role": "user", "content": "/demo build the thing"}
