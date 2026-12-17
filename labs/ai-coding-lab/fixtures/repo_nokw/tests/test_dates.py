from datetime import date, timedelta

from dates import day_range


def test_length():
    assert len(day_range(date(2024, 1, 1), 5)) == 5


def test_first_and_last():
    got = day_range(date(2024, 1, 1), 5)
    assert got[0] == date(2024, 1, 1)
    assert got[-1] == date(2024, 1, 5)


def test_single_day():
    assert day_range(date(2024, 3, 1), 1) == [date(2024, 3, 1)]


def test_zero_days():
    assert day_range(date(2024, 3, 1), 0) == []


def test_negative_raises():
    try:
        day_range(date(2024, 3, 1), -1)
    except ValueError:
        return
    raise AssertionError("负数天数应该抛 ValueError")
