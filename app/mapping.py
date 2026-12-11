"""映射规则加载与校验。

映射规则唯一事实源是 sai_minutes_mapping.yaml；改映射只改 yaml，不改代码。
缺键在加载时直接报错，避免服务带着残缺规则启动。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class MappingError(RuntimeError):
    """映射配置非法。"""


@dataclass(frozen=True)
class FieldRule:
    """一个目标字段的映射规则。"""

    name: str
    label: str
    column: str
    source: str
    type: str
    aggregate: str | None = None
    filter: dict[str, Any] = field(default_factory=dict)
    resolve: str | None = None
    default_source: str | None = None


@dataclass(frozen=True)
class MergeRule:
    """合并类子对象的归并与新建规则。

    key_column: 归并键所在列（need_type / contact_key / task_key）。
    key_source: 从纪要条目里取归并键的候选字段，按顺序取第一个非空值。
    create_values: 新建记录时，除归并键外还需要从条目里带过去的列 -> 来源字段。
    """

    key_column: str
    key_source: tuple[str, ...]
    dedupe: str = "by_key"
    create_values: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TargetRule:
    """一个目标对象的映射规则。"""

    name: str
    description: str
    table: str
    identity_column: str
    source: str | None = None
    parent: str | None = None
    filter: dict[str, Any] = field(default_factory=dict)
    merge: MergeRule | None = None
    fields: dict[str, FieldRule] = field(default_factory=dict)


@dataclass(frozen=True)
class MappingSpec:
    """整份映射配置。"""

    version: str
    namespace: str
    timezone: str
    source_fields: dict[str, str]
    targets: dict[str, TargetRule]
    path: str | None = None


def _require(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise MappingError("映射配置缺少必填键 " + str(key) + "（位置：" + where + "）")
    return mapping[key]


def load_mapping(path: str | Path) -> MappingSpec:
    """读取并校验映射配置。

    映射文件路径只来自环境变量 SAI_MAPPING_FILE（默认仓库根的 sai_minutes_mapping.yaml）。
    映射规则是非密钥业务数据，不含连接串/口令；读取前校验路径必须落在仓库根内，防止
    路径被改成任意文件。任何 shell 拼接都不参与，环境变量只当路径字符串使用。
    """
    root = Path(__file__).resolve().parent.parent
    file_path = Path(path)
    if not file_path.is_absolute():
        file_path = root / file_path
    resolved = file_path.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise MappingError("映射文件必须位于仓库根目录内：" + str(resolved)) from exc
    if not resolved.is_file():
        raise MappingError("映射文件不存在：" + str(resolved))
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    origin = str(resolved)
    if not isinstance(raw, dict):
        raise MappingError("映射配置顶层必须是对象")

    version = str(_require(raw, "version", "顶层"))
    namespace = str(_require(raw, "namespace", "顶层"))
    timezone = str(raw.get("timezone", "Asia/Shanghai"))
    source_fields = dict(_require(raw, "source_fields", "顶层"))
    raw_targets = _require(raw, "targets", "顶层")
    if not isinstance(raw_targets, dict) or not raw_targets:
        raise MappingError("映射配置 targets 必须是非空对象")

    targets: dict[str, TargetRule] = {}
    for target_name, target_cfg in raw_targets.items():
        where = "targets." + str(target_name)
        if not isinstance(target_cfg, dict):
            raise MappingError(where + " 必须是对象")
        description = str(_require(target_cfg, "description", where))
        table = str(_require(target_cfg, "table", where))
        identity_column = str(target_cfg.get("identity_column", "id"))

        merge = None
        if target_cfg.get("merge"):
            merge_cfg = target_cfg["merge"]
            mwhere = where + ".merge"
            key_column = str(_require(merge_cfg, "key_column", mwhere))
            key_source = tuple(str(x) for x in _require(merge_cfg, "key_source", mwhere))
            if not key_source:
                raise MappingError(mwhere + ".key_source 不能为空")
            merge = MergeRule(
                key_column=key_column,
                key_source=key_source,
                dedupe=str(merge_cfg.get("dedupe", "by_key")),
                create_values=dict(merge_cfg.get("create_values") or {}),
            )

        raw_fields = _require(target_cfg, "fields", where)
        if not isinstance(raw_fields, dict) or not raw_fields:
            raise MappingError(where + ".fields 必须是非空对象")
        fields: dict[str, FieldRule] = {}
        for field_name, field_cfg in raw_fields.items():
            fwhere = where + ".fields." + str(field_name)
            if not isinstance(field_cfg, dict):
                raise MappingError(fwhere + " 必须是对象")
            filter_cfg = field_cfg.get("filter") or {}
            fields[str(field_name)] = FieldRule(
                name=str(field_name),
                label=str(field_cfg.get("label", field_name)),
                column=str(_require(field_cfg, "column", fwhere)),
                source=str(_require(field_cfg, "source", fwhere)),
                type=str(_require(field_cfg, "type", fwhere)),
                aggregate=(str(field_cfg["aggregate"]) if field_cfg.get("aggregate") else None),
                filter=dict(filter_cfg),
                resolve=(str(field_cfg["resolve"]) if field_cfg.get("resolve") else None),
                default_source=(
                    str(field_cfg["default_source"]) if field_cfg.get("default_source") else None
                ),
            )

        targets[str(target_name)] = TargetRule(
            name=str(target_name),
            description=description,
            table=table,
            identity_column=identity_column,
            source=(str(target_cfg["source"]) if target_cfg.get("source") else None),
            parent=(str(target_cfg["parent"]) if target_cfg.get("parent") else None),
            filter=dict(target_cfg.get("filter") or {}),
            merge=merge,
            fields=fields,
        )

    return MappingSpec(
        version=version,
        namespace=namespace,
        timezone=timezone,
        source_fields=source_fields,
        targets=targets,
        path=origin,
    )