"""金额与百分比格式化。"""
from decimal import Decimal, ROUND_HALF_UP


def fmt_money(x) -> str:
    """1234.5 -> '¥1,234.50'，负数带前置减号。"""
    d = Decimal(str(x)).quantize(Decimal("0.01"))
    neg = d < 0
    d = abs(d)
    return ("-" if neg else "") + "¥" + f"{d:,.2f}"


def fmt_pct(x, nd: int = 1) -> str:
    """0.3333 -> '33.3%'"""
    d = Decimal(str(x * 100)).quantize(Decimal("1." + "0" * nd), rounding=ROUND_HALF_UP)
    return f"{d}%"
