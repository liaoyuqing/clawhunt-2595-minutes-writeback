"""写回服务：校验 preview_id、比对 updated_at、落库。

流程：
  1. 写回请求必须带 preview_id（入口层校验）；缺失直接 422，不退化成「没预览也照写」。
  2. 从缓存取预览：不存在 404 PREVIEW_NOT_FOUND；已过期 409 PREVIEW_EXPIRED。
  3. 比对本次预览涉及对象的 updated_at：任一不相等即 409 PREVIEW_STALE，
     并列出变化的 target_object 与 key；比较用「不相等即失效」，时钟回拨也能挡住。
     比对前对涉及行加行级锁（SELECT ... FOR UPDATE），锁一直持有到提交，
     避免「检查时没变、提交前被别人改掉」的 TOCTOU 竞态。
  4. 预览时不存在、写回前已被别人创建的同键记录同样算失效。
  5. 写回请求里手工塞了锁定字段直接 422，不静默忽略。
  6. 通过校验后按预览逐项落库：create 建行、update 改字段，均为真实持久化。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.orm import Session

from .crm_stub import CrmClient
from .errors import ConflictError, ValidationError
from .mapping import MappingSpec


@dataclass
class WriteBackItem:
    """写回请求里的一条。"""

    target_object: str
    target_field: str
    target_key: str
    new_value: Any


def diff_snapshots(snapshots, current_of):
    """纯函数：比对预览快照与当前 updated_at，返回变化清单。

    snapshots 每项含 target_object / target_key / updated_at / exists；
    current_of(snapshot) 返回当前记录的 updated_at ISO 字符串，记录不存在时返回 None。
    判定规则：记录应存在却查无 -> deleted；预览时不存在而如今存在 -> created；
    两侧都存在但 updated_at 不相等（含时钟回拨）-> updated。空列表表示预览仍有效。
    """
    changed: list[dict[str, Any]] = []
    for snap in snapshots:
        target = snap.get("target_object", "")
        expected = snap.get("updated_at")
        exists = bool(snap.get("exists"))
        actual = current_of(snap)
        if actual is None:
            if exists:
                changed.append({
                    "target_object": target,
                    "target_key": snap.get("target_key"),
                    "expected_updated_at": expected,
                    "actual_updated_at": None,
                    "change": "deleted",
                })
            continue
        if not exists:
            changed.append({
                "target_object": target,
                "target_key": snap.get("target_key"),
                "expected_updated_at": None,
                "actual_updated_at": actual,
                "change": "created",
            })
            continue
        if actual != expected:
            changed.append({
                "target_object": target,
                "target_key": snap.get("target_key"),
                "expected_updated_at": expected,
                "actual_updated_at": actual,
                "change": "updated",
            })
    return changed


def _as_uuid(value: Any) -> uuid.UUID | None:
    """把字符串形式的 UUID 转成 uuid.UUID；非法返回 None。"""
    if isinstance(value, uuid.UUID):
        return value
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _column_of(model: Any, name: str) -> Any:
    """按列名取 SQLAlchemy Column。"""
    return model.__table__.columns[name]


def _coerce(model: Any, column_name: str, value: Any) -> Any:
    """把 JSON 里的值还原成目标列的类型（日期 / UUID / 文本）。"""
    if value is None:
        return None
    column = _column_of(model, column_name)
    if isinstance(column.type, sa.Date) and not isinstance(column.type, sa.DateTime):
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError as exc:
            raise ValidationError(
                "VALUE_TYPE_INVALID",
                "字段 " + column_name + " 需要 YYYY-MM-DD 日期，收到：" + str(value),
            ) from exc
    try:
        uuid_type = sa.Uuid
    except AttributeError:  # pragma: no cover - 老版本 SQLAlchemy
        uuid_type = None
    is_uuid = (uuid_type is not None and isinstance(column.type, uuid_type)) or (
        column_name == "id" or column_name.endswith("_id")
    )
    if is_uuid:
        parsed = _as_uuid(value)
        if parsed is None:
            raise ValidationError(
                "VALUE_TYPE_INVALID",
                "字段 " + column_name + " 需要 UUID，收到：" + str(value),
            )
        return parsed
    if isinstance(value, str):
        return value
    return value


class WriteBackService:
    """写回逻辑。"""

    def __init__(self, session: Session, mapping: MappingSpec, crm: CrmClient) -> None:
        self.session = session
        self.mapping = mapping
        self.crm = crm

    # ------------------------------------------------------------------ stale

    def check_stale(self, preview: dict[str, Any]) -> list[dict[str, Any]]:
        """比对 updated_at；返回变化清单，空列表表示预览仍有效。"""
        lead_id = _as_uuid(preview.get("lead_id"))
        snapshots = [s for s in preview.get("snapshots", []) if s.get("target_object", "") in self.mapping.targets]

        def current_of(snap: dict[str, Any]) -> str | None:
            rule = self.mapping.targets[snap.get("target_object", "")]
            record = self._locate_for_snapshot(rule, snap, lead_id, lock=True)
            if record is None or record.updated_at is None:
                return None
            return record.updated_at.isoformat()

        return diff_snapshots(snapshots, current_of)

    def _locate_for_snapshot(
        self, rule: Any, snap: dict[str, Any], lead_id: Any, lock: bool = False
    ) -> Any:
        """按快照定位 CRM 记录；lock=True 时加行级锁（FOR UPDATE）。"""
        model = CrmClient.MODEL_BY_TARGET.get(rule.name)
        if model is None:
            return None
        if rule.merge is None:
            record_id = _as_uuid(snap.get("record_id"))
            if record_id is None:
                return None
            obj = self.session.get(model, record_id, with_for_update=lock)
            if obj is None or obj.deleted_at is not None:
                return None
            return self.crm._to_record(rule.name, obj, self._columns(rule))
        key = snap.get("target_key")
        return self._find_by_merge_key(rule, key, lead_id, self._columns(rule), lock=lock)

    def _find_by_merge_key(
        self, rule: Any, key: str, lead_id: Any, columns: list[str], lock: bool = False
    ) -> Any:
        """按 (线索, 归并键) 找一条记录；lock=True 时加行级锁。"""
        model = CrmClient.MODEL_BY_TARGET.get(rule.name)
        if model is None or rule.merge is None:
            return None
        query = select(model).where(model.deleted_at.is_(None))
        if lead_id is not None and hasattr(model, "lead_id"):
            query = query.where(model.lead_id == lead_id)
        query = query.where(getattr(model, rule.merge.key_column) == key)
        if lock:
            query = query.with_for_update()
        obj = self.session.execute(query).scalars().first()
        if obj is None:
            return None
        return self.crm._to_record(rule.name, obj, columns)

    @staticmethod
    def _columns(rule: Any) -> list[str]:
        return [f.column for f in rule.fields.values()]

    # ------------------------------------------------------------------ locked

    def assert_no_locked_field(self, items: list[WriteBackItem]) -> None:
        """写回请求里手工塞了锁定字段 -> 422，不静默忽略。"""
        locks = self.crm.get_field_locks(self.session)
        offenders = []
        for item in items:
            for lock in locks:
                if lock.matches(item.target_object, item.target_field, item.target_key):
                    offenders.append({
                        "target_object": item.target_object,
                        "target_field": item.target_field,
                        "target_key": item.target_key,
                    })
                    break
        if offenders:
            raise ValidationError(
                "FIELD_LOCKED",
                "写回请求包含被人工锁定的字段，已拒绝执行",
                {"locked_items": offenders},
            )

    # ------------------------------------------------------------------- write

    def write(
        self, preview: dict[str, Any], requested: list[WriteBackItem] | None
    ) -> dict[str, Any]:
        """按预览逐项落库。requested 为 None 时取预览里全部 create/update 项。"""
        cached_items = preview.get("items", [])
        index: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in cached_items:
            index[(item.get("target_object"), item.get("target_field"), item.get("target_key"))] = item

        if requested is None:
            selected = [
                WriteBackItem(
                    target_object=item["target_object"],
                    target_field=item["target_field"],
                    target_key=item["target_key"],
                    new_value=item.get("new_value"),
                )
                for item in cached_items
                if item.get("operation") in ("create", "update")
            ]
            cached_for = {
                (i.target_object, i.target_field, i.target_key): index[
                    (i.target_object, i.target_field, i.target_key)
                ]
                for i in selected
            }
        else:
            selected = list(requested)
            cached_for = {}
            for item in selected:
                cached = index.get((item.target_object, item.target_field, item.target_key))
                if cached is None:
                    raise ValidationError(
                        "ITEM_NOT_IN_PREVIEW",
                        "写回项不在该 preview 的差异清单里",
                        {
                            "target_object": item.target_object,
                            "target_field": item.target_field,
                            "target_key": item.target_key,
                        },
                    )
                cached_for[(item.target_object, item.target_field, item.target_key)] = cached

        # 锁定字段优先判定：即使预览里它是 skip，手工塞进来也按 FIELD_LOCKED 拒绝。
        self.assert_no_locked_field(selected)

        if requested is not None:
            for item in selected:
                cached = cached_for[(item.target_object, item.target_field, item.target_key)]
                if cached.get("operation") == "skip":
                    raise ValidationError(
                        "ITEM_NOT_WRITABLE",
                        "写回项在预览中为 skip，不能写回",
                        {
                            "target_object": item.target_object,
                            "target_field": item.target_field,
                            "target_key": item.target_key,
                        },
                    )

        written = 0
        skipped = 0
        details: list[dict[str, Any]] = []
        created_objects: dict[tuple[str, str], Any] = {}

        for item in selected:
            rule = self.mapping.targets.get(item.target_object)
            if rule is None:
                raise ValidationError(
                    "TARGET_UNKNOWN",
                    "未知的目标对象类型：" + str(item.target_object),
                    {"target_object": item.target_object},
                )
            field_rule = rule.fields.get(item.target_field)
            if field_rule is None:
                raise ValidationError(
                    "FIELD_UNKNOWN",
                    "目标对象 " + str(item.target_object) + " 没有字段 " + str(item.target_field),
                    {"target_object": item.target_object, "target_field": item.target_field},
                )
            cached = cached_for[(item.target_object, item.target_field, item.target_key)]
            new_value = item.new_value if item.new_value is not None else cached.get("new_value")
            if cached.get("operation") == "create":
                object_key = (item.target_object, item.target_key)
                obj = created_objects.get(object_key)
                if obj is None:
                    obj = self._create_object(rule, item.target_key, cached, preview, new_value=None)
                    created_objects[object_key] = obj
                    details.append({
                        "target_object": item.target_object,
                        "target_key": item.target_key,
                        "record_id": str(obj.id),
                        "status": "created",
                    })
                setattr(obj, field_rule.column, _coerce(type(obj), field_rule.column, new_value))
                written += 1
            else:
                obj = self._locate_for_write(rule, item.target_key, preview, cached)
                if obj is None:
                    skipped += 1
                    details.append({
                        "target_object": item.target_object,
                        "target_field": item.target_field,
                        "target_key": item.target_key,
                        "status": "skipped",
                        "reason": "目标记录不存在或不属于本次上下文",
                    })
                    continue
                setattr(obj, field_rule.column, _coerce(type(obj), field_rule.column, new_value))
                written += 1
                details.append({
                    "target_object": item.target_object,
                    "target_field": item.target_field,
                    "target_key": item.target_key,
                    "record_id": str(obj.id),
                    "status": "written",
                })

        self.session.flush()
        return {"written_count": written, "skipped_count": skipped, "details": details}

    def _create_object(
        self,
        rule: Any,
        key: str,
        cached: dict[str, Any],
        preview: dict[str, Any],
        new_value: Any,
    ) -> Any:
        """按预览里记录的建行值新建一条记录。"""
        model = CrmClient.MODEL_BY_TARGET.get(rule.name)
        if model is None or rule.merge is None:
            raise ValidationError("TARGET_UNKNOWN", "无法新建目标对象：" + rule.name)
        values: dict[str, Any] = {}
        create_values = cached.get("create_values") or {}
        for column, value in create_values.items():
            values[column] = _coerce(model, column, value)
        values.setdefault(rule.merge.key_column, key)
        values["id"] = uuid.uuid4()
        values["org_id"] = _as_uuid(preview.get("org_id"))
        values["site_id"] = _as_uuid(preview.get("site_id"))
        values["created_by"] = _as_uuid(preview.get("created_by"))
        if hasattr(model, "lead_id"):
            values["lead_id"] = _as_uuid(preview.get("lead_id"))
        obj = model(**values)
        self.session.add(obj)
        return obj

    def _locate_for_write(
        self, rule: Any, key: str, preview: dict[str, Any], cached: dict[str, Any]
    ) -> Any:
        """update 时定位既有记录（优先用预览快照里的记录 id）。"""
        model = CrmClient.MODEL_BY_TARGET.get(rule.name)
        if model is None:
            return None
        if rule.merge is None:
            record_id = _as_uuid(key)
            if record_id is None:
                return None
            obj = self.session.get(model, record_id)
            if obj is None or obj.deleted_at is not None:
                return None
            return obj
        record_id = None
        for snap in preview.get("snapshots", []):
            if snap.get("target_object") == rule.name and snap.get("target_key") == key:
                record_id = snap.get("record_id")
                break
        lead_id = _as_uuid(preview.get("lead_id"))
        obj = self.session.get(model, _as_uuid(record_id)) if record_id else None
        if obj is None or obj.deleted_at is not None:
            record = self._find_by_merge_key(rule, key, lead_id, self._columns(rule))
            if record is None:
                return None
            obj = self.session.get(model, record.record_id)
        return obj


def stale_error(preview_id: str, changed: list[dict[str, Any]]) -> ConflictError:
    """统一的 PREVIEW_STALE 错误体。"""
    return ConflictError(
        "PREVIEW_STALE",
        "预览生成后 CRM 数据已被他人修改，请重新生成预览",
        {"preview_id": preview_id, "changed": changed},
    )