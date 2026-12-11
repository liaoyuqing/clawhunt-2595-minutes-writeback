"""相对时间换算：以拜访日期为基准，换算为具体日期。

支持 5 种写法（来自订单验收标准）：下周三、月底前、本周五、三天内、下个月初。
基准日永远是 visit.visit_date，不使用当天日期——否则同一份用例隔天复跑结果会变。
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta


class RelativeDateError(ValueError):
    """无法识别的相对时间表述。"""


@dataclass(frozen=True)
class ResolvedDate:
    """换算结果。

    统一约定：返回的 value 是「截止日」（最晚可接受的那一天），供跟进待办落库；
    相对时间本身是模糊表述，不代表只有这一天可以做，语义标记在 semantics 里。
    """

    value: date
    rule: str
    reason: str
    rolled_forward: bool = False
    semantics: str = "deadline"  # deadline=模糊上界取的截止日；absolute=原文已是绝对日期


def _last_day_of_month(base: date) -> date:
    return date(base.year, base.month, calendar.monthrange(base.year, base.month)[1])


def _first_day_of_next_month(base: date) -> date:
    if base.month == 12:
        return date(base.year + 1, 1, 1)
    return date(base.year, base.month + 1, 1)


def _normalize(text: str) -> str:
    return "".join(text.split())


def resolve_relative_date(text: str, base_date: date) -> ResolvedDate:
    """把纪要里的相对时间表述换算成具体日期。

    参数:
        text: 纪要原文，例如「下周三」「月底前」。
        base_date: 基准日（拜访日期）。

    返回 ResolvedDate；无法识别时抛 RelativeDateError。
    """
    raw = (text or "").strip()
    if not raw:
        raise RelativeDateError("时间表述为空")
    compact = _normalize(raw)

    absolute = None
    try:
        absolute = date.fromisoformat(compact)
    except ValueError:
        absolute = None
    if absolute is not None:
        return ResolvedDate(
            value=absolute,
            rule="absolute_date",
            reason=f"「{raw}」已是绝对日期，直接取 {absolute.isoformat()}",
        )

    if compact == "下周三":
        week_start = base_date - timedelta(days=base_date.weekday())
        next_week_start = week_start + timedelta(days=7)
        target = next_week_start + timedelta(days=2)
        reason = (
            f"以拜访日期 {base_date.isoformat()} 为基准，「下周三」取下一自然周"
            f"（{next_week_start.isoformat()} 起，周一为周首）的周三，得 {target.isoformat()}"
        )
        return ResolvedDate(value=target, rule="下周三", reason=reason)

    if compact == "本周五":
        week_start = base_date - timedelta(days=base_date.weekday())
        target = week_start + timedelta(days=4)
        rolled = target < base_date
        if rolled:
            target = target + timedelta(days=7)
        reason = (
            f"以拜访日期 {base_date.isoformat()} 为基准，「本周五」指本周"
            f"（{week_start.isoformat()} 起）的周五，得 {target.isoformat()}"
        )
        if rolled:
            reason += "（该周五早于基准日，按规则顺延到下一个周五）"
        return ResolvedDate(value=target, rule="本周五", reason=reason, rolled_forward=rolled)

    if compact in {"月底前", "本月底前", "月底"}:
        # 「月底前」是模糊表述：允许月底前的任何一天，落库时取当月最后一天作为截止日。
        target = _last_day_of_month(base_date)
        reason = (
            f"以拜访日期 {base_date.isoformat()} 为基准，「月底前」是模糊表述，"
            f"取当月最后一天 {target.isoformat()} 作为截止日（最晚可接受日期）"
        )
        return ResolvedDate(value=target, rule="月底前", reason=reason,
                            semantics="fuzzy_deadline")

    if compact in {"三天内", "三天以内", "3天内", "三天之内"}:
        # 计数口径：拜访日不算在内，自次日起满 3 个自然日（base+1..base+3），
        # 截止日取最后一天 base+3；这是「三天内」的最晚可接受日期。
        target = base_date + timedelta(days=3)
        reason = (
            f"以拜访日期 {base_date.isoformat()} 为基准，「三天内」自次日起算 3 个自然日"
            f"（{ (base_date + timedelta(days=1)).isoformat()} 至 {target.isoformat()}），"
            f"截止日取 {target.isoformat()}；拜访日不计入这 3 天"
        )
        return ResolvedDate(value=target, rule="三天内", reason=reason,
                            semantics="within_deadline")

    if compact in {"下个月初", "下月初"}:
        target = _first_day_of_next_month(base_date)
        reason = (
            f"以拜访日期 {base_date.isoformat()} 为基准，「下个月初」取次月 1 号，"
            f"得 {target.isoformat()}"
        )
        return ResolvedDate(value=target, rule="下个月初", reason=reason)

    raise RelativeDateError(f"无法识别的相对时间表述：{raw}")