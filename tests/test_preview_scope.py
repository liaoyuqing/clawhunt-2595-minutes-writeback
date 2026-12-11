"""预览缓存作用域校验（跨租户防护）单元测试。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import NotFoundError
from app.main import assert_preview_scope


def _visit(org_id="org-a", created_by="user-a", site_id="site-a", lead_id="lead-a", visit_id="visit-a"):
    return SimpleNamespace(
        id=visit_id, org_id=org_id, created_by=created_by, site_id=site_id, lead_id=lead_id
    )


def _cached(**overrides):
    base = {
        "visit_id": "visit-a",
        "task_id": "task-a",
        "org_id": "org-a",
        "site_id": "site-a",
        "lead_id": "lead-a",
        "created_by": "user-a",
    }
    base.update(overrides)
    return base


def test_scope_match_passes():
    """同一拜访/租户/创建人：校验通过。"""
    assert_preview_scope(_cached(), _visit(), "task-a")


def test_org_mismatch_rejected():
    """A 租户的预览拿到 B 租户的拜访路径下使用：拒绝，并按不存在处理。"""
    with pytest.raises(NotFoundError) as exc:
        assert_preview_scope(_cached(org_id="org-b"), _visit(), "task-a")
    assert exc.value.code == "PREVIEW_NOT_FOUND"
    assert "org_id" in exc.value.details.get("fields", [])


def test_creator_mismatch_rejected():
    """创建人不一致（换人复用同一拜访）同样拒绝。"""
    with pytest.raises(NotFoundError):
        assert_preview_scope(_cached(created_by="user-b"), _visit(), "task-a")


def test_task_mismatch_rejected():
    """预览生成于另一份纪要任务：拒绝。"""
    with pytest.raises(NotFoundError):
        assert_preview_scope(_cached(task_id="task-b"), _visit(), "task-a")
