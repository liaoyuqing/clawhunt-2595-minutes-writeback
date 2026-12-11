"""测试用数据构造（全部为虚构测试数据，不含任何真实个人或企业信息）。"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
USER_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
OWNER_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")


def minutes_payload(
    need_type: str = "exhibition_space",
    visit_date: date | None = None,
) -> dict[str, Any]:
    """标准纪要 JSON：needs 里同一 need_type 出现两次，用来验证归并。"""
    return {
        "summary": "客户对本季度展示位有明确意向，预算约三十万元。",
        "needs": [
            {"need_type": need_type, "details": "需要 2 个标准展示位，为期 3 个月"},
            {"need_type": need_type, "details": "另需 1 个临时展位用于路演"},
        ],
        "decision_makers": [
            {"name": "客户方甲", "role": "决策人", "contact_key": "jia"},
            {"name": "客户方乙", "role": "影响者", "contact_key": "yi"},
        ],
        "next_steps": [
            {"text": "下周三前给出展位方案", "owner_side": "我方", "due": "下周三"},
            {"text": "月底前确认预算口径", "owner_side": "我方", "due": "月底前"},
            {"text": "客户内部评审后反馈", "owner_side": "对方"},
        ],
        "objections": ["担心周末人流不足", "认为报价偏高"],
        "budget_signal": "预算约三十万元，四季度可追加",
    }


def seed_crm(engine, *, seed_existing_need: bool = True, visit_date: date | None = None) -> dict:
    """建一条线索、一次拜访、一份纪要任务；可选地预置一条同类需求。"""
    from sqlalchemy import text

    visit_date = visit_date or date(2026, 11, 25)
    lead_id = uuid.uuid4()
    visit_id = uuid.uuid4()
    task_id = uuid.uuid4()
    existing_need_id = uuid.uuid4()

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sai_leads (id, org_id, site_id, created_by, name, risk_notes, budget_signal) "
                "VALUES (:id, :org, :site, :by, :name, NULL, NULL)"
            ),
            {"id": lead_id, "org": ORG_ID, "site": SITE_ID, "by": USER_ID, "name": "示例会员企业甲"},
        )
        conn.execute(
            text(
                "INSERT INTO sai_visits (id, org_id, site_id, created_by, lead_id, owner_id, "
                "visitor_name, visit_date, summary, awaiting_feedback) "
                "VALUES (:id, :org, :site, :by, :lead, :owner, :visitor, :vd, NULL, NULL)"
            ),
            {
                "id": visit_id,
                "org": ORG_ID,
                "site": SITE_ID,
                "by": USER_ID,
                "lead": lead_id,
                "owner": OWNER_ID,
                "visitor": "招商同事甲",
                "vd": visit_date,
            },
        )
        if seed_existing_need:
            conn.execute(
                text(
                    "INSERT INTO sai_lead_needs (id, org_id, site_id, created_by, lead_id, need_type, details) "
                    "VALUES (:id, :org, :site, :by, :lead, :nt, :details)"
                ),
                {
                    "id": existing_need_id,
                    "org": ORG_ID,
                    "site": SITE_ID,
                    "by": USER_ID,
                    "lead": lead_id,
                    "nt": "exhibition_space",
                    "details": "既有记录：需要 2 个标准展示位（上一次拜访已录入）",
                },
            )
        conn.execute(
            text(
                "INSERT INTO sai_minutes_tasks (id, org_id, site_id, created_by, visit_id, payload) "
                "VALUES (:id, :org, :site, :by, :visit, CAST(:payload AS JSONB))"
            ),
            {
                "id": task_id,
                "org": ORG_ID,
                "site": SITE_ID,
                "by": USER_ID,
                "visit": visit_id,
                "payload": _json(minutes_payload(visit_date=visit_date)),
            },
        )

    return {
        "lead_id": str(lead_id),
        "visit_id": str(visit_id),
        "task_id": str(task_id),
        "existing_need_id": str(existing_need_id) if seed_existing_need else None,
        "visit_date": visit_date.isoformat(),
    }


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def add_field_lock(engine, target_object: str, target_field: str, target_key=None, reason=None) -> str:
    """插一条字段级锁定元数据。"""
    from sqlalchemy import text

    lock_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sai_crm_field_locks (id, org_id, site_id, created_by, "
                "target_object, target_field, target_key, locked, reason) "
                "VALUES (:id, :org, :site, :by, :obj, :fld, :key, true, :reason)"
            ),
            {
                "id": lock_id,
                "org": ORG_ID,
                "site": SITE_ID,
                "by": USER_ID,
                "obj": target_object,
                "fld": target_field,
                "key": target_key,
                "reason": reason,
            },
        )
    return str(lock_id)
