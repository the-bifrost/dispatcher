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
    body = create_resp.json()
    created = body["device"]
    assert created["id"] == "sensor_api"
    assert "token" not in created
    assert isinstance(body["token"], str) and len(body["token"]) == 32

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
    resp_body = resp.json()
    assert resp_body["status"] == "queued"
    assert "token" not in resp_body["envelope"]
    assert len(received) == 1
    assert received[0]["protocol"] == "api"
    assert received[0]["meta"] == {"source": "rest"}
    assert received[0]["envelope"].src == "sensor_api"


async def test_put_device_updates_fields_preserves_and_hides_token(
    api_client: TestClient, registry: Any
) -> None:
    create_resp = api_client.post(
        "/devices",
        json={
            "id": "dev_put",
            "protocol": "mqtt",
            "config": {"topic_out": "bifrost/dev_put/cmd"},
        },
    )
    assert create_resp.status_code == 201
    stored_before = await registry.get_device("dev_put")
    assert stored_before is not None

    # Payload vazio deve retornar 400
    empty_resp = api_client.put("/devices/dev_put", json={})
    assert empty_resp.status_code == 400

    # Protocolo vazio deve ser rejeitado pelo schema (422)
    empty_protocol_resp = api_client.put("/devices/dev_put", json={"protocol": ""})
    assert empty_protocol_resp.status_code == 422

    # Atualização válida preserva token no DB e omite na resposta
    update_resp = api_client.put(
        "/devices/dev_put",
        json={"protocol": "lora", "config": {"address": 42}},
    )
    assert update_resp.status_code == 200
    updated_device = update_resp.json()["device"]
    assert updated_device["protocol"] == "lora"
    assert updated_device["config"] == {"address": 42}
    assert "token" not in updated_device

    stored = await registry.get_device("dev_put")
    assert stored is not None
    assert stored.token == stored_before.token
    assert stored.protocol == "lora"
    assert stored.config == {"address": 42}

    # Dispositivo inexistente retorna 404
    not_found_resp = api_client.put("/devices/nao_existe", json={"protocol": "mqtt"})
    assert not_found_resp.status_code == 404


async def test_delete_device_removes_from_db_and_clears_memory_state(
    api_client: TestClient, registry: Any, state_machine: Any
) -> None:
    api_client.post(
        "/devices",
        json={"id": "dev_del", "protocol": "mqtt", "config": {}},
    )
    state_machine._states["dev_del"] = {"temp": 25}
    assert api_client.get("/states/dev_del").status_code == 200

    del_resp = api_client.delete("/devices/dev_del")
    assert del_resp.status_code == 200
    assert del_resp.json()["device_id"] == "dev_del"

    assert await registry.get_device("dev_del") is None
    assert api_client.get("/states/dev_del").status_code == 404

    # Segunda remoção retorna 404
    assert api_client.delete("/devices/dev_del").status_code == 404


async def test_get_history_filters_and_limit(api_client: TestClient, db_path: Any) -> None:
    import aiosqlite

    async with aiosqlite.connect(db_path) as db:
        await db.executemany(
            "INSERT INTO history (device_id, payload) VALUES (?, ?)",
            [
                ("dev_a", '{"temp": 20}'),
                ("dev_b", '{"temp": 30}'),
                ("dev_a", '{"temp": 21}'),
                ("dev_a", '{"temp": 22}'),
            ],
        )
        await db.commit()

    # Sem filtro: retorna todos em ordem decrescente de id
    all_resp = api_client.get("/history")
    assert all_resp.status_code == 200
    all_items = all_resp.json()
    assert len(all_items) == 4
    assert all_items[0]["payload"] == {"temp": 22}

    # Filtro por device_id + limit
    filtered_resp = api_client.get("/history", params={"device_id": "dev_a", "limit": 2})
    assert filtered_resp.status_code == 200
    filtered = filtered_resp.json()
    assert len(filtered) == 2
    assert all(item["device_id"] == "dev_a" for item in filtered)
    assert [item["payload"]["temp"] for item in filtered] == [22, 21]

    # Validação de limites inválidos
    assert api_client.get("/history", params={"limit": 0}).status_code == 422
    assert api_client.get("/history", params={"limit": 1001}).status_code == 422
