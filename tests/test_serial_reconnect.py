"""Testes de reconexão serial, backoff exponencial, erro de escrita e shutdown."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import serial

from dispatcher.core.event_bus import EventBus
from dispatcher.protocols import espnow, lora
from dispatcher.protocols import serial as serial_mod
from dispatcher.protocols.espnow import EspNowProtocol
from dispatcher.protocols.serial import BaseSerialProtocol
from dispatcher.start import _shutdown_protocols
from dispatcher.utils.device import Device
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events


class _FakeSerialTransport:
    def __init__(self, *, write_error: Exception | None = None) -> None:
        self.written: list[bytes] = []
        self.closed = False
        self._write_error = write_error

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return "/dev/ttyFAKE0" if name == "name" else default

    def write(self, data: bytes) -> None:
        if self._write_error is not None:
            raise self._write_error
        self.written.append(data)

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


async def test_serial_reconnect_exponential_backoff_and_reset_keeps_single_listener(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
) -> None:
    attempts = 0
    sleep_delays: list[float] = []
    connected_second_time = asyncio.Event()
    send_event = f"{Events.Protocol.SEND_PREFIX}espnow"

    async def fake_create_serial_connection(
        _loop: Any, protocol_factory: Any, port: str, baudrate: int
    ) -> tuple[_FakeSerialTransport, BaseSerialProtocol]:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise serial.SerialException("device not found")

        transport = _FakeSerialTransport()
        proto: BaseSerialProtocol = protocol_factory()
        proto.connection_made(transport)  # type: ignore[arg-type]

        if attempts == 4:
            # Conecta com sucesso, verifica 1 listener e simula queda da porta
            assert len(event_bus._listeners.get(send_event, [])) == 1
            proto.connection_lost(OSError("USB unplugged"))
            return transport, proto

        # 5ª tentativa: reconectou com sucesso após reset de delay
        assert len(event_bus._listeners.get(send_event, [])) == 1
        connected_second_time.set()
        return transport, proto

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(
        serial_mod.serial_asyncio,
        "create_serial_connection",
        fake_create_serial_connection,
    )
    monkeypatch.setattr(serial_mod.asyncio, "sleep", fake_sleep)

    task = asyncio.create_task(
        espnow.setup_protocol(
            tmp_path,
            {
                "port": "/dev/ttyUSB0",
                "baudrate": 115200,
                "reconnect_initial_delay": 1.0,
                "reconnect_max_delay": 3.0,
            },
            event_bus,
        )
    )
    await asyncio.wait_for(connected_second_time.wait(), timeout=2.0)

    # 3 falhas: 1.0 -> 2.0 -> 3.0 (teto); 4ª conectou e caiu -> reseta para 1.0
    assert sleep_delays == [1.0, 2.0, 3.0, 1.0]
    assert len(event_bus._listeners.get(send_event, [])) == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert event_bus._listeners.get(send_event, []) == []


async def test_serial_cancel_while_connected_and_during_backoff(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
) -> None:
    send_event = f"{Events.Protocol.SEND_PREFIX}lora"
    connected_transport = _FakeSerialTransport()
    connected = asyncio.Event()

    async def fake_connect_ok(
        _loop: Any, protocol_factory: Any, port: str, baudrate: int
    ) -> tuple[_FakeSerialTransport, BaseSerialProtocol]:
        proto: BaseSerialProtocol = protocol_factory()
        proto.connection_made(connected_transport)  # type: ignore[arg-type]
        connected.set()
        return connected_transport, proto

    monkeypatch.setattr(serial_mod.serial_asyncio, "create_serial_connection", fake_connect_ok)

    task_connected = asyncio.create_task(
        lora.setup_protocol(tmp_path, {"port": "/dev/ttyUSB1"}, event_bus)
    )
    await asyncio.wait_for(connected.wait(), timeout=2.0)
    assert len(event_bus._listeners.get(send_event, [])) == 1

    task_connected.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_connected

    assert connected_transport.closed is True
    assert event_bus._listeners.get(send_event, []) == []

    # Cancelamento durante o backoff
    in_backoff = asyncio.Event()

    async def fake_connect_fail(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("port busy")

    async def fake_sleep_wait(_delay: float) -> None:
        in_backoff.set()
        await asyncio.Future()

    monkeypatch.setattr(serial_mod.serial_asyncio, "create_serial_connection", fake_connect_fail)
    monkeypatch.setattr(serial_mod.asyncio, "sleep", fake_sleep_wait)

    task_backoff = asyncio.create_task(
        lora.setup_protocol(tmp_path, {"port": "/dev/ttyUSB1"}, event_bus)
    )
    await asyncio.wait_for(in_backoff.wait(), timeout=2.0)
    task_backoff.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_backoff

    assert event_bus._listeners.get(send_event, []) == []


async def test_serial_invalid_config_returns_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
) -> None:
    create_mock = AsyncMock()
    monkeypatch.setattr(serial_mod.serial_asyncio, "create_serial_connection", create_mock)

    await espnow.setup_protocol(tmp_path, {"baudrate": 115200}, event_bus)
    await lora.setup_protocol(
        tmp_path, {"port": "/dev/ttyUSB0", "reconnect_initial_delay": -1}, event_bus
    )
    create_mock.assert_not_called()


async def test_serial_write_error_logs_and_closes_transport(
    event_bus: EventBus,
    caplog: pytest.LogCaptureFixture,
) -> None:
    proto = EspNowProtocol(event_bus)
    transport = _FakeSerialTransport(write_error=serial.SerialException("write timeout"))
    proto.connection_made(transport)  # type: ignore[arg-type]

    env = Envelope(v=1, src="api", type="cmd", payload={"on": True})
    device = Device(id="esp_01", protocol="espnow", config={"address": "AA:BB:CC:DD:EE:01"})

    with caplog.at_level(logging.ERROR, logger="dispatcher.protocols.serial"):
        await proto.handle_event({"envelope": env, "device": device})

    assert transport.closed is True
    assert any("Falha ao escrever na porta serial" in r.getMessage() for r in caplog.records)


async def test_serial_shutdown_protocols_cancels_loop_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_bus: EventBus,
) -> None:
    transport = _FakeSerialTransport()
    connected = asyncio.Event()
    send_event = f"{Events.Protocol.SEND_PREFIX}espnow"

    async def fake_connect(
        _loop: Any, protocol_factory: Any, port: str, baudrate: int
    ) -> tuple[_FakeSerialTransport, BaseSerialProtocol]:
        proto: BaseSerialProtocol = protocol_factory()
        proto.connection_made(transport)  # type: ignore[arg-type]
        connected.set()
        return transport, proto

    monkeypatch.setattr(serial_mod.serial_asyncio, "create_serial_connection", fake_connect)

    task = asyncio.create_task(
        espnow.setup_protocol(tmp_path, {"port": "/dev/ttyUSB0"}, event_bus),
        name="protocol:espnow",
    )
    await asyncio.wait_for(connected.wait(), timeout=2.0)

    await _shutdown_protocols([task])

    assert task.cancelled()
    assert transport.closed is True
    assert event_bus._listeners.get(send_event, []) == []
