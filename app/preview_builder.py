"""预览构建器：把结构化纪要 + CRM 当前值 变成逐条差异。

设计要点：
  - 差异粒度是「一行一个 (目标对象, 归并键, 目标字段)」：一条需求一行、一个联系人一行。
  - operation 只有 create / update / skip 三种取值。
  - 合并类子对象（lead_need / lead_contact / follow_up_task）按 yaml 的 merge 键
    定位既有记录：命中即 update，绝不重复 create；纪要里同类条目出现多次先按归并键合并。
  - 目标字段被人工锁定（字段级元数据）时 operation=skip，new_value 不展示变化，reason 说明锁定。
  - 相对时间（下周三 / 月底前 / 本周五 / 三天内 / 下个月初）以拜访日期为基准换算成具体日期。
"""
from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from .crm_stub import CrmClient, CrmRecord, FieldLock
from .errors import ValidationError
from .mapping import FieldRule, MappingSpec, TargetRule
from .preview import PreviewItem, PreviewResult, Snapshot
from .preview_helpers import aggregate, jsonable, merge_key, normalize, pick, text_of
from .relative_dates import RelativeDateError, resolve_relative_date

FALLBACK_KEY_FIELDS = ("text", "title", "details", "name", "need_type")
LOCK_SKIP_REASON = "字段被人工锁定，需在 CRM 侧解锁后重试"
UNCHANGED_SKIP_REASON = "值与 CRM 当前值一致，无需写回"


def find_lock(locks: list[FieldLock], target: str, field_name: str, key: str) -> FieldLock | None:
    """找出覆盖该 (对象, 字段, 记录) 的锁定标记。"""
    for lock in locks:
        if lock.matches(target, field_name, key):
            return lock
    return None


def lock_reason(lock: FieldLock) -> str:
    """锁定项的 skip 理由。"""
    if lock.reason:
        return LOCK_SKIP_REASON + "（锁定备注：" + str(lock.reason) + "）"
    return LOCK_SKIP_REASON


def _stringify(value: Any) -> str:
    """把任意来源值压成一段文本；结构化对象退化为 JSON 文本。"""
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    text = text_of(value)
    if text:
        return text
    if hasattr(value, "hex") and hasattr(value, "int"):
        return str(value)
    try:
        return json.dumps(jsonable(value), ensure_ascii=False, sort_keys=True)
    except TypeError:
        return str(value)


def _values_of(payload: dict[str, Any], field_rule: FieldRule) -> list[Any]:
    """取某个来源字段的原始值列表。"""
    raw = payload.get(field_rule.source)
    if raw in (None, ""):
        return []
    if isinstance(raw, list):
        return list(raw)
    return [raw]


def _aggregate_texts(values: list[Any], mode: str | None) -> Any:
    """把多段来源值按 yaml 指定的方式合并。"""
    texts = [_stringify(v) for v in values]
    texts = [t for t in texts if t]
    if not texts:
        return None
    return aggregate(texts, mode)


class PreviewBuilder:
    """把纪要 payload 与 CRM 当前值合成逐条差异。"""

    def __init__(self, session: Session, mapping: MappingSpec, crm: CrmClient) -> None:
        self.session = session
        self.mapping = mapping
        self.crm = crm

    def build(
        self,
        visit_id: str,
        task_id: str,
        payload: dict[str, Any],
        lead_id: str,
        org_id: str,
        site_id: str,
        created_by: str,
        visit_date: date,
        visit_owner_id: str,
        visit_summary: str | None,
        visit_awaiting: str | None,
    ) -> PreviewResult:
        """构建预览结果。"""
        locks = self.crm.get_field_locks(self.session)
        result = PreviewResult(
            visit_id=visit_id,
            task_id=task_id,
            lead_id=lead_id,
            org_id=org_id,
            site_id=site_id,
            created_by=created_by,
            visit_date=visit_date.isoformat(),
            default_owner_id=visit_owner_id,
        )
        for rule in self.mapping.targets.values():
            if rule.name == "visit_record":
                self._build_visit(result, rule, payload, locks, visit_summary, visit_awaiting)
            elif rule.name == "lead":
                self._build_lead(result, rule, payload, locks)
            else:
                self._build_merged(result, rule, payload, locks, visit_date, visit_owner_id)
        return result

    # ------------------------------------------------------------ visit record

    def _build_visit(
        self,
        result: PreviewResult,
        rule: TargetRule,
        payload: dict[str, Any],
        locks: list[FieldLock],
        visit_summary: str | None,
        visit_awaiting: str | None,
    ) -> None:
        """拜访记录：正文取 summary；「待对方反馈」取 owner_side 为对方的后续动作。"""
        columns = [f.column for f in rule.fields.values()]
        record = self.crm.get_visit(self.session, uuid.UUID(result.visit_id), columns)
        self._append_snapshot(result, rule.name, record, record.target_key)
        for field_name, field_rule in rule.fields.items():
            current = record.values.get(field_rule.column)
            if field_rule.source == "summary":
                proposed = payload.get("summary")
                new_value = proposed if proposed not in (None, "") else current
                suffix = ""
            elif field_rule.source == "next_steps":
                steps = self._filtered_items(payload, rule, source="next_steps", filters=field_rule.filter)
                texts = [_stringify(text_of(step)) for step in steps]
                texts = [t for t in texts if t]
                new_value = aggregate(texts, field_rule.aggregate) if texts else current
                suffix = "（仅取 owner_side 为我方以外的动作）" if field_rule.filter else ""
            else:
                new_value = current
                suffix = ""
            self._emit(
                result, rule.name, field_name, field_rule, record.target_key,
                record.record_id, current, new_value, "", locks, suffix,
                existed=True,
            )

    # -------------------------------------------------------------------- lead

    def _build_lead(
        self,
        result: PreviewResult,
        rule: TargetRule,
        payload: dict[str, Any],
        locks: list[FieldLock],
    ) -> None:
        """线索：风险备注取异议清单；预算信号取 budget_signal。"""
        columns = [f.column for f in rule.fields.values()]
        record = self.crm.get_lead(self.session, uuid.UUID(result.lead_id), columns)
        self._append_snapshot(result, rule.name, record, record.target_key)
        for field_name, field_rule in rule.fields.items():
            current = record.values.get(field_rule.column)
            values = _values_of(payload, field_rule)
            if field_rule.source == "objections":
                values = [v if isinstance(v, str) else text_of(v) for v in values]
            proposed = _aggregate_texts(values, field_rule.aggregate)
            new_value = proposed if proposed not in (None, "") else current
            self._emit(
                result, rule.name, field_name, field_rule, record.target_key,
                record.record_id, current, new_value, "", locks, "",
                existed=True,
            )

    # ----------------------------------------------------------------- merged

    def _build_merged(
        self,
        result: PreviewResult,
        rule: TargetRule,
        payload: dict[str, Any],
        locks: list[FieldLock],
        visit_date: date,
        visit_owner_id: str,
    ) -> None:
        """合并类子对象：按归并键分组，命中既有记录即 update，否则 create。"""
        if rule.merge is None:
            raise ValidationError("MAPPING_INVALID", "合并类目标缺少 merge 规则：" + rule.name)
        entries = self._filtered_items(payload, rule)
        groups: dict[str, list[Any]] = {}
        for entry in entries:
            key = merge_key(rule.merge, entry, FALLBACK_KEY_FIELDS)
            groups.setdefault(key, []).append(entry)
        existing = self._existing_records(rule, result.lead_id)

        for key, group in groups.items():
            record = existing.get(key)
            create_values = self._create_values(rule, key, group)
            if record is not None:
                self._append_snapshot(result, rule.name, record, key)
            else:
                self._append_snapshot(result, rule.name, None, key)
            for field_name, field_rule in rule.fields.items():
                current = record.values.get(field_rule.column) if record else None
                new_value, suffix = self._merged_value(
                    field_rule, group, current, visit_date, visit_owner_id, rule
                )
                reason = self._merge_reason(rule, key, group, record is not None)
                self._emit(
                    result, rule.name, field_name, field_rule, key,
                    record.record_id if record else None, current, new_value,
                    reason, locks, suffix, existed=record is not None,
                    create_values=create_values,
                )

    def _filtered_items(
        self,
        payload: dict[str, Any],
        rule: TargetRule,
        *,
        source: str | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[Any]:
        """取 source 段落并按 filter 过滤；默认用 target 级别的 source / filter。"""
        source_name = source if source is not None else rule.source
        if source_name is None:
            return []
        active_filters = dict(rule.filter) if filters is None else dict(filters)
        raw = payload.get(source_name) or []
        if isinstance(raw, (str, dict)):
            raw = [raw]
        items = list(raw)
        if active_filters:
            items = [
                item
                for item in items
                if all(str(pick(item, k)) == str(v) for k, v in active_filters.items())
            ]
        return items

    def _merged_value(
        self,
        field_rule: FieldRule,
        group: list[Any],
        current: Any,
        visit_date: date,
        visit_owner_id: str,
        rule: TargetRule,
    ) -> tuple[Any, str]:
        """算某个合并类字段的新值；返回 (新值, 补充说明)。"""
        if field_rule.resolve == "relative_date":
            for entry in group:
                raw = pick(entry, field_rule.source)
                if raw in (None, ""):
                    continue
                try:
                    resolved = resolve_relative_date(str(raw), visit_date)
                except RelativeDateError as exc:
                    raise ValidationError(
                        "RELATIVE_DATE_UNSUPPORTED",
                        "无法换算的相对时间：" + str(raw),
                        {"text": str(raw), "detail": str(exc)},
                    ) from exc
                suffix = "；" + resolved.reason
                return resolved.value, suffix
            return None, ""

        if field_rule.default_source == "visit.owner_id":
            for entry in group:
                raw = pick(entry, field_rule.source)
                if raw not in (None, ""):
                    return raw, ""
            return visit_owner_id, "；负责人默认取拜访负责人"

        values: list[Any] = []
        for entry in group:
            raw = pick(entry, field_rule.source)
            if raw not in (None, ""):
                values.append(raw)
        proposed = _aggregate_texts(values, field_rule.aggregate)
        if proposed in (None, ""):
            return current, ""
        return proposed, ""

    def _merge_reason(
        self, rule: TargetRule, key: str, group: list[Any], existed: bool
    ) -> str:
        """update / create 的 reason，写明归并键与合并次数。"""
        if rule.merge is None:
            return ""
        if existed:
            reason = (
                "按归并键 " + rule.merge.key_column + "=" + key
                + " 命中既有记录，更新该字段而不是新增记录"
            )
        else:
            reason = (
                "按归并键 " + rule.merge.key_column + "=" + key
                + " 未命中既有记录，新建该记录"
            )
        if len(group) > 1:
            reason += "；纪要中同类条目出现 " + str(len(group)) + " 次，已合并为一项"
        return reason

    def _create_values(self, rule: TargetRule, key: str, group: list[Any]) -> dict[str, Any]:
        """新建记录时除归并键外还要带上的列值。"""
        if rule.merge is None:
            return {}
        values: dict[str, Any] = {rule.merge.key_column: key}
        for column, source in rule.merge.create_values.items():
            value: Any = None
            for entry in group:
                candidate = pick(entry, source)
                if candidate not in (None, ""):
                    value = _stringify(candidate)
                    break
            if value in (None, ""):
                value = _stringify(text_of(group[0])) if group else ""
            values[column] = value
        if "name" in values and not values["name"]:
            values["name"] = key
        return values

    def _existing_records(self, rule: TargetRule, lead_id: str) -> dict[str, CrmRecord]:
        """按归并键索引该线索下已有的记录；同键多条时取第一条作为主记录。"""
        if rule.merge is None:
            return {}
        columns = [f.column for f in rule.fields.values()]
        records = self.crm.list_merged(self.session, rule.name, uuid.UUID(lead_id), columns)
        out: dict[str, CrmRecord] = {}
        for record in records:
            out.setdefault(record.target_key, record)
        return out

    # ------------------------------------------------------------------- emit

    def _append_snapshot(
        self, result: PreviewResult, target: str, record: CrmRecord | None, key: str
    ) -> None:
        """每类记录只记一条 updated_at 快照。"""
        for snap in result.snapshots:
            if snap.target_object == target and snap.target_key == key:
                return
        if record is None:
            result.snapshots.append(
                Snapshot(target_object=target, target_key=key, record_id=None, updated_at=None, exists=False)
            )
            return
        result.snapshots.append(
            Snapshot(
                target_object=target,
                target_key=key,
                record_id=str(record.record_id),
                updated_at=record.updated_at.isoformat() if record.updated_at else None,
                exists=True,
            )
        )

    def _emit(
        self,
        result: PreviewResult,
        target: str,
        field_name: str,
        field_rule: FieldRule,
        key: str,
        record_id: Any,
        current: Any,
        new_value: Any,
        base_reason: str,
        locks: list[FieldLock],
        suffix: str = "",
        *,
        existed: bool,
        create_values: dict[str, Any] | None = None,
    ) -> None:
        """生成一行差异并决定 operation。"""
        lock = find_lock(locks, target, field_name, key)
        if lock is not None:
            result.items.append(PreviewItem(
                operation="skip",
                target_object=target,
                target_field=field_name,
                target_key=key,
                current_value=current,
                new_value=current,
                reason=lock_reason(lock),
                label=field_rule.label,
            ))
            return
        if normalize(new_value) == normalize(current):
            result.items.append(PreviewItem(
                operation="skip",
                target_object=target,
                target_field=field_name,
                target_key=key,
                current_value=current,
                new_value=current,
                reason=(base_reason + "；" if base_reason else "") + UNCHANGED_SKIP_REASON,
                label=field_rule.label,
            ))
            return
        operation = "update" if existed else "create"
        reason = base_reason
        if suffix:
            reason = (reason + suffix) if reason else suffix.lstrip("；")
        if not reason:
            reason = "按映射规则写回目标字段「" + field_rule.label + "」"
        result.items.append(PreviewItem(
            operation=operation,
            target_object=target,
            target_field=field_name,
            target_key=key,
            current_value=current,
            new_value=new_value,
            reason=reason,
            label=field_rule.label,
            create_values=dict(create_values or {}) if operation == "create" else {},
        ))
