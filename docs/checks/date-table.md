# 相对时间换算实测表

基准：拜访日期 `2026-11-25`（周三），时区 `Asia/Shanghai`。
实现：`app/relative_dates.py`；单测：`tests/test_relative_dates.py`。

| 纪要写法 | 语义 | 规则 | 换算结果 | 验证用例 |
| --- | --- | --- | --- | --- |
| 下周三 | 具体日 | 下一自然周的周三 | 2026-12-02 | `test_next_wednesday` |
| 月底前 | 模糊（取截止日） | 允许月底前任何一天，取当月最后一天 | 2026-11-30 | `test_end_of_month` / `test_end_of_month_variants` |
| 本周五 | 具体日 | 本周周五（早于拜访日期则顺延一周） | 2026-11-27 | `test_this_friday` / `test_this_friday_rolls_forward_when_past` |
| 三天内 | 模糊（取截止日） | 拜访日不计入，次日起 3 个自然日取最后一天 | 2026-11-28 | `test_within_three_days` / `test_within_three_days_variants` |
| 下个月初 | 具体日 | 次月 1 号 | 2026-12-01 | `test_early_next_month` |

模糊表述输出的是「截止日（最晚可接受日期）」，语义标记在 `ResolvedDate.semantics`
（`deadline` / `fuzzy_deadline` / `within_deadline`），不是「只有这一天可以执行」。

无法识别的写法（如「过几天」）抛 `RelativeDateError`，接口层转换为 422 `RELATIVE_DATE_UNSUPPORTED`。