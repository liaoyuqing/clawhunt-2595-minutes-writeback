"""AC1：同一 need_type 已存在时预览为 update，不重复 create；归并按 need_type 而非文本。"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.db

from sqlalchemy import text

from app.preview_helpers import normalize

from .factories import ORG_ID, SITE_ID, USER_ID, seed_crm
from .support import build_preview, items_for


def _need_rows(result):
    return items_for(result, "lead_need")


def test_existing_need_type_updates_instead_of_create(engine, session):
    """AC1 核心：库里已有 exhibition_space，预览只能 update 同一条，不能 create。"""
    seed = seed_crm(engine)
    result = build_preview(session, seed)
    rows = _need_rows(result)
    assert len(rows) == 1, "同一 need_type 只应出现一行差异"
    row = rows[0]
    assert row.operation == "update"
    assert row.target_object == "lead_need"
    assert row.target_field == "details"
    assert row.target_key == "exhibition_space"
    assert row.current_value == "既有记录：需要 2 个标准展示位（上一次拜访已录入）"
    assert row.new_value == "需要 2 个标准展示位，为期 3 个月\n另需 1 个临时展位用于路演"
    assert "归并键 need_type" in row.reason
    assert "2 次" in row.reason
    assert all(item.operation != "create" for item in _need_rows(result))


def test_duplicate_entries_in_minutes_merge_into_single_diff(engine, session):
    """纪要里同类型两条先合并，只有一行差异，不会生成两个 create。"""
    seed = seed_crm(engine, seed_existing_need=False)
    result = build_preview(session, seed)
    rows = _need_rows(result)
    assert len(rows) == 1
    row = rows[0]
    assert row.operation == "create"
    assert row.target_key == "exhibition_space"
    assert "2 次" in row.reason
    assert "合并为一项" in row.reason
    assert row.new_value.count("\n") == 1
    assert "标准展示位" in row.new_value
    assert "临时展位" in row.new_value


def test_new_need_type_creates_when_absent(engine, session):
    """库里没有该 need_type 时才允许 create，且新建值带上归并键。"""
    seed = seed_crm(engine, seed_existing_need=False)
    result = build_preview(session, seed)
    row = _need_rows(result)[0]
    assert row.operation == "create"
    assert "未命中既有记录" in row.reason
    assert row.create_values.get("need_type") == "exhibition_space"


def test_merge_by_need_type_not_text_similarity(engine, session):
    """既有记录的 details 与纪要完全一致，但 need_type 不同，仍应 create。"""
    seed = seed_crm(engine, seed_existing_need=False)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sai_lead_needs (id, org_id, site_id, created_by, lead_id, need_type, details) "
                "VALUES (gen_random_uuid(), :org, :site, :by, :lead, :nt, :details)"
            ),
            {
                "org": ORG_ID,
                "site": SITE_ID,
                "by": USER_ID,
                "lead": seed["lead_id"],
                "nt": "venue_rental",
                "details": "需要 2 个标准展示位，为期 3 个月\n另需 1 个临时展位用于路演",
            },
        )
    result = build_preview(session, seed)
    row = _need_rows(result)[0]
    assert row.target_key == "exhibition_space"
    assert row.operation == "create"
    assert normalize(row.current_value) == ""
