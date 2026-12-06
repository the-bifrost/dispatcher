"""Gerenciamento de onboarding híbrido (modo pairing e dispositivos pendentes)."""

import logging
import math
from collections.abc import Callable
from time import time
from typing import Any

from pydantic import BaseModel, Field

_LOGGER = logging.getLogger(__name__)

DEFAULT_PAIRING_TTL_SECONDS = 300
DEFAULT_PENDING_TTL_SECONDS = 300
DEFAULT_MAX_PENDING = 100


class PendingDevice(BaseModel):
    """Dispositivo descoberto aguardando aprovação no fluxo de onboarding."""

    device_id: str
    protocol: str
    suggested_config: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    first_seen: float
    last_seen: float
    expires_at: float


def build_suggested_config(
    device_id: str,
    protocol: str,
    payload: dict[str, Any],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Deriva a configuração inicial sugerida para o dispositivo descoberto."""
    proto = protocol.lower()

    if proto == "mqtt":
        topic_out = payload.get("topic_out")
        if isinstance(topic_out, str) and topic_out:
            return {"topic_out": topic_out}
        return {"topic_out": f"bifrost/{device_id}/cmd"}

    if proto == "espnow":
        address = payload.get("address")
        if address is None:
            address = meta.get("address")
        if isinstance(address, str) and address:
            return {"address": address}
        return {}

    if proto == "lora":
        address = payload.get("address")
        if address is None:
            address = meta.get("address")
        if (isinstance(address, int) and not isinstance(address, bool)) or (
            isinstance(address, str) and address
        ):
            return {"address": address}
        return {}

    return {}


class OnboardingManager:
    """Controla janela de pairing e fila de dispositivos pendentes com TTL em memória."""

    def __init__(
        self,
        *,
        default_pairing_ttl: int = DEFAULT_PAIRING_TTL_SECONDS,
        pending_ttl: int = DEFAULT_PENDING_TTL_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING,
        clock: Callable[[], float] = time,
    ) -> None:
        self._default_pairing_ttl = default_pairing_ttl
        self._pending_ttl = pending_ttl
        self._max_pending = max_pending
        self._clock = clock
        self._pairing_enabled = False
        self._pairing_expires_at: float | None = None
        self._pending: dict[str, PendingDevice] = {}

    def _prune_expired(self, now: float | None = None) -> None:
        """Remove dispositivos pendentes expirados e desativa pairing vencido."""
        current = self._clock() if now is None else now

        if (
            self._pairing_enabled
            and self._pairing_expires_at is not None
            and self._pairing_expires_at <= current
        ):
            self._pairing_enabled = False
            self._pairing_expires_at = None
            _LOGGER.info("Janela de pairing expirada automaticamente.")

        expired_ids = [
            device_id for device_id, entry in self._pending.items() if entry.expires_at <= current
        ]
        for device_id in expired_ids:
            self._pending.pop(device_id, None)

    def is_pairing_active(self) -> bool:
        """Retorna True se o modo pairing estiver ativo e dentro do TTL."""
        self._prune_expired()
        return self._pairing_enabled

    def enable_pairing(self, ttl_seconds: int | None = None) -> dict[str, Any]:
        """Ativa o modo pairing pelo TTL informado (em segundos)."""
        ttl = self._default_pairing_ttl if ttl_seconds is None else ttl_seconds
        now = self._clock()
        self._pairing_enabled = True
        self._pairing_expires_at = now + ttl
        _LOGGER.info("Modo pairing ativado por %ds.", ttl)
        return self.get_pairing_status()

    def disable_pairing(self) -> dict[str, Any]:
        """Desativa imediatamente o modo pairing."""
        self._pairing_enabled = False
        self._pairing_expires_at = None
        _LOGGER.info("Modo pairing desativado.")
        return self.get_pairing_status()

    def get_pairing_status(self) -> dict[str, Any]:
        """Retorna o estado atual da janela de pairing."""
        now = self._clock()
        self._prune_expired(now)
        remaining = (
            max(0, int(math.ceil(self._pairing_expires_at - now)))
            if self._pairing_enabled and self._pairing_expires_at is not None
            else 0
        )
        return {
            "enabled": self._pairing_enabled,
            "expires_at": self._pairing_expires_at,
            "remaining_seconds": remaining,
        }

    def register_candidate(
        self,
        device_id: str,
        protocol: str,
        payload: dict[str, Any],
        meta: dict[str, Any],
    ) -> PendingDevice | None:
        """Registra ou atualiza um dispositivo pendente respeitando TTL e limite máximo."""
        now = self._clock()
        self._prune_expired(now)

        existing = self._pending.get(device_id)
        if existing is None and len(self._pending) >= self._max_pending:
            _LOGGER.warning(
                "Limite máximo de dispositivos pendentes atingido (%d); ignorando '%s'.",
                self._max_pending,
                device_id,
            )
            return None

        suggested_config = build_suggested_config(device_id, protocol, payload, meta)
        first_seen = existing.first_seen if existing is not None else now
        entry = PendingDevice(
            device_id=device_id,
            protocol=protocol,
            suggested_config=suggested_config,
            payload=payload,
            meta=meta,
            first_seen=first_seen,
            last_seen=now,
            expires_at=now + self._pending_ttl,
        )
        self._pending[device_id] = entry
        return entry

    def list_pending(self) -> list[PendingDevice]:
        """Lista todos os dispositivos pendentes ainda dentro do TTL."""
        self._prune_expired()
        return list(self._pending.values())

    def get_pending(self, device_id: str) -> PendingDevice | None:
        """Obtém um dispositivo pendente pelo ID, ou None se ausente/expirado."""
        self._prune_expired()
        return self._pending.get(device_id)

    def pop_pending(self, device_id: str) -> PendingDevice | None:
        """Remove e retorna um dispositivo pendente válido."""
        self._prune_expired()
        return self._pending.pop(device_id, None)

    def remove_pending(self, device_id: str) -> bool:
        """Remove um dispositivo da lista de pendentes. Retorna True se existia."""
        self._prune_expired()
        return self._pending.pop(device_id, None) is not None
