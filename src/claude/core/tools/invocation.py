from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import cast

from claude.core.bus.events import (
    ToolCallFailedEvent,
    ToolCallFinishedEvent,
    ToolCallStartedEvent,
)
from claude.core.events.bus import EventBus
from claude.core.llm.types import ToolCallBlock
from claude.core.tools.base import ToolResult
from claude.core.tools.registry import ToolRegistry

_DEFAULT_TIMEOUT: float = 120.0


def _now() -> str:
    return datetime.now(UTC).isoformat()


# bool 是 int 的子类，integer / number 需要单独排除
_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


# 按 input_schema.properties 校验顶层参数的 JSON 类型，返回错误描述列表
def _check_param_types(schema: dict[str, object], params: dict[str, object]) -> list[str]:
    props = schema.get("properties")
    if not isinstance(props, dict):
        return []
    errors: list[str] = []
    for name, value in params.items():
        spec = props.get(name)
        if not isinstance(spec, dict):
            continue
        expected = spec.get("type")
        if not isinstance(expected, str) or expected not in _JSON_TYPES:
            continue
        ok = isinstance(value, _JSON_TYPES[expected])
        if expected in ("integer", "number") and isinstance(value, bool):
            ok = False
        if not ok:
            errors.append(f"{name} must be {expected}, got {type(value).__name__}")
    return errors


# 发布 ToolCallFailedEvent 并返回对应的 ToolResult
async def _fail(
    bus: EventBus,
    run_id: str,
    tool_call: ToolCallBlock,
    error_type: str,
    error_message: str,
    elapsed_ms: int,
) -> ToolResult:
    await bus.publish(
        ToolCallFailedEvent(
            run_id=run_id,
            tool_use_id=tool_call.id,
            tool_name=tool_call.name,
            error_type=error_type,
            error_message=error_message,
            elapsed_ms=elapsed_ms,
            ts=_now(),
        )
    )
    return ToolResult(content=error_message, is_error=True, error_type=error_type)


# 校验参数、限时调用工具、发布进度事件，返回 ToolResult（不抛异常）
async def invoke_tool(
    registry: ToolRegistry,
    tool_call: ToolCallBlock,
    bus: EventBus,
    run_id: str,
    timeout: float = _DEFAULT_TIMEOUT,
) -> ToolResult:
    t0 = time.monotonic()

    await bus.publish(
        ToolCallStartedEvent(
            run_id=run_id,
            tool_use_id=tool_call.id,
            tool_name=tool_call.name,
            params=dict(tool_call.input),
            ts=_now(),
        )
    )

    def elapsed() -> int:
        return int((time.monotonic() - t0) * 1000)

    tool = registry.get(tool_call.name)
    if tool is None:
        return await _fail(
            bus, run_id, tool_call,
            "runtime_error", f"unknown tool: {tool_call.name}", elapsed(),
        )

    required: list[str] = cast(list[str], tool.input_schema.get("required", []))
    missing = [p for p in required if p not in tool_call.input]
    if missing:
        return await _fail(
            bus, run_id, tool_call,
            "schema_error", f"missing required parameters: {', '.join(missing)}", elapsed(),
        )

    type_errors = _check_param_types(tool.input_schema, tool_call.input)
    if type_errors:
        return await _fail(
            bus, run_id, tool_call,
            "schema_error", f"invalid parameter types: {'; '.join(type_errors)}", elapsed(),
        )
    
    try:
        result = await asyncio.wait_for(tool.invoke(dict(tool_call.input)), timeout=timeout)
        ms = elapsed()
        if result.is_error:
            return await _fail(
                bus, run_id, tool_call,
                result.error_type or "runtime_error", result.content, ms,
            )
        await bus.publish(
            ToolCallFinishedEvent(
                run_id=run_id,
                tool_use_id=tool_call.id,
                tool_name=tool_call.name,
                elapsed_ms=ms,
                output=result.content,
                ts=_now(),
            )
        )
        return result
    except TimeoutError:
        return await _fail(
            bus, run_id, tool_call,
            "timeout", f"tool time out after {timeout}s", elapsed(),
        )
    except Exception as exc:
        return await _fail(
            bus, run_id, tool_call,
            "runtime_error", str(exc), elapsed(),
        )