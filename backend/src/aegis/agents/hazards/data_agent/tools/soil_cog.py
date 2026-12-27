"""OpenLandMap 的目录和 COG 分段读取。只缓存原始数据，始终按所选坐标重新取像元。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from weakref import WeakValueDictionary

import httpx

from .satellite_cog import CogError, range_size

log = logging.getLogger(__name__)
_CHUNK = 96 * 1024
_CACHE_BYTES = 256 * 1024 * 1024
_TTL = 86400
_DOWNLOADS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="soil-range")
_GUARD = Lock()
_LOCKS: WeakValueDictionary[str, Lock] = WeakValueDictionary()
_HTTP: httpx.Client | None = None


class VersionChanged(CogError):
    """同一读取过程遇到了不同的原件版本，需要从头部重新定位。"""


def source_lock(url: str) -> Lock:
    """合并同一原件的并发冷读，后续调用直接使用已校验的分段。"""
    with _GUARD:
        return _LOCKS.setdefault(url, Lock())


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise CogError("土壤读取超出总时限")
    return seconds


@contextmanager
def locked_source(url: str, deadline: float):
    lock = source_lock(url)
    start = time.monotonic()
    if not lock.acquire(timeout=remaining(deadline)):
        raise CogError("等待同一土壤原件超时")
    try:
        yield (time.monotonic() - start) * 1000
    finally:
        lock.release()


def _client() -> httpx.Client:
    global _HTTP
    with _GUARD:
        if _HTTP is None:
            _HTTP = httpx.Client(
                follow_redirects=True,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=8, keepalive_expiry=30),
            )
        return _HTTP


@dataclass(frozen=True)
class _Entry:
    key: str
    payload: bytes
    etag: str
    fetched: float


def _connect(deadline: float) -> sqlite3.Connection:
    root = Path(os.getenv("AEGIS_SOIL_CACHE_DIR") or "data/cache/soil")
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "ranges.sqlite3", timeout=min(2.0, remaining(deadline)))
    db.execute("CREATE TABLE IF NOT EXISTS ranges (key TEXT PRIMARY KEY, payload BLOB NOT NULL, etag TEXT, fetched REAL, digest BLOB)")
    return db


def _lookup(key: str, deadline: float) -> _Entry | None:
    try:
        with closing(_connect(deadline)) as db:
            row = db.execute("SELECT payload,etag,fetched,digest FROM ranges WHERE key=?", (key,)).fetchone()
        if row and 0 <= time.time() - row[2] < _TTL and hashlib.sha256(row[0]).digest() == row[3]:
            return _Entry(key, *row[:3])
    except (OSError, sqlite3.Error) as exc:
        log.warning("土壤缓存不可读，改为在线读取 %s", exc)
    return None


def _save(entries: list[_Entry], deadline: float) -> None:
    if not entries:
        return
    try:
        with closing(_connect(deadline)) as db, db:
            db.execute("DELETE FROM ranges WHERE fetched <= ?", (time.time() - _TTL,))
            db.executemany(
                "INSERT OR REPLACE INTO ranges VALUES (?, ?, ?, ?, ?)",
                [(e.key, e.payload, e.etag, e.fetched, hashlib.sha256(e.payload).digest()) for e in entries],
            )
            # 按原始字节做容量上限，避免长期巡检不同区县时无限增长。
            db.execute(
                "DELETE FROM ranges WHERE key IN (SELECT key FROM "
                "(SELECT key, SUM(length(payload)) OVER (ORDER BY fetched DESC, rowid DESC) AS used FROM ranges) "
                "WHERE used > ?)",
                (_CACHE_BYTES,),
            )
    except (OSError, sqlite3.Error) as exc:
        log.warning("土壤缓存写入失败，仍返回已校验读数 %s", exc)


def catalog(url: str, timeout: float, user_agent: str) -> dict:
    deadline = time.monotonic() + timeout
    with locked_source(url, deadline):
        hit = _lookup(url, deadline)
        if hit is not None:
            return {**json.loads(hit.payload), "_cache_hit": True}
        try:
            response = _client().get(url, timeout=remaining(deadline), headers={"User-Agent": user_agent})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise CogError(f"土壤目录读取失败（{type(exc).__name__}）") from exc
        item = response.json()
        if item.get("features") and item["features"][0].get("assets"):
            _save([_Entry(url, response.content, "", time.time())], deadline)
        return item


class SoilRangeReader:
    """每个 reader 对应一份 TIFF。头部的 ETag 固定本次请求的索引和瓦片版本。"""

    def __init__(self, url: str, *, timeout: float, user_agent: str):
        self.url = url
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.lock_wait_ms = 0.0
        self.download_ms = 0.0
        self.user_agent = user_agent
        self.etag = ""
        self.refresh = False
        self.requests = 0
        self.bytes_fetched = 0
        self.cache_hits = 0
        self.fetched = 0.0
        self._pending: list[_Entry] = []
        self._stats_lock = Lock()

    def _part(self, start: int, end: int, *, retry: bool = True) -> tuple[bytes, str]:
        headers = {"Range": f"bytes={start}-{end}", "User-Agent": self.user_agent, "Accept-Encoding": "identity"}
        if self.etag:
            headers["If-Match"] = self.etag
        with self._stats_lock:
            self.requests += 1
        try:
            with _client().stream("GET", self.url, headers=headers, timeout=remaining(self.deadline)) as response:
                if response.status_code == 412:
                    raise VersionChanged("土壤栅格原件已更新")
                if response.status_code in (502, 503, 504):
                    response.raise_for_status()
                size = range_size(response.status_code, response.headers.get("content-range", ""), start, end)
                tag = response.headers.get("etag", "")
                if self.etag and tag != self.etag:
                    raise VersionChanged("土壤栅格版本已变化，拒绝拼接不同版本")
                raw = bytearray()
                for chunk in response.iter_raw():
                    remaining(self.deadline)
                    if len(raw) + len(chunk) > size:
                        raise CogError("土壤分段超过声明长度")
                    raw.extend(chunk)
                if len(raw) != size:
                    raise CogError("土壤分段不完整")
                return bytes(raw), tag
        except httpx.HTTPError as exc:
            if retry and isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError, httpx.HTTPStatusError)):
                return self._part(start, end, retry=False)
            raise CogError(f"土壤分段读取失败（{type(exc).__name__}）") from exc

    def read_range(self, start: int, end: int) -> bytes:
        if start < 0 or end < start or end - start + 1 > 32 * 1024 * 1024:
            raise CogError("土壤栅格分段范围无效")
        remaining(self.deadline)
        key = json.dumps([self.url, self.etag, start, end])
        hit = None if self.refresh else _lookup(key, self.deadline)
        if hit is not None:
            self.cache_hits += 1
            self.etag = hit.etag
            self.fetched = hit.fetched
            return hit.payload

        # 没有强版本标识时不拼接子分段，也不跨请求缓存。
        step = _CHUNK if self.etag else end - start + 1
        started = time.monotonic()
        futures = [_DOWNLOADS.submit(self._part, pos, min(pos + step - 1, end)) for pos in range(start, end + 1, step)]
        try:
            parts = [job.result(timeout=remaining(self.deadline)) for job in futures]
        except TimeoutError as exc:
            raise CogError("土壤栅格分段读取超时") from exc
        finally:
            self.download_ms += (time.monotonic() - started) * 1000
            for job in futures:
                job.cancel()
        raw = b"".join(part for part, _ in parts)
        if start and len(raw) != end - start + 1:
            raise CogError("土壤栅格分段被截断")
        self.bytes_fetched += len(raw)
        self.fetched = time.time()
        if start == 0:
            tag = parts[0][1]
            self.etag = tag if tag.startswith('"') and tag.endswith('"') else ""
        if self.etag:
            self._pending.append(_Entry(key, raw, self.etag, self.fetched))
        return raw

    def commit(self) -> None:
        """必须在解压、像素尺寸和数据类型校验成功之后调用。"""
        _save(self._pending, self.deadline)
        self._pending.clear()
