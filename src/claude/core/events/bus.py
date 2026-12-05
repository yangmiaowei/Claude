from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from pydantic import BaseModel

type EventHandler = Callable[[BaseModel], Awaitable[None]]

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self) -> None:
        self._subscribers: list[EventHandler] = []

    # 注册一个事件处理函数
    def subscribe(self, handler: EventHandler) -> None:
        self._subscribers.append(handler)

    # 移除一个事件处理函数，未注册时忽略
    def unsubscribe(self, handler: EventHandler) -> None:
        if handler in self._subscribers:
            self._subscribers.remove(handler)

    # 按注册顺序依次调用所有订阅者；单个订阅者出错只记日志，不影响其它订阅者和发布方
    async def publish(self, event: BaseModel) -> None:
        # 遍历副本：订阅者可能在 await 期间退订（例如 run 结束时 EventWriter 退出）
        for handler in list(self._subscribers):
            try:
                await handler(event)
            except Exception:
                logger.exception(
                    "event subscriber %r failed on %s",
                    handler,
                    getattr(event, "type", type(event).__name__),
                )
