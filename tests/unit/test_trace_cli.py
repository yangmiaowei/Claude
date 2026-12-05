from __future__ import annotations

from claude.cli.commands.trace import _print_record, _short_run_id, _summarize
from claude.core.trace.record import TraceRecord


# 功能：验证摘要用的短 run_id 是末尾随机后缀，不是日期前缀
# 设计：run_id 格式 YYYYMMDD-HHMMSS-xxxxxx，[:8] 会得到日期；断言取的是最后一段
def test_short_run_id_uses_suffix_not_date() -> None:
    run_id = "20261205-093000-abc123"
    assert _short_run_id(run_id) == "abc123"
    assert _short_run_id(run_id) != run_id[:8]


# 功能：验证 response 摘要里的 run_id 同样用后缀
# 设计：直接调 _summarize，避免依赖彩色终端输出
def test_summarize_response_uses_short_run_id() -> None:
    record = TraceRecord(
        ts="2026-12-05T01:00:00.000Z",
        direction="CORE→CLIENT",
        layer="ipc",
        kind="response",
        data={
            "jsonrpc": "2.0",
            "id": "1",
            "result": {"run_id": "20261205-093000-abc123"},
        },
    )
    assert _summarize(record) == "run_id=abc123"


# 功能：验证 _print_record 在有 run_id 时输出后缀而非日期
# 设计：用 capsys 捕获 stdout，检查行里是 run=abc123 而不是日期前缀
def test_print_record_shows_suffix(capsys: object) -> None:
    record = TraceRecord(
        ts="2026-12-05T01:02:03.456Z",
        direction="CORE",
        layer="event",
        kind="event",
        run_id="20261205-093000-abc123",
        data={"type": "run.started"},
    )
    _print_record(record)
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "run=abc123" in out
    assert "run=20261205" not in out
