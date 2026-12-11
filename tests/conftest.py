"""pytest 共享夹具：真连 PostgreSQL 16 建表跑迁移，逐用例清表。

连接串只从环境变量读（DATABASE_URL 或 PG16_URL），不在仓库里写地址或口令。
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL") or os.environ.get("PG16_URL")
    if not url:
        pytest.exit(
            "缺少 DATABASE_URL / PG16_URL 环境变量，测试无法连接 PostgreSQL 16",
            returncode=2,
        )
    return url


@pytest.fixture(scope="session")
def db_url() -> str:
    return _db_url()


@pytest.fixture(scope="session")
def engine(db_url):
    """会话级引擎：确认没有同名残留对象后跑 alembic 迁移。"""
    from sqlalchemy import create_engine, inspect, text

    eng = create_engine(db_url, pool_pre_ping=True, future=True)
    insp = inspect(eng)
    leftovers = [t for t in insp.get_table_names() if t.startswith("sai_")]
    if leftovers:
        # 清掉本项目上一次运行留下的表（同名对象只可能是本项目建的）
        with eng.begin() as conn:
            for table in leftovers:
                conn.execute(text("DROP TABLE IF EXISTS " + table + " CASCADE"))
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError("alembic upgrade 失败：\n" + result.stdout + result.stderr)
    yield eng
    # 收尾：降级并清掉本项目建的表，不留垃圾
    with eng.begin() as conn:
        for table in (
            "sai_crm_field_locks",
            "sai_minutes_tasks",
            "sai_follow_up_tasks",
            "sai_lead_contacts",
            "sai_lead_needs",
            "sai_leads",
            "sai_visits",
        ):
            conn.execute(text("DROP TABLE IF EXISTS " + table + " CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    eng.dispose()


@pytest.fixture(scope="session")
def db_facts(engine) -> dict:
    """记录 PG 版本与 pgvector 版本，用于环境证据。"""
    from sqlalchemy import text

    with engine.begin() as conn:
        version = conn.execute(text("SELECT version()")).scalar_one()
        try:
            vector = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one_or_none()
        except Exception:
            vector = None
    return {"version": version, "pgvector": vector}


@pytest.fixture(autouse=True)
def _clean_tables(request):
    """仅数据库用例（标记 db）清表；纯函数用例离线跑，不碰 PG。"""
    if not request.node.get_closest_marker("db"):
        yield
        return
    engine = request.getfixturevalue("engine")
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE sai_crm_field_locks, sai_minutes_tasks, sai_follow_up_tasks, "
                "sai_lead_contacts, sai_lead_needs, sai_leads, sai_visits RESTART IDENTITY CASCADE"
            )
        )
    yield


from .fixtures_client import _env_defaults, client  # noqa: E402,F401


@pytest.fixture()
def session(engine):
    """ORM 会话。"""
    from sqlalchemy.orm import Session

    with Session(engine, future=True) as s:
        yield s
        s.rollback()