from __future__ import annotations

from pathlib import Path


# 将工具传入的路径解析到当前工作目录之下；绝对路径、.. 或符号链接逃逸到目录外时抛 PermissionError
def resolve_in_cwd(path_str: str) -> Path:
    if Path(path_str).is_absolute():
        raise PermissionError(f"absolute path not allowed: {path_str}")
    if ".." in Path(path_str).parts:
        raise PermissionError(f"path traversal not allowed: {path_str}")

    root = Path.cwd().resolve()
    resolved = (root / path_str).resolve()
    if not resolved.is_relative_to(root):
        raise PermissionError(f"path escapes working directory: {path_str}")
    return resolved
