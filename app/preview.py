"""预览数据结构：差异条目、updated_at 快照、预览结果。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .preview_helpers import jsonable

OPERATIONS = ("create", "update", "skip")


@dataclass
class PreviewItem:
    """一行差异：一个 (目标对象, 归并键, 目标字段)。"""

    operation: str
    target_object: str
    target_field: str
    target_key: str
    current_value: Any = None
    new_value: Any = None
    reason: str = ""
    label: str = ""
    create_values: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """对外输出：必填六字段 + 便于核对的 target_key / label。"""
        return {
            "operation": self.operation,
            "target_object": self.target_object,
            "target_field": self.target_field,
            "target_key": self.target_key,
            "current_value": jsonable(self.current_value),
            "new_value": jsonable(self.new_value),
            "reason": self.reason,
            "label": self.label,
        }

    def to_cache(self) -> dict[str, Any]:
        """写回时要用：多带一份新建记录需要的列值，不对外暴露。"""
        data = self.to_dict()
        data["create_values"] = jsonable(self.create_values)
        return data


@dataclass
class Snapshot:
    """预览时某条 CRM 记录的 updated_at 快照，用于写回时判定失效。

    exists=False 表示预览时该记录尚不存在（create）；写回时若已出现同键记录，
    说明期间有人创建过，同样按失效处理。
    """

    target_object: str
    target_key: str
    record_id: str | None
    updated_at: str | None
    exists: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_object": self.target_object,
            "target_key": self.target_key,
            "record_id": self.record_id,
            "updated_at": self.updated_at,
            "exists": self.exists,
        }


@dataclass
class PreviewResult:
    """一次预览的完整结果。"""

    items: list[PreviewItem] = field(default_factory=list)
    snapshots: list[Snapshot] = field(default_factory=list)
    visit_id: str = ""
    task_id: str = ""
    lead_id: str = ""
    org_id: str = ""
    site_id: str = ""
    created_by: str = ""
    visit_date: str = ""
    default_owner_id: str = ""

    def to_cache(self) -> dict[str, Any]:
        """缓存形态（写回接口只认这份）。"""
        return {
            "visit_id": self.visit_id,
            "task_id": self.task_id,
            "lead_id": self.lead_id,
            "org_id": self.org_id,
            "site_id": self.site_id,
            "created_by": self.created_by,
            "visit_date": self.visit_date,
            "default_owner_id": self.default_owner_id,
            "items": [item.to_cache() for item in self.items],
            "snapshots": [snap.to_dict() for snap in self.snapshots],
        }
