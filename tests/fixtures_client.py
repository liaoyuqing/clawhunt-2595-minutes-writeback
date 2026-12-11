"""测试客户端夹具：把 app 指向测试库与测试缓存后端。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def _env_defaults(db_url):
    """必须在导入 app 之前设好环境变量。"""
    os.environ.setdefault("PREVIEW_CACHE_BACKEND", "memory")
    os.environ["DATABASE_URL"] = db_url
    os.environ.setdefault("SAI_MAPPING_FILE", str(ROOT / "sai_minutes_mapping.yaml"))


@pytest.fixture()
def client(engine, _env_defaults):
    """FastAPI 测试客户端（走 lifespan，装配缓存后端）。"""
    from fastapi.testclient import TestClient

    from app.db import reset_engine
    from app.main import app, reset_mapping_cache

    reset_engine()
    reset_mapping_cache()
    with TestClient(app) as c:
        yield c