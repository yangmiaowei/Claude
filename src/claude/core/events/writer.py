from __future__ import annotations

import logging
from pathlib import Path
from typing import IO

from pydantic import BaseModel

from claude.core.events.bus import EventBus

logger = logging.getLogger(__name__)


class EventWriter:
    # run_id 为 None 时写入收到的全部事件；否则只写属于该 run 的事件
    def __init__(self, path: Path, *, run_id: str | None = None) -> None:
        self._path = path
        self._run_id = run_id
        self._file: IO[str] | None = None
        self._bus: EventBus | None = None

    # 打开事件文件（追加模式），供 async with 使用
    async def __aenter__(self) -> EventWriter:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self._path, "a", encoding="utf-8")
        return self

    # 从 bus 退订并关闭事件文件
    async def __aexit__(self, *args: object) -> None:
        if self._bus is not None:
            self._bus.unsubscribe(self.handle)
            self._bus = None
        if self._file is not None:
            self._file.close()
            self._file = None

    # 将事件序列化为 JSON 行并写入文件，写入失败时记录日志但不抛出异常
    async def handle(self, event: BaseModel) -> None:
        if self._file is None or not self._belongs_to_run(event):
            return
        try:
            self._file.write(event.model_dump_json() + "\n")
            self._file.flush()
        except (OSError, ValueError) as e:
            logger.error("EventWriter: failed to write event: %s", e)

    # 判断事件是否属于本 run：run_id 相同，或是本 run 派生出的子 run 的生命周期事件
    def _belongs_to_run(self, event: BaseModel) -> bool:
        if self._run_id is None:
            return True
        return (
            getattr(event, "run_id", None) == self._run_id
            or getattr(event, "parent_run_id", None) == self._run_id
        )

    # 将 handle 注册为 bus 的订阅者，退出 async with 时自动退订
    def subscribe(self, bus: EventBus) -> None:
        bus.subscribe(self.handle)
        self._bus = bus
