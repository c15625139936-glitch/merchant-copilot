from money import split_bill


def test_split_bill_sums_to_total():
    parts = split_bill(100.0, 3)
    assert len(parts) == 3
    assert abs(sum(parts) - 100.0) < 1e-9
    # 每份必须是两位小数（不能是 33.333333）
    assert all(round(p, 2) == p for p in parts)


def test_split_bill_sums_to_total_odd():
    parts = split_bill(10.0, 3)
    assert abs(sum(parts) - 10.0) < 1e-9
    # 每人之间差额不能超过 1 分钱
    assert max(parts) - min(parts) <= 0.011
    assert all(round(p, 2) == p for p in parts)
