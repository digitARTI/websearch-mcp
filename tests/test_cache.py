from websearch_mcp.cache import TTLCache


def test_cache_ttl():
    now = [1000.0]
    cache = TTLCache(600, clock=lambda: now[0])
    cache.set("k", "v")
    now[0] = 1599.0
    assert cache.get("k") == "v"
    now[0] = 1601.0
    assert cache.get("k") is None
    assert cache.get("missing") is None


def test_cache_evicts_oldest_when_full_after_sweep():
    now = [1000.0]
    cache = TTLCache(600, clock=lambda: now[0], max_entries=3)
    for k in "abc":
        cache.set(k, k)
    cache.set("d", "d")
    assert cache.get("a") is None
    assert [cache.get(k) for k in "bcd"] == ["b", "c", "d"]
    cache.set("b", "B")  # refresh moves b to the newest position
    cache.set("e", "e")
    assert cache.get("c") is None and cache.get("b") == "B"


def test_cache_sweeps_expired_before_evicting():
    now = [1000.0]
    cache = TTLCache(600, clock=lambda: now[0], max_entries=2)
    cache.set("old", "x")
    now[0] = 1500.0
    cache.set("keep", "y")
    now[0] = 1700.0  # "old" expired, "keep" alive
    cache.set("new", "z")
    assert cache.get("keep") == "y" and cache.get("new") == "z"


def test_cache_default_max_entries():
    cache = TTLCache(600, clock=lambda: 0.0)
    for i in range(300):
        cache.set(str(i), "v")
    assert len(cache._data) == 256 and cache.get("299") == "v" and cache.get("0") is None
