"""测试辅助：直接用预览构建器跑一次预览（不起 HTTP 服务）。"""
from __future__ import annotations

import os

import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from app.crm_stub import build_crm_client
from app.mapping import load_mapping
from app.models import MinutesTask, Visit
from app.preview_builder import PreviewBuilder

ROOT = Path(__file__).resolve().parent.parent


def mapping():
    return load_mapping(ROOT / "sai_minutes_mapping.yaml")


def build_preview(session: Session, seed: dict):
    """按 seed 里的 visit/task 跑一次预览，返回 PreviewResult。"""
    visit = session.get(Visit, uuid.UUID(seed["visit_id"]))
    task = session.get(MinutesTask, uuid.UUID(seed["task_id"]))
    builder = PreviewBuilder(session, mapping(), build_crm_client())
    return builder.build(
        visit_id=str(visit.id),
        task_id=str(task.id),
        payload=dict(task.payload),
        lead_id=str(visit.lead_id),
        org_id=str(visit.org_id),
        site_id=str(visit.site_id),
        created_by=str(visit.created_by),
        visit_date=visit.visit_date,
        visit_owner_id=str(visit.owner_id),
        visit_summary=visit.summary,
        visit_awaiting=visit.awaiting_feedback,
    )


def items_for(result, target_object: str, field: str | None = None):
    """按目标对象（可选字段）过滤差异行。"""
    out = [i for i in result.items if i.target_object == target_object]
    if field is not None:
        out = [i for i in out if i.target_field == field]
    return out