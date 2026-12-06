"""Centraliza todos os tópicos de eventos do sistema."""

from typing import Any, TypedDict

from .envelope import Envelope


class ProtocolMessageEvent(TypedDict):
    """Payload estruturado publicado em Events.Protocol.RECEIVED."""

    envelope: Envelope
    protocol: str
    meta: dict[str, Any]


class Events:
    """Classe Global de Eventos."""

    class Protocol:
        """Eventos de entrada/saída bruta de dados."""

        RECEIVED = "protocol.message_received"
        SEND_PREFIX = "protocol.send_to."

    class Device:
        """Eventos da camada de negócio/dispositivos."""

        VALIDATED = "device.message_validated"
        DISCOVERED = "device.discovered"
        UNREGISTERED = "device.unregistered"
        AUTH_FAILED = "device.auth_failed"
        STATE_CHANGED = "device.state_changed"

    class Flow:
        """Eventos emitidos pelo Flow Engine."""

        DEBUG = "flow.debug"
