from report import summarize


def test_half_up_on_item():
    """0.125 元按四舍五入应该是 0.13，不是 0.12。"""
    out = summarize([("甲", 0.125, 0.3333), ("乙", 0.875, 0.6667)])
    assert "甲 ¥0.13" in out


def test_total_and_pct():
    out = summarize([("甲", 0.125, 0.3333), ("乙", 0.875, 0.6667)])
    assert "合计 ¥1.00" in out
    assert "33.3%" in out
    assert "66.7%" in out
