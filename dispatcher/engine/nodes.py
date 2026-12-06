"""Tipos de nó disponíveis no Flow Engine da Bifrost."""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from time import monotonic, time
from typing import Any, ClassVar

from ..core.device_registry import DeviceRegistry
from ..core.event_bus import EventBus
from ..utils.envelope import Envelope
from ..utils.events import Events
from .expressions import ExpressionError, evaluate_expression
from .node import Node

_LOGGER = logging.getLogger(__name__)

COMPARISON_OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda a, b: bool(a == b),
    "neq": lambda a, b: bool(a != b),
    "gt": lambda a, b: bool(a > b),
    "gte": lambda a, b: bool(a >= b),
    "lt": lambda a, b: bool(a < b),
    "lte": lambda a, b: bool(a <= b),
}


def _get_field(data: dict[str, Any], path: str) -> Any:
    """Lê um campo de um dicionário usando notação de ponto (ex: 'sensor.temp')."""
    value: Any = data

    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return None

    return value


def _resolve_rate_key(envelope: Envelope, key_field: Any) -> str:
    """Resolve a chave de agrupamento para nós de controle de taxa (throttle/debounce)."""
    if isinstance(key_field, str) and key_field:
        value = _get_field(envelope.payload, key_field)
        return f"{envelope.src}:{value}"
    return envelope.src


class InputNode(Node):
    """Ponto de entrada do flow. Escuta mensagens validadas de um dispositivo específico."""

    async def on_event(self, data: dict[str, Any]) -> None:
        """Callback inscrito no EventBus para Device.VALIDATED."""
        envelope: Envelope | None = data.get("envelope")

        if not envelope:
            return

        device_id = self.config.get("device_id")

        if device_id and envelope.src != device_id:
            return

        await self.receive(data)

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        return message


class OutputNode(Node):
    """Ponto de saída do flow. Envia a mensagem para o protocolo do dispositivo destino."""

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        device_id = self.config.get("device_id")
        envelope: Envelope | None = message.get("envelope")

        if not device_id or not envelope:
            _LOGGER.warning("OutputNode %s sem device_id/envelope configurado", self.id)
            return None

        if self.registry is None or self.event_bus is None:
            _LOGGER.error("OutputNode %s sem registry/event_bus injetado", self.id)
            return None

        device = await self.registry.get_device(device_id)

        if not device:
            _LOGGER.warning(
                "OutputNode %s: dispositivo destino '%s' não encontrado",
                self.id,
                device_id,
            )
            return None

        event_topic = f"{Events.Protocol.SEND_PREFIX}{device.protocol}"
        await self.event_bus.publish(event_topic, {"envelope": envelope, "device": device})

        return None


class FilterNode(Node):
    """Deixa a mensagem passar somente se a condição configurada for verdadeira."""

    OPERATORS: ClassVar[dict[str, Callable[[Any, Any], bool]]] = COMPARISON_OPERATORS

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        envelope: Envelope | None = message.get("envelope")

        if not envelope:
            return None

        field = self.config.get("field", "")
        op = self.config.get("op", "eq")
        expected = self.config.get("value")

        actual = _get_field(envelope.payload, field)
        operator = self.OPERATORS.get(op)

        if actual is None or operator is None:
            return None

        try:
            if operator(actual, expected):
                return message
        except TypeError:
            _LOGGER.debug(
                "FilterNode %s: comparação inválida entre %r e %r",
                self.id,
                actual,
                expected,
            )

        return None


class SwitchNode(Node):
    """Roteia mensagens para múltiplos branches nomeados com base em condições."""

    async def receive(self, message: dict[str, Any]) -> None:
        envelope: Envelope | None = message.get("envelope")
        if envelope is None:
            return

        field = self.config.get("field", "")
        cases = self.config.get("cases", [])
        default_branch = self.config.get("default_branch", "default")
        match_all = bool(self.config.get("match_all", False))

        actual = _get_field(envelope.payload, field)
        matched_branches: list[str] = []

        if actual is not None and isinstance(cases, list):
            for case in cases:
                if not isinstance(case, dict):
                    continue
                op = case.get("op", "eq")
                branch = case.get("branch")
                operator = COMPARISON_OPERATORS.get(op)
                if operator is None or not isinstance(branch, str) or not branch:
                    continue
                try:
                    if operator(actual, case.get("value")):
                        matched_branches.append(branch)
                        if not match_all:
                            break
                except TypeError:
                    _LOGGER.debug(
                        "SwitchNode %s: comparação inválida entre %r e %r",
                        self.id,
                        actual,
                        case.get("value"),
                    )

        if not matched_branches and isinstance(default_branch, str) and default_branch:
            matched_branches.append(default_branch)

        for branch in matched_branches:
            await self.emit(message, branch=branch)

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        return message


class TransformNode(Node):
    """Modifica o payload da mensagem via atribuições literais, '$campo' ou expressões AST."""

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        envelope: Envelope | None = message.get("envelope")

        if not envelope:
            return None

        new_payload = dict(envelope.payload)

        for key, value in self.config.get("set", {}).items():
            if isinstance(value, str) and value.startswith("$"):
                new_payload[key] = _get_field(envelope.payload, value[1:])
            else:
                new_payload[key] = value

        expressions = self.config.get("expressions", {})
        if isinstance(expressions, dict):
            for key, expr in expressions.items():
                try:
                    new_payload[key] = evaluate_expression(expr, new_payload)
                except ExpressionError as exc:
                    _LOGGER.warning(
                        "TransformNode %s: falha ao avaliar expressão '%s': %s",
                        self.id,
                        key,
                        exc,
                    )

        new_envelope = envelope.model_copy(update={"payload": new_payload})

        return {**message, "envelope": new_envelope}


class DebugNode(Node):
    """Loga a mensagem sanitizada e publica Events.Flow.DEBUG no EventBus."""

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        envelope: Envelope | None = message.get("envelope")
        sanitized_json = (
            envelope.model_dump_json(exclude={"token"}) if envelope is not None else str(message)
        )
        _LOGGER.info("[DEBUG %s] %s", self.id, sanitized_json)

        if self.event_bus is not None:
            debug_event: dict[str, Any] = {
                "flow_id": self.flow_id,
                "node_id": self.id,
                "envelope": (
                    envelope.model_dump(mode="json", exclude={"token"})
                    if envelope is not None
                    else None
                ),
                "ts": time(),
            }
            await self.event_bus.publish(Events.Flow.DEBUG, debug_event)

        return message


class ThrottleNode(Node):
    """Controla a taxa de mensagens (leading-edge) por janela de tempo."""

    def __init__(
        self,
        node_id: str,
        config: dict[str, Any],
        registry: DeviceRegistry | None = None,
        event_bus: EventBus | None = None,
        flow_id: str = "default",
        clock: Callable[[], float] = monotonic,
    ) -> None:
        super().__init__(node_id, config, registry, event_bus, flow_id=flow_id)
        self._clock = clock
        self._last_emitted: dict[str, float] = {}

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        envelope: Envelope | None = message.get("envelope")
        if envelope is None:
            return None

        interval = float(self.config.get("interval_seconds", 0))
        if interval <= 0:
            return message

        key = _resolve_rate_key(envelope, self.config.get("key_field"))
        now = self._clock()
        last = self._last_emitted.get(key)

        if last is not None and (now - last) < interval:
            return None

        self._last_emitted[key] = now
        return message


class DebounceNode(Node):
    """Emite apenas a última mensagem após uma janela de silêncio (trailing-edge)."""

    def __init__(
        self,
        node_id: str,
        config: dict[str, Any],
        registry: DeviceRegistry | None = None,
        event_bus: EventBus | None = None,
        flow_id: str = "default",
    ) -> None:
        super().__init__(node_id, config, registry, event_bus, flow_id=flow_id)
        self._pending_tasks: dict[str, asyncio.Task[None]] = {}

    async def receive(self, message: dict[str, Any]) -> None:
        envelope: Envelope | None = message.get("envelope")
        if envelope is None:
            return

        interval = float(self.config.get("interval_seconds", 0))
        if interval <= 0:
            await self.emit(message)
            return

        key = _resolve_rate_key(envelope, self.config.get("key_field"))
        previous = self._pending_tasks.pop(key, None)
        if previous is not None and not previous.done():
            previous.cancel()

        async def _delayed_emit() -> None:
            try:
                await asyncio.sleep(interval)
                await self.emit(message)
            except asyncio.CancelledError:
                raise
            finally:
                current = asyncio.current_task()
                if self._pending_tasks.get(key) is current:
                    self._pending_tasks.pop(key, None)

        self._pending_tasks[key] = asyncio.create_task(
            _delayed_emit(),
            name=f"debounce:{self.flow_id}:{self.id}:{key}",
        )

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        return message

    async def teardown(self) -> None:
        """Cancela e aguarda todas as tasks de debounce pendentes."""
        tasks = list(self._pending_tasks.values())
        self._pending_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class TimerNode(Node):
    """Gera mensagens periódicas no pipeline em um intervalo configurado."""

    def __init__(
        self,
        node_id: str,
        config: dict[str, Any],
        registry: DeviceRegistry | None = None,
        event_bus: EventBus | None = None,
        flow_id: str = "default",
    ) -> None:
        super().__init__(node_id, config, registry, event_bus, flow_id=flow_id)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Inicia a task periódica do timer."""
        interval = float(self.config.get("interval_seconds", 0))
        if interval <= 0:
            _LOGGER.warning("TimerNode %s com interval_seconds inválido (%s)", self.id, interval)
            return
        self._task = asyncio.create_task(
            self._run_loop(interval),
            name=f"timer:{self.flow_id}:{self.id}",
        )

    async def _run_loop(self, interval: float) -> None:
        raw_src = self.config.get("src")
        src = raw_src if isinstance(raw_src, str) and raw_src else f"timer:{self.id}"
        raw_type = self.config.get("type")
        msg_type = raw_type if isinstance(raw_type, str) and raw_type else "timer"
        raw_payload = self.config.get("payload")
        payload_template = dict(raw_payload) if isinstance(raw_payload, dict) else {}

        try:
            while True:
                await asyncio.sleep(interval)
                envelope = Envelope(
                    v=1,
                    src=src,
                    type=msg_type,
                    payload=dict(payload_template),
                )
                try:
                    await self.emit({"envelope": envelope, "device": None})
                except Exception:
                    _LOGGER.exception("Erro ao disparar TimerNode %s", self.id)
        except asyncio.CancelledError:
            _LOGGER.debug("TimerNode %s cancelado.", self.id)
            raise

    async def teardown(self) -> None:
        """Cancela e aguarda o encerramento limpo da task periódica."""
        if self._task is None:
            return
        task = self._task
        self._task = None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        return message


NODE_REGISTRY: dict[str, type[Node]] = {
    "input": InputNode,
    "output": OutputNode,
    "filter": FilterNode,
    "transform": TransformNode,
    "debug": DebugNode,
    "switch": SwitchNode,
    "throttle": ThrottleNode,
    "debounce": DebounceNode,
    "timer": TimerNode,
}
