"""Testes do Flow Engine (FlowRunner e nós)."""

from typing import Any

from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.engine.flow_runner import FlowRunner
from dispatcher.utils.envelope import Envelope
from dispatcher.utils.events import Events, ProtocolMessageEvent


def _wrap(envelope: Envelope, protocol: str = "espnow") -> ProtocolMessageEvent:
    return {"envelope": envelope, "protocol": protocol, "meta": {}}


async def test_flow_pipeline_routes_filtered_and_transformed_message(
    registry: DeviceRegistry, flow_runner: FlowRunner, event_bus: EventBus
) -> None:
    sent: list[dict[str, Any]] = []

    async def on_send_mqtt(data: dict[str, Any]) -> None:
        sent.append(data)

    event_bus.subscribe(f"{Events.Protocol.SEND_PREFIX}mqtt", on_send_mqtt)

    await registry.add_device("sensor_cozinha", "espnow", {"address": "11:22"}, token="tok-src")
    await registry.add_device("ac_sala", "mqtt", {"topic_out": "ac/cmd"}, token="tok-dst")

    flow = {
        "nodes": [
            {"id": "n1", "type": "input", "config": {"device_id": "sensor_cozinha"}},
            {
                "id": "n2",
                "type": "filter",
                "config": {"field": "sensor.temp", "op": "gt", "value": 30},
            },
            {
                "id": "n3",
                "type": "transform",
                "config": {"set": {"power": "on", "measured": "$sensor.temp"}},
            },
            {"id": "n4", "type": "debug", "config": {}},
            {"id": "n5", "type": "output", "config": {"device_id": "ac_sala"}},
        ],
        "wires": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n3", "to": "n4"},
            {"from": "n4", "to": "n5"},
        ],
    }
    await flow_runner.save_and_reload(flow)

    # Abaixo do limite: não deve disparar saída
    cold = Envelope(
        v=1,
        src="sensor_cozinha",
        token="tok-src",
        type="telemetry",
        payload={"sensor": {"temp": 24}},
    )
    await event_bus.publish(Events.Protocol.RECEIVED, _wrap(cold))
    await event_bus.wait_idle()
    assert sent == []

    # Acima do limite: deve transformar e publicar para protocol.send_to.mqtt
    hot = Envelope(
        v=1,
        src="sensor_cozinha",
        token="tok-src",
        type="telemetry",
        payload={"sensor": {"temp": 33}},
    )
    await event_bus.publish(Events.Protocol.RECEIVED, _wrap(hot))
    await event_bus.wait_idle()

    assert len(sent) == 1
    assert sent[0]["device"].id == "ac_sala"
    assert sent[0]["envelope"].token is None
    assert sent[0]["envelope"].payload["power"] == "on"
    assert sent[0]["envelope"].payload["measured"] == 33


async def test_flow_reload_unsubscribes_previous_input_nodes(
    registry: DeviceRegistry, flow_runner: FlowRunner, event_bus: EventBus
) -> None:
    sent: list[dict[str, Any]] = []

    async def on_send_mqtt(data: dict[str, Any]) -> None:
        sent.append(data)

    event_bus.subscribe(f"{Events.Protocol.SEND_PREFIX}mqtt", on_send_mqtt)

    await registry.add_device("sensor_a", "espnow", {}, token="tok-a")
    await registry.add_device("atuador_b", "mqtt", {"topic_out": "b/cmd"}, token="tok-b")

    flow = {
        "nodes": [
            {"id": "n1", "type": "input", "config": {"device_id": "sensor_a"}},
            {"id": "n2", "type": "output", "config": {"device_id": "atuador_b"}},
        ],
        "wires": [{"from": "n1", "to": "n2"}],
    }

    # Recarrega duas vezes para garantir que não há duplicação de callbacks
    await flow_runner.save_and_reload(flow)
    await flow_runner.save_and_reload(flow)

    env = Envelope(v=1, src="sensor_a", token="tok-a", type="ping", payload={})
    await event_bus.publish(Events.Protocol.RECEIVED, _wrap(env))
    await event_bus.wait_idle()

    assert len(sent) == 1
