"""预览响应脱敏（配置驱动）单元测试。"""
from __future__ import annotations

from app.preview_masking import MASK, mask_item, mask_items


def _item(field="budget_signal", current="高", new="很高"):
    return {"target_object": "lead", "target_field": field, "target_key": "k", "current_value": current, "new_value": new}


def test_mask_hit_replaces_values():
    """命中配置字段：current/new 都替换为 ***。"""
    masked = mask_item(_item(), ["budget_signal"])
    assert masked["current_value"] == MASK
    assert masked["new_value"] == MASK


def test_mask_miss_keeps_values():
    """未命中字段保持原值。"""
    masked = mask_item(_item(), ["role"])
    assert masked["current_value"] == "高"
    assert masked["new_value"] == "很高"


def test_mask_empty_fields_noop():
    """未配置脱敏字段时原样返回。"""
    assert mask_items([_item()], []) == [_item()]
