"""生成 docs/checks 下的真实预览/写回样例。

用当前环境变量连接真实的 PostgreSQL 16 与 Redis，跑一次预览 + 一次写回，
把请求与响应写入 docs/checks；不打印、不落盘任何连接口令。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _drop_old_tables(engine) -> None:
    from sqlalchemy import inspect, text

    tables = [t for t in inspect(engine).get_table_names() if t.startswith("sai_")]
    with engine.begin() as conn:
        for table in tables:
            conn.execute(text("DROP TABLE IF EXISTS " + table + " CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


def main() -> int:
    url = os.environ.get("DATABASE_URL") or os.environ.get("PG16_URL")
    if not url:
        print("[probe] 缺少 DATABASE_URL / PG16_URL")
        return 2
    from sqlalchemy import create_engine, text

    engine = create_engine(url, pool_pre_ping=True, future=True)
    _drop_old_tables(engine)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(ROOT),
        check=True,
    )

    from tests.factories import minutes_payload, seed_crm

    seed = seed_crm(engine, visit_date=date(2026, 11, 25))

    from fastapi.testclient import TestClient

    from app.main import app

    docs = ROOT / "docs" / "checks"
    docs.mkdir(parents=True, exist_ok=True)
    payload = minutes_payload()
    with TestClient(app) as client:
        health = client.get("/api/sai/health").json()
        preview_url = (
            "/api/sai/visits/" + seed["visit_id"] + "/minutes/" + seed["task_id"]
            + "/writeback-preview"
        )
        response = client.post(preview_url, json={"payload": payload})
        if response.status_code != 200:
            print("[probe] 预览失败：" + response.text)
            return 1
        preview = response.json()
        ttl = client.app.state.cache.ttl(preview["preview_id"])
        writeback_url = preview_url.replace("writeback-preview", "writeback")
        writeback = client.post(writeback_url, json={"preview_id": preview["preview_id"]})
        if writeback.status_code != 200:
            print("[probe] 写回失败：" + writeback.text)
            return 1

    (docs / "preview-sample.json").write_text(
        json.dumps(
            {"request": {"method": "POST", "path": preview_url, "payload": payload},
             "response": preview},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (docs / "writeback-sample.json").write_text(
        json.dumps(
            {"request": {"method": "POST", "path": writeback_url,
                          "body": {"preview_id": preview["preview_id"]}},
             "response": writeback.json()},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    with engine.begin() as conn:
        version = conn.execute(text("SELECT version()")).scalar_one()
        vector = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()
    print("[probe] PG: " + version)
    print("[probe] pgvector: " + str(vector))
    print("[probe] cache_backend: " + health["cache_backend"])
    print("[probe] preview_id: " + preview["preview_id"])
    print("[probe] preview_ttl_seconds: " + str(ttl))
    print("[probe] preview_items: " + str(len(preview["items"])))
    print("[probe] written_count: " + str(writeback.json()["written_count"]))
    print("[probe] artifacts: docs/checks/preview-sample.json, docs/checks/writeback-sample.json")
    _drop_old_tables(engine)
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
