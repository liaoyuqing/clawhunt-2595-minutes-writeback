"""预览构建辅助函数（被 preview_builder 调用）。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .errors import ValidationError
from .mapping import MergeRule


def pick(item: Any, key: str) -> Any:
    """从来源条目里取一个键的值。"""
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def text_of(item: Any) -> str:
    """把列表条目压成一段文本。"""
    if isinstance(item, str):
        return item
    for key in ("text", "value", "content", "description", "detail", "details"):
        value = pick(item, key)
        if isinstance(value, str) and value:
            return value
    return ""


def aggregate(values: list[Any], mode: str | None) -> Any:
    """按 yaml 指定的聚合方式合并多段文本。"""
    texts = [v if isinstance(v, str) else ("" if v is None else str(v)) for v in values]
    texts = [t for t in texts if t != ""]
    if mode == "join_semicolon":
        return "；".join(texts)
    if mode == "join_lines":
        return "\n".join(texts)
    if not texts:
        return None
    return texts[0] if len(texts) == 1 else texts


def normalize(value: Any) -> Any:
    """比较用的归一化：None 与空串等价，日期与 UUID 转字符串。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return value.strip()
    return str(value)


def jsonable(value: Any) -> Any:
    """转成可 JSON 序列化的值（容器递归处理，保证 preview 缓存里的建行值仍是对象）。"""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "hex") and hasattr(value, "int"):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def merge_key(merge: MergeRule, item: Any, fallback_fields: tuple[str, ...]) -> str:
    """算归并键：优先 key_source，其次回退字段，都没有则报错。"""
    for candidate in merge.key_source:
        value = pick(item, candidate)
        if value not in (None, ""):
            return str(value)
    for candidate in fallback_fields:
        value = pick(item, candidate)
        if value not in (None, ""):
            return str(value)
    raise ValidationError(
        "MERGE_KEY_MISSING",
        "归并键缺失：" + str(merge.key_column) + " 无法从条目中解析",
        {"key_column": merge.key_column},
    )
