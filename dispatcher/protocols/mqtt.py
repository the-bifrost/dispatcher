"""Protocolo MQTT para a Bifrost."""

import asyncio
import logging
from pathlib import Path
from typing import Any

import aiomqtt
from pydantic import BaseModel, Field, ValidationError

from ..core.event_bus import EventBus
from ..utils.device import Device
from ..utils.envelope import Envelope, parse_envelope
from ..utils.events import Events

_LOGGER = logging.getLogger(__name__)

DEFAULT_TOPIC_IN = "bifrost/+/data"
DEFAULT_RECONNECT_INITIAL_DELAY = 1.0
DEFAULT_RECONNECT_MAX_DELAY = 60.0


class MqttConfig(BaseModel):
    """Configurações do protocolo MQTT."""

    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    topic_in: str = Field(default=DEFAULT_TOPIC_IN, min_length=1)
    reconnect_initial_delay: float = Field(default=DEFAULT_RECONNECT_INITIAL_DELAY, gt=0)
    reconnect_max_delay: float = Field(default=DEFAULT_RECONNECT_MAX_DELAY, gt=0)


async def _mqtt_loop(config: MqttConfig, event_bus: EventBus) -> None:
    """Mantém conexão MQTT com reconexão automática em backoff exponencial."""
    send_event = f"{Events.Protocol.SEND_PREFIX}mqtt"
    active_client: aiomqtt.Client | None = None
    initial_delay = min(config.reconnect_initial_delay, config.reconnect_max_delay)
    delay = initial_delay

    async def handle_outbound(data: dict[str, Any]) -> None:
        envelope: Envelope | None = data.get("envelope")
        device: Device | None = data.get("device")

        if envelope is None or device is None:
            _LOGGER.warning("Dados incompletos para roteamento MQTT: %s", data)
            return

        topic = device.config.get("topic_out")
        if not isinstance(topic, str) or not topic:
            return

        client = active_client
        if client is None:
            _LOGGER.warning(
                "Broker MQTT desconectado; mensagem para '%s' não enviada.",
                topic,
            )
            return

        try:
            await client.publish(topic, envelope.model_dump_json())
        except (aiomqtt.MqttError, OSError) as e:
            _LOGGER.error("Falha ao publicar mensagem MQTT em '%s': %s", topic, e)

    event_bus.subscribe(send_event, handle_outbound)
    try:
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=config.host,
                    port=config.port,
                    username=config.username,
                    password=config.password,
                ) as client:
                    active_client = client
                    await client.subscribe(config.topic_in)
                    delay = initial_delay
                    _LOGGER.info(
                        "Conectado ao Broker MQTT: %s:%d (tópico: %s)",
                        config.host,
                        config.port,
                        config.topic_in,
                    )

                    async for message in client.messages:
                        raw_payload = message.payload
                        payload = (
                            raw_payload.decode("utf-8", errors="replace")
                            if isinstance(raw_payload, bytes | bytearray)
                            else str(raw_payload)
                        )
                        envelope = parse_envelope(payload)
                        if envelope is not None:
                            await event_bus.publish(Events.Protocol.RECEIVED, envelope)

                _LOGGER.warning(
                    "Stream de mensagens MQTT encerrado (%s:%d). Reconectando em %.1fs...",
                    config.host,
                    config.port,
                    delay,
                )
            except (aiomqtt.MqttError, OSError) as e:
                _LOGGER.warning(
                    "Conexão MQTT perdida (%s:%d): %s. Reconectando em %.1fs...",
                    config.host,
                    config.port,
                    e,
                    delay,
                )
            finally:
                active_client = None

            await asyncio.sleep(delay)
            delay = min(delay * 2, config.reconnect_max_delay)
    except asyncio.CancelledError:
        _LOGGER.info("Protocolo MQTT encerrado (%s:%d).", config.host, config.port)
        raise
    finally:
        active_client = None
        event_bus.unsubscribe(send_event, handle_outbound)


async def setup_protocol(config_dir: Path, raw_config: dict[str, Any], event_bus: EventBus) -> None:
    """Valida a configuração e executa o loop assíncrono do protocolo MQTT."""
    try:
        config = MqttConfig(**raw_config)
    except ValidationError as e:
        _LOGGER.error("Configuração MQTT inválida: %s", e)
        return

    await _mqtt_loop(config, event_bus)
