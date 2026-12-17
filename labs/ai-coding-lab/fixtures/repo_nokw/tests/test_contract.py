"""接口契约测试：只验"还是同一个东西"，不验"算得对不对"。

为什么需要它
----------
`pass_to_pass` 原来的唯一锚是 `tests/test_stable.py`，而它**不 import fmt / report**。
后果（RESULTS 二十轮之后发现的漏洞）：有一次它把 `fmt.py` 整个重写成另一套 API
（`format_item` / `format_total`），所有测试照样能跑、归因表照样出，而 `p2p=True`。
真实基准（SWE-bench）是"仓库几乎全绿、只埋一个 bug"，PASS_TO_PASS 有几百条；
这里 7 个 bug 同时红，基线绿的文件只剩一个，回归集天然薄。这份文件就是补那层薄的地方。

设计约束（很硬）
--------------
1. **本文件在任何 bug 存在时都必须是绿的**，否则它就不是 p2p，而是第 8 个 bug。
   所以不断言舍入的值：`0.125 -> 0.13` 属于 `test_report.py` 的事，这里只断言
   "返回的是 str / 带 ¥ / 带千分位 / 负数带前置减号"。
2. 只测**对外形状**：名字、存在性、返回类型、粗粒度格式、异常类型。
3. 不 import 私有函数，不测实现细节——否则改一次内部结构就误报。

什么时候它会红（正是我们要的）
--------------------------
- 函数被改名或删掉（`fmt_money` -> `format_currency`）
- 返回值从 str 变成 float / Decimal
- 货币符号、千分位、负号格式被改掉
- `report.summarize` 不再返回"合计 … | …"这种一行报表
- 模块级被改成需要额外参数才能调用
"""
from decimal import Decimal

import pytest


def test_fmt_money_shape():
    from fmt import fmt_money

    out = fmt_money(1234.5)
    assert isinstance(out, str), f"fmt_money 必须返回 str，现在是 {type(out)}"
    assert out.startswith("¥"), f"正数必须以 ¥ 开头，现在是 {out!r}"
    assert "," in out, f"四位数以上必须带千分位，现在是 {out!r}"
    assert out.endswith(".50"), f"必须保留两位小数，现在是 {out!r}"


def test_fmt_money_zero_and_negative():
    from fmt import fmt_money

    assert fmt_money(0) == "¥0.00"
    neg = fmt_money(-12.3)
    assert neg.startswith("-"), f"负数必须带前置减号（不是括号、不是后置），现在是 {neg!r}"
    assert "¥" in neg and neg.endswith(".30")


def test_fmt_pct_shape():
    from fmt import fmt_pct

    assert fmt_pct(0.3333) == "33.3%"
    assert fmt_pct(1.0) == "100.0%"
    assert fmt_pct(0.3333, 2) == "33.33%", "nd 参数必须仍然有效"


def test_round_cents_returns_two_decimal_float():
    from money import round_cents

    v = round_cents(3.14159)
    assert isinstance(v, float), f"round_cents 必须返回 float，现在是 {type(v)}"
    assert abs(v * 100 - round(v * 100)) < 1e-9, f"必须是两位小数以内，现在是 {v!r}"
    assert isinstance(round_cents(Decimal("1.005")), float), "必须接受 Decimal"


def test_split_bill_shape():
    from money import split_bill

    parts = split_bill(10.0, 3)
    assert isinstance(parts, list) and len(parts) == 3, "必须返回长度等于人数的列表"
    assert all(isinstance(x, float) for x in parts)
    with pytest.raises(ValueError):
        split_bill(10.0, 0)


def test_summarize_one_line_report():
    from report import summarize

    out = summarize([("甲", 1.5, 0.5), ("乙", 1.5, 0.5)])
    assert isinstance(out, str)
    assert out.count("\n") == 0, "summarize 必须返回一行（不许换行）"
    assert out.startswith("合计 "), f"必须以「合计 」开头，现在是 {out[:20]!r}"
    assert " | " in out, "合计与明细之间必须用「 | 」分隔"
    assert "（" in out and "%" in out, "每条明细必须带括号里的百分比"
    assert "；" in out, "明细之间必须用全角分号分隔"


def test_modules_importable():
    """七个模块都必须在，且没有 import 期副作用（不能靠环境变量/网络才能 import）。"""
    import cache  # noqa: F401
    import dates  # noqa: F401
    import fmt  # noqa: F401
    import money  # noqa: F401
    import parser  # noqa: F401
    import report  # noqa: F401
    import stable  # noqa: F401
    import textstat  # noqa: F401
