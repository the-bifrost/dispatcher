"""Testes dos protocolos seriais (BaseSerialProtocol, EspNow e LoRa)."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from dispatcher.core.event_bus import EventBus
from dispatcher.protocols import espnow, lora
from dispatcher.protocols.serial import BaseSerialProtocol
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


class FakeTransport:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return "/dev/ttyFAKE0" if name == "name" else default

    def write(self, data: bytes) -> None:
        self.written.append(data)


async def test_serial_buffers_fragmented_lines_and_ignores_invalid_json(
    event_bus: EventBus,
) -> None:
    received: list[Envelope] = []

    async def on_received(envelope: Envelope) -> None:
        received.append(envelope)

    event_bus.subscribe(Events.Protocol.RECEIVED, on_received)

    protocol = BaseSerialProtocol("espnow", event_bus)
    transport = FakeTransport()
    protocol.connection_made(transport)  # type: ignore[arg-type]

    valid_json = json.dumps(
        {
            "v": 1,
            "src": "sensor_01",
            "token": "abc",
            "type": "telemetry",
            "payload": {"hum": 60},
        }
    )

    # Envia linha inválida + mensagem válida quebrada em dois pedaços
    protocol.data_received(b"{json-quebrado}\n")
    protocol.data_received(valid_json[:20].encode())
    protocol.data_received((valid_json[20:] + "\n").encode())
    await event_bus.wait_idle()

    assert len(received) == 1
    assert received[0].src == "sensor_01"
    assert received[0].payload == {"hum": 60}


async def test_serial_handle_event_writes_without_mutating_original_envelope(
    event_bus: EventBus,
) -> None:
    protocol = BaseSerialProtocol("espnow", event_bus)
    transport = FakeTransport()
    protocol.connection_made(transport)  # type: ignore[arg-type]

    original = Envelope(
        v=1,
        src="sensor_01",
        token="abc",
        dst=None,
        type="cmd",
        payload={"relay": True},
    )
    target_device = Device(
        id="rele_01",
        protocol="espnow",
        config={"address": "AA:BB:CC:DD:EE:01"},
    )

    await event_bus.publish(
        f"{Events.Protocol.SEND_PREFIX}espnow",
        {"envelope": original, "device": target_device},
    )
    await event_bus.wait_idle()

    # Original não foi mutado
    assert original.dst is None
    assert len(transport.written) == 1
    sent_payload = json.loads(transport.written[0].decode().strip())
    assert sent_payload["dst"] == {"address": "AA:BB:CC:DD:EE:01"}
    assert sent_payload["payload"] == {"relay": True}


@pytest.mark.parametrize(
    ("module", "expected_name"),
    [(espnow, "espnow"), (lora, "lora")],
)
async def test_serial_protocol_setup_injects_event_bus(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
    module: Any,
    expected_name: str,
) -> None:
    created_protocol: list[BaseSerialProtocol] = []

    async def fake_create_serial_connection(
        _loop: Any, protocol_factory: Any, port: str, baudrate: int
    ) -> tuple[FakeTransport, BaseSerialProtocol]:
        proto = protocol_factory()
        created_protocol.append(proto)
        return FakeTransport(), proto

    monkeypatch.setattr(
        module.serial_asyncio,
        "create_serial_connection",
        AsyncMock(side_effect=fake_create_serial_connection),
    )

    result = await module.setup_protocol(
        tmp_path, {"port": "/dev/ttyUSB0", "baudrate": 115200}, event_bus
    )

    assert result is created_protocol[0]
    assert result.protocol_name == expected_name
    assert result.event_bus is event_bus
