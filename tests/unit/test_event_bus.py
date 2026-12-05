from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from claude.core.events.bus import EventBus


class _FakeEvent(BaseModel):
    value: str


async def test_publish_reaches_subscriber() -> None:
    bus = EventBus()
    received: list[BaseModel] = []

    async def handler(event: BaseModel) -> None:
        received.append(event)

    bus.subscribe(handler)
    event = _FakeEvent(value="hello")
    await bus.publish(event)
    assert received == [event]


async def test_multiple_subscribers_all_receive() -> None:
    bus = EventBus()
    counts = [0, 0]

    async def h1(e: BaseModel) -> None:
        counts[0] += 1

    async def h2(e: BaseModel) -> None:
        counts[1] += 1

    bus.subscribe(h1)
    bus.subscribe(h2)
    await bus.publish(_FakeEvent(value="x"))
    assert counts == [1, 1]


async def test_subscribers_called_in_order() -> None:
    bus = EventBus()
    order: list[int] = []

    async def h1(e: BaseModel) -> None:
        order.append(1)

    async def h2(e: BaseModel) -> None:
        order.append(2)

    bus.subscribe(h1)
    bus.subscribe(h2)
    await bus.publish(_FakeEvent(value="x"))
    assert order == [1, 2]


async def test_no_subscribers_publish_is_noop() -> None:
    bus = EventBus()
    await bus.publish(_FakeEvent(value="x"))  # should not raise


# 功能：验证某个订阅者抛异常时，后续订阅者照常收到事件，publish 本身也不抛出
# 设计：把会失败的订阅者放在第一个，若异常未被隔离，第二个订阅者就收不到，能同时验证两条性质
async def test_failing_subscriber_does_not_block_others() -> None:
    bus = EventBus()
    received: list[BaseModel] = []

    async def broken(e: BaseModel) -> None:
        raise RuntimeError("subscriber bug")

    async def ok(e: BaseModel) -> None:
        received.append(e)

    bus.subscribe(broken)
    bus.subscribe(ok)
    event = _FakeEvent(value="x")
    await bus.publish(event)
    assert received == [event]


# 功能：验证订阅者里的 CancelledError 仍会向上传播
# 设计：取消是 BaseException，隔离只针对 Exception；吞掉取消会让 Ctrl+C 和 run 取消失效
async def test_cancelled_error_in_subscriber_propagates() -> None:
    bus = EventBus()

    async def cancelled(e: BaseModel) -> None:
        raise asyncio.CancelledError()

    bus.subscribe(cancelled)
    with pytest.raises(asyncio.CancelledError):
        await bus.publish(_FakeEvent(value="x"))
