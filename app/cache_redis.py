"""Redis 预览缓存实现（多进程 / 多实例共享；生产主用）。"""
from __future__ import annotations

import json
from typing import Any

from .cache import PreviewCache


class RedisPreviewCache(PreviewCache):
    """Redis 缓存实现：与内存兜底实现同一套语义。

    数据键按 TTL 自动过期；另有一个存活期更长的标记键，用来区分「过期」与「不存在」——
    Redis 删键后无法再分辨这两种情况，标记键补上了这个语义。
    """

    backend_name = "redis"

    def __init__(self, redis_url: str, key_prefix: str = "sai:writeback-preview:") -> None:
        import redis

        self._redis = redis.Redis.from_url(
            redis_url, decode_responses=True, socket_connect_timeout=5, socket_timeout=5
        )
        self._prefix = key_prefix

    def _key(self, preview_id: str) -> str:
        return self._prefix + preview_id

    def _marker(self, preview_id: str) -> str:
        return self._key(preview_id) + ":previous"

    def get(self, preview_id: str) -> dict[str, Any] | None:
        raw = self._redis.get(self._key(preview_id))
        if raw is None:
            return None
        return json.loads(raw)

    def set(self, preview_id: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        self._redis.set(
            self._key(preview_id),
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            ex=ttl_seconds,
        )
        self._redis.set(self._marker(preview_id), "1", ex=ttl_seconds + 300)

    def ttl(self, preview_id: str) -> int:
        """剩余秒数；-1 表示已过期，-2 表示从未存在。"""
        ttl = int(self._redis.ttl(self._key(preview_id)))
        if ttl == -2 and self._redis.exists(self._marker(preview_id)):
            return -1
        return ttl

    def delete(self, preview_id: str) -> None:
        self._redis.delete(self._key(preview_id), self._marker(preview_id))

    def ping(self) -> bool:
        return bool(self._redis.ping())
