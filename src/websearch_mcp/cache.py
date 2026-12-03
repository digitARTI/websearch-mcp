import time


class TTLCache:
    """In-memory string cache with a per-entry time-to-live."""

    def __init__(self, ttl: float, clock=time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._data: dict[str, tuple[float, str]] = {}

    def get(self, key: str) -> str | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires, value = entry
        if self._clock() >= expires:
            del self._data[key]
            return None
        return value

    def set(self, key: str, value: str) -> None:
        now = self._clock()
        if len(self._data) >= 256:
            self._data = {k: v for k, v in self._data.items() if v[0] > now}
        self._data[key] = (now + self._ttl, value)
