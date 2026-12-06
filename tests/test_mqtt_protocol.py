"""Testes unitários para o protocolo MQTT (topic_in, reconexão, erros e cancelamento)."""

from __future__ import annotations

import asyncio
import json
import logging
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
from dispatcher.utils.events import Events, ProtocolMessageEvent


class _FakeMessage:
    def __init__(self, payload: bytes | str, topic: str = "bifrost/sensor_mqtt/data") -> None:
        self.payload = payload
        self.topic = topic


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
        self.published: list[tuple[str, str, bool]] = []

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

    async def publish(self, topic: str, payload: str, retain: bool = False) -> None:
        if self._publish_error is not None:
            raise self._publish_error
        self.published.append((topic, payload, retain))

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

    received: list[ProtocolMessageEvent] = []

    async def on_received(event: ProtocolMessageEvent) -> None:
        received.append(event)

    event_bus.subscribe(Events.Protocol.RECEIVED, on_received)

    task = asyncio.create_task(mqtt_mod.setup_protocol(tmp_path, {"host": "broker"}, event_bus))
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)
    await asyncio.sleep(0)

    assert fake_client.subscribed_topics == [mqtt_mod.DEFAULT_TOPIC_IN]
    assert len(received) == 1
    assert received[0]["protocol"] == "mqtt"
    assert received[0]["meta"] == {"topic": "bifrost/sensor_mqtt/data"}
    assert received[0]["envelope"].src == "sensor_mqtt"
    assert received[0]["envelope"].payload == {"temp": 23.5}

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


async def test_mqtt_outbound_sanitizes_token_uses_retain_false_and_hides_provision_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
    caplog: pytest.LogCaptureFixture,
) -> None:
    subscribed = asyncio.Event()
    fake_client = _FakeMqttClient(block_forever=True, on_subscribe=subscribed)
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", lambda **kwargs: fake_client)

    task = asyncio.create_task(mqtt_mod.setup_protocol(tmp_path, {"host": "broker"}, event_bus))
    await asyncio.wait_for(subscribed.wait(), timeout=2.0)

    secret_token = "mqtt-provision-secret-xyz"
    device_ok = Device(id="dev_mqtt", protocol="mqtt", config={"topic_out": "bifrost/dev_mqtt/cmd"})
    device_no_topic = Device(id="dev_no_topic", protocol="mqtt", config={})

    cmd_env = Envelope(
        v=1,
        src="api",
        token="header-token-secreto",
        dst="dev_mqtt",
        type="cmd",
        payload={"on": True},
    )
    prov_env = Envelope(
        v=1,
        src="dispatcher",
        dst="dev_mqtt",
        type="provision",
        payload={"token": secret_token},
    )

    with caplog.at_level(logging.DEBUG, logger="dispatcher.protocols.mqtt"):
        await event_bus.publish(
            f"{Events.Protocol.SEND_PREFIX}mqtt",
            {"envelope": cmd_env, "device": device_ok},
        )
        await event_bus.publish(
            f"{Events.Protocol.SEND_PREFIX}mqtt",
            {"envelope": prov_env, "device": device_ok},
        )
        await event_bus.publish(
            f"{Events.Protocol.SEND_PREFIX}mqtt",
            {"envelope": cmd_env, "device": device_no_topic},
        )
        await event_bus.wait_idle()

    assert len(fake_client.published) == 2

    topic_0, payload_0, retain_0 = fake_client.published[0]
    assert topic_0 == "bifrost/dev_mqtt/cmd"
    assert retain_0 is False
    parsed_0 = json.loads(payload_0)
    assert "token" not in parsed_0
    assert parsed_0["payload"] == {"on": True}

    topic_1, payload_1, retain_1 = fake_client.published[1]
    assert topic_1 == "bifrost/dev_mqtt/cmd"
    assert retain_1 is False
    assert json.loads(payload_1)["payload"] == {"token": secret_token}

    # Log de provision não pode vazar payload['token'], e topic_out ausente gera WARNING
    assert all(secret_token not in record.getMessage() for record in caplog.records)
    assert any(
        record.levelno == logging.WARNING and "dev_no_topic" in record.getMessage()
        for record in caplog.records
    )

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
