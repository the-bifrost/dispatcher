"""Logger de Histórico. Escuta eventos validados e persiste no SQLite em lote."""

import asyncio
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import aiosqlite

from ..core.event_bus import EventBus
from ..utils.device import Device
from ..utils.envelope import Envelope
from ..utils.events import Events

_LOGGER = logging.getLogger(__name__)

BATCH_SIZE = 50
FLUSH_INTERVAL = 5  # segundos


class History:
    def __init__(self, db_path: Path, event_bus: EventBus) -> None:
        self.db_path = db_path
        self._queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.event_bus = event_bus

        # Inscreve-se para ouvir apenas mensagens que passaram pela validação do Registry
        self.event_bus.subscribe(Events.Device.VALIDATED, self.save_history)
        _LOGGER.info("HistoryLogger iniciado e monitorando: %s", Events.Device.VALIDATED)

    def start(self) -> None:
        """Inicia a task de escrita em lote no SQLite."""
        self._task = asyncio.create_task(self._writer_loop())

    async def stop(self) -> None:
        """Encerra a task de escrita garantindo o flush dos itens pendentes na fila."""
        if self._task is None or self._task.done():
            self._task = None
            return

        await self._queue.put(None)
        try:
            await self._task
        except asyncio.CancelledError:
            _LOGGER.debug("Task de histórico cancelada durante encerramento.")
        finally:
            self._task = None
            _LOGGER.info("HistoryLogger encerrado.")

    async def save_history(self, data: dict[str, Any]) -> None:
        """Enfileira o payload da mensagem para ser persistido em lote."""
        envelope: Envelope | None = data.get("envelope")
        device: Device | None = data.get("device")

        if not envelope or not device:
            _LOGGER.warning("Dados incompletos para salvar histórico: %s", data)
            return

        await self._queue.put((device.id, json.dumps(envelope.payload)))

    async def _writer_loop(self) -> None:
        """Mantém uma única conexão aberta e persiste registros em lote."""
        async with aiosqlite.connect(self.db_path) as db:
            try:
                while True:
                    batch: list[tuple[str, str]] = []
                    stopping = False

                    try:
                        item = await asyncio.wait_for(self._queue.get(), timeout=FLUSH_INTERVAL)
                    except TimeoutError:
                        continue

                    if item is None:
                        stopping = True
                    else:
                        batch.append(item)

                    while not stopping and len(batch) < BATCH_SIZE:
                        try:
                            next_item = self._queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        if next_item is None:
                            stopping = True
                            break
                        batch.append(next_item)

                    if batch:
                        await self._flush(db, batch)

                    if stopping:
                        await self._drain_queue(db)
                        break
            except asyncio.CancelledError:
                await self._drain_queue(db)
                raise

    async def _drain_queue(self, db: aiosqlite.Connection) -> None:
        """Esvazia registros remanescentes na fila antes de fechar a conexão SQLite."""
        batch: list[tuple[str, str]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if item is None:
                continue
            batch.append(item)
            if len(batch) >= BATCH_SIZE:
                await self._flush(db, batch)
                batch.clear()

        if batch:
            await self._flush(db, batch)

    async def _flush(self, db: aiosqlite.Connection, batch: list[tuple[str, str]]) -> None:
        try:
            await db.executemany(
                "INSERT INTO history (device_id, payload) VALUES (?, ?)",
                batch,
            )
            await db.commit()
            _LOGGER.debug("Histórico persistido: %d registro(s)", len(batch))
        except sqlite3.Error as e:
            _LOGGER.error("Falha ao salvar histórico no banco: %s", e)

    async def get_history(
        self, device_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Consulta registros de histórico persistidos no SQLite."""
        return await self.query_history(self.db_path, device_id=device_id, limit=limit)

    @staticmethod
    async def query_history(
        db_path: Path, device_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Executa a consulta de histórico no banco SQLite informado."""
        query = "SELECT id, device_id, payload, timestamp FROM history"
        params: list[Any] = []

        if device_id is not None:
            query += " WHERE device_id = ?"
            params.append(device_id)

        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)

        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(query, params) as cursor:
                rows = await cursor.fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            item: dict[str, Any] = dict(row)
            raw_payload = item.get("payload")
            if isinstance(raw_payload, str):
                try:
                    item["payload"] = json.loads(raw_payload)
                except json.JSONDecodeError:
                    _LOGGER.warning("Payload JSON inválido no histórico (id=%s)", item.get("id"))
            results.append(item)

        return results
