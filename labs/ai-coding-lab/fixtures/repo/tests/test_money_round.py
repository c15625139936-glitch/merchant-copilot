from money import round_cents


def test_round_half_up():
    # 0.125 必须进位到 0.13（四舍五入，不是银行家舍入）
    assert round_cents(0.125) == 0.13
    assert round_cents(2.675) == 2.68


def test_round_basic():
    assert round_cents(10) == 10.0
    assert round_cents(1.004) == 1.0
