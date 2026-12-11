"""SQLAlchemy 2 ORM 模型。

统一约定（来自订单技术约定）：业务表统一含 id(UUID)、org_id、site_id、created_at、
created_by、updated_at、deleted_at（软删除）；金额一律以「分」存整数。

本单依赖工单 S2-CRM（CRM 核心对象）尚未交付，因此下面这些表在此扮演「CRM 核心对象」的
本地实现：读取走 app/crm_stub.py 的接口桩，写回落库到同样的表，使「不重复 create」与
「updated_at 比对」具备真实语义。真实 S2-CRM 就绪后，替换 app/crm_stub.py 的实现即可，
本单其余逻辑不变（见 README「对接点」）。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


class TenantMixin:
    """所有业务表共有的租户与审计字段。"""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)


class Visit(TenantMixin, Base):
    """拜访记录（CRM 侧）。"""

    __tablename__ = "sai_visits"

    lead_id: Mapped[uuid.UUID] = mapped_column(index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column()
    visitor_name: Mapped[str] = mapped_column(String(128))
    visit_date: Mapped[date] = mapped_column(Date)
    visit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    awaiting_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)


class Lead(TenantMixin, Base):
    """线索（CRM 侧）。"""

    __tablename__ = "sai_leads"

    name: Mapped[str] = mapped_column(String(128))
    risk_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    budget_signal: Mapped[str | None] = mapped_column(Text, nullable=True)
    budget_amount_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LeadNeed(TenantMixin, Base):
    """线索需求明细；归并键 need_type。"""

    __tablename__ = "sai_lead_needs"

    lead_id: Mapped[uuid.UUID] = mapped_column(index=True)
    need_type: Mapped[str] = mapped_column(String(64), index=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LeadContact(TenantMixin, Base):
    """线索联系人；归并键 contact_key。"""

    __tablename__ = "sai_lead_contacts"

    lead_id: Mapped[uuid.UUID] = mapped_column(index=True)
    contact_key: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str | None] = mapped_column(String(64), nullable=True)


class FollowUpTask(TenantMixin, Base):
    """跟进待办；归并键 task_key。"""

    __tablename__ = "sai_follow_up_tasks"

    lead_id: Mapped[uuid.UUID] = mapped_column(index=True)
    task_key: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="open")


class MinutesTask(TenantMixin, Base):
    """纪要抽取任务；payload 为结构化纪要 JSON（抽取本身属其他工单）。"""

    __tablename__ = "sai_minutes_tasks"

    visit_id: Mapped[uuid.UUID] = mapped_column(index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


class CrmFieldLock(TenantMixin, Base):
    """CRM 字段级人工锁定元数据。

    target_field 写 "*" 表示整个对象被锁定；target_key 为空表示该对象类型下所有记录
    的该字段都被锁定。
    """

    __tablename__ = "sai_crm_field_locks"

    target_object: Mapped[str] = mapped_column(String(64), index=True)
    target_field: Mapped[str] = mapped_column(String(64))
    target_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    locked: Mapped[bool] = mapped_column(default=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
