"""运行期配置。

约定：配置与密钥只从环境变量读取，仓库内不写任何真实地址、库名或口令。
连接串从 DATABASE_URL / PG16_URL 读取，具体取值见 README 的运行环境一节。
"""
from __future__ import annotations

import os

DEFAULT_MAPPING_FILENAME = "sai_minutes_mapping.yaml"
from dataclasses import dataclass
from functools import lru_cache

DEFAULT_CACHE_TTL_SECONDS = 1800


class ConfigError(RuntimeError):
    """环境变量缺失或取值非法。"""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str | None
    mapping_file: str
    preview_cache_ttl_seconds: int
    preview_cache_backend: str
    timezone: str
    preview_mask_fields: tuple[str, ...] = ()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """从环境变量装配运行期配置；缺关键项直接报错，不静默降级。"""
    database_url = _env("DATABASE_URL") or _env("PG16_URL")
    if not database_url:
        raise ConfigError(
            "缺少数据库连接环境变量：请设置 DATABASE_URL 或 PG16_URL",
            "例如 postgresql+psycopg://postgres:<password>@<host>:<port>/<database>"
        )
    backend = (_env("PREVIEW_CACHE_BACKEND", "redis") or "redis").lower()
    if backend not in {"redis", "memory"}:
        raise ConfigError(f"PREVIEW_CACHE_BACKEND 取值非法：{backend}")
    ttl = int(_env("PREVIEW_CACHE_TTL_SECONDS", str(DEFAULT_CACHE_TTL_SECONDS)))
    if ttl <= 0:
        raise ConfigError("PREVIEW_CACHE_TTL_SECONDS 必须为正整数")
    return Settings(
        database_url=database_url,
        redis_url=_env("REDIS_URL"),
        mapping_file=_env("SAI_MAPPING_FILE", DEFAULT_MAPPING_FILENAME) or DEFAULT_MAPPING_FILENAME,
        preview_cache_ttl_seconds=ttl,
        preview_cache_backend=backend,
        timezone=_env("SAI_TIMEZONE", "Asia/Shanghai") or "Asia/Shanghai",
        preview_mask_fields=tuple(
            item.strip()
            for item in (_env("PREVIEW_MASK_FIELDS", "") or "").split(",")
            if item.strip()
        ),
    )


def reset_settings_cache() -> None:
    """测试或多进程场景下重新读取环境变量。"""
    get_settings.cache_clear()