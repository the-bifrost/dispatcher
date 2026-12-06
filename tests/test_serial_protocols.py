"""Testes dos protocolos seriais (BaseSerialProtocol, EspNow e LoRa)."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from dispatcher.core.event_bus import EventBus
from dispatcher.protocols import espnow, lora
from dispatcher.protocols import serial as serial_mod
from dispatcher.protocols.espnow import EspNowProtocol
from dispatcher.protocols.lora import LoraProtocol
from dispatcher.protocols.serial import BaseSerialProtocol
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events, ProtocolMessageEvent


class FakeTransport:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return "/dev/ttyFAKE0" if name == "name" else default

    def write(self, data: bytes) -> None:
        self.written.append(data)

    def close(self) -> None:
        return None


async def test_serial_buffers_fragmented_lines_and_ignores_invalid_json(
    event_bus: EventBus,
) -> None:
    received: list[ProtocolMessageEvent] = []

    async def on_received(event: ProtocolMessageEvent) -> None:
        received.append(event)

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
    assert received[0]["protocol"] == "espnow"
    assert received[0]["meta"] == {"port": "/dev/ttyFAKE0"}
    assert received[0]["envelope"].src == "sensor_01"
    assert received[0]["envelope"].payload == {"hum": 60}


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

    # Original não foi mutado e token não vaza no frame enviado
    assert original.dst is None
    assert len(transport.written) == 1
    sent_payload = json.loads(transport.written[0].decode().strip())
    assert sent_payload["dst"] == "AA:BB:CC:DD:EE:01"
    assert "token" not in sent_payload
    assert sent_payload["payload"] == {"relay": True}


async def test_espnow_and_lora_resolve_dst_and_discard_invalid(
    event_bus: EventBus,
    caplog: pytest.LogCaptureFixture,
) -> None:
    esp_proto = EspNowProtocol(event_bus)
    esp_transport = FakeTransport()
    esp_proto.connection_made(esp_transport)  # type: ignore[arg-type]

    lora_proto = LoraProtocol(event_bus)
    lora_transport = FakeTransport()
    lora_proto.connection_made(lora_transport)  # type: ignore[arg-type]

    cmd = Envelope(v=1, src="api", token="segredo", type="cmd", payload={"on": True})

    # ESP-NOW: aceita str MAC, rejeita int com WARNING + descarte
    with caplog.at_level(logging.WARNING, logger="dispatcher.protocols.serial"):
        await esp_proto.handle_event(
            {
                "envelope": cmd,
                "device": Device(id="esp_bad", protocol="espnow", config={"address": 123}),
            }
        )
    assert esp_transport.written == []
    assert any("esp_bad" in r.getMessage() for r in caplog.records)

    await esp_proto.handle_event(
        {
            "envelope": cmd,
            "device": Device(id="esp_ok", protocol="espnow", config={"address": " AA:BB:CC "}),
        }
    )
    assert len(esp_transport.written) == 1
    esp_frame = json.loads(esp_transport.written[0].decode().strip())
    assert esp_frame["dst"] == "AA:BB:CC"
    assert "token" not in esp_frame

    # LoRa: aceita int (não-bool) e str; rejeita bool com WARNING + descarte
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="dispatcher.protocols.serial"):
        await lora_proto.handle_event(
            {
                "envelope": cmd,
                "device": Device(id="lora_bool", protocol="lora", config={"address": True}),
            }
        )
    assert lora_transport.written == []
    assert any("lora_bool" in r.getMessage() for r in caplog.records)

    await lora_proto.handle_event(
        {
            "envelope": cmd,
            "device": Device(id="lora_int", protocol="lora", config={"address": 42}),
        }
    )
    await lora_proto.handle_event(
        {
            "envelope": cmd,
            "device": Device(id="lora_str", protocol="lora", config={"address": "NODE-7"}),
        }
    )
    assert len(lora_transport.written) == 2
    assert json.loads(lora_transport.written[0].decode())["dst"] == 42
    assert json.loads(lora_transport.written[1].decode())["dst"] == "NODE-7"


async def test_serial_provision_log_does_not_leak_payload_token(
    event_bus: EventBus,
    caplog: pytest.LogCaptureFixture,
) -> None:
    proto = EspNowProtocol(event_bus)
    transport = FakeTransport()
    proto.connection_made(transport)  # type: ignore[arg-type]

    secret_token = "super-secret-provision-token-999"
    prov_env = Envelope(
        v=1,
        src="dispatcher",
        dst="esp_01",
        type="provision",
        payload={"token": secret_token},
    )
    device = Device(id="esp_01", protocol="espnow", config={"address": "AA:BB:CC:DD:EE:01"})

    with caplog.at_level(logging.DEBUG, logger="dispatcher.protocols.serial"):
        await proto.handle_event({"envelope": prov_env, "device": device})

    assert len(transport.written) == 1
    assert all(secret_token not in record.getMessage() for record in caplog.records)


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
    connected = asyncio.Event()

    async def fake_create_serial_connection(
        _loop: Any, protocol_factory: Any, port: str, baudrate: int
    ) -> tuple[FakeTransport, BaseSerialProtocol]:
        transport = FakeTransport()
        proto = protocol_factory()
        proto.connection_made(transport)
        created_protocol.append(proto)
        connected.set()
        return transport, proto

    monkeypatch.setattr(
        serial_mod.serial_asyncio,
        "create_serial_connection",
        AsyncMock(side_effect=fake_create_serial_connection),
    )

    task = asyncio.create_task(
        module.setup_protocol(tmp_path, {"port": "/dev/ttyUSB0", "baudrate": 115200}, event_bus)
    )
    await asyncio.wait_for(connected.wait(), timeout=2.0)

    assert len(created_protocol) == 1
    assert created_protocol[0].protocol_name == expected_name
    assert created_protocol[0].event_bus is event_bus

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
