from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_GLOBAL_CONTEXT = "~/.claude/context.md"
_DEFAULT_PROJECT_CONTEXT = ".claude/context.md"


# 解析全局 context 路径：CLAUDE_GLOBAL_CONTEXT 优先
def default_global_context_path() -> Path:
    return Path(os.environ.get("CLAUDE_GLOBAL_CONTEXT", _DEFAULT_GLOBAL_CONTEXT)).expanduser()


# 解析项目 context 路径：CLAUDE_PROJECT_CONTEXT 优先（相对守护进程 cwd）
def default_project_context_path() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_CONTEXT", _DEFAULT_PROJECT_CONTEXT)).expanduser()


# 读取指定路径的 context.md，路径不存在或内容为空时返回空字符串
def load_context_file(path: Path) -> str:
    p = path.expanduser()
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()
