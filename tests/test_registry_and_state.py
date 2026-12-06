"""Testes do DeviceRegistry, StateMachine e History."""

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import aiosqlite

from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.history import History
from dispatcher.core.state_machine import StateMachine
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


async def test_device_authentication_valid_and_invalid(
    registry: DeviceRegistry, event_bus: EventBus
) -> None:
    validated: list[dict[str, Any]] = []
    unknown: list[Envelope] = []

    async def on_validated(data: dict[str, Any]) -> None:
        validated.append(data)

    async def on_unknown(envelope: Envelope) -> None:
        unknown.append(envelope)

    event_bus.subscribe(Events.Device.VALIDATED, on_validated)
    event_bus.subscribe(Events.Device.UNKNOWN, on_unknown)

    await registry.add_device(
        device_id="sensor_cozinha",
        protocol="espnow",
        config={"address": "AA:BB:CC:DD:EE:FF"},
        token="segredo-123",
    )

    valid_env = Envelope(
        v=1,
        src="sensor_cozinha",
        token="segredo-123",
        type="telemetry",
        payload={"temperature": 25.4},
    )
    wrong_token_env = Envelope(
        v=1,
        src="sensor_cozinha",
        token="token-errado",
        type="telemetry",
        payload={"temperature": 25.4},
    )
    unknown_dev_env = Envelope(
        v=1,
        src="intruso",
        token="qualquer",
        type="telemetry",
        payload={},
    )

    await event_bus.publish(Events.Protocol.RECEIVED, valid_env)
    await event_bus.publish(Events.Protocol.RECEIVED, wrong_token_env)
    await event_bus.publish(Events.Protocol.RECEIVED, unknown_dev_env)
    await event_bus.wait_idle()

    assert len(validated) == 1
    assert validated[0]["device"].id == "sensor_cozinha"
    assert validated[0]["envelope"].payload == {"temperature": 25.4}
    assert len(unknown) == 2


async def test_state_machine_persists_and_restores(
    db_path: Path, registry: DeviceRegistry, state_machine: StateMachine, event_bus: EventBus
) -> None:
    changes: list[dict[str, Any]] = []

    async def on_change(data: dict[str, Any]) -> None:
        changes.append(data)

    event_bus.subscribe(Events.Device.STATE_CHANGED, on_change)

    await registry.add_device(
        device_id="lampada_sala",
        protocol="mqtt",
        config={"topic_out": "bifrost/lampada_sala/cmd"},
        token="tok-1",
    )

    env = Envelope(
        v=1,
        src="lampada_sala",
        token="tok-1",
        type="on",
        payload={"brightness": 80},
    )
    await event_bus.publish(Events.Protocol.RECEIVED, env)
    await event_bus.wait_idle()

    assert state_machine.get_state("lampada_sala") == {
        "state": "on",
        "attributes": {"brightness": 80},
    }
    assert len(changes) == 1
    assert changes[0]["old_state"] is None
    assert changes[0]["new_state"]["state"] == "on"

    # Nova instância deve restaurar o estado persistido no SQLite
    restored_sm = StateMachine(db_path, EventBus())
    await restored_sm.restore()
    assert restored_sm.get_state("lampada_sala") == {
        "state": "on",
        "attributes": {"brightness": 80},
    }


async def test_history_persists_validated_messages(
    db_path: Path, registry: DeviceRegistry, event_bus: EventBus
) -> None:
    history = History(db_path, event_bus)
    history.start()

    try:
        await registry.add_device(
            device_id="sensor_temp",
            protocol="lora",
            config={"device_id": "sensor_temp"},
            token="tok-hist",
        )
        env = Envelope(
            v=1,
            src="sensor_temp",
            token="tok-hist",
            type="reading",
            payload={"temp": 29.5},
        )
        await event_bus.publish(Events.Protocol.RECEIVED, env)
        await event_bus.wait_idle()
        await asyncio.sleep(0.05)

        async with (
            aiosqlite.connect(db_path) as db,
            db.execute(
                "SELECT device_id, payload FROM history WHERE device_id = ?",
                ("sensor_temp",),
            ) as cursor,
        ):
            rows = await cursor.fetchall()

        assert len(rows) == 1
        assert rows[0][0] == "sensor_temp"
        assert json.loads(rows[0][1]) == {"temp": 29.5}
    finally:
        if history._task:
            history._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await history._task
