from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

from claude.core.config import ClaudeConfig
from claude.core.transport.socket_client import IpcError, SocketClient

_DECISION_MAP: dict[str, str] = {
    "y": "allow_once",
    "a": "always_allow",
    "n": "deny_once",
    "d": "always_deny",
}


class StdoutPrinter:
    # 接收 dict 格式的事件并将运行进度格式化打印到终端
    def __init__(self) -> None:
        self._inline = False  # True while LLM tokens are mid-line
        self._run_start: float = 0.0
        self.pending_permission_id: str | None = None

    # 若当前行有未换行的 token，补一个换行符
    def _ensure_newline(self) -> None:
        if self._inline:
            print()
            self._inline = False

    # 根据事件 type 字段分发并格式化打印到 stdout/stderr
    async def handle(self, event: dict[str, Any]) -> None:
        t = event.get("type", "")

        if t == "run.started":
            self._run_start = time.monotonic()
            print(f"[run] {event.get('run_id', '')}")

        elif t == "step.started":
            self._ensure_newline()
            print(f"[step {event.get('step')}] planning...")

        elif t == "llm.token":
            print(event.get("token", ""), end="", flush=True)
            self._inline = True

        elif t == "tool.call_started":
            self._ensure_newline()
            params_str = json.dumps(event.get("params", {}), ensure_ascii=False)
            print(f"[tool] {event.get('tool_name', '')} {params_str}")

        elif t == "tool.call_finished":
            print(f"[tool] {event.get('tool_name', '')} ✓  {event.get('elapsed_ms')}ms")

        elif t == "tool.call_failed":
            print(
                f"[tool] {event.get('tool_name', '')} ✗  {event.get('error_message', '')}",
                file=sys.stderr,
            )

        elif t == "permission.requested":
            self._ensure_newline()
            tool_name = str(event.get("tool_name", ""))
            param_preview = str(event.get("param_preview", ""))
            tool_use_id = str(event.get("tool_use_id", ""))
            print(f"[permission] {tool_name}  {param_preview}")
            print("  y=allow once  a=always allow  n=deny once  d=always deny")
            self.pending_permission_id = tool_use_id

        elif t == "step.finished":
            self._ensure_newline()
            print(f"[step {event.get('step')}] done")

        elif t == "run.finished":
            self._ensure_newline()
            self.pending_permission_id = None
            elapsed = time.monotonic() - self._run_start
            print(f"[run] {event.get('status', '')}  {event.get('steps')} steps  {elapsed:.1f}s")


type EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


class RunEventFilter:
    # 从全局事件流中只挑出本次 run（及其派生子 run）的事件转交给 deliver
    def __init__(self, deliver: EventCallback) -> None:
        self._deliver = deliver
        self._run_ids: set[str] = set()
        self._bound = False
        self._pending: list[dict[str, Any]] = []

    # 作为 SocketClient 事件回调：run_id 未知前先缓存，之后按 run_id 过滤
    async def on_event(self, event: dict[str, Any]) -> None:
        if not self._bound:
            self._pending.append(event)
            return
        await self._accept(event)

    # agent.run 返回后绑定 run_id，并按到达顺序补发缓存中属于本 run 的事件
    async def bind(self, run_id: str) -> None:
        self._run_ids.add(run_id)
        # 补发期间新到的事件仍进缓存；清空缓存与置 _bound 之间没有 await，不会乱序
        while self._pending:
            await self._accept(self._pending.pop(0))
        self._bound = True

    # 属于本 run 或已知子 run 的事件才转交；子 agent 启动时登记其 run_id
    async def _accept(self, event: dict[str, Any]) -> None:
        if event.get("type") == "subagent.started" and event.get("parent_run_id") in self._run_ids:
            self._run_ids.add(event.get("run_id", ""))
        if event.get("run_id") in self._run_ids:
            await self._deliver(event)


# 在线程池中读取 stdin，避免阻塞 socket event loop
async def _readline(prompt: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, input, prompt)


# 等待本 run 结束；期间若出现权限审批则读 [y/a/n/d] 并响应
async def _wait_finished_with_permissions(
    client: SocketClient,
    printer: StdoutPrinter,
    finished: asyncio.Event,
) -> None:
    wait_task = asyncio.create_task(finished.wait())
    try:
        while not wait_task.done():
            if printer.pending_permission_id is not None:
                try:
                    line = await _readline("[y/a/n/d] ")
                except (EOFError, KeyboardInterrupt):
                    raise
                decision = _DECISION_MAP.get(line.strip().lower())
                if decision is None:
                    print(
                        "  enter y (allow once), a (always allow), "
                        "n (deny once), d (always deny)"
                    )
                    continue
                tool_use_id = printer.pending_permission_id
                printer.pending_permission_id = None
                await client.send_command(
                    "permission.respond",
                    {"tool_use_id": tool_use_id, "decision": decision},
                )
                continue
            await asyncio.wait({wait_task}, timeout=0.1)
        await wait_task
    finally:
        if not wait_task.done():
            wait_task.cancel()
            try:
                await wait_task
            except asyncio.CancelledError:
                pass


# 异步核心：连接 daemon，订阅事件，触发 run，等待本 run 的 run.finished
async def _run_async(goal: str, config: ClaudeConfig) -> int:
    client = SocketClient(config.host, config.port)
    try:
        await client.connect()
    except (ConnectionRefusedError, OSError):
        print(f"error: core not running ({config.host}:{config.port})", file=sys.stderr)
        return 1

    printer = StdoutPrinter()
    finished = asyncio.Event()
    exit_code = 0
    run_id = ""

    async def deliver(event: dict[str, Any]) -> None:
        nonlocal exit_code
        await printer.handle(event)
        if event.get("type") == "run.finished" and event.get("run_id") == run_id:
            if event.get("status") != "success":
                exit_code = 1
            finished.set()

    events = RunEventFilter(deliver)
    client.on_event(events.on_event)
    loop_task = asyncio.create_task(client.run_event_loop())

    try:
        await client.send_command(
            "event.subscribe",
            {
                "topics": [
                    "run.*",
                    "step.*",
                    "tool.*",
                    "llm.token",
                    "llm.usage",
                    "subagent.*",
                    "permission.*",
                ],
                "scope": "global",
            },
        )
        result = await client.send_command("agent.run", {"goal": goal})
    except IpcError as e:
        print(f"error: {e}", file=sys.stderr)
        loop_task.cancel()
        await client.close()
        return 1

    run_id = result["run_id"]
    await events.bind(run_id)
    try:
        await _wait_finished_with_permissions(client, printer, finished)
    except (EOFError, KeyboardInterrupt):
        loop_task.cancel()
        await client.close()
        raise

    loop_task.cancel()
    try:
        await loop_task
    except asyncio.CancelledError:
        pass

    await client.close()
    return exit_code


# 执行 claude run --goal "..." 命令
def cmd_run(goal: str, config: ClaudeConfig) -> None:
    try:
        exit_code = asyncio.run(_run_async(goal, config))
    except KeyboardInterrupt:
        sys.exit(130)
    sys.exit(exit_code)
