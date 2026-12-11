"""AC4：人工锁定字段预览为 skip 且给 reason，写回请求塞锁定字段 422。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.db

import uuid

from sqlalchemy import text

from .factories import add_field_lock, minutes_payload, seed_crm

PREVIEW = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview"
WRITEBACK = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback"


def _preview(client, seed: dict) -> dict:
    url = PREVIEW.format(visit_id=seed["visit_id"], task_id=seed["task_id"])
    response = client.post(url, json={"payload": minutes_payload()})
    assert response.status_code == 200, response.text
    return response.json()


def _items(body: dict, target: str, field: str | None = None) -> list[dict]:
    rows = [item for item in body["items"] if item["target_object"] == target]
    if field is not None:
        rows = [item for item in rows if item["target_field"] == field]
    return rows


def test_locked_field_is_skipped_with_reason(client, engine):
    """AC4 核心：锁定字段 operation=skip，reason 说明锁定，不展示新值。"""
    seed = seed_crm(engine)
    add_field_lock(engine, "lead", "budget_signal")
    body = _preview(client, seed)
    rows = _items(body, "lead", "budget_signal")
    assert len(rows) == 1
    row = rows[0]
    assert row["operation"] == "skip"
    assert "锁定" in row["reason"]
    assert row["new_value"] == row["current_value"]


def test_object_level_lock_skips_all_fields(client, engine):
    """target_field 写 * 表示整个对象锁定：该对象所有字段都 skip。"""
    seed = seed_crm(engine)
    add_field_lock(engine, "lead", "*")
    body = _preview(client, seed)
    lead_rows = _items(body, "lead")
    assert len(lead_rows) == 2
    assert all(row["operation"] == "skip" for row in lead_rows)
    assert all("锁定" in row["reason"] for row in lead_rows)


def test_lock_beats_unchanged_value(client, engine):
    """已锁定且现值恰好相同，reason 仍应是锁定而不是「值一致」。"""
    seed = seed_crm(engine)
    payload = minutes_payload()
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE sai_leads SET budget_signal = :value WHERE id = :id"),
            {"value": payload["budget_signal"], "id": uuid.UUID(seed["lead_id"])},
        )
    add_field_lock(engine, "lead", "budget_signal", reason="财务复核中")
    body = _preview(client, seed)
    row = _items(body, "lead", "budget_signal")[0]
    assert row["operation"] == "skip"
    assert "锁定" in row["reason"]
    assert "财务复核中" in row["reason"]
    assert "值一致" not in row["reason"]


def test_writeback_rejects_locked_item_and_default_omits_it(client, engine):
    """写回请求手工塞锁定字段 -> 422；不带 items 时默认写回跳过锁定项。"""
    seed = seed_crm(engine)
    add_field_lock(engine, "lead", "budget_signal")
    body = _preview(client, seed)
    locked = _items(body, "lead", "budget_signal")[0]
    url = WRITEBACK.format(visit_id=seed["visit_id"], task_id=seed["task_id"])

    explicit = client.post(
        url,
        json={
            "preview_id": body["preview_id"],
            "items": [
                {
                    "target_object": locked["target_object"],
                    "target_field": locked["target_field"],
                    "target_key": locked["target_key"],
                    "new_value": "试图强行覆盖",
                }
            ],
        },
    )
    assert explicit.status_code == 422, explicit.text
    assert explicit.json()["code"] == "FIELD_LOCKED"

    default = client.post(url, json={"preview_id": body["preview_id"]})
    assert default.status_code == 200, default.text
    with engine.begin() as conn:
        value = conn.execute(
            text("SELECT budget_signal FROM sai_leads WHERE id = :id"),
            {"id": uuid.UUID(seed["lead_id"])},
        ).scalar_one()
    assert value is None, "锁定字段不得被默认写回"
