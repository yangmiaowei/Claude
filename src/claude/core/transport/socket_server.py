from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from claude.core.bus.envelope import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    HandlerError,
    JsonRpcError,
    JsonRpcRequest,
    JsonRpcSuccess,
    make_error,
)
from claude.core.trace.record import TraceRecord
from claude.core.trace.writer import TraceWriter
from claude.core.transport.ipc_broadcaster import IpcEventBroadcaster

logger = logging.getLogger(__name__)

type CommandHandler = Callable[[dict[str, Any]], Awaitable[Any]]
type DisconnectHook = Callable[[asyncio.StreamWriter], None]

# 每个连接处理协程中，当前正在处理的 writer（供 handler 读取连接上下文）
_writer_var: ContextVar[asyncio.StreamWriter] = ContextVar("_writer_var")


def _now() -> str:
    return datetime.now(UTC).isoformat()


# 返回当前 handler 调用所属连接的 StreamWriter
def get_connection_writer() -> asyncio.StreamWriter:
    return _writer_var.get()

_MAX_LINE_BYTES = 64 * 1024 * 1024  # 64 MB per frame，兼容 MCP 大文件工具结果


class SocketServer:
    def __init__(
        self,
        host: str,
        port: int,
        broadcaster: IpcEventBroadcaster | None = None,
        trace: TraceWriter | None = None,
        *,
        on_disconnect: DisconnectHook | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._handlers: dict[str, CommandHandler] = {}
        self._server: asyncio.AbstractServer | None = None
        self._broadcaster = broadcaster
        self._trace = trace
        self._on_disconnect = on_disconnect
        self._active_writers: set[asyncio.StreamWriter] = set()
        # 每连接一把写锁，避免 create_task 后并发 _send 交错 NDJSON 行
        self._write_locks: dict[int, asyncio.Lock] = {}

    # 注册一个方法名对应的命令处理函数
    def register(self, method: str, handler: CommandHandler) -> None:
        self._handlers[method] = handler

    # 启动 TCP 服务器；若端口已被占用则退出进程
    async def start(self) -> str:
        try:
            _r, w = await asyncio.open_connection(self._host, self._port)
            w.close()
            await w.wait_closed()
            raise SystemExit(f"core already running at {self._host}:{self._port}")
        except (ConnectionRefusedError, OSError):
            pass

        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self._host,
            port=self._port,
            limit=_MAX_LINE_BYTES,
        )
        return f"{self._host}:{self._port}"

    # 关闭服务器：先断开所有活跃连接，再等待服务器完全关闭（最多 2 秒）
    async def stop(self) -> None:
        if self._server is None:
            return
        for writer in list(self._active_writers):
            try:
                writer.close()
            except Exception:
                pass
        self._server.close()
        try:
            await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
        except (TimeoutError, asyncio.CancelledError):
            pass

    # 处理单个客户端连接，完成后关闭写流
    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        peer = writer.get_extra_info("peername", "<unknown>")
        logger.debug("client connected: %s", peer)
        self._active_writers.add(writer)
        self._write_locks[id(writer)] = asyncio.Lock()
        try:
            await self._read_loop(reader, writer)
        finally:
            self._active_writers.discard(writer)
            self._write_locks.pop(id(writer), None)
            if self._on_disconnect is not None:
                try:
                    self._on_disconnect(writer)
                except Exception:
                    logger.exception("on_disconnect hook failed for %s", peer)
            if self._broadcaster is not None:
                self._broadcaster.unsubscribe(writer)
            try:
                writer.close()
            except Exception:
                pass
            logger.debug("client disconnected: %s", peer)

    # 持续读取换行分隔的 JSON 行并逐行分发处理
    async def _read_loop(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        while True:
            try:
                line = await reader.readline()
            # readline 超过 limit 时把 LimitOverrunError 转成 ValueError 抛出
            except ValueError:
                await self._send(writer, make_error(None, INVALID_REQUEST, "Request too large"))
                return

            if not line:
                return

            # 每条命令独立作为 task 执行，避免长时间运行的 handler（如 session.send_message）
            # 阻塞读循环，使 permission.respond 等并发命令能被及时处理
            asyncio.create_task(self._handle_line(line, writer))

    # 解析单行 JSON-RPC 请求并调用对应 handler，将结果或错误写回客户端
    async def _handle_line(self, line: bytes, writer: asyncio.StreamWriter) -> None:
        try:
            raw: Any = json.loads(line)
        except json.JSONDecodeError as e:
            await self._send(writer, make_error(None, PARSE_ERROR, f"Parse error: {e}"))
            return

        try:
            req = JsonRpcRequest.model_validate(raw)
        except ValidationError as e:
            await self._send(writer, make_error(None, INVALID_REQUEST, "Invalid Request", str(e)))
            return

        # 命令记录延后到 handler 返回后再写，以便填上 result 里的 run_id；
        # 失败路径同样先记 command，再记 error，按 run_id 过滤时不会丢 IPC 段
        cmd_ts = _now()
        client_id = str(writer.get_extra_info("peername", "<unknown>"))

        handler = self._handlers.get(req.method)
        if handler is None:
            self._emit_ipc_command(cmd_ts, client_id, req, run_id=None)
            await self._send(
                writer,
                make_error(req.id, METHOD_NOT_FOUND, f"Method not found: {req.method}"),
            )
            return

        _writer_var.set(writer)
        try:
            result = await handler(req.params)
        except HandlerError as e:
            self._emit_ipc_command(cmd_ts, client_id, req, run_id=None)
            await self._send(writer, make_error(req.id, e.code, str(e), e.data))
            return
        except ValidationError as e:
            self._emit_ipc_command(cmd_ts, client_id, req, run_id=None)
            await self._send(
                writer,
                make_error(req.id, INVALID_PARAMS, "Invalid params", str(e)),
            )
            return
        except Exception as e:
            logger.exception("handler %s raised: %s", req.method, e)
            self._emit_ipc_command(cmd_ts, client_id, req, run_id=None)
            await self._send(writer, make_error(req.id, INTERNAL_ERROR, "Internal error"))
            return

        result_data: Any = result.model_dump() if isinstance(result, BaseModel) else result
        run_id = result_data.get("run_id") if isinstance(result_data, dict) else None
        if not isinstance(run_id, str):
            run_id = None
        self._emit_ipc_command(cmd_ts, client_id, req, run_id=run_id)
        try:
            await self._send(
                writer, JsonRpcSuccess(id=req.id, result=result_data), run_id=run_id
            )
        except (ConnectionResetError, BrokenPipeError, OSError):
            logger.debug("client disconnected before response for %s", req.method)

    # 写入一条 IPC command 埋点（run_id 可空）
    def _emit_ipc_command(
        self,
        ts: str,
        client_id: str,
        req: JsonRpcRequest,
        *,
        run_id: str | None,
    ) -> None:
        if self._trace is None:
            return
        self._trace.emit(
            TraceRecord(
                ts=ts,
                direction="CLIENT→CORE",
                layer="ipc",
                kind="command",
                run_id=run_id,
                client_id=client_id,
                data={"method": req.method, "id": req.id, "params": req.params},
            )
        )

    # 将 pydantic 消息序列化为 JSON 行并写入流，随后刷新缓冲区
    async def _send(
        self,
        writer: asyncio.StreamWriter,
        msg: BaseModel,
        *,
        run_id: str | None = None,
    ) -> None:
        lock = self._write_locks.get(id(writer))
        if lock is None:
            lock = asyncio.Lock()
            self._write_locks[id(writer)] = lock
        async with lock:
            writer.write(msg.model_dump_json().encode() + b"\n")
            await writer.drain()
            if self._trace is not None:
                kind = "error" if isinstance(msg, JsonRpcError) else "response"
                client_id = str(writer.get_extra_info("peername", "<unknown>"))
                self._trace.emit(
                    TraceRecord(
                        ts=_now(),
                        direction="CORE→CLIENT",
                        layer="ipc",
                        kind=kind,
                        run_id=run_id,
                        client_id=client_id,
                        data=msg.model_dump(),
                    )
                )
