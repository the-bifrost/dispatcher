"""Start Async Bifrost."""

import asyncio
import contextlib
import importlib
import inspect
import logging
import pkgutil
import signal
from importlib.resources import files
from pathlib import Path
from typing import Any

import aiosqlite

from . import protocols
from .core.api import BifrostAPI
from .core.device_registry import DeviceRegistry
from .core.event_bus import EventBus
from .core.history import History
from .core.onboarding import OnboardingManager
from .core.state_machine import StateMachine
from .engine.flow_runner import FlowRunner
from .settings import Settings

_LOGGER = logging.getLogger(__name__)


async def initialize_db(db_path: Path) -> None:
    """Inicializa o banco de dados."""
    try:
        schema_sql = files("dispatcher.core.sql").joinpath("schema.sql").read_text(encoding="utf-8")

        async with aiosqlite.connect(db_path) as db:
            await db.executescript(schema_sql)
            await db.commit()
            _LOGGER.info("Banco de dados iniciado: %s", db_path)
    except Exception:
        _LOGGER.exception("Erro fatal ao inicializar banco de dados: %s", db_path)


async def discover_protocols(
    config_dir: Path, settings: Settings, event_bus: EventBus
) -> list[asyncio.Task[Any]]:
    """Descobre e importa todos os protocolos, só faz setup dos que estão configurados."""
    _LOGGER.debug("Descobrindo Protocolos...")
    protocol_tasks: list[asyncio.Task[Any]] = []

    for _loader, module_name, _is_pkg in pkgutil.iter_modules(protocols.__path__):
        _LOGGER.debug("Descoberto módulo %s", module_name)

        try:
            module = importlib.import_module(f"{protocols.__name__}.{module_name}")
        except ModuleNotFoundError as e:
            if e.name == module_name or e.name == f"{protocols.__name__}.{module_name}":
                _LOGGER.warning("Erro de caminho> Não conseguiu achar o arquivo %s.", module_name)
            else:
                _LOGGER.error(
                    "ERRO INTERNO em %s: O módulo existe, mas falhou ao carregar: %s",
                    module_name,
                    e.name,
                )
            continue

        # Só prossegue se tiver uma função setup protocol
        if hasattr(module, "setup_protocol"):
            _LOGGER.debug("O módulo %s tem uma função de setup", module_name)
            conf = getattr(settings, module_name, None)

            if conf:
                _LOGGER.info(
                    "Existe uma configuração para o módulo %s, iniciando uma task assíncrona",
                    module_name,
                )
                task: asyncio.Task[Any] = asyncio.create_task(
                    module.setup_protocol(config_dir, conf, event_bus),
                    name=f"protocol:{module_name}",
                )
                protocol_tasks.append(task)
        else:
            _LOGGER.debug("Módulo %s não tem uma função de setup!", module_name)

    _LOGGER.info("Finalizou inicialização dos protocolos!")
    return protocol_tasks


async def _close_protocol_handle(handle: Any) -> list[asyncio.Task[Any]]:
    """Encerra um recurso retornado por setup_protocol (task, protocolo ou transporte)."""
    if handle is None:
        return []

    if isinstance(handle, asyncio.Task):
        if not handle.done():
            handle.cancel()
        return [handle]

    for method_name in ("stop", "close"):
        method = getattr(handle, method_name, None)
        if callable(method):
            try:
                outcome = method()
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception:
                _LOGGER.exception("Erro ao encerrar protocolo via %s()", method_name)
            return []

    transport = getattr(handle, "transport", None)
    if transport is not None and callable(getattr(transport, "close", None)):
        try:
            transport.close()
        except Exception:
            _LOGGER.exception("Erro ao fechar transporte de protocolo.")

    return []


async def _shutdown_protocols(protocol_tasks: list[asyncio.Task[Any]]) -> None:
    """Cancela tasks de protocolos ativas e fecha recursos retornados no setup."""
    pending_tasks: list[asyncio.Task[Any]] = []

    for task in protocol_tasks:
        if not task.done():
            task.cancel()
            pending_tasks.append(task)
            continue

        if task.cancelled():
            continue

        exc = task.exception()
        if exc is not None:
            _LOGGER.warning("Task de protocolo %s já havia falhado: %s", task.get_name(), exc)
            continue

        extra_tasks = await _close_protocol_handle(task.result())
        pending_tasks.extend(extra_tasks)

    if pending_tasks:
        results = await asyncio.gather(*pending_tasks, return_exceptions=True)
        for task, result in zip(pending_tasks, results, strict=False):
            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                _LOGGER.warning(
                    "Erro ao encerrar task de protocolo %s: %s", task.get_name(), result
                )


async def start(config_dir: Path, data_dir: Path, settings: Settings) -> None:
    """Inicializa todos os componentes da Bifrost e aguarda sinal de encerramento."""
    _LOGGER.info("Inicializando a Bifrost")

    db_path = data_dir / settings.registry_db_path

    # Inicializa o barramento de eventos
    event_bus = EventBus()

    # Inicializa o banco de dados SQLite
    await initialize_db(db_path=db_path)

    # Inicializa o gerenciador de onboarding e o registro de dispositivos
    onboarding = OnboardingManager()
    registry = DeviceRegistry(db_path, event_bus, onboarding=onboarding)

    # Inicializa a state machine e restaura o último estado conhecido de cada dispositivo
    state_machine = StateMachine(db_path, event_bus)
    await state_machine.restore()

    # Inicia o Flow Engine com as automações definidas em automations.json
    flow_runner = FlowRunner(config_dir / settings.automations_path, registry, event_bus)
    await flow_runner.start()

    # Inicia o histórico via SQLite
    history = History(db_path, event_bus)
    history.start()

    # Inicia a API
    api = BifrostAPI(
        host=settings.api.get("host", "0.0.0.0"),
        port=settings.api.get("port", 8000),
        registry=registry,
        state_machine=state_machine,
        flow_runner=flow_runner,
        event_bus=event_bus,
        history=history,
        onboarding=onboarding,
        api_key=settings.get_api_key(),
        cors_origins=settings.get_cors_origins(),
    )
    await api.start()

    # Faz a descoberta, configuração e inicialização dos protocolos
    protocol_tasks = await discover_protocols(config_dir, settings, event_bus)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_shutdown(sig_name: str) -> None:
        if not stop_event.is_set():
            _LOGGER.info("Sinal %s recebido. Iniciando shutdown gracioso...", sig_name)
            stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_shutdown, sig.name)
        except NotImplementedError:
            _LOGGER.debug("add_signal_handler não suportado para %s neste ambiente.", sig.name)

    _LOGGER.info("Bifrost Iniciada!")
    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        _LOGGER.info("Execução cancelada. Iniciando shutdown gracioso...")
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.remove_signal_handler(sig)

        _LOGGER.info("Encerrando protocolos...")
        await _shutdown_protocols(protocol_tasks)

        _LOGGER.info("Encerrando FlowRunner...")
        await flow_runner.stop()

        _LOGGER.info("Encerrando API...")
        await api.stop()

        _LOGGER.info("Encerrando History...")
        await history.stop()

        _LOGGER.info("Shutdown gracioso concluído.")
