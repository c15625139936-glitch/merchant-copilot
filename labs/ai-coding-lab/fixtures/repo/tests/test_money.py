from money import round_cents, split_bill


def test_round_half_up():
    # 0.125 必须进位到 0.13（四舍五入，不是银行家舍入）
    assert round_cents(0.125) == 0.13
    assert round_cents(2.675) == 2.68


def test_round_basic():
    assert round_cents(10) == 10.0
    assert round_cents(1.004) == 1.0


def test_split_bill_sums_to_total():
    parts = split_bill(100.0, 3)
    assert len(parts) == 3
    assert abs(sum(parts) - 100.0) < 1e-9


def test_split_bill_sums_to_total_odd():
    parts = split_bill(10.0, 3)
    assert abs(sum(parts) - 10.0) < 1e-9
    # 每人之间差额不能超过 1 分钱
    assert max(parts) - min(parts) <= 0.011
