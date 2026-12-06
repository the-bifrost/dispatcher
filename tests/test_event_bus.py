"""Testes unitários do EventBus."""

from typing import Any

from dispatcher.core.event_bus import EventBus


async def test_publish_and_subscribe(event_bus: EventBus) -> None:
    received: list[Any] = []

    async def listener(data: Any) -> None:
        received.append(data)

    event_bus.subscribe("test.event", listener)
    await event_bus.publish("test.event", {"ok": True})
    await event_bus.wait_idle()

    assert received == [{"ok": True}]


async def test_unsubscribe_stops_delivery(event_bus: EventBus) -> None:
    received: list[Any] = []

    async def listener(data: Any) -> None:
        received.append(data)

    event_bus.subscribe("test.event", listener)
    event_bus.unsubscribe("test.event", listener)
    await event_bus.publish("test.event", {"ok": True})
    await event_bus.wait_idle()

    assert received == []


async def test_callback_exception_is_isolated(event_bus: EventBus) -> None:
    received: list[Any] = []

    async def broken_listener(_data: Any) -> None:
        raise RuntimeError("falha simulada")

    async def healthy_listener(data: Any) -> None:
        received.append(data)

    event_bus.subscribe("test.event", broken_listener)
    event_bus.subscribe("test.event", healthy_listener)

    await event_bus.publish("test.event", "payload")
    await event_bus.wait_idle()

    assert received == ["payload"]


async def test_publish_soon_tracks_tasks(event_bus: EventBus) -> None:
    received: list[Any] = []

    async def listener(data: Any) -> None:
        received.append(data)

    event_bus.subscribe("test.soon", listener)
    event_bus.publish_soon("test.soon", 42)
    await event_bus.wait_idle()

    assert received == [42]
