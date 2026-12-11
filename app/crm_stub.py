"""CRM 读取接口桩。

依赖工单 S2-CRM（CRM 核心对象）尚未交付，本单按要求用接口桩先行。
本模块是「读取当前值 / 查询字段锁定元数据」的唯一入口：
  - 现在：从本单自带的 CRM 表读（sai_visits / sai_leads / sai_lead_needs 等）。
  - S2-CRM 就绪后：把 CrmClient 的方法换成真实 HTTP 客户端即可，
    预览、失效判定、写回三段逻辑完全不变（见 README「对接点」）。

所有记录都带 updated_at（数据库 timestamptz，微秒精度），写回时用它判定预览是否过期。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from .errors import NotFoundError
from .models import CrmFieldLock, FollowUpTask, Lead, LeadContact, LeadNeed, Visit


@dataclass
class CrmRecord:
    """桩返回的统一记录结构。"""

    target_object: str
    target_key: str
    record_id: uuid.UUID
    values: dict[str, Any] = field(default_factory=dict)
    updated_at: datetime | None = None


@dataclass
class FieldLock:
    """字段级人工锁定标记。"""

    target_object: str
    target_field: str
    target_key: str | None = None
    reason: str | None = None

    def matches(self, target_object: str, target_field: str, target_key: str) -> bool:
        """判断某个 (对象, 字段, 记录) 是否被本条锁定覆盖。"""
        if self.target_object != target_object:
            return False
        if self.target_field != "*" and self.target_field != target_field:
            return False
        if self.target_key is None or self.target_key == "*":
            return True
        return self.target_key == target_key


class CrmClient:
    """CRM 侧读写接口桩。"""

    MODEL_BY_TARGET = {
        "visit_record": Visit,
        "lead": Lead,
        "lead_need": LeadNeed,
        "lead_contact": LeadContact,
        "follow_up_task": FollowUpTask,
    }

    MERGE_KEY_BY_TARGET = {
        "visit_record": "id",
        "lead": "id",
        "lead_need": "need_type",
        "lead_contact": "contact_key",
        "follow_up_task": "task_key",
    }

    @staticmethod
    def _serialize(value: Any) -> Any:
        if isinstance(value, (datetime, date, uuid.UUID)):
            return value
        return value

    @classmethod
    def _model_columns(cls, model: Any) -> set[str]:
        return set(inspect(model).columns.keys())

    @classmethod
    def _to_record(cls, target: str, obj: Any, columns: list[str]) -> CrmRecord:
        available = cls._model_columns(type(obj))
        values: dict[str, Any] = {}
        for column in columns:
            if column in available:
                values[column] = cls._serialize(getattr(obj, column, None))
        key_attr = cls.MERGE_KEY_BY_TARGET[target]
        key = str(getattr(obj, key_attr))
        return CrmRecord(
            target_object=target,
            target_key=key,
            record_id=obj.id,
            values=values,
            updated_at=obj.updated_at,
        )

    def get_visit(self, session: Session, visit_id: uuid.UUID, columns: list[str]) -> CrmRecord:
        """按 id 读取拜访记录。"""
        obj = session.get(Visit, visit_id)
        if obj is None or obj.deleted_at is not None:
            raise NotFoundError("VISIT_NOT_FOUND", f"拜访记录不存在：{visit_id}")
        return self._to_record("visit_record", obj, columns)

    def get_lead(self, session: Session, lead_id: uuid.UUID, columns: list[str]) -> CrmRecord:
        """按 id 读取线索。"""
        obj = session.get(Lead, lead_id)
        if obj is None or obj.deleted_at is not None:
            raise NotFoundError("LEAD_NOT_FOUND", f"线索不存在：{lead_id}")
        return self._to_record("lead", obj, columns)

    def list_merged(
        self, session: Session, target: str, lead_id: uuid.UUID, columns: list[str]
    ) -> list[CrmRecord]:
        """读取某类明细对象在该线索下的全部记录（按归并键定位用）。"""
        model = self.MODEL_BY_TARGET.get(target)
        if model is None:
            raise NotFoundError("CRM_TARGET_UNKNOWN", f"未知的目标对象类型：{target}")
        stmt = select(model).where(model.deleted_at.is_(None))
        if hasattr(model, "lead_id"):
            stmt = stmt.where(model.lead_id == lead_id)
        rows = session.execute(stmt).scalars().all()
        return [self._to_record(target, obj, columns) for obj in rows]

    def get_field_locks(self, session: Session) -> list[FieldLock]:
        """读取全部字段级人工锁定元数据。"""
        stmt = select(CrmFieldLock).where(
            CrmFieldLock.deleted_at.is_(None), CrmFieldLock.locked.is_(True)
        )
        rows = session.execute(stmt).scalars().all()
        return [
            FieldLock(
                target_object=row.target_object,
                target_field=row.target_field,
                target_key=row.target_key,
                reason=row.reason,
            )
            for row in rows
        ]


def build_crm_client() -> CrmClient:
    """工厂：真实 CRM 接入后在此切换实现。"""
    return CrmClient()
