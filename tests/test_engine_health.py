import httpx
import pytest
import respx

from websearch_mcp.engine_health import EngineHealth
from websearch_mcp.search_tool import SOURCES, search_with_meta

BASE = "http://searx.test"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


def test_three_failing_requests_pause(clock):
    h = EngineHealth(clock=clock)
    h.record({"duckduckgo"}, set())
    h.record({"duckduckgo"}, set())
    assert h.paused() == {}
    h.record({"duckduckgo"}, set())
    assert h.paused() == {"duckduckgo": 300}
    clock.t += 100
    assert h.paused() == {"duckduckgo": 200}


def test_answer_resets_count(clock):
    h = EngineHealth(clock=clock)
    h.record({"a"}, set())
    h.record({"a"}, set())
    h.record(set(), {"a"})
    h.record({"a"}, set())
    h.record({"a"}, set())
    assert h.paused() == {}


def test_pause_expires(clock):
    h = EngineHealth(clock=clock)
    for _ in range(3):
        h.record({"a"}, set())
    clock.t += 300
    assert h.paused() == {}
    assert h.allowed(["a", "b"]) == ["a", "b"]


def test_allowed_never_empty(clock):
    h = EngineHealth(clock=clock)
    for _ in range(3):
        h.record({"a", "b"}, set())
    assert h.allowed(["a", "c"]) == ["c"]
    assert h.allowed(["a"]) == ["a"]
    assert h.allowed(["a", "b"]) == ["a", "b"]


def _resp(engine_ok="google cse", failing=()):
    return {
        "results": [
            {"url": "https://a.example/x", "title": "t", "content": "c", "engines": [engine_ok]}
        ],
        "unresponsive_engines": [[n, "CAPTCHA"] for n in failing],
    }


def _paused_health(clock, name, category="general"):
    h = EngineHealth(clock=clock)
    h.record(set(), {name, "other"}, category)  # both answered before
    for _ in range(3):
        h.record({name}, set())
    return h


@respx.mock
async def test_search_pauses_after_three_requests_and_reports(client, clock):
    h = EngineHealth(clock=clock)
    h.record(set(), {"google news", "other"}, "general")
    route = respx.get(f"{BASE}/search").respond(json=_resp(failing=["google news"]))
    for _ in range(3):
        out, cacheable = await search_with_meta(client, BASE, ["q"], health=h)
    assert "Paused engines: google news (300s left)" in out
    assert cacheable  # a pause alone does not block caching (Ruling 10)
    assert "disabled_engines" not in route.calls[0].request.url.params
    clock.t += 0.5
    out, cacheable = await search_with_meta(client, BASE, ["q"], health=h)
    params = route.calls.last.request.url.params
    assert params["disabled_engines"] == "google news__general"
    assert "(300s left)" in out  # 299.5 rounded up
    assert cacheable


@respx.mock
async def test_disabled_engines_for_news(client, clock):
    h = _paused_health(clock, "duckduckgo news", "news")
    route = respx.get(f"{BASE}/search").respond(json=_resp())
    await search_with_meta(client, BASE, ["q"], source="news", health=h)
    params = route.calls.last.request.url.params
    assert params["disabled_engines"] == "duckduckgo news__news"
    assert params["categories"] == "news"


@respx.mock
async def test_reddit_uses_general_category(client, clock):
    h = _paused_health(clock, "duckduckgo")
    route = respx.get(f"{BASE}/search").respond(json=_resp())
    await search_with_meta(client, BASE, ["q"], source="reddit", health=h)
    assert route.calls.last.request.url.params["disabled_engines"] == "duckduckgo__general"


@respx.mock
async def test_single_engine_source_never_emptied_but_reported(client, clock):
    h = _paused_health(clock, "github")
    route = respx.get(f"{BASE}/search").respond(json=_resp("github"))
    out, cacheable = await search_with_meta(client, BASE, ["q"], source="github", health=h)
    params = route.calls.last.request.url.params
    assert params["engines"] == "github"
    assert "disabled_engines" not in params
    assert "github" not in h.paused()  # answered -> pause cleared
    assert "Paused engines" not in out
    assert cacheable


@respx.mock
async def test_single_engine_pause_reported_when_still_failing(client, clock):
    h = _paused_health(clock, "github")
    respx.get(f"{BASE}/search").respond(
        json={"results": [], "unresponsive_engines": [["github", "timeout"]]}
    )
    out, cacheable = await search_with_meta(client, BASE, ["q"], source="github", health=h)
    assert "Paused engines: github (300s left)" in out
    assert not cacheable


@respx.mock
async def test_paused_engine_removed_from_multi_engine_list(client, clock, monkeypatch):
    from websearch_mcp import search_tool

    monkeypatch.setitem(SOURCES, "web", search_tool.Source(engines=("a", "b")))
    h = _paused_health(clock, "a")
    route = respx.get(f"{BASE}/search").respond(json=_resp("b"))
    await search_with_meta(client, BASE, ["q"], health=h)
    assert route.calls.last.request.url.params["engines"] == "b"


@respx.mock
async def test_healthy_search_cacheable_and_no_line(client, clock):
    h = EngineHealth(clock=clock)
    respx.get(f"{BASE}/search").respond(json=_resp())
    out, cacheable = await search_with_meta(client, BASE, ["q"], health=h)
    assert "Paused engines" not in out
    assert cacheable


@respx.mock
async def test_time_range_not_sent_for_explicit_engine_source(client):
    route = respx.get(f"{BASE}/search").respond(json=_resp("arxiv"))
    out, _ = await search_with_meta(client, BASE, ["q"], source="arxiv", time_range="week")
    params = route.calls.last.request.url.params
    assert "time_range" not in params
    assert params["engines"] == "arxiv"
    assert "fresh: no time filter for source=arxiv, stale marking only" in out


@respx.mock
async def test_suffix_appended_after_rstrip(client):
    route = respx.get(f"{BASE}/search").respond(json=_resp())
    await search_with_meta(client, BASE, ["homelab  "], source="reddit")
    assert route.calls.last.request.url.params["q"] == "homelab site:reddit.com"


def test_union_across_queries_counts_once_per_request(clock):
    h = EngineHealth(clock=clock)
    # two queries in one request both report "a": a single record() call
    h.record({"a"} | {"a"}, set())
    h.record({"a"}, set())
    assert h.paused() == {}
    h.record({"a"}, set())
    assert "a" in h.paused()


def test_failing_in_one_query_answering_in_another_no_increment(clock):
    h = EngineHealth(clock=clock)
    h.record({"a"}, set())
    h.record({"a"}, set())
    h.record({"a"}, {"a"})
    h.record({"a"}, set())
    assert h.paused() == {}


def test_expiry_then_one_failure_repauses(clock):
    h = EngineHealth(clock=clock)
    for _ in range(3):
        h.record({"a"}, set())
    clock.t += 301
    assert h.paused() == {}
    h.record({"a"}, set())
    assert "a" in h.paused()


def test_disabled_for_ignores_engines_not_seen_in_category(clock):
    h = EngineHealth(clock=clock)
    h.record(set(), {"x", "y"}, "general")
    for _ in range(3):
        h.record({"github"}, set())
    assert h.disabled_for("general") == []
    assert h.disabled_for("news") == []


@respx.mock
async def test_category_guard_keeps_one_answerer(client, clock):
    h = EngineHealth(clock=clock)
    respx.get(f"{BASE}/search").respond(
        json={
            "results": [
                {"url": "https://a.example/x", "title": "t", "content": "c",
                 "engines": ["duckduckgo", "google cse"]}
            ]
        }
    )
    await search_with_meta(client, BASE, ["q"], health=h)
    for _ in range(3):
        h.record({"duckduckgo", "google cse"}, set())
    clock.t += 10
    h._until["duckduckgo"] += 5  # google cse expires first
    respx.clear()
    route = respx.get(f"{BASE}/search").respond(
        json={"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["google cse", "CAPTCHA"]]}
    )
    out, _ = await search_with_meta(client, BASE, ["q"], health=h)
    assert route.calls.last.request.url.params["disabled_engines"] == "duckduckgo__general"
    assert "duckduckgo (" in out and "google cse (" in out.split("Paused engines:")[1]


@respx.mock
async def test_never_answering_engine_is_disabled_silently(client, clock):
    h = EngineHealth(clock=clock)
    route = respx.get(f"{BASE}/search").respond(json=_resp(failing=["wikidata"]))
    outs = []
    for _ in range(4):
        outs.append(await search_with_meta(client, BASE, ["q"], health=h))
    assert "wikidata" in h.paused()
    assert "disabled_engines" not in route.calls[2].request.url.params
    assert route.calls[3].request.url.params["disabled_engines"] == "wikidata__general"
    for out, cacheable in outs:
        assert "Paused engines" not in out
        assert cacheable


@respx.mock
async def test_paused_line_only_for_answerers_of_the_category(client, clock):
    h = _paused_health(clock, "duckduckgo")  # answered in general, then paused
    respx.get(f"{BASE}/search").respond(json=_resp())
    out, _ = await search_with_meta(client, BASE, ["q"], health=h)
    assert "Paused engines: duckduckgo (300s left)" in out
    out, _ = await search_with_meta(client, BASE, ["q"], source="news", health=h)
    assert "Paused engines" not in out


@respx.mock
async def test_paused_line_for_explicit_engine_list(client, clock):
    h = EngineHealth(clock=clock)
    for _ in range(3):
        h.record({"arxiv", "github"}, set())  # never answered anywhere
    respx.get(f"{BASE}/search").respond(json=_resp("other"))
    out, _ = await search_with_meta(client, BASE, ["q"], source="arxiv", health=h)
    assert "github" in h.paused()
    assert "Paused engines: arxiv (" in out and "github" not in out.split("Paused")[1]


def test_disabled_for_includes_seen_failing_engines(clock):
    h = EngineHealth(clock=clock)
    h.record(set(), {"google cse"}, "general")
    for _ in range(3):
        h.record({"wikidata", "duckduckgo"}, {"google cse"}, "general")
    assert sorted(h.disabled_for("general")) == ["duckduckgo", "wikidata"]
    assert h.disabled_for("news") == []


def test_keep_one_guard_ignores_never_answering_engines(clock):
    h = EngineHealth(clock=clock)
    h.record(set(), {"a", "b"}, "general")
    for _ in range(3):
        h.record({"a", "b", "wikidata"}, set(), "general")
    h._until["a"] += 5  # b expires first
    assert sorted(h.disabled_for("general")) == ["a", "wikidata"]
