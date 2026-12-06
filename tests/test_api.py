"""Testes de integração da API REST e WebSocket."""

from typing import Any

from fastapi.testclient import TestClient

from dispatcher.core.api import app
from dispatcher.core.event_bus import EventBus
from dispatcher.utils.events import Events


def test_root_and_dynamic_version(api_client: TestClient) -> None:
    response = api_client.get("/")
    assert response.status_code == 200
    assert response.json() == {"status": "online", "system": "Bifrost Dispatcher"}
    assert app.version != "2.3.0"


def test_register_and_list_devices_hides_token(api_client: TestClient) -> None:
    create_resp = api_client.post(
        "/devices",
        json={
            "id": "sensor_api",
            "protocol": "mqtt",
            "config": {"topic_out": "bifrost/sensor_api/cmd"},
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()["device"]
    assert created["id"] == "sensor_api"
    assert created["token"]

    list_resp = api_client.get("/devices")
    assert list_resp.status_code == 200
    devices = list_resp.json()
    assert len(devices) == 1
    assert devices[0]["id"] == "sensor_api"
    assert "token" not in devices[0]


def test_states_and_automations_endpoints(api_client: TestClient) -> None:
    assert api_client.get("/states").json() == {}
    assert api_client.get("/states/inexistente").status_code == 404

    flow = {
        "nodes": [{"id": "n1", "type": "input", "config": {"device_id": "sensor_api"}}],
        "wires": [],
    }
    post_resp = api_client.post("/automations", json=flow)
    assert post_resp.status_code == 200
    assert api_client.get("/automations").json() == flow


def test_post_messages_publishes_to_event_bus(api_client: TestClient, event_bus: EventBus) -> None:
    received: list[Any] = []

    async def on_received(data: Any) -> None:
        received.append(data)

    event_bus.subscribe(Events.Protocol.RECEIVED, on_received)

    resp = api_client.post(
        "/messages",
        json={
            "v": 1,
            "src": "sensor_api",
            "token": "tok",
            "dst": "atuador",
            "type": "command",
            "payload": {"on": True},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"
    assert len(received) == 1
    assert received[0].src == "sensor_api"
