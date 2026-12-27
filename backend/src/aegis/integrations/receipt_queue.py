"""Local fallback for evidence receipts. Only remove a row after a confirmed PostgreSQL commit."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from aegis.integrations.dataset_catalog import digest

log = logging.getLogger(__name__)
Entry = tuple[Any, ...]


class ReceiptQueue:
    def __init__(self, store: Any, directory: Path) -> None:
        self.store = store
        self.path = directory / f"receipts-{digest(getattr(store, 'dsn_target', 'local'))[:24]}.sqlite3"
        self._volatile: dict[str, Entry] = {}
        self._lock = asyncio.Lock()
        self.failures = 0
        self.pending = 0
        self.disk_error = False

    def status(self) -> dict[str, Any]:
        return {"pending": self.pending + len(self._volatile), "failures": self.failures, "disk_error": self.disk_error}

    def _disk(self, *, save: Iterable[Entry] = (), clear: Iterable[str] = ()) -> list[Entry]:
        if not save and not self.path.exists():
            return []
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS pending (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.executemany("INSERT OR IGNORE INTO pending VALUES (?,?)", ((row[-1], json.dumps(row)) for row in save))
            db.executemany("DELETE FROM pending WHERE key=?", ((key,) for key in clear))
            self.pending = db.execute("SELECT count(*) FROM pending").fetchone()[0]
            return [tuple(json.loads(row[0])) for row in db.execute("SELECT payload FROM pending ORDER BY rowid LIMIT 100")]

    async def _commit(self, rows: list[Entry], timeout: float) -> None:
        async with asyncio.timeout(timeout), self.store.acquire() as conn:
            await conn.executemany(
                """INSERT INTO dataset_consumption(dataset_id,version,batch_id,trace_id,stage,agent,outcome,evidence,receipt_key)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(receipt_key) DO NOTHING""",
                rows,
            )

    async def deliver(self, entries: list[Entry], *, ready: bool) -> None:
        rows = [(*entry, digest(entry)) for entry in entries]
        if ready:
            try:
                await self._commit(rows, 0.6)
                return
            except Exception:
                log.warning("数据使用回执暂存，等待重试", exc_info=True)
        self.failures += len(rows)
        self._volatile.update({row[-1]: row for row in rows})
        await self._stage()

    async def _stage(self) -> list[Entry]:
        async with self._lock:
            batch = list(self._volatile.values())
            try:
                waiting = await asyncio.to_thread(self._disk, save=batch)
                for row in batch:
                    self._volatile.pop(row[-1], None)
                self.disk_error = False
                return waiting
            except Exception:
                self.disk_error = True
                log.error("回执暂存文件不可用，待补记录仅保留在内存", exc_info=True)
                return batch

    async def retry(self, *, ready: bool) -> None:
        rows = await self._stage()
        if not rows or not ready:
            return
        try:
            await self._commit(rows, 5)
            async with self._lock:
                for row in rows:
                    self._volatile.pop(row[-1], None)
                await asyncio.to_thread(self._disk, clear=[row[-1] for row in rows])
        except Exception:
            self.failures += len(rows)
            log.warning("数据使用回执补写未完成，将继续重试", exc_info=True)
