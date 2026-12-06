"""Protocolo LoRa que herda de BaseSerialProtocol."""

import asyncio
import logging
from pathlib import Path
from typing import Any

import serial_asyncio
from pydantic import BaseModel

from ..core.event_bus import EventBus
from .serial import BaseSerialProtocol

_LOGGER = logging.getLogger(__name__)


class LoraConfig(BaseModel):
    """Configs padrão do protocolo LoRa."""

    port: str
    baudrate: int = 9600


class LoraProtocol(BaseSerialProtocol):
    def __init__(self, event_bus: EventBus) -> None:
        super().__init__(protocol_name="lora", event_bus=event_bus)


async def setup_protocol(
    config_dir: Path, raw_config: dict[str, Any], event_bus: EventBus
) -> LoraProtocol | None:
    """Faz o setup assíncrono do LoRa."""

    # Carrega configurações
    try:
        config = LoraConfig(**raw_config)
    except (TypeError, ValueError) as e:
        _LOGGER.error(f"Erro de validação [{type(e).__name__}]: {e.__cause__}")
        return None

    # Pega o loop atual
    loop = asyncio.get_running_loop()

    _LOGGER.info("Iniciando LoRa na porta %s a %sbps", config.port, config.baudrate)

    _transport, protocol = await serial_asyncio.create_serial_connection(
        loop, lambda: LoraProtocol(event_bus), config.port, config.baudrate
    )

    return protocol  # type: ignore[no-any-return]
