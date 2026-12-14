from cache import TTLCache


def test_hit_within_ttl():
    c = TTLCache(ttl=60)
    c.set("a", 1, now=0)
    assert c.get("a", now=59) == 1


def test_expired_at_boundary():
    # 恰好等于 ttl 时就已经过期（区间是 [0, ttl) ）
    c = TTLCache(ttl=60)
    c.set("a", 1, now=0)
    assert c.get("a", now=60) is None


def test_expired_after_ttl():
    c = TTLCache(ttl=60)
    c.set("a", 1, now=0)
    assert c.get("a", now=61) is None


def test_missing_key():
    c = TTLCache(ttl=60)
    assert c.get("nope", now=0) is None


def test_value_none_not_confused():
    # 存进去的值本身是 None 时，也要能正确区分"存在且为 None"和"不存在"
    c = TTLCache(ttl=60)
    c.set("a", None, now=0)
    assert c.get("a", now=1) is None
