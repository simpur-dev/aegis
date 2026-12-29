"""共享内存集合及其同步索引回调。"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Iterable
from typing import Generic, TypeVar

T = TypeVar("T")


class BoundedCollection(Generic[T]):
    """线程安全（单事件循环 + Lock）的有界追加集合，读侧返回快照避免迭代期变更。

    `on_evict`：条目被挤出上限时回调（参数是被挤掉的那一条）。
    存在的理由：`deque(maxlen=)` 挤条目是**静默**的——调用方若同时维护一份
    旁路索引（如 `TaskStore._index`），索引就永远等不到"我这条被淘汰了"的通知，
    于是索引无界增长（实测 put 5000 条、上限 1000 → 索引留 5000 条）。
    淘汰通知放在这里，是因为**只有这一处知道上限是多少**。
    """

    def __init__(
        self,
        maxlen: int = 10_000,
        *,
        on_evict: Callable[[T], None] | None = None,
        on_add: Callable[[T], None] | None = None,
    ) -> None:
        if maxlen <= 0:
            raise ValueError("maxlen 必须为正")
        self._items: deque[T] = deque(maxlen=maxlen)
        self._lock = asyncio.Lock()
        self._on_evict = on_evict
        # on_add 在锁内逐条触发：旁路索引（region 桶等）要求数组序 == 集合序。
        # 此前 TelemetryStore.add 在拿锁**之前**建桶，两个并发 add 的桶序会与集合序分叉，
        # 淘汰快路径（`bucket[0] is reading`）失配退化成 O(桶) 的等值扫描。
        self._on_add = on_add

    def _append_locked(self, item: T) -> None:
        """在锁内追加一条；满了先通知"即将被挤掉的那条"。"""
        if self._on_evict is not None and len(self._items) == (self._items.maxlen or 0):
            # deque(maxlen) 追加时会静默丢掉最左端 —— 通知必须在 append 之前发。
            self._on_evict(self._items[0])
        self._items.append(item)
        if self._on_add is not None:
            self._on_add(item)

    async def add(self, item: T) -> None:
        async with self._lock:
            self._append_locked(item)

    async def add_many(self, items: Iterable[T]) -> int:
        async with self._lock:
            count = 0
            for item in items:
                self._append_locked(item)
                count += 1
            return count

    def snapshot(self) -> list[T]:
        return list(self._items)

    def latest(self, count: int = 10) -> list[T]:
        if count <= 0:
            raise ValueError("count 必须为正")
        return list(self._items)[-count:]

    def __len__(self) -> int:
        return len(self._items)
