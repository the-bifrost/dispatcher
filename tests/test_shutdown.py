"""Testes unitários para o shutdown gracioso (History, BifrostAPI e protocolos)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from dispatcher.core import api as api_mod
from dispatcher.core.api import BifrostAPI
from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.history import History
from dispatcher.core.state_machine import StateMachine
from dispatcher.engine.flow_runner import FlowRunner
from dispatcher.start import _shutdown_protocols
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


async def test_history_stop_drains_pending_queue(db_path: Path, event_bus: EventBus) -> None:
    history = History(db_path, event_bus)
    history.start()
    device = Device(id="sensor_hist", protocol="mqtt", config={})

    for idx in range(5):
        env = Envelope(v=1, src="sensor_hist", token="tok", type="telemetry", payload={"seq": idx})
        await history.save_history({"envelope": env, "device": device})

    await history.stop()

    rows = await history.get_history(device_id="sensor_hist", limit=10)
    assert len(rows) == 5
    seqs = sorted(row["payload"]["seq"] for row in rows)
    assert seqs == [0, 1, 2, 3, 4]


async def test_bifrost_api_stop_closes_websockets_and_stops_server(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
) -> None:
    api = BifrostAPI(
        host="127.0.0.1",
        port=8000,
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
    )

    fake_ws = AsyncMock()
    api_mod.manager.active_connections.append(fake_ws)

    fake_server = MagicMock()
    fake_server.should_exit = False
    server_done = asyncio.Event()

    async def fake_serve() -> None:
        await server_done.wait()

    api._server = fake_server
    api._server_task = asyncio.create_task(fake_serve())
    server_done.set()

    await api.stop()

    fake_ws.close.assert_awaited_once()
    assert fake_ws not in api_mod.manager.active_connections
    assert fake_server.should_exit is True
    assert api._server is None
    assert api._server_task is None


async def test_bifrost_api_start_stop_unsubscribes_bridges_idempotently(
    registry: DeviceRegistry,
    state_machine: StateMachine,
    flow_runner: FlowRunner,
    event_bus: EventBus,
) -> None:
    api = BifrostAPI(
        host="127.0.0.1",
        port=8000,
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
    )
    topics = (
        Events.Device.VALIDATED,
        Events.Device.STATE_CHANGED,
        Events.Device.DISCOVERED,
        Events.Device.UNREGISTERED,
        Events.Device.AUTH_FAILED,
        Events.Flow.DEBUG,
    )
    baseline = {topic: len(event_bus._listeners[topic]) for topic in topics}

    class _FakeServer:
        def __init__(self, _config: Any) -> None:
            self.should_exit = False

        async def serve(self) -> None:
            while not self.should_exit:
                await asyncio.sleep(0)

    with patch.object(api_mod, "_ManagedUvicornServer", _FakeServer):
        for _ in range(2):
            await api.start()
            for topic in topics:
                assert len(event_bus._listeners[topic]) == baseline[topic] + 1

            await api.stop()
            for topic in topics:
                assert len(event_bus._listeners[topic]) == baseline[topic]

            # Chamada extra de stop deve ser idempotente
            await api.stop()
            for topic in topics:
                assert len(event_bus._listeners[topic]) == baseline[topic]


async def test_shutdown_protocols_cancels_tasks_and_closes_handles() -> None:
    cancelled_flag = False

    async def long_running_protocol() -> None:
        nonlocal cancelled_flag
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled_flag = True
            raise

    stop_mock = AsyncMock()

    class _HandleWithStop:
        stop = stop_mock

    async def setup_returning_handle() -> Any:
        return _HandleWithStop()

    async def failing_protocol() -> None:
        raise RuntimeError("falha simulada")

    running_task = asyncio.create_task(long_running_protocol(), name="protocol:running")
    handle_task = asyncio.create_task(setup_returning_handle(), name="protocol:handle")
    failed_task = asyncio.create_task(failing_protocol(), name="protocol:failed")

    await asyncio.sleep(0)
    await _shutdown_protocols([running_task, handle_task, failed_task])

    assert cancelled_flag is True
    assert running_task.cancelled()
    stop_mock.assert_awaited_once()
