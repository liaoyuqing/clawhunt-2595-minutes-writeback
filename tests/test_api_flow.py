"""接口级验收：预览契约、preview_id 必填、完整写回持久化、回读与错误码。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.db

import uuid

from sqlalchemy import text

from .factories import OWNER_ID, minutes_payload, seed_crm

PREVIEW = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview"
WRITEBACK = "/api/sai/visits/{visit_id}/minutes/{task_id}/writeback"
REQUIRED_KEYS = {
    "operation",
    "target_object",
    "target_field",
    "current_value",
    "new_value",
    "reason",
}


def _urls(seed: dict) -> tuple[str, str]:
    return (
        PREVIEW.format(visit_id=seed["visit_id"], task_id=seed["task_id"]),
        WRITEBACK.format(visit_id=seed["visit_id"], task_id=seed["task_id"]),
    )


def _preview(client, seed: dict) -> dict:
    url, _ = _urls(seed)
    response = client.post(url, json={"payload": minutes_payload()})
    assert response.status_code == 200, response.text
    return response.json()


def test_preview_contract_and_summary(client, engine):
    """预览逐项含六字段、operation 合法、summary 与 items 一致。"""
    seed = seed_crm(engine)
    body = _preview(client, seed)
    assert body["preview_id"].startswith("prev_")
    assert body["expires_in_seconds"] == 1800
    for item in body["items"]:
        assert REQUIRED_KEYS.issubset(item.keys())
        assert item["operation"] in {"create", "update", "skip"}
        assert item["reason"], "每行都必须有 reason"
    counts = {
        key: sum(1 for item in body["items"] if item["operation"] == key)
        for key in ("create", "update", "skip")
    }
    assert counts == body["summary"]
    targets = {item["target_object"] for item in body["items"]}
    assert targets == {"visit_record", "lead", "lead_need", "lead_contact", "follow_up_task"}


def test_writeback_requires_preview_id(client, engine):
    """不带 preview_id 直接 422，绝不退化成「没预览也照写」。"""
    seed = seed_crm(engine)
    _, url = _urls(seed)
    for payload in ({}, {"preview_id": ""}):
        response = client.post(url, json=payload)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "PREVIEW_ID_REQUIRED"


def test_full_writeback_persists_all_mapped_fields(client, engine):
    """默认写回全部 create/update 项，并逐项核对落库值。"""
    seed = seed_crm(engine)
    body = _preview(client, seed)
    _, url = _urls(seed)
    response = client.post(url, json={"preview_id": body["preview_id"]})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["written_count"] == 11
    assert result["skipped_count"] == 0

    with engine.begin() as conn:
        summary, awaiting = conn.execute(
            text("SELECT summary, awaiting_feedback FROM sai_visits WHERE id = :id"),
            {"id": uuid.UUID(seed["visit_id"])},
        ).one()
        assert summary == "客户对本季度展示位有明确意向，预算约三十万元。"
        assert awaiting == "客户内部评审后反馈"

        risk, budget = conn.execute(
            text("SELECT risk_notes, budget_signal FROM sai_leads WHERE id = :id"),
            {"id": uuid.UUID(seed["lead_id"])},
        ).one()
        assert risk == "担心周末人流不足；认为报价偏高"
        assert budget == "预算约三十万元，四季度可追加"

        needs = conn.execute(
            text("SELECT details FROM sai_lead_needs WHERE lead_id = :id"),
            {"id": uuid.UUID(seed["lead_id"])},
        ).scalars().all()
        assert len(needs) == 1, "同类需求不得 duplicate create"
        assert needs[0] == "需要 2 个标准展示位，为期 3 个月\n另需 1 个临时展位用于路演"

        contacts = conn.execute(
            text("SELECT contact_key, name, role FROM sai_lead_contacts WHERE lead_id = :id ORDER BY contact_key"),
            {"id": uuid.UUID(seed["lead_id"])},
        ).all()
        assert [(row[0], row[1], row[2]) for row in contacts] == [
            ("jia", "客户方甲", "决策人"),
            ("yi", "客户方乙", "影响者"),
        ]

        tasks = conn.execute(
            text(
                "SELECT task_key, title, owner_id, due_date FROM sai_follow_up_tasks "
                "WHERE lead_id = :id ORDER BY due_date"
            ),
            {"id": uuid.UUID(seed["lead_id"])},
        ).all()
        assert len(tasks) == 2
        assert {str(row[2]) for row in tasks} == {str(OWNER_ID)}, "负责人默认拜访负责人"
        assert [row[3].isoformat() for row in tasks] == ["2026-11-30", "2026-12-02"]
        assert tasks[0][1] == "月底前确认预算口径"
        assert tasks[1][1] == "下周三前给出展位方案"


def test_preview_can_be_read_back(client, engine):
    """GET 回读同一 preview_id，差异清单与生成时一致（且不暴露内部列值）。"""
    seed = seed_crm(engine)
    body = _preview(client, seed)
    url = PREVIEW.format(visit_id=seed["visit_id"], task_id=seed["task_id"]) + "/" + body["preview_id"]
    response = client.get(url)
    assert response.status_code == 200, response.text
    read_back = response.json()
    assert read_back["preview_id"] == body["preview_id"]
    assert len(read_back["items"]) == len(body["items"])
    assert all("create_values" not in item for item in read_back["items"])
    expected = [{k: v for k, v in item.items() if k != "create_values"} for item in body["items"]]
    assert read_back["items"] == expected


def test_visit_task_mismatch_and_unknown_visit(client, engine):
    """纪要任务不属于该拜访 -> 422；拜访 id 非法 -> 404。"""
    seed = seed_crm(engine)
    other = seed_crm(engine)
    url = PREVIEW.format(visit_id=seed["visit_id"], task_id=other["task_id"])
    response = client.post(url, json={"payload": minutes_payload()})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "TASK_VISIT_MISMATCH"

    response = client.post(
        "/api/sai/visits/not-a-uuid/minutes/not-a-uuid/writeback-preview",
        json={"payload": minutes_payload()},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "VISIT_NOT_FOUND"
