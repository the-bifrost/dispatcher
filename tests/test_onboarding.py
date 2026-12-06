"""Testes para OnboardingManager, fluxo de descoberta e endpoints REST /onboarding/*."""

import logging
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.onboarding import DEFAULT_MAX_PENDING, OnboardingManager
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events, ProtocolMessageEvent
from dispatcher.utils.token import TOKEN_HASH_PREFIX, verify_token


class FakeClock:
    """Relógio determinístico injetável para testar expiração de TTL."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_hello_with_pairing_disabled_publishes_unregistered(
    db_path: Path,
    event_bus: EventBus,
) -> None:
    onboarding = OnboardingManager()
    DeviceRegistry(db_path, event_bus, onboarding=onboarding)

    discovered: list[dict[str, Any]] = []
    unregistered: list[dict[str, Any]] = []

    async def on_discovered(data: dict[str, Any]) -> None:
        discovered.append(data)

    async def on_unregistered(data: dict[str, Any]) -> None:
        unregistered.append(data)

    event_bus.subscribe(Events.Device.DISCOVERED, on_discovered)
    event_bus.subscribe(Events.Device.UNREGISTERED, on_unregistered)

    event: ProtocolMessageEvent = {
        "envelope": Envelope(v=1, src="novo_sensor", type="hello", payload={"address": "AA:BB"}),
        "protocol": "espnow",
        "meta": {"port": "/dev/ttyUSB0"},
    }
    await event_bus.publish(Events.Protocol.RECEIVED, event)
    await event_bus.wait_idle()

    assert discovered == []
    assert len(unregistered) == 1
    assert unregistered[0]["src"] == "novo_sensor"
    assert unregistered[0]["protocol"] == "espnow"
    assert unregistered[0]["type"] == "hello"
    assert onboarding.list_pending() == []


async def test_hello_with_pairing_enabled_registers_pending_and_publishes_discovered(
    db_path: Path,
    event_bus: EventBus,
) -> None:
    clock = FakeClock(start=2000.0)
    onboarding = OnboardingManager(clock=clock)
    onboarding.enable_pairing(ttl_seconds=60)
    DeviceRegistry(db_path, event_bus, onboarding=onboarding)

    discovered: list[dict[str, Any]] = []

    async def on_discovered(data: dict[str, Any]) -> None:
        discovered.append(data)

    event_bus.subscribe(Events.Device.DISCOVERED, on_discovered)

    event: ProtocolMessageEvent = {
        "envelope": Envelope(
            v=1,
            src="esp_01",
            type="hello",
            payload={"address": "AA:BB:CC:DD:EE:01", "fw": "2.0"},
        ),
        "protocol": "espnow",
        "meta": {"port": "/dev/ttyUSB0"},
    }
    await event_bus.publish(Events.Protocol.RECEIVED, event)
    await event_bus.wait_idle()

    assert len(discovered) == 1
    assert discovered[0]["device_id"] == "esp_01"
    assert discovered[0]["protocol"] == "espnow"
    assert discovered[0]["suggested_config"] == {"address": "AA:BB:CC:DD:EE:01"}

    pending = onboarding.get_pending("esp_01")
    assert pending is not None
    assert pending.suggested_config == {"address": "AA:BB:CC:DD:EE:01"}


def test_onboarding_pairing_and_pending_ttl_expiration() -> None:
    clock = FakeClock(start=5000.0)
    manager = OnboardingManager(default_pairing_ttl=60, pending_ttl=30, clock=clock)

    status = manager.enable_pairing(ttl_seconds=60)
    assert status["enabled"] is True
    assert status["remaining_seconds"] == 60
    assert manager.is_pairing_active() is True

    entry = manager.register_candidate(
        device_id="lora_01",
        protocol="lora",
        payload={"address": 42},
        meta={},
    )
    assert entry is not None
    assert entry.suggested_config == {"address": 42}

    # Avança 31s -> pendente expira, mas pairing ainda ativo (restam 29s)
    clock.advance(31.0)
    assert manager.get_pending("lora_01") is None
    assert manager.list_pending() == []
    assert manager.is_pairing_active() is True
    assert manager.get_pairing_status()["remaining_seconds"] == 29

    # Avança mais 30s -> pairing expira automaticamente
    clock.advance(30.0)
    assert manager.is_pairing_active() is False
    expired_status = manager.get_pairing_status()
    assert expired_status["enabled"] is False
    assert expired_status["expires_at"] is None
    assert expired_status["remaining_seconds"] == 0


def test_onboarding_max_pending_limit_enforced(caplog: Any) -> None:
    clock = FakeClock(start=100.0)
    manager = OnboardingManager(max_pending=DEFAULT_MAX_PENDING, clock=clock)
    assert DEFAULT_MAX_PENDING == 100

    for idx in range(DEFAULT_MAX_PENDING):
        created = manager.register_candidate(
            device_id=f"dev_{idx:03d}",
            protocol="mqtt",
            payload={},
            meta={},
        )
        assert created is not None

    assert len(manager.list_pending()) == 100

    # 101º dispositivo novo é rejeitado com WARNING
    with caplog.at_level(logging.WARNING, logger="dispatcher.core.onboarding"):
        overflow = manager.register_candidate(
            device_id="dev_overflow",
            protocol="mqtt",
            payload={},
            meta={},
        )
    assert overflow is None
    assert len(manager.list_pending()) == 100
    assert any("Limite máximo" in r.getMessage() for r in caplog.records)

    # Atualizar dispositivo já pendente continua permitido
    clock.advance(5.0)
    updated = manager.register_candidate(
        device_id="dev_000",
        protocol="mqtt",
        payload={"topic_out": "custom/cmd"},
        meta={},
    )
    assert updated is not None
    assert updated.suggested_config == {"topic_out": "custom/cmd"}


def test_rest_pairing_toggle_and_list_pending(
    api_client: TestClient,
    onboarding: OnboardingManager,
) -> None:
    status_initial = api_client.get("/onboarding/pairing")
    assert status_initial.status_code == 200
    assert status_initial.json()["enabled"] is False

    enable_res = api_client.post(
        "/onboarding/pairing",
        json={"enabled": True, "ttl_seconds": 120},
    )
    assert enable_res.status_code == 200
    assert enable_res.json()["enabled"] is True
    assert enable_res.json()["remaining_seconds"] > 0

    onboarding.register_candidate(
        device_id="mqtt_01",
        protocol="mqtt",
        payload={},
        meta={"topic": "bifrost/mqtt_01/data"},
    )
    pending_res = api_client.get("/onboarding/pending")
    assert pending_res.status_code == 200
    items = pending_res.json()
    assert len(items) == 1
    assert items[0]["device_id"] == "mqtt_01"
    assert items[0]["suggested_config"] == {"topic_out": "bifrost/mqtt_01/cmd"}

    disable_res = api_client.post("/onboarding/pairing", json={"enabled": False})
    assert disable_res.status_code == 200
    assert disable_res.json()["enabled"] is False


async def test_rest_approve_pending_persists_hash_and_publishes_provision(
    api_client: TestClient,
    onboarding: OnboardingManager,
    registry: DeviceRegistry,
    event_bus: EventBus,
) -> None:
    onboarding.register_candidate(
        device_id="esp_approve",
        protocol="espnow",
        payload={"address": "AA:BB:CC:DD:EE:10"},
        meta={},
    )

    provision_events: list[dict[str, Any]] = []

    async def on_send_espnow(data: dict[str, Any]) -> None:
        provision_events.append(data)

    event_bus.subscribe(f"{Events.Protocol.SEND_PREFIX}espnow", on_send_espnow)

    res = api_client.post("/onboarding/pending/esp_approve/approve")
    assert res.status_code == 201
    body = res.json()
    assert body["provisioned"] is True
    assert "token" in body and isinstance(body["token"], str) and len(body["token"]) == 32
    assert "token" not in body["device"]
    assert body["device"]["id"] == "esp_approve"
    assert body["device"]["config"] == {"address": "AA:BB:CC:DD:EE:10"}

    raw_token = body["token"]

    # Removido da lista de pendentes
    assert onboarding.get_pending("esp_approve") is None

    # Salvo no DB com hash sha256:
    saved = await registry.get_device("esp_approve")
    assert saved is not None
    assert isinstance(saved.token, str)
    assert saved.token.startswith(TOKEN_HASH_PREFIX)
    assert saved.token != raw_token
    assert verify_token(raw_token, saved.token) is True

    # Evento de provisionamento publicado em protocol.send_to.espnow
    assert len(provision_events) == 1
    prov_env: Envelope = provision_events[0]["envelope"]
    assert prov_env.type == "provision"
    assert prov_env.src == "dispatcher"
    assert prov_env.dst == "esp_approve"
    assert prov_env.token is None
    assert prov_env.payload == {"token": raw_token}


def test_rest_approve_validation_errors_and_not_found(
    api_client: TestClient,
    onboarding: OnboardingManager,
) -> None:
    # 404 para dispositivo inexistente
    not_found = api_client.post("/onboarding/pending/inexistente/approve")
    assert not_found.status_code == 404

    # 400 para espnow sem address
    onboarding.register_candidate(device_id="esp_no_addr", protocol="espnow", payload={}, meta={})
    bad_espnow = api_client.post("/onboarding/pending/esp_no_addr/approve")
    assert bad_espnow.status_code == 400
    assert onboarding.get_pending("esp_no_addr") is not None

    # 400 para lora sem address (ou bool)
    onboarding.register_candidate(device_id="lora_no_addr", protocol="lora", payload={}, meta={})
    bad_lora = api_client.post(
        "/onboarding/pending/lora_no_addr/approve",
        json={"config": {"address": True}},
    )
    assert bad_lora.status_code == 400

    # 400 para mqtt com topic_out vazio
    onboarding.register_candidate(device_id="mqtt_bad", protocol="mqtt", payload={}, meta={})
    bad_mqtt = api_client.post(
        "/onboarding/pending/mqtt_bad/approve",
        json={"config": {"topic_out": ""}},
    )
    assert bad_mqtt.status_code == 400


def test_rest_delete_pending_device(
    api_client: TestClient,
    onboarding: OnboardingManager,
) -> None:
    onboarding.register_candidate(device_id="dev_del", protocol="mqtt", payload={}, meta={})

    res_del = api_client.delete("/onboarding/pending/dev_del")
    assert res_del.status_code == 200
    assert res_del.json()["device_id"] == "dev_del"
    assert onboarding.get_pending("dev_del") is None

    res_again = api_client.delete("/onboarding/pending/dev_del")
    assert res_again.status_code == 404
