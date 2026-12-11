"""预览缓存。

需求：预览结果缓存 30 分钟并返回 preview_id；过期后写回返回 PREVIEW_EXPIRED。

实现：Redis 用于多进程/多实例共享（生产默认）；进程内内存仅供单进程开发与测试显式启用。
两者行为一致——同样 30 分钟 TTL、同样过期即视为失效、同样 delete 后不可再取。

切换点：环境变量 PREVIEW_CACHE_BACKEND 取 redis / memory（默认 redis）。
  - redis：强制 Redis；未配 REDIS_URL 或连不上直接启动失败（不静默降级）。
  - memory：只用进程内内存，需显式开启，且只能单进程运行。
PREVIEW_CACHE_BACKEND=auto 已移除，避免多进程下预览被静默降级到进程内、跨进程不可见。
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Any


class PreviewCache:
    """预览缓存接口。两者（Redis / 内存）实现同一套语义。"""

    backend_name = "memory"

    def get(self, preview_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def set(self, preview_id: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        raise NotImplementedError

    def ttl(self, preview_id: str) -> int:
        """剩余秒数；-1 表示键已过期/待回收，-2 表示不存在。"""
        raise NotImplementedError

    def delete(self, preview_id: str) -> None:
        raise NotImplementedError

    def ping(self) -> bool:
        raise NotImplementedError


@dataclass
class _Entry:
    payload: dict[str, Any]
    expires_at: float


class MemoryPreviewCache(PreviewCache):
    """进程内内存兜底实现。"""

    backend_name = "memory"

    def __init__(self) -> None:
        self._store: dict[str, _Entry] = {}
        self._expired: set[str] = set()
        self._lock = threading.Lock()

    def get(self, preview_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._store.get(preview_id)
            if entry is None:
                return None
            if entry.expires_at <= time.time():
                self._store.pop(preview_id, None)
                self._expired.add(preview_id)
                return None
            return json.loads(json.dumps(entry.payload))

    def set(self, preview_id: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        with self._lock:
            self._store[preview_id] = _Entry(
                payload=json.loads(json.dumps(payload)),
                expires_at=time.time() + ttl_seconds,
            )
            self._expired.discard(preview_id)

    def ttl(self, preview_id: str) -> int:
        with self._lock:
            entry = self._store.get(preview_id)
            if entry is None:
                return -1 if preview_id in self._expired else -2
            remaining = int(entry.expires_at - time.time())
            return remaining if remaining > 0 else -1

    def delete(self, preview_id: str) -> None:
        with self._lock:
            self._store.pop(preview_id, None)
            self._expired.discard(preview_id)

    def ping(self) -> bool:
        return True


def build_cache(backend: str, redis_url: str | None, ttl_seconds: int) -> tuple[PreviewCache, str]:
    """按配置装配缓存后端，返回 (cache, 说明文字)。"""
    if backend == "memory":
        return MemoryPreviewCache(), "进程内内存缓存（PREVIEW_CACHE_BACKEND=memory）"
    if not redis_url:
        raise RuntimeError("PREVIEW_CACHE_BACKEND=redis 但未配置 REDIS_URL（多进程部署必须用 Redis）")
    try:
        from .cache_redis import RedisPreviewCache

        cache = RedisPreviewCache(redis_url)
        cache.ping()
        return cache, "Redis 预览缓存（TTL " + str(ttl_seconds) + " 秒）"
    except Exception as exc:
        raise RuntimeError("Redis 缓存不可用：" + str(exc)) from exc