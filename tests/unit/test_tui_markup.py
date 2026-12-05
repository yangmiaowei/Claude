from __future__ import annotations

from rich.markup import escape
from rich.text import Text

from claude.tui.app import ToolCallBlock, _param_summary, _preview


# 功能：验证工具摘要里参数中的 [x] / list[str] 不会被 Rich 当成 markup 吞掉
# 设计：bash command 含括号；用 Text.from_markup 解析 _summary()，断言原文仍在 plain 里
def test_tool_summary_escapes_brackets() -> None:
    block = ToolCallBlock("bash", {"command": "echo '[x] #1 list[str]'"})
    plain = Text.from_markup(block._summary()).plain
    assert "[x] #1" in plain
    assert "list[str]" in plain


# 功能：验证展开详情时 output 含 [/x] 不会触发 MarkupError
# 设计：直接拼 detail 用的 markup 字符串并 from_markup；未 escape 时会抛
def test_tool_detail_escapes_closing_tag() -> None:
    block = ToolCallBlock("bash", {"command": "echo"})
    block.set_result("prefix [/x] suffix", 1)
    markup = (
        f"[dim]params[/dim]\n{escape(block._params_full)}\n\n"
        f"[dim]output[/dim]\n{escape(block._output)}\n\n"
        f"[dim]elapsed:[/dim] {block._elapsed_ms}ms"
    )
    Text.from_markup(markup)  # must not raise


# 功能：验证 escape(_preview(...)) 对含括号的截断串仍安全
# 设计：纯函数层确认 preview + escape 组合可被 from_markup 吃下
def test_preview_then_escape_is_safe_markup() -> None:
    raw = "[x] " + ("a" * 80) + "[/x]"
    Text.from_markup(escape(_preview(raw, 50)))
    Text.from_markup(escape(_param_summary("bash", {"command": raw})))
