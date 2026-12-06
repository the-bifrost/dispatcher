"""Testes do Flow Engine v2: schema, ciclos, múltiplos flows, expressões AST e novos nós."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatcher.core.api import make_bridge, manager
from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.engine.expressions import ExpressionError, evaluate_expression, validate_expression
from dispatcher.engine.flow_runner import FlowRunner
from dispatcher.engine.node import Node
from dispatcher.engine.nodes import DebounceNode, SwitchNode, ThrottleNode, TransformNode
from dispatcher.engine.schema import FlowValidationError, normalize_automations
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events, ProtocolMessageEvent


class _CollectorNode(Node):
    """Nó auxiliar em memória para coletar mensagens emitidas nos testes."""

    def __init__(self, node_id: str) -> None:
        super().__init__(node_id, {})
        self.received: list[dict[str, Any]] = []

    async def process(self, message: dict[str, Any]) -> dict[str, Any] | None:
        self.received.append(message)
        return None


def _wrap(envelope: Envelope, protocol: str = "espnow") -> ProtocolMessageEvent:
    return {"envelope": envelope, "protocol": protocol, "meta": {}}


def test_post_automations_invalid_schema_returns_422_without_overwriting_disk(
    api_client: TestClient,
    flow_runner: FlowRunner,
) -> None:
    valid_doc = {
        "flows": [
            {
                "id": "f1",
                "name": "Fluxo Válido",
                "enabled": True,
                "nodes": [{"id": "n1", "type": "input", "config": {"device_id": "s1"}}],
                "wires": [],
            }
        ]
    }
    ok_res = api_client.post("/automations", json=valid_doc)
    assert ok_res.status_code == 200
    before_disk = flow_runner.flows_path.read_text(encoding="utf-8")

    # Tipo de nó desconhecido -> 422 e arquivo em disco permanece intacto
    invalid_res = api_client.post(
        "/automations",
        json={
            "flows": [
                {
                    "id": "f_bad",
                    "name": "Inválido",
                    "nodes": [{"id": "n1", "type": "nao_existe", "config": {}}],
                    "wires": [],
                }
            ]
        },
    )
    assert invalid_res.status_code == 422
    assert flow_runner.flows_path.read_text(encoding="utf-8") == before_disk


def test_schema_detects_cycles_and_supports_legacy_format() -> None:
    # Auto-conexão
    with pytest.raises(FlowValidationError, match="auto-conexão"):
        normalize_automations(
            {
                "flows": [
                    {
                        "id": "self_loop",
                        "name": "Loop",
                        "nodes": [{"id": "a", "type": "debug", "config": {}}],
                        "wires": [{"from": "a", "to": "a"}],
                    }
                ]
            }
        )

    # Ciclo multi-nó (a -> b -> c -> a)
    with pytest.raises(FlowValidationError, match="Ciclo detectado"):
        normalize_automations(
            {
                "flows": [
                    {
                        "id": "cycle",
                        "name": "Ciclo",
                        "nodes": [
                            {"id": "a", "type": "debug", "config": {}},
                            {"id": "b", "type": "debug", "config": {}},
                            {"id": "c", "type": "debug", "config": {}},
                        ],
                        "wires": [
                            {"from": "a", "to": "b"},
                            {"from": "b", "to": "c"},
                            {"from": "c", "to": "a"},
                        ],
                    }
                ]
            }
        )

    # Retrocompatibilidade com {nodes, wires}
    legacy = normalize_automations(
        {
            "nodes": [{"id": "n1", "type": "input", "config": {"device_id": "s1"}}],
            "wires": [],
        }
    )
    assert len(legacy.flows) == 1
    assert legacy.flows[0].id == "default"
    assert legacy.flows[0].enabled is True


async def test_multiple_flows_respect_enabled_flag(
    registry: DeviceRegistry,
    flow_runner: FlowRunner,
    event_bus: EventBus,
) -> None:
    sent: list[str] = []

    async def on_send_mqtt(data: dict[str, Any]) -> None:
        sent.append(data["device"].id)

    event_bus.subscribe(f"{Events.Protocol.SEND_PREFIX}mqtt", on_send_mqtt)

    await registry.add_device("sensor_1", "espnow", {"address": "AA:BB"}, token="t1")
    await registry.add_device("out_enabled", "mqtt", {"topic_out": "a/cmd"}, token="t2")
    await registry.add_device("out_disabled", "mqtt", {"topic_out": "b/cmd"}, token="t3")

    doc = {
        "flows": [
            {
                "id": "flow_on",
                "name": "Ativo",
                "enabled": True,
                "nodes": [
                    {"id": "in1", "type": "input", "config": {"device_id": "sensor_1"}},
                    {"id": "out1", "type": "output", "config": {"device_id": "out_enabled"}},
                ],
                "wires": [{"from": "in1", "to": "out1"}],
            },
            {
                "id": "flow_off",
                "name": "Desativado",
                "enabled": False,
                "nodes": [
                    {"id": "in2", "type": "input", "config": {"device_id": "sensor_1"}},
                    {"id": "out2", "type": "output", "config": {"device_id": "out_disabled"}},
                ],
                "wires": [{"from": "in2", "to": "out2"}],
            },
        ]
    }
    await flow_runner.save_and_reload(doc)

    env = Envelope(v=1, src="sensor_1", token="t1", type="telemetry", payload={"v": 1})
    await event_bus.publish(Events.Protocol.RECEIVED, _wrap(env))
    await event_bus.wait_idle()

    assert sent == ["out_enabled"]


def test_debug_node_publishes_flow_debug_to_ws_without_token(
    api_client: TestClient,
    event_bus: EventBus,
) -> None:
    bridge = make_bridge("debug")
    event_bus.subscribe(Events.Flow.DEBUG, bridge)
    try:
        with api_client.websocket_connect("/events") as ws:
            assert api_client.portal is not None
            api_client.portal.call(
                event_bus.publish,
                Events.Flow.DEBUG,
                {
                    "flow_id": "f1",
                    "node_id": "dbg1",
                    "envelope": Envelope(
                        v=1,
                        src="sensor_1",
                        token="segredo-nao-vaza",
                        type="telemetry",
                        payload={"temp": 25},
                    ),
                    "ts": 1000.0,
                },
            )
            received = ws.receive_json()

        assert received["event"] == "debug"
        assert received["data"]["flow_id"] == "f1"
        assert received["data"]["node_id"] == "dbg1"
        assert "token" not in received["data"]["envelope"]
        assert "segredo-nao-vaza" not in json.dumps(received)
    finally:
        event_bus.unsubscribe(Events.Flow.DEBUG, bridge)
        manager.active_connections.clear()


async def test_switch_node_routes_branches_default_and_match_all() -> None:
    # match_all=False (default): apenas primeira branch compatível ou default
    sw = SwitchNode(
        "sw1",
        {
            "field": "temp",
            "default_branch": "normal",
            "cases": [
                {"op": "gt", "value": 30, "branch": "hot"},
                {"op": "gt", "value": 20, "branch": "warm"},
            ],
        },
    )
    hot = _CollectorNode("hot")
    warm = _CollectorNode("warm")
    normal = _CollectorNode("normal")
    sw.add_output(hot, branch="hot")
    sw.add_output(warm, branch="warm")
    sw.add_output(normal, branch="normal")

    await sw.receive({"envelope": Envelope(src="s1", type="t", payload={"temp": 35})})
    await sw.receive({"envelope": Envelope(src="s1", type="t", payload={"temp": 10})})

    assert len(hot.received) == 1
    assert len(warm.received) == 0
    assert len(normal.received) == 1

    # match_all=True: emite em todas as branches compatíveis
    sw_all = SwitchNode(
        "sw2",
        {
            "field": "temp",
            "match_all": True,
            "cases": [
                {"op": "gt", "value": 30, "branch": "hot"},
                {"op": "gt", "value": 20, "branch": "warm"},
            ],
        },
    )
    hot2 = _CollectorNode("hot2")
    warm2 = _CollectorNode("warm2")
    sw_all.add_output(hot2, branch="hot")
    sw_all.add_output(warm2, branch="warm")

    await sw_all.receive({"envelope": Envelope(src="s1", type="t", payload={"temp": 35})})
    assert len(hot2.received) == 1
    assert len(warm2.received) == 1


async def test_throttle_node_leading_edge_with_injectable_clock() -> None:
    now = 100.0
    throttle = ThrottleNode("th1", {"interval_seconds": 10}, clock=lambda: now)
    out = _CollectorNode("out")
    throttle.add_output(out)

    await throttle.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 1})})
    now = 105.0
    await throttle.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 2})})
    now = 110.0
    await throttle.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 3})})

    assert [m["envelope"].payload["seq"] for m in out.received] == [1, 3]


async def test_debounce_node_trailing_edge_and_teardown() -> None:
    debounce = DebounceNode("db1", {"interval_seconds": 0.03})
    out = _CollectorNode("out")
    debounce.add_output(out)

    # Rajada rápida: apenas a última mensagem deve passar
    await debounce.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 1})})
    await debounce.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 2})})
    await asyncio.sleep(0.06)
    assert [m["envelope"].payload["seq"] for m in out.received] == [2]

    # Teardown cancela mensagem pendente antes da emissão
    await debounce.receive({"envelope": Envelope(src="s1", type="t", payload={"seq": 3})})
    await debounce.teardown()
    await asyncio.sleep(0.05)
    assert [m["envelope"].payload["seq"] for m in out.received] == [2]


async def test_transform_node_safe_ast_expressions_and_injection_blocking() -> None:
    node = TransformNode(
        "tr1",
        {
            "expressions": {
                "temp_f": "round(temp * 1.8 + 32, 1)",
                "alerta": "'alto' if temp >= 30 else 'ok'",
            }
        },
    )
    msg = {"envelope": Envelope(src="s1", type="t", payload={"temp": 30.0})}
    result = await node.process(msg)
    assert result is not None
    assert result["envelope"].payload["temp_f"] == 86.0
    assert result["envelope"].payload["alerta"] == "alto"

    # Bloqueio de injeção, dunders, chamadas não permitidas e expoente gigante
    dangerous_expressions = [
        "__import__('os').system('id')",
        "eval('1+1')",
        "temp.__class__",
        "_secret + 1",
        "open('/etc/passwd')",
        "lambda x: x",
    ]
    for bad_expr in dangerous_expressions:
        with pytest.raises(ExpressionError):
            validate_expression(bad_expr)

    with pytest.raises(ExpressionError, match="limite seguro"):
        evaluate_expression("2 ** 101", {})


async def test_timer_node_emits_periodically_and_stops_cleanly_on_reload_and_stop(
    registry: DeviceRegistry,
    flow_runner: FlowRunner,
    event_bus: EventBus,
) -> None:
    debug_events: list[dict[str, Any]] = []

    async def on_debug(data: dict[str, Any]) -> None:
        debug_events.append(data)

    event_bus.subscribe(Events.Flow.DEBUG, on_debug)

    doc = {
        "flows": [
            {
                "id": "heartbeat",
                "name": "Heartbeat",
                "enabled": True,
                "nodes": [
                    {
                        "id": "t1",
                        "type": "timer",
                        "config": {"interval_seconds": 0.02, "payload": {"ping": True}},
                    },
                    {"id": "d1", "type": "debug", "config": {}},
                ],
                "wires": [{"from": "t1", "to": "d1"}],
            }
        ]
    }
    await flow_runner.save_and_reload(doc)
    await asyncio.sleep(0.055)
    await flow_runner.stop()

    count_after_stop = len(debug_events)
    assert count_after_stop >= 1

    # Após stop(), nenhuma nova emissão deve ocorrer
    await asyncio.sleep(0.05)
    assert len(debug_events) == count_after_stop
