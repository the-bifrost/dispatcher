"""Protocolo LoRa que herda de BaseSerialProtocol."""

import asyncio
import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..core.event_bus import EventBus
from ..utils.device import Device
from .serial import BaseSerialConfig, BaseSerialProtocol, run_serial_loop

_LOGGER = logging.getLogger(__name__)


class LoraConfig(BaseSerialConfig):
    """Configs padrão do protocolo LoRa."""


class LoraProtocol(BaseSerialProtocol):
    """Protocolo LoRa sobre conexão serial."""

    def __init__(
        self,
        event_bus: EventBus,
        disconnected_event: asyncio.Event | None = None,
    ) -> None:
        super().__init__(
            protocol_name="lora",
            event_bus=event_bus,
            disconnected_event=disconnected_event,
        )

    def _resolve_dst(self, device: Device) -> str | int | None:
        """Resolve o endereço LoRa (int não-bool ou str não vazia) de device.config['address']."""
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


async def setup_protocol(config_dir: Path, raw_config: dict[str, Any], event_bus: EventBus) -> None:
    """Valida a configuração e executa o loop assíncrono do protocolo LoRa."""
    try:
        config = LoraConfig(**raw_config)
    except ValidationError as e:
        _LOGGER.error("Configuração LoRa inválida: %s", e)
        return

    await run_serial_loop("lora", config, LoraProtocol, event_bus)
