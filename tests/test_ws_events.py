"""Testes dedicados ao endpoint WebSocket /events e ao broadcast de eventos."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatcher.core.api import ConnectionManager, make_bridge, manager
from dispatcher.core.event_bus import EventBus
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


@pytest.fixture
def ws_client(api_client: TestClient, event_bus: EventBus) -> Iterator[TestClient]:
    """Registra os bridges de eventos no EventBus e garante limpeza das conexões WebSocket."""
    bridges = [
        (Events.Device.VALIDATED, make_bridge("message")),
        (Events.Device.STATE_CHANGED, make_bridge("state_changed")),
        (Events.Device.DISCOVERED, make_bridge("device_discovered")),
        (Events.Device.UNREGISTERED, make_bridge("device_unregistered")),
        (Events.Device.AUTH_FAILED, make_bridge("auth_failed")),
        (Events.Flow.DEBUG, make_bridge("debug")),
    ]
    for event_type, callback in bridges:
        event_bus.subscribe(event_type, callback)

    try:
        yield api_client
    finally:
        for event_type, callback in bridges:
            event_bus.unsubscribe(event_type, callback)
        manager.active_connections.clear()


def _publish_on_portal(client: TestClient, event_bus: EventBus, event_type: str, data: Any) -> None:
    """Publica um evento no mesmo event loop do TestClient."""
    assert client.portal is not None
    client.portal.call(event_bus.publish, event_type, data)


def test_ws_events_connect_and_disconnect(ws_client: TestClient) -> None:
    """Verifica registro e remoção da conexão ao abrir e fechar o WebSocket /events."""
    assert manager.active_connections == []

    with ws_client.websocket_connect("/events"):
        assert len(manager.active_connections) == 1

    assert manager.active_connections == []


def test_ws_events_broadcasts_message_event(ws_client: TestClient, event_bus: EventBus) -> None:
    """Verifica broadcast do evento 'message' quando Events.Device.VALIDATED é publicado."""
    envelope = Envelope(
        v=1,
        src="sensor_sala",
        token="tok-123",
        dst=None,
        type="telemetry",
        payload={"temperature": 24.5},
    )
    device = Device(
        id="sensor_sala",
        protocol="mqtt",
        config={"topic_out": "bifrost/sala/cmd"},
        token="sha256:hash-secreto",
    )

    with ws_client.websocket_connect("/events") as ws:
        _publish_on_portal(
            ws_client,
            event_bus,
            Events.Device.VALIDATED,
            {"envelope": envelope, "device": device},
        )
        received = ws.receive_json()

    assert received["event"] == "message"
    assert received["data"]["envelope"]["src"] == "sensor_sala"
    assert received["data"]["envelope"]["type"] == "telemetry"
    assert received["data"]["envelope"]["payload"] == {"temperature": 24.5}
    assert "token" not in received["data"]["envelope"]
    assert received["data"]["device"]["id"] == "sensor_sala"
    assert received["data"]["device"]["protocol"] == "mqtt"
    assert "token" not in received["data"]["device"]


def test_ws_events_broadcasts_onboarding_and_auth_events(
    ws_client: TestClient, event_bus: EventBus
) -> None:
    """Verifica broadcast de device_discovered, device_unregistered e auth_failed."""
    discovered_payload = {
        "device_id": "esp_novo",
        "protocol": "espnow",
        "suggested_config": {"address": "AA:BB:CC:DD:EE:01"},
    }
    unregistered_payload = {
        "src": "intruso",
        "protocol": "mqtt",
        "type": "telemetry",
        "meta": {"topic": "bifrost/intruso/data"},
        "ts": 1234.5,
    }
    auth_failed_payload = {
        "src": "sensor_01",
        "protocol": "mqtt",
        "reason": "invalid_token",
        "meta": {"topic": "bifrost/sensor_01/data"},
        "ts": 1235.0,
    }

    with ws_client.websocket_connect("/events") as ws:
        _publish_on_portal(ws_client, event_bus, Events.Device.DISCOVERED, discovered_payload)
        assert ws.receive_json() == {"event": "device_discovered", "data": discovered_payload}

        _publish_on_portal(ws_client, event_bus, Events.Device.UNREGISTERED, unregistered_payload)
        assert ws.receive_json() == {"event": "device_unregistered", "data": unregistered_payload}

        _publish_on_portal(ws_client, event_bus, Events.Device.AUTH_FAILED, auth_failed_payload)
        assert ws.receive_json() == {"event": "auth_failed", "data": auth_failed_payload}


def test_ws_events_broadcasts_state_changed_event(
    ws_client: TestClient, event_bus: EventBus
) -> None:
    """Verifica broadcast do evento 'state_changed' quando Events.Device.STATE_CHANGED ocorre."""
    payload = {
        "device_id": "lampada_quarto",
        "old_state": {"state": "status", "attributes": {"on": False}},
        "new_state": {"state": "status", "attributes": {"on": True}},
    }

    with ws_client.websocket_connect("/events") as ws:
        _publish_on_portal(ws_client, event_bus, Events.Device.STATE_CHANGED, payload)
        received = ws.receive_json()

    assert received["event"] == "state_changed"
    assert received["data"] == payload


def test_ws_events_broadcasts_to_multiple_clients(
    ws_client: TestClient, event_bus: EventBus
) -> None:
    """Verifica entrega simultânea a múltiplos clientes e continuidade após desconexão de um."""
    first_payload = {
        "device_id": "sensor_1",
        "old_state": None,
        "new_state": {"state": "telemetry", "attributes": {"temp": 21.0}},
    }
    second_payload = {
        "device_id": "sensor_1",
        "old_state": first_payload["new_state"],
        "new_state": {"state": "telemetry", "attributes": {"temp": 22.0}},
    }

    with ws_client.websocket_connect("/events") as ws1:
        with ws_client.websocket_connect("/events") as ws2:
            assert len(manager.active_connections) == 2

            _publish_on_portal(ws_client, event_bus, Events.Device.STATE_CHANGED, first_payload)

            assert ws1.receive_json() == {"event": "state_changed", "data": first_payload}
            assert ws2.receive_json() == {"event": "state_changed", "data": first_payload}

        assert len(manager.active_connections) == 1
        _publish_on_portal(ws_client, event_bus, Events.Device.STATE_CHANGED, second_payload)
        assert ws1.receive_json() == {"event": "state_changed", "data": second_payload}

    assert manager.active_connections == []


async def test_connection_manager_disconnects_broken_client_on_broadcast() -> None:
    """Garante que conexões com erro no envio sejam removidas sem afetar clientes saudáveis."""

    class _BrokenWebSocket:
        async def send_text(self, message: str) -> None:
            raise RuntimeError("socket closed")

    class _HealthyWebSocket:
        def __init__(self) -> None:
            self.messages: list[str] = []

        async def send_text(self, message: str) -> None:
            self.messages.append(message)

    local_manager = ConnectionManager()
    broken: Any = _BrokenWebSocket()
    healthy: Any = _HealthyWebSocket()
    local_manager.active_connections.extend([broken, healthy])

    await local_manager.broadcast('{"event": "message", "data": {}}')

    assert broken not in local_manager.active_connections
    assert healthy in local_manager.active_connections
    assert healthy.messages == ['{"event": "message", "data": {}}']
