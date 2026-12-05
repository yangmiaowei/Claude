from __future__ import annotations

from rich.markup import escape
from rich.text import Text

from claude.tui.app import ToolCallBlock, _preview


# 功能：验证工具摘要里的 [x] / list[str] 不会被 Rich 当成 markup 吞掉
# 设计：用 Text.from_markup 解析 _summary()，断言转义后的原文仍在 plain 文本里
def test_tool_summary_escapes_brackets() -> None:
    block = ToolCallBlock("task_list", {})
    block.set_result("[x] #1: done\nlist[str] ok", 3)
    plain = Text.from_markup(block._summary()).plain
    assert "[x] #1: done" in plain
    assert "list[str]" in plain


# 功能：验证输出含 [/x] 时 _summary 不会触发 MarkupError
# 设计：未 escape 时 from_markup("[/x]") 会抛；escape 后应能解析
def test_tool_summary_escapes_closing_tag() -> None:
    block = ToolCallBlock("bash", {"command": "echo"})
    block.set_result("prefix [/x] suffix", 1)
    Text.from_markup(block._summary())  # must not raise


# 功能：验证 escape(_preview(...)) 对含括号的截断串仍安全
# 设计：纯函数层确认 preview + escape 组合可被 from_markup 吃下
def test_preview_then_escape_is_safe_markup() -> None:
    raw = "[x] " + ("a" * 80) + "[/x]"
    Text.from_markup(escape(_preview(raw, 50)))
