"""AC3 的纯函数部分：预览快照与当前 updated_at 的比对（离线可跑，不连数据库）。"""
from __future__ import annotations

from app.writeback import diff_snapshots


def _snap(key, expected, exists=True):
    return {
        "target_object": "lead_need",
        "target_key": key,
        "updated_at": expected,
        "exists": exists,
    }


def test_unchanged_preview_is_valid():
    assert diff_snapshots([_snap("exhibition_space", "2026-11-25T10:00:00")], lambda s: "2026-11-25T10:00:00") == []


def test_updated_at_change_marks_stale():
    changed = diff_snapshots([_snap("exhibition_space", "2026-11-25T10:00:00")], lambda s: "2026-11-25T10:00:01")
    assert changed[0]["change"] == "updated"
    assert changed[0]["expected_updated_at"] == "2026-11-25T10:00:00"
    assert changed[0]["actual_updated_at"] == "2026-11-25T10:00:01"


def test_clock_rollback_also_marks_stale():
    """不相等即失效：时钟回拨导致时间变小也要挡住。"""
    changed = diff_snapshots([_snap("exhibition_space", "2026-11-25T10:00:05")], lambda s: "2026-11-25T09:59:00")
    assert changed[0]["change"] == "updated"


def test_record_deleted_since_preview():
    changed = diff_snapshots([_snap("exhibition_space", "2026-11-25T10:00:00")], lambda s: None)
    assert changed[0]["change"] == "deleted"


def test_record_created_since_preview():
    changed = diff_snapshots([_snap("exhibition_space", None, exists=False)], lambda s: "2026-11-25T11:00:00")
    assert changed[0]["change"] == "created"


def test_absent_stays_absent():
    assert diff_snapshots([_snap("exhibition_space", None, exists=False)], lambda s: None) == []
