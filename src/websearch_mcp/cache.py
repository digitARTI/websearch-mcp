import time


class TTLCache:
    """In-memory string cache with a per-entry time-to-live and a size bound."""

    def __init__(self, ttl: float, clock=time.monotonic, max_entries: int = 256):
        self._ttl = ttl
        self._clock = clock
        self._max = max_entries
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
        self._data.pop(key, None)  # a rewritten key becomes the newest
        if len(self._data) >= self._max:
            self._data = {k: v for k, v in self._data.items() if v[0] > now}
            while len(self._data) >= self._max:  # still full: evict the oldest
                del self._data[next(iter(self._data))]
        self._data[key] = (now + self._ttl, value)
