"""Dispatcher API."""

import asyncio
import hmac
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from importlib.metadata import PackageNotFoundError, version
from typing import Any

import aiosqlite
import uvicorn
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from ..core.device_registry import DeviceRegistry
from ..core.event_bus import EventBus, EventCallback
from ..core.history import History
from ..core.onboarding import DEFAULT_PAIRING_TTL_SECONDS, OnboardingManager
from ..core.state_machine import StateMachine
from ..engine.flow_runner import FlowRunner
from ..engine.schema import FlowValidationError
from ..utils.device import Device
from ..utils.envelope import Envelope
from ..utils.events import Events, ProtocolMessageEvent
from ..utils.token import generate_token

_LOGGER = logging.getLogger(__name__)


def _get_version() -> str:
    try:
        return version("dispatcher")
    except PackageNotFoundError:
        return "0.0.0-dev"


def _extract_bearer_token(authorization: str | None) -> str | None:
    """Extrai o token de um header Authorization: Bearer <token>."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    stripped = token.strip()
    return stripped or None


def _is_valid_api_key(provided: str | None, configured: str | None) -> bool:
    """Valida a API Key em tempo constante; libera acesso quando não configurada."""
    if not configured:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided, configured)


async def verify_api_key(request: Request) -> None:
    """Dependency FastAPI para validar X-API-Key ou Authorization: Bearer."""
    configured: str | None = getattr(request.app.state, "api_key", None)
    if not configured:
        return

    provided = request.headers.get("X-API-Key") or _extract_bearer_token(
        request.headers.get("Authorization")
    )
    if not _is_valid_api_key(provided, configured):
        raise HTTPException(status_code=401, detail="API Key inválida ou ausente")


public_router = APIRouter()
protected_router = APIRouter(dependencies=[Depends(verify_api_key)])


# --- Rotas Públicas ---
@public_router.get("/")
async def root() -> dict[str, str]:
    """Healthcheck público da Bifrost API."""
    return {"status": "online", "system": "Bifrost Dispatcher"}


# --- Rotas Protegidas da API ---
@protected_router.get("/devices")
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


@protected_router.post("/devices", status_code=201)
async def register_new_device(request: Request, device: Device) -> dict[str, Any]:
    """Cadastra um novo dispositivo no banco de dados e retorna o token uma única vez."""
    registry: DeviceRegistry = request.app.state.registry

    if not device.token:
        raw_token = generate_token()
    else:
        raw_token = (
            device.token.decode("utf-8") if isinstance(device.token, bytes) else device.token
        )

    try:
        await registry.add_device(
            device_id=device.id,
            protocol=device.protocol,
            config=device.config,
            token=raw_token,
        )

        _LOGGER.info("Novo dispositivo cadastrado via API: %s", device.id)

        device_data = device.model_dump(mode="json", exclude={"token"})
        return {
            "message": "Dispositivo cadastrado com sucesso",
            "device": device_data,
            "token": raw_token,
        }

    except sqlite3.Error as e:
        _LOGGER.error("Erro ao cadastrar dispositivo via API: %s", e)
        raise HTTPException(status_code=500, detail=f"Erro interno ao salvar: {e!s}") from e


class DeviceUpdate(BaseModel):
    """Campos atualizáveis de um dispositivo via API."""

    protocol: str | None = Field(default=None, min_length=1)
    config: dict[str, Any] | None = None


@protected_router.put("/devices/{device_id}")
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


@protected_router.delete("/devices/{device_id}")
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


@protected_router.get("/history")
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


@protected_router.post("/messages")
async def send_message(envelope: Envelope, request: Request) -> dict[str, Any]:
    """Injeta comandos no barramento."""
    event_bus: EventBus = request.app.state.event_bus

    _LOGGER.info("API recebeu comando para: %s", envelope.dst)
    event: ProtocolMessageEvent = {
        "envelope": envelope,
        "protocol": "api",
        "meta": {"source": "rest"},
    }
    await event_bus.publish(Events.Protocol.RECEIVED, event)
    sanitized = envelope.model_dump(mode="json", exclude={"token"})
    return {"status": "queued", "envelope": sanitized}


# --- Onboarding (Modo Pairing e Pendentes) ---


class PairingToggleRequest(BaseModel):
    """Payload para ativar ou desativar o modo pairing."""

    enabled: bool
    ttl_seconds: int = Field(default=DEFAULT_PAIRING_TTL_SECONDS, ge=10, le=3600)


class ApprovePendingRequest(BaseModel):
    """Sobrescritas opcionais ao aprovar um dispositivo pendente."""

    protocol: str | None = Field(default=None, min_length=1)
    config: dict[str, Any] | None = None


def _validate_protocol_config(protocol: str, config: dict[str, Any]) -> None:
    """Valida campos mínimos de endereçamento exigidos por cada protocolo na aprovação."""
    proto = protocol.lower()

    if proto == "espnow":
        address = config.get("address")
        if not isinstance(address, str) or not address:
            raise HTTPException(
                status_code=400,
                detail="Protocolo 'espnow' exige 'config.address' (string não vazia)",
            )
        return

    if proto == "lora":
        address = config.get("address")
        valid_int = isinstance(address, int) and not isinstance(address, bool)
        valid_str = isinstance(address, str) and bool(address)
        if not (valid_int or valid_str):
            raise HTTPException(
                status_code=400,
                detail="Protocolo 'lora' exige 'config.address' (int ou string não vazia)",
            )
        return

    if proto == "mqtt":
        topic_out = config.get("topic_out")
        if not isinstance(topic_out, str) or not topic_out:
            raise HTTPException(
                status_code=400,
                detail="Protocolo 'mqtt' exige 'config.topic_out' (string não vazia)",
            )


@protected_router.get("/onboarding/pairing")
async def get_pairing_status(request: Request) -> dict[str, Any]:
    """Retorna o estado atual da janela de pairing."""
    onboarding: OnboardingManager = request.app.state.onboarding
    return onboarding.get_pairing_status()


@protected_router.post("/onboarding/pairing")
async def set_pairing_status(payload: PairingToggleRequest, request: Request) -> dict[str, Any]:
    """Ativa (com TTL) ou desativa o modo pairing."""
    onboarding: OnboardingManager = request.app.state.onboarding
    if payload.enabled:
        return onboarding.enable_pairing(payload.ttl_seconds)
    return onboarding.disable_pairing()


@protected_router.get("/onboarding/pending")
async def list_pending_devices(request: Request) -> list[dict[str, Any]]:
    """Lista os dispositivos descobertos que ainda aguardam aprovação."""
    onboarding: OnboardingManager = request.app.state.onboarding
    return [item.model_dump(mode="json") for item in onboarding.list_pending()]


@protected_router.post("/onboarding/pending/{device_id}/approve", status_code=201)
async def approve_pending_device(
    device_id: str,
    request: Request,
    payload: ApprovePendingRequest | None = None,
) -> dict[str, Any]:
    """Aprova um dispositivo pendente, persiste no SQLite e envia provisionamento."""
    onboarding: OnboardingManager = request.app.state.onboarding
    registry: DeviceRegistry = request.app.state.registry
    event_bus: EventBus = request.app.state.event_bus

    pending = onboarding.get_pending(device_id)
    if pending is None:
        raise HTTPException(
            status_code=404,
            detail="Dispositivo pendente não encontrado ou expirado",
        )

    protocol = (
        payload.protocol
        if payload is not None and payload.protocol is not None
        else pending.protocol
    )
    merged_config = dict(pending.suggested_config)
    if payload is not None and payload.config is not None:
        merged_config.update(payload.config)

    if protocol.lower() == "mqtt" and "topic_out" not in merged_config:
        merged_config["topic_out"] = f"bifrost/{device_id}/cmd"

    _validate_protocol_config(protocol, merged_config)

    raw_token = generate_token()
    try:
        await registry.add_device(
            device_id=device_id,
            protocol=protocol,
            config=merged_config,
            token=raw_token,
        )
    except sqlite3.Error as e:
        _LOGGER.error("Erro ao aprovar dispositivo pendente %s: %s", device_id, e)
        raise HTTPException(status_code=500, detail=f"Erro interno ao salvar: {e!s}") from e

    onboarding.pop_pending(device_id)
    saved_device = await registry.get_device(device_id)
    if saved_device is None:
        saved_device = Device(id=device_id, protocol=protocol, config=merged_config)

    provision_envelope = Envelope(
        v=1,
        src="dispatcher",
        dst=device_id,
        type="provision",
        payload={"token": raw_token},
    )
    send_topic = f"{Events.Protocol.SEND_PREFIX}{saved_device.protocol.lower()}"
    await event_bus.publish(send_topic, {"envelope": provision_envelope, "device": saved_device})

    _LOGGER.info("Dispositivo pendente aprovado e provisionado: %s (%s)", device_id, protocol)
    return {
        "message": "Dispositivo aprovado e provisionado",
        "device": saved_device.model_dump(mode="json", exclude={"token"}),
        "token": raw_token,
        "provisioned": True,
    }


@protected_router.delete("/onboarding/pending/{device_id}")
async def delete_pending_device(device_id: str, request: Request) -> dict[str, str]:
    """Remove um dispositivo da lista de pendentes sem aprová-lo."""
    onboarding: OnboardingManager = request.app.state.onboarding
    if not onboarding.remove_pending(device_id):
        raise HTTPException(status_code=404, detail="Dispositivo pendente não encontrado")
    return {"message": "Dispositivo pendente removido", "device_id": device_id}


# --- Estados dos dispositivos ---


@protected_router.get("/states")
async def get_states(request: Request) -> dict[str, dict[str, Any]]:
    """Retorna o último estado conhecido de todos os dispositivos."""
    state_machine: StateMachine = request.app.state.state_machine
    return state_machine.get_all_states()


@protected_router.get("/states/{device_id}")
async def get_device_state(device_id: str, request: Request) -> dict[str, Any]:
    """Retorna o último estado conhecido de um dispositivo."""
    state_machine: StateMachine = request.app.state.state_machine
    state = state_machine.get_state(device_id)

    if state is None:
        raise HTTPException(status_code=404, detail="Estado não encontrado para este dispositivo")

    return state


# --- Automações (Flow Engine) ---


@protected_router.get("/automations")
async def get_automations(request: Request) -> dict[str, Any]:
    """Retorna o flow de automações atualmente carregado."""
    flow_runner: FlowRunner = request.app.state.flow_runner
    return flow_runner.get_flow()


@protected_router.post("/automations")
async def update_automations(flow: dict[str, Any], request: Request) -> dict[str, Any]:
    """Valida, salva um novo documento de automações e recarrega o engine sem reiniciar."""
    flow_runner: FlowRunner = request.app.state.flow_runner

    try:
        await flow_runner.save_and_reload(flow)
    except FlowValidationError as e:
        _LOGGER.warning("Documento de automações rejeitado: %s", e)
        raise HTTPException(status_code=422, detail=str(e)) from e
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


@public_router.websocket("/events")
async def events_endpoint(websocket: WebSocket) -> None:
    """Canal WebSocket de eventos em tempo real com autenticação opcional por API Key."""
    configured_key: str | None = getattr(websocket.app.state, "api_key", None)
    if configured_key:
        provided = (
            websocket.query_params.get("api_key")
            or websocket.headers.get("x-api-key")
            or _extract_bearer_token(websocket.headers.get("authorization"))
        )
        if not _is_valid_api_key(provided, configured_key):
            await websocket.close(code=1008, reason="Unauthorized")
            return

    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


def create_app(cors_origins: list[str] | None = None) -> FastAPI:
    """Cria uma instância FastAPI configurada com CORS e rotas da Bifrost API."""
    origins = list(cors_origins) if cors_origins else ["*"]
    allow_credentials = "*" not in origins

    instance = FastAPI(title="Bifrost API", version=_get_version())
    instance.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    instance.include_router(public_router)
    instance.include_router(protected_router)
    return instance


app = create_app()


def _serialize(data: Any) -> Any:
    """Converte Envelopes/Devices e estruturas aninhadas em JSON sem expor tokens."""
    if isinstance(data, dict):
        return {key: _serialize(value) for key, value in data.items()}

    if isinstance(data, Device | Envelope):
        return data.model_dump(mode="json", exclude={"token"})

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
        onboarding: OnboardingManager | None = None,
        api_key: str | None = None,
        cors_origins: list[str] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self._event_bus = event_bus
        self._api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        self._cors_origins = list(cors_origins) if cors_origins else None
        self._server: uvicorn.Server | None = None
        self._server_task: asyncio.Task[None] | None = None
        self._bridges: list[tuple[str, EventCallback]] = []
        self.app = create_app(cors_origins=self._cors_origins)

        resolved_onboarding = onboarding if onboarding is not None else OnboardingManager()
        for target_app in (self.app, app):
            target_app.state.registry = registry
            target_app.state.state_machine = state_machine
            target_app.state.flow_runner = flow_runner
            target_app.state.event_bus = event_bus
            target_app.state.history = history
            target_app.state.onboarding = resolved_onboarding
            target_app.state.api_key = self._api_key

    async def start(self) -> None:
        """Inicia o servidor de forma assíncrona."""
        if self._api_key is None:
            _LOGGER.warning(
                "BifrostAPI iniciada SEM API Key configurada (modo dev aberto). "
                "Defina api.api_key ou API_KEY em produção."
            )

        if not self._bridges:
            bridge_specs = [
                (Events.Device.VALIDATED, "message"),
                (Events.Device.STATE_CHANGED, "state_changed"),
                (Events.Device.DISCOVERED, "device_discovered"),
                (Events.Device.UNREGISTERED, "device_unregistered"),
                (Events.Device.AUTH_FAILED, "auth_failed"),
                (Events.Flow.DEBUG, "debug"),
            ]
            for event_type, ws_event_name in bridge_specs:
                bridge = make_bridge(ws_event_name)
                self._event_bus.subscribe(event_type, bridge)
                self._bridges.append((event_type, bridge))

        config = uvicorn.Config(app=self.app, host=self.host, port=self.port, log_level="warning")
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
