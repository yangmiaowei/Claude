from __future__ import annotations

from pathlib import Path

import pytest

from claude.core.tools.builtin.read_file import ReadFileTool


async def test_read_existing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "hello.txt"
    f.write_text("hello world", encoding="utf-8")
    result = await ReadFileTool().invoke({"path": f.name})
    assert not result.is_error
    assert result.content == "hello world"


async def test_file_not_found_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError):
        await ReadFileTool().invoke({"path": "missing.txt"})


async def test_path_traversal_dotdot_raises() -> None:
    with pytest.raises(PermissionError):
        await ReadFileTool().invoke({"path": "../secret.txt"})


async def test_path_traversal_nested_raises() -> None:
    with pytest.raises(PermissionError):
        await ReadFileTool().invoke({"path": "subdir/../../etc/passwd"})


async def test_truncation_over_512kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "big.txt"
    f.write_bytes(b"x" * (600 * 1024))
    result = await ReadFileTool().invoke({"path": f.name})
    assert not result.is_error
    assert result.content.endswith("[truncated]")
    # Actual text content is exactly 512KB worth of 'x' chars
    assert result.content.startswith("x" * (512 * 1024))


async def test_exact_512kb_is_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "exact.txt"
    f.write_bytes(b"y" * (512 * 1024))
    result = await ReadFileTool().invoke({"path": f.name})
    assert not result.is_error
    assert not result.content.endswith("[truncated]")
    assert len(result.content) == 512 * 1024


async def test_empty_file_returns_empty_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "empty.txt"
    f.write_text("", encoding="utf-8")
    result = await ReadFileTool().invoke({"path": f.name})
    assert not result.is_error
    assert result.content == ""


# 功能：验证绝对路径即使指向真实存在的文件也会被拒绝
# 设计：在 tmp_path 中建文件并以其绝对路径调用，排除"文件不存在"导致的误判，确保拒绝来自路径检查
async def test_absolute_path_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "inside.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(PermissionError):
        await ReadFileTool().invoke({"path": str(f)})


# 功能：验证工作目录内指向目录外的符号链接无法被读取
# 设计：路径字符串本身是合法的相对路径，只有 resolve 之后才能发现逃逸，覆盖纯字符串检查的盲区
async def test_symlink_escaping_cwd_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "link.txt").symlink_to(outside)
    monkeypatch.chdir(workdir)
    with pytest.raises(PermissionError):
        await ReadFileTool().invoke({"path": "link.txt"})
