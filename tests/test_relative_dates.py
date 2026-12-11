"""AC2：5 种相对时间写法按拜访日期换算（单元测试）。"""
from __future__ import annotations

from datetime import date

import pytest

from app.relative_dates import RelativeDateError, resolve_relative_date

BASE = date(2026, 11, 25)  # 周三


def test_next_wednesday():
    """下周三 -> 下一自然周的周三（2026-12-02）。"""
    resolved = resolve_relative_date("下周三", BASE)
    assert resolved.value == date(2026, 12, 2)
    assert resolved.rule == "下周三"
    assert "2026-11-25" in resolved.reason


def test_within_three_days_count_is_three_natural_days():
    """计数口径：从次日起算 3 个自然日，截止日 = 拜访日 + 3 天（含周末，不按工作日折算）。"""
    resolved = resolve_relative_date("三天内", BASE)
    assert (resolved.value - BASE).days == 3
    assert resolved.semantics == "within_deadline"
    assert "次日起算" in resolved.reason


def test_end_of_month():
    """月底前 -> 模糊表述取当月最后一天作为截止日（2026-11-30）。"""
    resolved = resolve_relative_date("月底前", BASE)
    assert resolved.value == date(2026, 11, 30)
    assert resolved.semantics == "fuzzy_deadline"
    assert "截止日" in resolved.reason


def test_this_friday():
    """本周五 -> 基准周的周五（2026-11-27），早于基准日才顺延。"""
    resolved = resolve_relative_date("本周五", BASE)
    assert resolved.value == date(2026, 11, 27)
    assert resolved.value.weekday() == 4


def test_this_friday_rolls_forward_when_past():
    """基准日是周六时，本周五已过，按规则顺延到下一个周五。"""
    resolved = resolve_relative_date("本周五", date(2026, 11, 28))
    assert resolved.value == date(2026, 12, 4)
    assert resolved.rolled_forward is True


def test_within_three_days():
    """三天内 -> 次日起算 3 个自然日，截止日 2026-11-28（拜访日不计入）。"""
    resolved = resolve_relative_date("三天内", BASE)
    assert resolved.value == date(2026, 11, 28)
    assert resolved.semantics == "within_deadline"
    assert "2026-11-26" in resolved.reason


def test_early_next_month():
    """下个月初 -> 次月 1 号（2026-12-01）。"""
    resolved = resolve_relative_date("下个月初", BASE)
    assert resolved.value == date(2026, 12, 1)


def test_within_three_days_variants():
    """同义写法「3天内」「三天之内」与「三天内」同口径。"""
    for text in ("3天内", "三天之内", "三天以内"):
        assert resolve_relative_date(text, BASE).value == date(2026, 11, 28)


def test_end_of_month_variants():
    """「月底」「本月底前」与「月底前」同口径。"""
    for text in ("月底", "本月底前"):
        assert resolve_relative_date(text, BASE).value == date(2026, 11, 30)


def test_unsupported_relative_date_raises():
    """无法识别的写法必须报错，不能静默改成别的日期。"""
    with pytest.raises(RelativeDateError):
        resolve_relative_date("过几天", BASE)