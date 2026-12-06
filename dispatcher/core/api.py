"""Dispatcher API."""

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from importlib.metadata import PackageNotFoundError, version
from typing import Any

import aiosqlite
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from ..core.device_registry import DeviceRegistry
from ..core.event_bus import EventBus, EventCallback
from ..core.history import History
from ..core.state_machine import StateMachine
from ..engine.flow_runner import FlowRunner
from ..utils.device import Device
from ..utils.envelope import Envelope
from ..utils.events import Events
from ..utils.token import generate_token

_LOGGER = logging.getLogger(__name__)


def _get_version() -> str:
    try:
        return version("dispatcher")
    except PackageNotFoundError:
        return "0.0.0-dev"


app = FastAPI(title="Bifrost API", version=_get_version())

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- Rotas da API ---
@app.get("/")
async def root() -> dict[str, str]:
    return {"status": "online", "system": "Bifrost Dispatcher"}


@app.get("/devices")
async def get_devices(request: Request) -> list[dict[str, Any]]:
    """Lista dispositivos usando a instância do registry injetada no app.state."""
    registry: DeviceRegistry = request.app.state.registry

    try:
        async with aiosqlite.connect(registry.db_path) as db:
            db.row_factory = aiosqlite.Row

            async with db.execute("SELECT * FROM devices") as cursor:
                rows = await cursor.fetchall()

                results: list[dict[str, Any]] = []

                for row in rows:
                    item: dict[str, Any] = dict(row)

                    if item.get("config"):
                        try:
                            item["config"] = json.loads(item["config"])
                        except json.JSONDecodeError:
                            _LOGGER.warning("Configuração JSON inválida ignorada")

                    item.pop("token", None)
                    results.append(item)
                return results
    except sqlite3.Error as e:
        _LOGGER.error("Erro ao ler banco de dados na api: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/devices", status_code=201)
async def register_new_device(request: Request, device: Device) -> dict[str, Any]:
    """Cadastra um novo dispositivo no banco de dados."""
    registry: DeviceRegistry = request.app.state.registry

    if not device.token:
        device.token = generate_token()

    token_str = device.token.decode("utf-8") if isinstance(device.token, bytes) else device.token

    try:
        await registry.add_device(
            device_id=device.id,
            protocol=device.protocol,
            config=device.config,
            token=token_str,
        )

        _LOGGER.info("Novo dispositivo cadastrado via API: %s", device.id)

        return {"message": "Dispositivo cadastrado com sucesso", "device": device}

    except sqlite3.Error as e:
        _LOGGER.error("Erro ao cadastrar dispositivo via API: %s", e)
        raise HTTPException(status_code=500, detail=f"Erro interno ao salvar: {e!s}") from e


class DeviceUpdate(BaseModel):
    """Campos atualizáveis de um dispositivo via API."""

    protocol: str | None = Field(default=None, min_length=1)
    config: dict[str, Any] | None = None


@app.put("/devices/{device_id}")
async def update_device(device_id: str, payload: DeviceUpdate, request: Request) -> dict[str, Any]:
    """Atualiza protocolo e/ou configuração de um dispositivo existente."""
    if payload.protocol is None and payload.config is None:
        raise HTTPException(
            status_code=400,
            detail="Informe ao menos 'protocol' ou 'config' para atualizar",
        )

    registry: DeviceRegistry = request.app.state.registry

    try:
        updated = await registry.update_device(
            device_id=device_id,
            protocol=payload.protocol,
            config=payload.config,
        )
    except sqlite3.Error as e:
        _LOGGER.error("Erro ao atualizar dispositivo %s via API: %s", device_id, e)
        raise HTTPException(status_code=500, detail=f"Erro interno ao atualizar: {e!s}") from e

    if updated is None:
        raise HTTPException(status_code=404, detail="Dispositivo não encontrado")

    device_data = updated.model_dump(mode="json", exclude={"token"})
    return {"message": "Dispositivo atualizado com sucesso", "device": device_data}


@app.delete("/devices/{device_id}")
async def delete_device(device_id: str, request: Request) -> dict[str, str]:
    """Remove um dispositivo cadastrado do banco de dados."""
    registry: DeviceRegistry = request.app.state.registry
    state_machine: StateMachine = request.app.state.state_machine

    try:
        deleted = await registry.delete_device(device_id)
    except sqlite3.Error as e:
        _LOGGER.error("Erro ao remover dispositivo %s via API: %s", device_id, e)
        raise HTTPException(status_code=500, detail=f"Erro interno ao remover: {e!s}") from e

    if not deleted:
        raise HTTPException(status_code=404, detail="Dispositivo não encontrado")

    state_machine.remove_state(device_id)
    return {"message": "Dispositivo removido com sucesso", "device_id": device_id}


@app.get("/history")
async def get_history(
    request: Request,
    device_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
) -> list[dict[str, Any]]:
    """Retorna registros de histórico com filtro opcional por device_id e limite."""
    history: History | None = getattr(request.app.state, "history", None)

    try:
        if history is not None:
            return await history.get_history(device_id=device_id, limit=limit)

        registry: DeviceRegistry = request.app.state.registry
        return await History.query_history(registry.db_path, device_id=device_id, limit=limit)
    except sqlite3.Error as e:
        _LOGGER.error("Erro ao consultar histórico na API: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/messages")
async def send_message(envelope: Envelope, request: Request) -> dict[str, Any]:
    """Injeta comandos no barramento."""
    event_bus: EventBus = request.app.state.event_bus

    _LOGGER.info("API recebeu comando para: %s", envelope.dst)
    await event_bus.publish(Events.Protocol.RECEIVED, envelope)
    return {"status": "queued", "envelope": envelope}


# --- Estados dos dispositivos ---


@app.get("/states")
async def get_states(request: Request) -> dict[str, dict[str, Any]]:
    """Retorna o último estado conhecido de todos os dispositivos."""
    state_machine: StateMachine = request.app.state.state_machine
    return state_machine.get_all_states()


@app.get("/states/{device_id}")
async def get_device_state(device_id: str, request: Request) -> dict[str, Any]:
    """Retorna o último estado conhecido de um dispositivo."""
    state_machine: StateMachine = request.app.state.state_machine
    state = state_machine.get_state(device_id)

    if state is None:
        raise HTTPException(status_code=404, detail="Estado não encontrado para este dispositivo")

    return state


# --- Automações (Flow Engine) ---


@app.get("/automations")
async def get_automations(request: Request) -> dict[str, Any]:
    """Retorna o flow de automações atualmente carregado."""
    flow_runner: FlowRunner = request.app.state.flow_runner
    return flow_runner.get_flow()


@app.post("/automations")
async def update_automations(flow: dict[str, Any], request: Request) -> dict[str, Any]:
    """Salva um novo flow de automações e recarrega o engine sem reiniciar a Bifrost."""
    flow_runner: FlowRunner = request.app.state.flow_runner

    try:
        await flow_runner.save_and_reload(flow)
    except (OSError, ValueError) as e:
        _LOGGER.error("Erro ao salvar automações: %s", e)
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {"message": "Automações atualizadas e recarregadas", "flow": flow}


# --- Websocket e Bridge ---
class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: str) -> None:
        for connection in list(self.active_connections):
            try:
                await connection.send_text(message)
            except (RuntimeError, WebSocketDisconnect) as e:
                _LOGGER.warning(
                    "Falha ao enviar mensagem WebSocket. Conexão possivelmente encerrada: %s",
                    e,
                )
                self.disconnect(connection)

    async def close_all(self) -> None:
        """Fecha todas as conexões WebSocket ativas durante o shutdown."""
        for connection in list(self.active_connections):
            try:
                await connection.close()
            except (RuntimeError, WebSocketDisconnect):
                pass
            finally:
                self.disconnect(connection)


manager = ConnectionManager()


@app.websocket("/events")
async def events_endpoint(websocket: WebSocket) -> None:
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


def _serialize(data: Any) -> Any:
    """Converte Envelopes/Devices e estruturas aninhadas em algo JSON-serializável."""
    if isinstance(data, dict):
        return {key: _serialize(value) for key, value in data.items()}

    if hasattr(data, "model_dump"):
        return data.model_dump(mode="json")

    return data


def make_bridge(event_name: str) -> Callable[[Any], Awaitable[None]]:
    """Cria um callback que repassa eventos do EventBus para o WebSocket com um schema tipado."""

    async def bridge(data: Any) -> None:
        try:
            message = json.dumps({"event": event_name, "data": _serialize(data)}, default=str)
            await manager.broadcast(message)
        except Exception:
            _LOGGER.exception("Erro interno no bridge WebSocket (%s)", event_name)

    bridge.__name__ = f"bridge_{event_name}"
    return bridge


class _ManagedUvicornServer(uvicorn.Server):
    """Servidor Uvicorn com captura de sinais delegada ao coordenador de shutdown."""

    def install_signal_handlers(self) -> None:
        """Desabilita handlers próprios para evitar conflito com start.py."""


# --- Classe e Inicialização ---
class BifrostAPI:
    def __init__(
        self,
        host: str,
        port: int,
        registry: DeviceRegistry,
        state_machine: StateMachine,
        flow_runner: FlowRunner,
        event_bus: EventBus,
        history: History | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self._event_bus = event_bus
        self._server: uvicorn.Server | None = None
        self._server_task: asyncio.Task[None] | None = None
        self._bridges: list[tuple[str, EventCallback]] = []
        app.state.registry = registry
        app.state.state_machine = state_machine
        app.state.flow_runner = flow_runner
        app.state.event_bus = event_bus
        app.state.history = history

    async def start(self) -> None:
        """Inicia o servidor de forma assíncrona."""
        if not self._bridges:
            bridge_specs = [
                (Events.Device.VALIDATED, "message"),
                (Events.Device.UNKNOWN, "unknown"),
                (Events.Device.STATE_CHANGED, "state_changed"),
            ]
            for event_type, ws_event_name in bridge_specs:
                bridge = make_bridge(ws_event_name)
                self._event_bus.subscribe(event_type, bridge)
                self._bridges.append((event_type, bridge))

        config = uvicorn.Config(app=app, host=self.host, port=self.port, log_level="warning")
        server = _ManagedUvicornServer(config)
        self._server = server

        _LOGGER.info("Core API iniciada em http://%s:%s", self.host, self.port)
        self._server_task = asyncio.create_task(server.serve())

    async def stop(self) -> None:
        """Encerra conexões WebSocket ativas e finaliza o servidor Uvicorn de forma limpa."""
        for event_type, bridge in self._bridges:
            self._event_bus.unsubscribe(event_type, bridge)
        self._bridges.clear()

        await manager.close_all()

        if self._server is not None:
            self._server.should_exit = True

        if self._server_task is not None:
            try:
                await self._server_task
            except asyncio.CancelledError:
                _LOGGER.debug("Task do servidor Uvicorn cancelada durante encerramento.")
            finally:
                self._server_task = None

        self._server = None
        _LOGGER.info("Core API encerrada.")
