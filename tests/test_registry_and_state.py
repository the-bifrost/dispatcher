"""Testes do DeviceRegistry, StateMachine e History."""

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from pydantic import ValidationError

from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.core.history import History
from dispatcher.core.state_machine import StateMachine
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events, ProtocolMessageEvent


def _make_protocol_event(
    envelope: Envelope, protocol: str = "espnow", meta: dict[str, Any] | None = None
) -> ProtocolMessageEvent:
    return {"envelope": envelope, "protocol": protocol, "meta": meta or {}}


def test_envelope_token_optional_and_dst_rejects_dict() -> None:
    env = Envelope(src="sensor_01", type="hello")
    assert env.v == 1
    assert env.token is None
    assert env.dst is None

    with pytest.raises(ValidationError):
        Envelope(src="sensor_01", dst={"address": "AA:BB"}, type="cmd")  # type: ignore[arg-type]


async def test_device_authentication_valid_and_invalid(
    registry: DeviceRegistry, event_bus: EventBus
) -> None:
    validated: list[dict[str, Any]] = []
    unregistered: list[dict[str, Any]] = []
    auth_failed: list[dict[str, Any]] = []

    async def on_validated(data: dict[str, Any]) -> None:
        validated.append(data)

    async def on_unregistered(data: dict[str, Any]) -> None:
        unregistered.append(data)

    async def on_auth_failed(data: dict[str, Any]) -> None:
        auth_failed.append(data)

    event_bus.subscribe(Events.Device.VALIDATED, on_validated)
    event_bus.subscribe(Events.Device.UNREGISTERED, on_unregistered)
    event_bus.subscribe(Events.Device.AUTH_FAILED, on_auth_failed)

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
    missing_token_env = Envelope(
        v=1,
        src="sensor_cozinha",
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

    await event_bus.publish(Events.Protocol.RECEIVED, _make_protocol_event(valid_env))
    await event_bus.publish(Events.Protocol.RECEIVED, _make_protocol_event(missing_token_env))
    await event_bus.publish(Events.Protocol.RECEIVED, _make_protocol_event(wrong_token_env))
    await event_bus.publish(Events.Protocol.RECEIVED, _make_protocol_event(unknown_dev_env))
    await event_bus.wait_idle()

    assert len(validated) == 1
    assert validated[0]["device"].id == "sensor_cozinha"
    assert validated[0]["envelope"].payload == {"temperature": 25.4}
    assert validated[0]["envelope"].token is None

    assert len(auth_failed) == 2
    assert {item["reason"] for item in auth_failed} == {"missing_token", "invalid_token"}

    assert len(unregistered) == 1
    assert unregistered[0]["src"] == "intruso"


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
    await event_bus.publish(Events.Protocol.RECEIVED, _make_protocol_event(env, protocol="mqtt"))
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
        await event_bus.publish(
            Events.Protocol.RECEIVED, _make_protocol_event(env, protocol="lora")
        )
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
