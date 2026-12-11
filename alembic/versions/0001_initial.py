"""初始表结构：CRM 核心对象表 + 纪要任务 + 字段锁定元数据。

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-11

业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、updated_at、
deleted_at（软删除）；金额一律以「分」存整数。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TENANT_COLUMNS = [
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
    sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
]


def _tenant_table(name: str, extra: list) -> None:
    op.create_table(name, *_TENANT_COLUMNS, *extra)
    op.create_index(name + "_org_idx", name, ["org_id"])
    op.create_index(name + "_site_idx", name, ["site_id"])


def upgrade() -> None:
    _tenant_table(
        "sai_visits",
        [
            sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("visitor_name", sa.String(128), nullable=False),
            sa.Column("visit_date", sa.Date(), nullable=False),
            sa.Column("visit_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("awaiting_feedback", sa.Text(), nullable=True),
        ],
    )
    op.create_index("sai_visits_lead_idx", "sai_visits", ["lead_id"])

    _tenant_table(
        "sai_leads",
        [
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("risk_notes", sa.Text(), nullable=True),
            sa.Column("budget_signal", sa.Text(), nullable=True),
            sa.Column("budget_amount_cents", sa.Integer(), nullable=True),
        ],
    )

    _tenant_table(
        "sai_lead_needs",
        [
            sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("need_type", sa.String(64), nullable=False),
            sa.Column("details", sa.Text(), nullable=True),
            sa.Column("quantity", sa.Integer(), nullable=True),
        ],
    )
    op.create_index("sai_lead_needs_lead_idx", "sai_lead_needs", ["lead_id"])
    op.create_index("sai_lead_needs_type_idx", "sai_lead_needs", ["need_type"])

    _tenant_table(
        "sai_lead_contacts",
        [
            sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("contact_key", sa.String(128), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("role", sa.String(64), nullable=True),
        ],
    )
    op.create_index("sai_lead_contacts_lead_idx", "sai_lead_contacts", ["lead_id"])
    op.create_index("sai_lead_contacts_key_idx", "sai_lead_contacts", ["contact_key"])

    _tenant_table(
        "sai_follow_up_tasks",
        [
            sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("task_key", sa.String(128), nullable=False),
            sa.Column("title", sa.Text(), nullable=True),
            sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("due_date", sa.Date(), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        ],
    )
    op.create_index("sai_follow_up_tasks_lead_idx", "sai_follow_up_tasks", ["lead_id"])
    op.create_index("sai_follow_up_tasks_key_idx", "sai_follow_up_tasks", ["task_key"])

    _tenant_table(
        "sai_minutes_tasks",
        [
            sa.Column("visit_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("payload", postgresql.JSONB(), nullable=False),
        ],
    )
    op.create_index("sai_minutes_tasks_visit_idx", "sai_minutes_tasks", ["visit_id"])

    _tenant_table(
        "sai_crm_field_locks",
        [
            sa.Column("target_object", sa.String(64), nullable=False),
            sa.Column("target_field", sa.String(64), nullable=False),
            sa.Column("target_key", sa.String(128), nullable=True),
            sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("reason", sa.Text(), nullable=True),
        ],
    )
    op.create_index("sai_crm_field_locks_obj_idx", "sai_crm_field_locks", ["target_object"])


def downgrade() -> None:
    for name in (
        "sai_crm_field_locks",
        "sai_minutes_tasks",
        "sai_follow_up_tasks",
        "sai_lead_contacts",
        "sai_lead_needs",
        "sai_leads",
        "sai_visits",
    ):
        op.drop_table(name)
