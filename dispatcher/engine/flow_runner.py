"""Flow Runner. Lê automations.json, valida flows, instancia nós e executa pipelines."""

import json
import logging
from pathlib import Path
from typing import Any

from ..core.device_registry import DeviceRegistry
from ..core.event_bus import EventBus
from ..utils.events import Events
from .node import Node
from .nodes import NODE_REGISTRY, InputNode
from .schema import AutomationsDocument, FlowValidationError, normalize_automations

_LOGGER = logging.getLogger(__name__)


class FlowRunner:
    """Orquestrador de flows de automação com hot-reload e validação de schema/ciclos."""

    def __init__(self, flows_path: Path, registry: DeviceRegistry, event_bus: EventBus) -> None:
        self.flows_path = flows_path
        self.registry = registry
        self._nodes: dict[str, Node] = {}
        self._input_nodes: list[InputNode] = []
        self.event_bus = event_bus

    async def start(self) -> None:
        """Carrega o automations.json e conecta os nós pela primeira vez."""
        await self.reload()

    async def stop(self) -> None:
        """Encerra todos os nós ativos (timers, debounces e inscrições) no shutdown."""
        await self._teardown()
        _LOGGER.info("FlowRunner encerrado.")

    async def reload(self) -> None:
        """Recarrega os flows a partir do disco, substituindo os anteriores sem derrubar a API."""
        await self._teardown()

        if not self.flows_path.exists():
            _LOGGER.warning("Arquivo de automações não encontrado: %s", self.flows_path)
            return

        try:
            raw_data = json.loads(self.flows_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            _LOGGER.error("automations.json inválido: %s", e)
            return

        try:
            document = normalize_automations(raw_data)
        except FlowValidationError as e:
            _LOGGER.error("automations.json rejeitado na validação: %s", e)
            return

        await self._build(document)
        enabled_flows = sum(1 for flow in document.flows if flow.enabled)
        _LOGGER.info(
            "Flows recarregados: %d ativo(s) de %d, %d nó(s)",
            enabled_flows,
            len(document.flows),
            len(self._nodes),
        )

    async def _teardown(self) -> None:
        """Desinscreve InputNodes e encerra tasks internas de todos os nós ativos."""
        for input_node in self._input_nodes:
            self.event_bus.unsubscribe(Events.Device.VALIDATED, input_node.on_event)

        for node in self._nodes.values():
            await node.teardown()

        self._nodes = {}
        self._input_nodes = []

    async def _build(self, document: AutomationsDocument) -> None:
        for flow in document.flows:
            if not flow.enabled:
                _LOGGER.debug("Flow '%s' (%s) desabilitado; ignorando.", flow.id, flow.name)
                continue

            flow_nodes: dict[str, Node] = {}
            for node_cfg in flow.nodes:
                node_class = NODE_REGISTRY.get(node_cfg.type)
                if node_class is None:
                    _LOGGER.warning(
                        "Tipo de nó desconhecido no flow '%s': %s (id=%s)",
                        flow.id,
                        node_cfg.type,
                        node_cfg.id,
                    )
                    continue

                instance = node_class(
                    node_cfg.id,
                    node_cfg.config,
                    self.registry,
                    self.event_bus,
                    flow_id=flow.id,
                )
                flow_nodes[node_cfg.id] = instance
                self._nodes[f"{flow.id}:{node_cfg.id}"] = instance

            for wire in flow.wires:
                source = flow_nodes.get(wire.from_node)
                target = flow_nodes.get(wire.to)
                if source is None or target is None:
                    _LOGGER.warning("Conexão inválida no flow '%s': %s", flow.id, wire)
                    continue
                source.add_output(target, branch=wire.branch)

            for node in flow_nodes.values():
                if isinstance(node, InputNode):
                    self.event_bus.subscribe(Events.Device.VALIDATED, node.on_event)
                    self._input_nodes.append(node)
                await node.start()

    async def save_and_reload(self, data: dict[str, Any]) -> None:
        """Valida o documento, salva no disco somente se válido e recarrega o runner."""
        normalize_automations(data)
        self.flows_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        await self.reload()

    def get_flow(self) -> dict[str, Any]:
        """Retorna o conteúdo atual de automations.json."""
        if not self.flows_path.exists():
            return {"flows": []}

        loaded: dict[str, Any] = json.loads(self.flows_path.read_text(encoding="utf-8"))
        return loaded
