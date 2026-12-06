"""Protocolo Base para Conexões que dependem de Serial."""

import asyncio
import logging
from collections.abc import Callable
from functools import partial
from typing import Any, cast

import serial
import serial_asyncio
from pydantic import BaseModel, Field

from ..core.event_bus import EventBus
from ..utils.device import Device
from ..utils.envelope import Envelope, parse_envelope
from ..utils.events import Events, ProtocolMessageEvent

_LOGGER = logging.getLogger(__name__)

DEFAULT_RECONNECT_INITIAL_DELAY = 1.0
DEFAULT_RECONNECT_MAX_DELAY = 60.0


class BaseSerialConfig(BaseModel):
    """Configurações base para protocolos seriais (ESP-NOW e LoRa)."""

    port: str = Field(min_length=1)
    baudrate: int = Field(default=9600, gt=0)
    reconnect_initial_delay: float = Field(default=DEFAULT_RECONNECT_INITIAL_DELAY, gt=0)
    reconnect_max_delay: float = Field(default=DEFAULT_RECONNECT_MAX_DELAY, gt=0)


class BaseSerialProtocol(asyncio.Protocol):
    """Classe base para qualquer protocolo serial na Bifrost."""

    def __init__(
        self,
        protocol_name: str,
        event_bus: EventBus,
        disconnected_event: asyncio.Event | None = None,
    ) -> None:
        self.protocol_name = protocol_name
        self.transport: asyncio.Transport | None = None
        self._buffer = b""
        self.event_bus = event_bus
        self._disconnected_event = disconnected_event
        self._send_event = f"{Events.Protocol.SEND_PREFIX}{protocol_name.lower()}"
        self._subscribed = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Salva a conexão e registra callbacks, caso a conexão for bem sucedida."""
        self.transport = cast(asyncio.Transport, transport)
        _LOGGER.info(
            "[%s] Porta aberta: %s",
            self.protocol_name,
            transport.get_extra_info("name"),
        )

        if not self._subscribed:
            self.event_bus.subscribe(self._send_event, self.handle_event)
            self._subscribed = True

    def cleanup(self) -> None:
        """Desinscreve o callback do EventBus e limpa o estado da conexão (idempotente)."""
        if self._subscribed:
            self.event_bus.unsubscribe(self._send_event, self.handle_event)
            self._subscribed = False
        self._buffer = b""
        self.transport = None

    def data_received(self, data: bytes) -> None:
        """Calback acionado de forma assíncrona pelo event loop."""
        self._buffer += data

        if b"\n" in self._buffer:
            lines = self._buffer.split(b"\n")
            self._buffer = lines.pop()

            for line in lines:
                decoded_line = line.decode(errors="ignore").strip()

                if decoded_line:
                    envelope = parse_envelope(decoded_line)

                    if envelope is not None:
                        port = (
                            self.transport.get_extra_info("name")
                            if self.transport is not None
                            else None
                        )
                        event: ProtocolMessageEvent = {
                            "envelope": envelope,
                            "protocol": self.protocol_name.lower(),
                            "meta": {"port": port},
                        }
                        self.event_bus.publish_soon(Events.Protocol.RECEIVED, event)

                    else:
                        _LOGGER.warning(
                            "[%s] JSON Inválido ou fora do envelope: %s",
                            self.protocol_name,
                            decoded_line,
                        )

    def _resolve_dst(self, device: Device) -> str | int | None:
        """Resolve o endereço físico escalar a partir de device.config['address']."""
        address = device.config.get("address")
        if isinstance(address, bool):
            return None
        if isinstance(address, int):
            return address
        if isinstance(address, str):
            stripped = address.strip()
            if stripped:
                return stripped
        return None

    async def handle_event(self, data: dict[str, Any]) -> None:
        """Recebe dados do EventBus e envia para a Serial."""
        envelope: Envelope | None = data.get("envelope")
        device: Device | None = data.get("device")

        if envelope is None or device is None:
            _LOGGER.warning("[%s] Dados incompletos para roteamento serial.", self.protocol_name)
            return

        dst = self._resolve_dst(device)
        if dst is None:
            _LOGGER.warning(
                "[%s] Dispositivo '%s' sem 'address' válido em config; mensagem descartada.",
                self.protocol_name,
                device.id,
            )
            return

        if self.transport is None:
            _LOGGER.warning(
                "[%s] Porta serial desconectada; mensagem para '%s' não enviada.",
                self.protocol_name,
                device.id,
            )
            return

        outbound = envelope.model_copy(update={"dst": dst})
        message = outbound.model_dump_json(exclude={"token"}, exclude_none=True) + "\n"
        try:
            self.transport.write(message.encode())
        except (serial.SerialException, OSError) as e:
            _LOGGER.error(
                "[%s] Falha ao escrever na porta serial para '%s': %s",
                self.protocol_name,
                device.id,
                e,
            )
            transport = self.transport
            is_closing = getattr(transport, "is_closing", None)
            if not (callable(is_closing) and is_closing()):
                transport.close()
            return

        if outbound.type == "provision":
            _LOGGER.debug(
                "[%s] Provisionamento enviado via serial para '%s' (dst=%s)",
                self.protocol_name,
                device.id,
                dst,
            )
        else:
            _LOGGER.debug("[%s] Enviado via serial: %s", self.protocol_name, message.strip())

    def connection_lost(self, exc: Exception | None) -> None:
        """Lida com encerramento ou perda da conexão serial."""
        if exc is not None:
            _LOGGER.error("[%s] Porta Serial Fechada: %s", self.protocol_name, exc)
        else:
            _LOGGER.info("[%s] Porta Serial Fechada.", self.protocol_name)

        self.cleanup()
        if self._disconnected_event is not None:
            self._disconnected_event.set()


async def run_serial_loop(
    protocol_name: str,
    config: BaseSerialConfig,
    protocol_factory: Callable[[EventBus, asyncio.Event], BaseSerialProtocol],
    event_bus: EventBus,
) -> None:
    """Mantém conexão serial com reconexão automática em backoff exponencial."""
    loop = asyncio.get_running_loop()
    initial_delay = min(config.reconnect_initial_delay, config.reconnect_max_delay)
    delay = initial_delay

    try:
        while True:
            disconnected = asyncio.Event()
            active_transport: asyncio.BaseTransport | None = None
            active_protocol: BaseSerialProtocol | None = None

            try:
                _LOGGER.info(
                    "[%s] Conectando na porta %s a %sbps",
                    protocol_name,
                    config.port,
                    config.baudrate,
                )
                transport, protocol = await serial_asyncio.create_serial_connection(
                    loop,
                    partial(protocol_factory, event_bus, disconnected),
                    config.port,
                    config.baudrate,
                )
                active_transport = transport
                active_protocol = cast(BaseSerialProtocol, protocol)
                delay = initial_delay

                await disconnected.wait()
                _LOGGER.warning(
                    "[%s] Conexão serial perdida (%s). Reconectando em %.1fs...",
                    protocol_name,
                    config.port,
                    delay,
                )
            except (serial.SerialException, OSError) as e:
                _LOGGER.warning(
                    "[%s] Falha na porta serial (%s): %s. Reconectando em %.1fs...",
                    protocol_name,
                    config.port,
                    e,
                    delay,
                )
            finally:
                if active_protocol is not None:
                    active_protocol.cleanup()
                if active_transport is not None:
                    is_closing = getattr(active_transport, "is_closing", None)
                    if not (callable(is_closing) and is_closing()):
                        active_transport.close()

            await asyncio.sleep(delay)
            delay = min(delay * 2, config.reconnect_max_delay)
    except asyncio.CancelledError:
        _LOGGER.info("[%s] Protocolo serial encerrado (%s).", protocol_name, config.port)
        raise
