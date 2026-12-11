"""AC3：预览后 CRM updated_at 变化，旧 preview_id 写回必须 409 PREVIEW_STALE。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.db

import uuid

from sqlalchemy import text

from .factories import ORG_ID, SITE_ID, USER_ID, add_field_lock, minutes_payload, seed_crm

PREVIEW = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview"
WRITEBACK = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback"


def _preview_url(seed: dict) -> str:
    return PREVIEW.format(visit_id=seed["visit_id"], task_id=seed["task_id"])


def _writeback_url(seed: dict) -> str:
    return WRITEBACK.format(visit_id=seed["visit_id"], task_id=seed["task_id"])


def _make_preview(client, seed: dict) -> dict:
    response = client.post(_preview_url(seed), json={"payload": minutes_payload()})
    assert response.status_code == 200, response.text
    return response.json()


def _expire(client, preview_id: str) -> None:
    cache = client.app.state.cache
    if cache.backend_name == "redis":
        cache._redis.delete(cache._key(preview_id))
    else:
        cache._store[preview_id].expires_at = 0


def _count(engine, table: str) -> int:
    with engine.begin() as conn:
        return int(conn.execute(text("SELECT count(*) FROM " + table)).scalar_one())


def test_writeback_with_fresh_preview_succeeds(client, engine):
    """未被改动时，writeback 正常落库。"""
    seed = seed_crm(engine)
    preview = _make_preview(client, seed)
    response = client.post(_writeback_url(seed), json={"preview_id": preview["preview_id"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["written_count"] > 0
    with engine.begin() as conn:
        awaiting = conn.execute(
            text("SELECT awaiting_feedback FROM sai_visits WHERE id = :id"),
            {"id": uuid.UUID(seed["visit_id"])},
        ).scalar_one()
    assert awaiting == "客户内部评审后反馈"


def test_changed_updated_at_makes_preview_stale(client, engine):
    """AC3 核心：预览后需求记录的 updated_at 被改动 -> 旧 preview_id 写回 409。"""
    seed = seed_crm(engine)
    preview = _make_preview(client, seed)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sai_lead_needs SET updated_at = now() + interval '1 second' "
                "WHERE lead_id = :lead AND need_type = 'exhibition_space'"
            ),
            {"lead": uuid.UUID(seed["lead_id"])},
        )
    response = client.post(_writeback_url(seed), json={"preview_id": preview["preview_id"]})
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "PREVIEW_STALE"
    changed = body["details"]["changed"]
    assert any(item["target_object"] == "lead_need" for item in changed)
    assert any(item["change"] == "updated" for item in changed)
    # 409 时不能写入任何数据
    assert _count(engine, "sai_lead_contacts") == 0
    with engine.begin() as conn:
        summary = conn.execute(
            text("SELECT summary FROM sai_visits WHERE id = :id"),
            {"id": uuid.UUID(seed["visit_id"])},
        ).scalar_one()
    assert summary is None


def test_unrelated_record_change_does_not_invalidate_preview(client, engine):
    """其他线索的记录被改动，不应影响本预览（比对范围只限本次涉及对象）。"""
    seed = seed_crm(engine)
    preview = _make_preview(client, seed)
    other_lead = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sai_leads (id, org_id, site_id, created_by, name) "
                "VALUES (:id, :org, :site, :by, :name)"
            ),
            {"id": other_lead, "org": ORG_ID, "site": SITE_ID, "by": USER_ID, "name": "另一家会员企业"},
        )
        conn.execute(
            text(
                "INSERT INTO sai_lead_needs (id, org_id, site_id, created_by, lead_id, need_type, details) "
                "VALUES (:id, :org, :site, :by, :lead, 'exhibition_space', '别的拜访记录') "
            ),
            {"id": uuid.uuid4(), "org": ORG_ID, "site": SITE_ID, "by": USER_ID, "lead": other_lead},
        )
        conn.execute(
            text("UPDATE sai_leads SET updated_at = now() + interval '1 second' WHERE id = :id"),
            {"id": other_lead},
        )
    response = client.post(_writeback_url(seed), json={"preview_id": preview["preview_id"]})
    assert response.status_code == 200, response.text


def test_expired_preview_returns_409(client, engine):
    """缓存里的预览过期后写回 -> 409 PREVIEW_EXPIRED。"""
    seed = seed_crm(engine)
    preview = _make_preview(client, seed)
    _expire(client, preview["preview_id"])
    response = client.post(_writeback_url(seed), json={"preview_id": preview["preview_id"]})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PREVIEW_EXPIRED"


def test_unknown_or_foreign_preview_returns_404(client, engine):
    """不存在的 preview_id、或不属于该拜访的 preview_id 都返回 404。"""
    seed = seed_crm(engine)
    response = client.post(_writeback_url(seed), json={"preview_id": "prev_" + uuid.uuid4().hex})
    assert response.status_code == 404
    assert response.json()["code"] == "PREVIEW_NOT_FOUND"

    preview = _make_preview(client, seed)
    foreign = "/api/sai/visits/00000000-0000-4000-8000-000000000000/minutes/"
    foreign += seed["task_id"] + "/writeback"
    response = client.post(foreign, json={"preview_id": preview["preview_id"]})
    assert response.status_code == 404
    assert response.json()["code"] == "PREVIEW_NOT_FOUND"
