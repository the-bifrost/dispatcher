"""Registro de Dispositivos da Dispatcher."""

import json
import logging
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic import ValidationError

from ..core.event_bus import EventBus
from ..core.onboarding import OnboardingManager
from ..utils.device import Device
from ..utils.events import Events, ProtocolMessageEvent
from ..utils.token import hash_token, verify_token

_LOGGER = logging.getLogger(__name__)


class DeviceRegistry:
    def __init__(
        self,
        db_path: Path,
        event_bus: EventBus,
        onboarding: OnboardingManager | None = None,
    ) -> None:
        _LOGGER.info("Inicializando o DeviceRegistry")

        self.db_path = db_path
        self.event_bus = event_bus
        self.onboarding = onboarding

        # Inscreve-se para ouvir mensagens brutas dos protocolos
        self.event_bus.subscribe(Events.Protocol.RECEIVED, self.handle_protocol_message)

        _LOGGER.info("Registry Inicializado!")

    async def get_device(self, device_id: str) -> Device | None:
        """Busca dispositivo no banco pelo ID e retorna um Device."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            # Assume que 'id' no banco bate com o 'src' do envelope
            async with db.execute("SELECT * FROM devices WHERE id = ?", (device_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    data: dict[str, Any] = dict(row)

                    if "config" in data and isinstance(data["config"], str):
                        try:
                            data["config"] = json.loads(data["config"])
                        except json.JSONDecodeError:
                            data["config"] = {}

                    if data.get("config") is None:
                        data["config"] = {}

                    try:
                        return Device(**data)
                    except ValidationError as e:
                        _LOGGER.error(f"Erro ao converter dados do banco para modelo Device: {e}")
                        return None
        return None

    async def handle_protocol_message(self, event: ProtocolMessageEvent) -> None:
        """Valida dispositivo e token a partir de ProtocolMessageEvent e publica resultado."""
        envelope = event["envelope"]
        protocol = event["protocol"]
        meta = dict(event.get("meta", {}))
        sender_id = envelope.src
        device = await self.get_device(sender_id)

        if device is None:
            if (
                envelope.type == "hello"
                and self.onboarding is not None
                and self.onboarding.is_pairing_active()
            ):
                pending = self.onboarding.register_candidate(
                    device_id=sender_id,
                    protocol=protocol,
                    payload=dict(envelope.payload),
                    meta=meta,
                )
                if pending is not None:
                    _LOGGER.info("Dispositivo pendente descoberto: %s (%s)", sender_id, protocol)
                    await self.event_bus.publish(
                        Events.Device.DISCOVERED, pending.model_dump(mode="json")
                    )
                return

            _LOGGER.warning(
                "Dispositivo não registrado no DB: %s (protocolo=%s)", sender_id, protocol
            )
            await self.event_bus.publish(
                Events.Device.UNREGISTERED,
                {
                    "src": sender_id,
                    "protocol": protocol,
                    "type": envelope.type,
                    "meta": meta,
                    "ts": envelope.ts,
                },
            )
            return

        if device.token:
            if not envelope.token:
                _LOGGER.warning("Falha de Autenticação (token ausente) para %s", sender_id)
                await self.event_bus.publish(
                    Events.Device.AUTH_FAILED,
                    {
                        "src": sender_id,
                        "protocol": protocol,
                        "reason": "missing_token",
                        "meta": meta,
                        "ts": envelope.ts,
                    },
                )
                return

            if not verify_token(envelope.token, device.token):
                _LOGGER.error("Falha de Autenticação (token inválido) para %s", sender_id)
                await self.event_bus.publish(
                    Events.Device.AUTH_FAILED,
                    {
                        "src": sender_id,
                        "protocol": protocol,
                        "reason": "invalid_token",
                        "meta": meta,
                        "ts": envelope.ts,
                    },
                )
                return

        sanitized = envelope.model_copy(update={"token": None})
        _LOGGER.debug("Dispositivo autenticado com sucesso: %s", sender_id)
        await self.event_bus.publish(
            Events.Device.VALIDATED,
            {
                "envelope": sanitized,
                "device": device,
                "protocol": protocol,
                "meta": meta,
            },
        )

    async def add_device(
        self, device_id: str, protocol: str, config: dict[str, Any], token: str | None = None
    ) -> None:
        """Adiciona Dispositivos Dinamicamente."""

        hashed_token = hash_token(token) if token else None

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO devices (id, protocol, config, token) VALUES (?, ?, ?, ?)",
                (device_id, protocol, json.dumps(config), hashed_token),
            )
            await db.commit()
            _LOGGER.info("Dispositivo %s salvo no banco.", device_id)

    async def update_device(
        self,
        device_id: str,
        protocol: str | None = None,
        config: dict[str, Any] | None = None,
    ) -> Device | None:
        """Atualiza protocolo e/ou configuração de um dispositivo existente, preservando o token."""
        updates: list[str] = []
        params: list[Any] = []

        if protocol is not None:
            updates.append("protocol = ?")
            params.append(protocol)

        if config is not None:
            updates.append("config = ?")
            params.append(json.dumps(config))

        if not updates:
            return await self.get_device(device_id)

        params.append(device_id)
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                f"UPDATE devices SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            await db.commit()
            if cursor.rowcount == 0:
                return None

        _LOGGER.info("Dispositivo %s atualizado no banco.", device_id)
        return await self.get_device(device_id)

    async def delete_device(self, device_id: str) -> bool:
        """Remove um dispositivo e seu estado persistido do banco de dados."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            if cursor.rowcount == 0:
                await db.commit()
                return False

            await db.execute("DELETE FROM device_states WHERE device_id = ?", (device_id,))
            await db.commit()

        _LOGGER.info("Dispositivo %s removido do banco.", device_id)
        return True
