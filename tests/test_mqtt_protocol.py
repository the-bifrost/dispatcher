"""Testes unitários para o protocolo MQTT (topic_in, reconexão, erros e cancelamento)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiomqtt
import pytest

from dispatcher.core.event_bus import EventBus
from dispatcher.protocols import mqtt as mqtt_mod
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


class _FakeMessage:
    def __init__(self, payload: bytes | str) -> None:
        self.payload = payload


class _FakeMqttClient:
    """Mock leve de aiomqtt.Client como context manager assíncrono."""

    def __init__(
        self,
        *,
        messages: list[_FakeMessage] | None = None,
        enter_error: Exception | None = None,
        publish_error: Exception | None = None,
        block_forever: bool = False,
        on_subscribe: asyncio.Event | None = None,
    ) -> None:
        self._messages = messages or []
        self._enter_error = enter_error
        self._publish_error = publish_error
        self._block_forever = block_forever
        self._on_subscribe = on_subscribe
        self.subscribed_topics: list[str] = []
        self.published: list[tuple[str, str]] = []

    async def __aenter__(self) -> _FakeMqttClient:
        if self._enter_error is not None:
            raise self._enter_error
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def subscribe(self, topic: str) -> None:
        self.subscribed_topics.append(topic)
        if self._on_subscribe is not None:
            self._on_subscribe.set()

    async def publish(self, topic: str, payload: str) -> None:
        if self._publish_error is not None:
            raise self._publish_error
        self.published.append((topic, payload))

    @property
    def messages(self) -> AsyncIterator[_FakeMessage]:
        return self._iter_messages()

    async def _iter_messages(self) -> AsyncIterator[_FakeMessage]:
        for msg in self._messages:
            yield msg
        if self._block_forever:
            await asyncio.Future()


async def test_mqtt_topic_in_default_and_inbound_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    payload = json.dumps(
        {
            "v": 1,
            "src": "sensor_mqtt",
            "token": "tok",
            "type": "telemetry",
            "payload": {"temp": 23.5},
        }
    ).encode("utf-8")

    subscribed = asyncio.Event()
    fake_client = _FakeMqttClient(
        messages=[_FakeMessage(payload)],
        block_forever=True,
        on_subscribe=subscribed,
    )
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", lambda **kwargs: fake_client)

    received: list[Envelope] = []

    async def on_received(env: Envelope) -> None:
        received.append(env)

    event_bus.subscribe(Events.Protocol.RECEIVED, on_received)

    task = asyncio.create_task(mqtt_mod.setup_protocol(tmp_path, {"host": "broker"}, event_bus))
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)
    await asyncio.sleep(0)

    assert fake_client.subscribed_topics == [mqtt_mod.DEFAULT_TOPIC_IN]
    assert len(received) == 1
    assert received[0].src == "sensor_mqtt"
    assert received[0].payload == {"temp": 23.5}

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_mqtt_topic_in_custom(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    subscribed = asyncio.Event()
    fake_client = _FakeMqttClient(block_forever=True, on_subscribe=subscribed)
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", lambda **kwargs: fake_client)

    task = asyncio.create_task(
        mqtt_mod.setup_protocol(
            tmp_path,
            {"host": "broker", "topic_in": "custom/+/telemetry"},
            event_bus,
        )
    )
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)

    assert fake_client.subscribed_topics == ["custom/+/telemetry"]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_mqtt_reconnect_exponential_backoff_and_reset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    attempts = 0
    sleep_delays: list[float] = []
    done_event = asyncio.Event()

    def client_factory(**kwargs: Any) -> _FakeMqttClient:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            return _FakeMqttClient(enter_error=aiomqtt.MqttError("broker down"))
        if attempts == 4:
            # Conecta com sucesso e encerra o stream para testar reset do backoff
            return _FakeMqttClient(messages=[], block_forever=False)
        # 5ª tentativa: sinaliza conclusão e bloqueia até cancelamento
        return _FakeMqttClient(block_forever=True, on_subscribe=done_event)

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", client_factory)
    monkeypatch.setattr(mqtt_mod.asyncio, "sleep", fake_sleep)

    task = asyncio.create_task(
        mqtt_mod.setup_protocol(
            tmp_path,
            {
                "host": "broker",
                "reconnect_initial_delay": 1.0,
                "reconnect_max_delay": 3.0,
            },
            event_bus,
        )
    )
    await asyncio.wait_for(done_event.wait(), timeout=2.0)

    # 3 falhas consecutivas: 1.0 -> 2.0 -> 3.0 (capped); após conexão bem-sucedida, reseta para 1.0
    assert sleep_delays == [1.0, 2.0, 3.0, 1.0]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_mqtt_outbound_publish_error_and_disconnected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    subscribed = asyncio.Event()
    fake_client = _FakeMqttClient(
        publish_error=aiomqtt.MqttError("publish failed"),
        block_forever=True,
        on_subscribe=subscribed,
    )
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", lambda **kwargs: fake_client)

    task = asyncio.create_task(mqtt_mod.setup_protocol(tmp_path, {"host": "broker"}, event_bus))
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)

    device = Device(id="dev1", protocol="mqtt", config={"topic_out": "bifrost/dev1/cmd"})
    envelope = Envelope(
        v=1, src="api", token="tok", dst="dev1", type="command", payload={"on": True}
    )

    # Erro no publish não deve derrubar a task MQTT
    await event_bus.publish(
        f"{Events.Protocol.SEND_PREFIX}mqtt",
        {"envelope": envelope, "device": device},
    )
    assert not task.done()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_mqtt_cancel_unsubscribes_from_event_bus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    subscribed = asyncio.Event()
    fake_client = _FakeMqttClient(block_forever=True, on_subscribe=subscribed)
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", lambda **kwargs: fake_client)

    send_event = f"{Events.Protocol.SEND_PREFIX}mqtt"
    task = asyncio.create_task(mqtt_mod.setup_protocol(tmp_path, {"host": "broker"}, event_bus))
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)

    assert len(event_bus._listeners.get(send_event, [])) == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert event_bus._listeners.get(send_event, []) == []


async def test_mqtt_invalid_config_returns_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_bus: EventBus
) -> None:
    client_mock = AsyncMock()
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", client_mock)

    await mqtt_mod.setup_protocol(tmp_path, {"topic_in": ""}, event_bus)
    client_mock.assert_not_called()
