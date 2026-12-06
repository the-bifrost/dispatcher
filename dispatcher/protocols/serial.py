"""Protocolo Base para Conexões que dependem de Serial."""

import asyncio
import logging
from typing import Any, cast

from ..core.event_bus import EventBus
from ..utils.device import Device
from ..utils.envelope import Envelope, parse_envelope
from ..utils.events import Events, ProtocolMessageEvent

_LOGGER = logging.getLogger(__name__)


class BaseSerialProtocol(asyncio.Protocol):
    """Classe base para qualquer protocolo serial na Bifrost."""

    def __init__(self, protocol_name: str, event_bus: EventBus) -> None:
        self.protocol_name = protocol_name
        self.transport: asyncio.Transport | None = None
        self._buffer = b""
        self.event_bus = event_bus

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Salva a conexão e registra callbacks, caso a conexão for bem sucedida."""
        self.transport = cast(asyncio.Transport, transport)
        _LOGGER.info(
            "[%s] Porta aberta: %s",
            self.protocol_name,
            transport.get_extra_info("name"),
        )

        # Registra nos eventos do EventBus
        self.event_bus.subscribe(
            f"{Events.Protocol.SEND_PREFIX}{self.protocol_name.lower()}",
            self.handle_event,
        )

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
        self.transport.write(message.encode())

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
        """Lida com problemas de conexão."""
        _LOGGER.error("[%s] Porta Serial Fechada: %s", self.protocol_name, exc)
