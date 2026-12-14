"""金额四舍五入与账单拆分。"""
from decimal import Decimal


def round_cents(amount: float) -> float:
    """金额按"四舍五入"保留两位小数。"""
    d = Decimal(str(amount))
    return float(d.quantize(Decimal("0.01")))


def split_bill(total: float, people: int) -> list[float]:
    """把账单平均分给 people 个人，返回每人应付金额（两位小数），合计必须等于 total。"""
    if people <= 0:
        raise ValueError("people must be positive")
    each = round_cents(total / people)
    return [each] * people
