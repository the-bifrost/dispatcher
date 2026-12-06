"""Fixtures compartilhadas para os testes da Bifrost Dispatcher."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatcher.core.api import BifrostAPI
from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.onboarding import OnboardingManager
from dispatcher.core.state_machine import StateMachine
from dispatcher.engine.flow_runner import FlowRunner
from dispatcher.start import initialize_db


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "devices.db"
    await initialize_db(path)
    return path


@pytest.fixture
def onboarding() -> OnboardingManager:
    return OnboardingManager()


@pytest.fixture
def registry(db_path: Path, event_bus: EventBus, onboarding: OnboardingManager) -> DeviceRegistry:
    return DeviceRegistry(db_path, event_bus, onboarding=onboarding)


@pytest.fixture
async def state_machine(db_path: Path, event_bus: EventBus) -> StateMachine:
    sm = StateMachine(db_path, event_bus)
    await sm.restore()
    return sm


@pytest.fixture
async def flow_runner(tmp_path: Path, registry: DeviceRegistry, event_bus: EventBus) -> FlowRunner:
    flows_path = tmp_path / "automations.json"
    runner = FlowRunner(flows_path, registry, event_bus)
    await runner.start()
    return runner


@pytest.fixture
def api_client(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
    onboarding: OnboardingManager,
) -> Any:
    api = BifrostAPI(
        host="127.0.0.1",
        port=8000,
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
        onboarding=onboarding,
    )
    with TestClient(api.app) as client:
        yield client
