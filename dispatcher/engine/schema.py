"""Validação de schema, normalização e detecção de ciclos do Flow Engine."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .expressions import ExpressionError, validate_expression

VALID_NODE_TYPES: frozenset[str] = frozenset(
    {
        "input",
        "output",
        "filter",
        "transform",
        "debug",
        "switch",
        "throttle",
        "debounce",
        "timer",
    }
)

VALID_OPERATORS: frozenset[str] = frozenset({"eq", "neq", "gt", "gte", "lt", "lte"})


class FlowValidationError(ValueError):
    """Erro levantado quando o documento de automações é inválido ou possui ciclos."""


class NodeSchema(BaseModel):
    """Schema validado de um nó dentro de um flow."""

    id: str = Field(min_length=1)
    type: str = Field(min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _validate_node_type(cls, value: str) -> str:
        if value not in VALID_NODE_TYPES:
            raise ValueError(f"Tipo de nó desconhecido: '{value}'")
        return value


class WireSchema(BaseModel):
    """Schema validado de uma conexão entre dois nós."""

    from_node: str = Field(alias="from", min_length=1)
    to: str = Field(min_length=1)
    branch: str | None = None

    model_config = ConfigDict(populate_by_name=True)


class FlowDefinition(BaseModel):
    """Definição de um flow nomeado e habilitável."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    enabled: bool = True
    nodes: list[NodeSchema] = Field(default_factory=list)
    wires: list[WireSchema] = Field(default_factory=list)


class AutomationsDocument(BaseModel):
    """Documento raiz de automações suportando múltiplos flows."""

    flows: list[FlowDefinition] = Field(default_factory=list)


def _validate_positive_interval(node: NodeSchema, flow_id: str) -> None:
    interval = node.config.get("interval_seconds")
    if isinstance(interval, bool) or not isinstance(interval, int | float) or interval <= 0:
        raise FlowValidationError(
            f"Flow '{flow_id}', nó '{node.id}' ({node.type}): "
            "'config.interval_seconds' deve ser um número maior que zero."
        )


def _validate_node_config(node: NodeSchema, flow_id: str) -> None:
    if node.type in ("timer", "throttle", "debounce"):
        _validate_positive_interval(node, flow_id)
        return

    if node.type == "switch":
        field = node.config.get("field")
        if not isinstance(field, str) or not field:
            raise FlowValidationError(
                f"Flow '{flow_id}', nó '{node.id}' (switch): "
                "'config.field' deve ser uma string não vazia."
            )
        cases = node.config.get("cases")
        if not isinstance(cases, list):
            raise FlowValidationError(
                f"Flow '{flow_id}', nó '{node.id}' (switch): 'config.cases' deve ser uma lista."
            )
        for idx, case in enumerate(cases):
            if not isinstance(case, dict):
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (switch): case #{idx} inválido."
                )
            op = case.get("op", "eq")
            branch = case.get("branch")
            if op not in VALID_OPERATORS:
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (switch): operador inválido '{op}'."
                )
            if not isinstance(branch, str) or not branch:
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (switch): "
                    f"case #{idx} exige 'branch' não vazio."
                )
            if "value" not in case:
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (switch): case #{idx} exige 'value'."
                )
        return

    if node.type == "transform":
        expressions = node.config.get("expressions")
        if expressions is None:
            return
        if not isinstance(expressions, dict):
            raise FlowValidationError(
                f"Flow '{flow_id}', nó '{node.id}' (transform): "
                "'config.expressions' deve ser um objeto chave -> expressão."
            )
        for key, expr in expressions.items():
            if not isinstance(key, str) or not key:
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (transform): chave de expressão inválida."
                )
            try:
                validate_expression(expr)
            except ExpressionError as exc:
                raise FlowValidationError(
                    f"Flow '{flow_id}', nó '{node.id}' (transform), campo '{key}': {exc}"
                ) from exc


def _detect_cycles(flow: FlowDefinition) -> None:
    """Detecta ciclos em um flow usando busca em profundidade (DFS) de 3 cores."""
    adjacency: dict[str, list[str]] = {node.id: [] for node in flow.nodes}
    for wire in flow.wires:
        adjacency[wire.from_node].append(wire.to)

    # 0 = não visitado (branco), 1 = em processamento (cinza), 2 = concluído (preto)
    color: dict[str, int] = {node.id: 0 for node in flow.nodes}
    stack: list[str] = []

    def dfs(node_id: str) -> None:
        color[node_id] = 1
        stack.append(node_id)
        for neighbor in adjacency[node_id]:
            state = color[neighbor]
            if state == 1:
                cycle_start = stack.index(neighbor)
                cycle_path = " -> ".join([*stack[cycle_start:], neighbor])
                raise FlowValidationError(f"Ciclo detectado no flow '{flow.id}': {cycle_path}")
            if state == 0:
                dfs(neighbor)
        stack.pop()
        color[node_id] = 2

    for node in flow.nodes:
        if color[node.id] == 0:
            dfs(node.id)


def _validate_flow_semantics(flow: FlowDefinition) -> None:
    node_ids: set[str] = set()
    for node in flow.nodes:
        if node.id in node_ids:
            raise FlowValidationError(f"Flow '{flow.id}' possui nó duplicado: '{node.id}'")
        node_ids.add(node.id)
        _validate_node_config(node, flow.id)

    for wire in flow.wires:
        if wire.from_node not in node_ids:
            raise FlowValidationError(
                f"Flow '{flow.id}': wire referencia origem inexistente '{wire.from_node}'"
            )
        if wire.to not in node_ids:
            raise FlowValidationError(
                f"Flow '{flow.id}': wire referencia destino inexistente '{wire.to}'"
            )
        if wire.from_node == wire.to:
            raise FlowValidationError(
                f"Flow '{flow.id}': auto-conexão (ciclo) não permitida no nó '{wire.from_node}'"
            )

    _detect_cycles(flow)


def normalize_automations(raw: dict[str, Any]) -> AutomationsDocument:
    """Valida e normaliza documentos de automações (formato v2 ou legado {nodes, wires})."""
    if not isinstance(raw, dict):
        raise FlowValidationError("Documento de automações deve ser um objeto JSON.")

    if "flows" in raw:
        payload: dict[str, Any] = raw
    elif "nodes" in raw or "wires" in raw or not raw:
        payload = {
            "flows": [
                {
                    "id": "default",
                    "name": "Default",
                    "enabled": True,
                    "nodes": raw.get("nodes", []),
                    "wires": raw.get("wires", []),
                }
            ]
        }
    else:
        raise FlowValidationError(
            "Documento de automações deve conter 'flows' ou o formato legado 'nodes'/'wires'."
        )

    try:
        document = AutomationsDocument.model_validate(payload)
    except ValidationError as exc:
        raise FlowValidationError(f"Schema de automações inválido: {exc}") from exc

    seen_flow_ids: set[str] = set()
    for flow in document.flows:
        if flow.id in seen_flow_ids:
            raise FlowValidationError(f"ID de flow duplicado: '{flow.id}'")
        seen_flow_ids.add(flow.id)
        _validate_flow_semantics(flow)

    return document
