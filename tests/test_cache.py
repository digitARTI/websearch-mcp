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
