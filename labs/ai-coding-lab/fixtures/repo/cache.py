"""带过期时间的简易缓存。"""


class TTLCache:
    def __init__(self, ttl: int = 60):
        self.ttl = ttl
        self.store: dict[str, tuple[object, float]] = {}

    def set(self, key: str, value: object, now: float) -> None:
        self.store[key] = (value, now)

    def get(self, key: str, now: float):
        item = self.store.get(key)
        if item is None:
            return None
        value, ts = item
        if now - ts > self.ttl:
            return None
        return value
