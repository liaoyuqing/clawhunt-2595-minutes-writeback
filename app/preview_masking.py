"""预览输出的字段脱敏（可选，配置驱动）。

按字段名把 current_value / new_value 替换为 ***，避免敏感 CRM 值下发到前端。
配置项 PREVIEW_MASK_FIELDS 逗号分隔（例如 budget_signal,role）；为空表示不脱敏。
脱敏只作用于接口响应，缓存里保留原值供写回使用。
"""
from __future__ import annotations

from typing import Any, Iterable

MASK = "***"


def mask_item(item: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    """返回脱敏副本：仅当 target_field 命中配置且值非空时替换。"""
    out = dict(item)
    names = set(fields)
    if item.get("target_field") in names:
        if out.get("current_value") not in (None, ""):
            out["current_value"] = MASK
        if out.get("new_value") not in (None, ""):
            out["new_value"] = MASK
    return out


def mask_items(items: list[dict[str, Any]], fields: Iterable[str]) -> list[dict[str, Any]]:
    """批量脱敏。"""
    return [mask_item(item, fields) for item in items]
