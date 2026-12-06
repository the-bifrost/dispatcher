"""Testes de segurança da BifrostAPI: autenticação por API Key, CORS e Settings."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dispatcher.core import api as api_mod
from dispatcher.core.api import BifrostAPI, manager
from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.onboarding import OnboardingManager
from dispatcher.core.state_machine import StateMachine
from dispatcher.engine.flow_runner import FlowRunner
from dispatcher.settings import Settings, load_configuration


def _build_client(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
    *,
    api_key: str | None = None,
    cors_origins: list[str] | None = None,
) -> TestClient:
    api = BifrostAPI(
        host="127.0.0.1",
        port=8000,
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
        onboarding=onboarding,
        api_key=api_key,
        cors_origins=cors_origins,
    )
    return TestClient(api.app)


def test_api_key_protects_rest_routes_but_keeps_root_open(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
) -> None:
    secret = "chave-secreta-producao-123"
    with _build_client(
        registry, state_machine, flow_runner, event_bus, onboarding, api_key=secret
    ) as client:
        # GET / permanece público
        assert client.get("/").status_code == 200

        # Sem credencial ou com credencial errada -> 401
        assert client.get("/devices").status_code == 401
        assert client.get("/states").status_code == 401
        assert client.get("/onboarding/pairing").status_code == 401
        assert client.get("/devices", headers={"X-API-Key": "errada"}).status_code == 401
        assert client.get("/devices", headers={"Authorization": "Bearer errada"}).status_code == 401
        assert client.get("/devices", headers={"Authorization": f"Basic {secret}"}).status_code == (
            401
        )

        # Com X-API-Key ou Authorization: Bearer -> 200
        assert client.get("/devices", headers={"X-API-Key": secret}).status_code == 200
        assert (
            client.get("/devices", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
        )


def test_api_key_protects_websocket_events_with_1008(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
) -> None:
    secret = "ws-secret-key"
    try:
        with _build_client(
            registry, state_machine, flow_runner, event_bus, onboarding, api_key=secret
        ) as client:
            # Sem chave -> fecha com 1008
            with (
                pytest.raises(WebSocketDisconnect) as exc_missing,
                client.websocket_connect("/events"),
            ):
                pass
            assert exc_missing.value.code == 1008

            # Chave errada -> fecha com 1008
            with (
                pytest.raises(WebSocketDisconnect) as exc_wrong,
                client.websocket_connect("/events?api_key=errada"),
            ):
                pass
            assert exc_wrong.value.code == 1008

            # Query ?api_key= -> conecta
            with client.websocket_connect(f"/events?api_key={secret}"):
                assert len(manager.active_connections) == 1

            # Header X-API-Key -> conecta
            with client.websocket_connect("/events", headers={"X-API-Key": secret}):
                assert len(manager.active_connections) == 1

            # Header Authorization: Bearer -> conecta
            with client.websocket_connect("/events", headers={"Authorization": f"Bearer {secret}"}):
                assert len(manager.active_connections) == 1
    finally:
        manager.active_connections.clear()


async def test_dev_mode_without_api_key_logs_warning_on_start(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
    caplog: pytest.LogCaptureFixture,
) -> None:
    api = BifrostAPI(
        host="127.0.0.1",
        port=8000,
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
        onboarding=onboarding,
        api_key=None,
    )

    class _FakeServer:
        def __init__(self, _config: Any) -> None:
            self.should_exit = False

        async def serve(self) -> None:
            while not self.should_exit:
                await asyncio.sleep(0)

    with (
        patch.object(api_mod, "_ManagedUvicornServer", _FakeServer),
        caplog.at_level(logging.WARNING, logger="dispatcher.core.api"),
    ):
        await api.start()
        await api.stop()

    assert any("SEM API Key" in r.getMessage() for r in caplog.records)


def test_cors_wildcard_disables_credentials_and_explicit_origins_enable_them(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
) -> None:
    # Wildcard '*': allow_credentials deve ser False
    with _build_client(
        registry, state_machine, flow_runner, event_bus, onboarding, cors_origins=["*"]
    ) as wildcard_client:
        res = wildcard_client.options(
            "/",
            headers={
                "Origin": "https://qualquer.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert res.status_code == 200
        assert res.headers.get("access-control-allow-origin") == "*"
        assert res.headers.get("access-control-allow-credentials") != "true"

    # Origem explícita: allow_credentials deve ser True e bloquear outras origens
    allowed = "https://ui.bifrost.local"
    with _build_client(
        registry, state_machine, flow_runner, event_bus, onboarding, cors_origins=[allowed]
    ) as strict_client:
        ok_res = strict_client.options(
            "/",
            headers={"Origin": allowed, "Access-Control-Request-Method": "GET"},
        )
        assert ok_res.status_code == 200
        assert ok_res.headers.get("access-control-allow-origin") == allowed
        assert ok_res.headers.get("access-control-allow-credentials") == "true"

        blocked_res = strict_client.options(
            "/",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )
        assert blocked_res.headers.get("access-control-allow-origin") is None


def test_settings_loads_api_key_and_cors_from_yaml_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Via variáveis de ambiente (CSV e JSON)
    monkeypatch.setenv("API_KEY", "env-key-123")
    monkeypatch.setenv("CORS_ORIGINS", "https://a.local, https://b.local")
    settings_env = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings_env.get_api_key() == "env-key-123"
    assert settings_env.get_cors_origins() == ["https://a.local", "https://b.local"]

    monkeypatch.setenv("CORS_ORIGINS", '["https://json.local"]')
    settings_json = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings_json.get_cors_origins() == ["https://json.local"]

    # Via config.yaml: api.api_key e api.cors_origins têm precedência sobre env
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "api:\n"
        "  host: 127.0.0.1\n"
        "  port: 8000\n"
        "  api_key: yaml-key-999\n"
        "  cors_origins:\n"
        "    - https://yaml.local\n",
        encoding="utf-8",
    )
    loaded = load_configuration(cfg_file)
    assert loaded.get_api_key() == "yaml-key-999"
    assert loaded.get_cors_origins() == ["https://yaml.local"]
