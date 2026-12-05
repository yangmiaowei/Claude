from __future__ import annotations

import asyncio
import json
from typing import cast
from unittest.mock import AsyncMock, MagicMock

from claude.core.bus.events import RunStartedEvent, StepStartedEvent
from claude.core.transport.ipc_broadcaster import _MAX_PENDING_BYTES, IpcEventBroadcaster


def _make_writer(
    *,
    write_raises: Exception | None = None,
    closing: bool = False,
    buffer_size: int = 0,
) -> asyncio.StreamWriter:
    writer = MagicMock(spec=asyncio.StreamWriter)
    writer.drain = AsyncMock()
    if write_raises is not None:
        writer.write.side_effect = write_raises
    writer.is_closing.return_value = closing
    writer.transport.get_write_buffer_size.return_value = buffer_size
    return cast(asyncio.StreamWriter, writer)


def _run_started(run_id: str = "r1") -> RunStartedEvent:
    return RunStartedEvent(run_id=run_id, goal="test", ts="2026-01-01T00:00:00Z")


# 功能：验证 subscribe 后 handle 将匹配 topic 的事件写入 writer，且内容是合法的 EventPushEnvelope
# 设计：用 MagicMock writer 捕获写入的字节，反序列化后断言 kind 和 event.type，排除对网络层的依赖
async def test_subscriber_receives_matching_event() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    broadcaster.subscribe(writer, topics=["run.*"])

    await broadcaster.handle(_run_started())

    writer.write.assert_called_once()  # type: ignore[attr-defined]
    data = json.loads(writer.write.call_args[0][0].rstrip(b"\n"))  # type: ignore[attr-defined]
    assert data["kind"] == "event"
    assert data["event"]["type"] == "run.started"


# 功能：验证无订阅时 handle 不向任何 writer 写入数据
# 设计：创建 broadcaster 但不 subscribe，调用 handle 后断言 write 从未被调用，验证空 fan-out 的边界情况
async def test_no_subscription_no_write() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()

    await broadcaster.handle(_run_started())

    writer.write.assert_not_called()  # type: ignore[attr-defined]


# 功能：验证 topic glob "step.*" 匹配 step.started 但不匹配 run.started
# 设计：向同一 broadcaster 发布两种事件，断言 write 只被调用一次，验证 fnmatch 语义的 glob 边界行为
async def test_topic_glob_matches_step_not_run() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    broadcaster.subscribe(writer, topics=["step.*"])

    step_event = StepStartedEvent(run_id="r1", step=1, ts="2026-01-01T00:00:00Z")
    run_event = _run_started()

    await broadcaster.handle(step_event)
    await broadcaster.handle(run_event)

    assert writer.write.call_count == 1  # type: ignore[attr-defined]
    data = json.loads(writer.write.call_args[0][0].rstrip(b"\n"))  # type: ignore[attr-defined]
    assert data["event"]["type"] == "step.started"


# 功能：验证 scope="global" 的订阅能收到任意 run_id 的事件
# 设计：发布两个不同 run_id 的事件，断言两次都写入，确认 global scope 不过滤 run_id 字段
async def test_scope_global_receives_all_run_ids() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    broadcaster.subscribe(writer, topics=["run.*"], scope="global")

    await broadcaster.handle(_run_started("r1"))
    await broadcaster.handle(_run_started("r2"))

    assert writer.write.call_count == 2  # type: ignore[attr-defined]


# 功能：验证 scope="run:<id>" 只接收匹配 run_id 的事件，过滤其他 run_id
# 设计：订阅 scope="run:abc"，发布 run_id="abc" 和 run_id="xyz"，断言只写入一次，验证 run-specific scope 的过滤语义
async def test_scope_run_specific_filters_other_run_ids() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    broadcaster.subscribe(writer, topics=["run.*"], scope="run:abc")

    await broadcaster.handle(_run_started("abc"))
    await broadcaster.handle(_run_started("xyz"))

    assert writer.write.call_count == 1  # type: ignore[attr-defined]


# 功能：验证 unsubscribe 后 handle 不再向该 writer 发送事件
# 设计：先 subscribe 再 unsubscribe，再调用 handle，断言 write 从未被调用，验证订阅生命周期的正确性
async def test_unsubscribe_stops_delivery() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    broadcaster.subscribe(writer, topics=["run.*"])
    broadcaster.unsubscribe(writer)

    await broadcaster.handle(_run_started())

    writer.write.assert_not_called()  # type: ignore[attr-defined]


# 功能：验证写入失败（ConnectionResetError）后订阅自动移除，下次 handle 不再尝试写入
# 设计：write() 抛出 ConnectionResetError 触发死连接清理；断言第二次 handle 时 write 未被调用；
#       第一次 write 已被调用（并抛错），call_count==1 是预期行为而非被测点
async def test_dead_connection_removed_after_failure() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer(write_raises=ConnectionResetError())
    broadcaster.subscribe(writer, topics=["run.*"])

    event = _run_started()
    await broadcaster.handle(event)  # write fails → subscription removed

    assert writer.write.call_count == 1  # type: ignore[attr-defined]

    writer.write.reset_mock()  # type: ignore[attr-defined]
    await broadcaster.handle(event)  # no subscribers remain
    writer.write.assert_not_called()  # type: ignore[attr-defined]


# 功能：验证已在关闭中的连接不再被写入，且订阅被移除
# 设计：is_closing()=True 模拟对端已断开但服务端 finally 尚未执行 unsubscribe 的窗口
async def test_closing_connection_skipped_and_removed() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer(closing=True)
    broadcaster.subscribe(writer, topics=["run.*"])

    await broadcaster.handle(_run_started())

    writer.write.assert_not_called()  # type: ignore[attr-defined]
    assert broadcaster._subscriptions == []


# 功能：验证 handle 不等待 drain：客户端不读数据时广播仍立即返回，不拖住 EventBus.publish
# 设计：drain 用永不完成的 Future 模拟发送缓冲区满的慢客户端；wait_for 1s 超时即说明 handle 被它卡住
async def test_handle_does_not_wait_for_drain() -> None:
    broadcaster = IpcEventBroadcaster()
    writer = _make_writer()
    writer.drain = AsyncMock(side_effect=lambda: asyncio.get_running_loop().create_future())  # type: ignore[method-assign]
    broadcaster.subscribe(writer, topics=["run.*"])

    await asyncio.wait_for(broadcaster.handle(_run_started()), timeout=1.0)

    writer.write.assert_called_once()  # type: ignore[attr-defined]


# 功能：验证积压超过上限的慢客户端被断开并移除订阅，其它订阅者不受影响
# 设计：直接设定 transport 的写缓冲大小越过 _MAX_PENDING_BYTES，避免真的堆积 8MB 数据；
#       同时挂一个正常 writer，确认断开慢连接不影响扇出
async def test_slow_client_disconnected() -> None:
    broadcaster = IpcEventBroadcaster()
    slow = _make_writer(buffer_size=_MAX_PENDING_BYTES + 1)
    fast = _make_writer()
    broadcaster.subscribe(slow, topics=["run.*"])
    broadcaster.subscribe(fast, topics=["run.*"])

    await broadcaster.handle(_run_started())

    slow.close.assert_called_once()  # type: ignore[attr-defined]
    assert [s.writer for s in broadcaster._subscriptions] == [fast]

    await broadcaster.handle(_run_started())
    assert slow.write.call_count == 1  # type: ignore[attr-defined]
    assert fast.write.call_count == 2  # type: ignore[attr-defined]
