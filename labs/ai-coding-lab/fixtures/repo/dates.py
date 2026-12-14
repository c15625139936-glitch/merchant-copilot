"""日期区间生成。"""
from datetime import date, timedelta


def day_range(start: date, days: int) -> list[date]:
    """返回从 start 开始、连续 days 天的日期列表（含 start）。"""
    if days < 0:
        raise ValueError("days must be >= 0")
    return [start + timedelta(days=i) for i in range(days - 1)]
