import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from websearch_mcp.search_tool import run_search
from websearch_mcp.searxng import query_searxng

BASE = "http://searx.test"
TODAY = date(2026, 12, 3)
FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text())


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


@respx.mock
async def test_query_params(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    q = 'site:docs.python.org "asyncio gather"'
    await query_searxng(client, BASE, q, 0, "general", None, "auto")
    params = route.calls.last.request.url.params
    assert params["format"] == "json"
    assert params["q"] == q
    assert params["categories"] == "general"
    assert params["language"] == "auto"
    assert "time_range" not in params
    await query_searxng(client, BASE, q, 0, "news", "week", "it")
    params = route.calls.last.request.url.params
    assert params["time_range"] == "week"
    assert params["categories"] == "news"
    assert params["language"] == "it"


@respx.mock
async def test_rank_per_engine_and_parsing(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    resp = await query_searxng(client, BASE, "q", 3, "general", None, "auto")
    got = {(r.url.rsplit("/", 2)[-2] if r.url.endswith("/") else r.url.rsplit("/", 1)[-1], r.engine): r.rank for r in resp.results}
    # ignores SearXNG positions: order of appearance per engine
    assert got[("asyncio.html", "google")] == 1
    assert got[("asyncio.html", "bing")] == 1
    assert got[("async-io-python", "bing")] == 2
    assert got[("asyncio-intro", "duckduckgo")] == 1
    assert got[("asyncio-intro", "google")] == 2
    assert all(r.query_idx == 3 for r in resp.results)
    assert len(resp.results) == 5
    pub = [r for r in resp.results if "realpython" in r.url][0].published
    assert pub is not None and pub.year == 2026 and pub.day == 30
    assert resp.answers == [
        "asyncio is Python's standard async library",
        "Older style string answer",
    ]
    assert resp.infobox == "asyncio: asyncio is a library to write concurrent code."
    assert resp.suggestions == ["python asyncio gather", "python asyncio example"]
    assert resp.unresponsive == ["brave (HTTP error)", "qwant (timeout)"]


@respx.mock
async def test_bad_published_date(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    resp = await query_searxng(client, BASE, "q", 0, "news", None, "auto")
    bad = [r for r in resp.results if "old-story" in r.url]
    assert len(bad) == 2 and all(r.published is None for r in bad)
    assert resp.infobox is None


@respx.mock
async def test_output_format(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    out = await run_search(client, BASE, ["python asyncio tutorial"], today=TODAY)
    lines = out.splitlines()
    assert lines[0] == "Direct answers:"
    assert "- asyncio is Python's standard async library" in out
    assert "Infobox: asyncio: asyncio is a library to write concurrent code." in out
    assert "[r1] " in out and "[r3] " in out
    assert "    https://docs.python.org/3/library/asyncio.html" in out
    assert "type=docs" in out
    assert "engines=google:1,bing:1" in out
    assert "q=1/1" in out
    assert "age=3d" in out  # realpython, 2026-11-30
    assert "age=?" in out
    assert "Suggestions: python asyncio gather; python asyncio example" in out
    assert "Unresponsive engines: brave (HTTP error); qwant (timeout)" in out
    assert out.index("[r1]") < out.index("Suggestions:")
    import re
    assert re.search(r"rrf=\d\.\d{3} lex=\d\.\d{2} q=1/1", out)


@respx.mock
async def test_output_omits_empty_sections(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["ollama release"], categories="news", today=TODAY)
    assert out.startswith("[r1] ")
    assert "Direct answers" not in out
    assert "Infobox" not in out
    assert "Suggestions" not in out
    assert "Unresponsive engines" not in out
    assert "age=3d" in out


@respx.mock
async def test_infobox_truncated(client):
    data = fixture("searxng_news.json")
    data["infoboxes"] = [{"infobox": "T", "content": "x" * 900}]
    respx.get(f"{BASE}/search").respond(json=data)
    out = await run_search(client, BASE, ["a"], today=TODAY)
    line = [l for l in out.splitlines() if l.startswith("Infobox:")][0]
    assert len(line) == len("Infobox: ") + 500


@respx.mock
async def test_merge_across_queries_dedup(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    out = await run_search(client, BASE, ["a", "b"], today=TODAY)
    assert out.count("Older style string answer") == 1
    assert out.count("python asyncio gather") == 1
    assert out.count("brave (HTTP error)") == 1
    assert "q=2/2" in out


@respx.mock
@pytest.mark.parametrize(
    "kwargs",
    [
        {"queries": []},
        {"queries": list("abcdef")},
        {"queries": ["  "]},
        {"queries": ["a"], "max_results": 31},
        {"queries": ["a"], "max_results": 0},
        {"queries": ["a"], "time_range": "decade"},
    ],
)
async def test_validation(client, kwargs):
    route = respx.get(f"{BASE}/search").respond(json={})
    out = await run_search(client, BASE, **kwargs)
    assert out.startswith("Error:")
    assert route.call_count == 0


@respx.mock
async def test_all_failed_500(client):
    respx.get(f"{BASE}/search").respond(500)
    out = await run_search(client, BASE, ["a", "b"], today=TODAY)
    assert "No engine responded" in out
    assert "HTTP 500" in out


@respx.mock
async def test_all_failed_timeout(client):
    respx.get(f"{BASE}/search").mock(side_effect=httpx.ReadTimeout("slow"))
    out = await run_search(client, BASE, ["a"], today=TODAY)
    assert "No engine responded" in out
    assert "ReadTimeout" in out


@respx.mock
async def test_invalid_json_fails(client):
    respx.get(f"{BASE}/search").respond(200, content=b"<html>")
    out = await run_search(client, BASE, ["a"], today=TODAY)
    assert "No engine responded" in out


@respx.mock
async def test_partial_failure(client):
    def handler(request):
        if request.url.params["q"] == "bad":
            return httpx.Response(500)
        return httpx.Response(200, json=fixture("searxng_news.json"))

    respx.get(f"{BASE}/search").mock(side_effect=handler)
    out = await run_search(client, BASE, ["good", "bad"], today=TODAY)
    assert "[r1] " in out
    assert "query 2 failed: HTTP 500" in out
    assert "q=1/2" in out


BAD_ITEMS = {
    "results": [
        {"url": "http:///go/v1/x", "title": "nohost", "content": "c", "engines": ["google"]},
        {"url": "javascript:alert(1)", "title": "js", "content": "c", "engines": ["google"]},
        "not a dict",
        {"title": "no url", "engines": ["google"]},
        {"url": "http://0177.0.0.1/", "title": "badurl", "engines": ["google"]},
        {"url": "https://ok.example/str", "title": None, "content": None, "engines": "google", "engine": "google"},
        {"url": "https://ok.example/noeng", "title": "t", "engines": 5},
        {"url": "https://ok.example/eng", "title": "t", "engines": [1, 2], "engine": "bing"},
    ],
}


@respx.mock
async def test_unusable_items_skipped(client):
    respx.get(f"{BASE}/search").respond(json=BAD_ITEMS)
    resp = await query_searxng(client, BASE, "q", 0, "general", None, "auto")
    got = {(r.url, r.engine) for r in resp.results}
    assert got == {("https://ok.example/str", "google"), ("https://ok.example/eng", "bing")}
    assert all(isinstance(r.title, str) and isinstance(r.snippet, str) for r in resp.results)


@respx.mock
async def test_output_collapses_whitespace_and_caps_title(client):
    long_title = "T" * 200
    respx.get(f"{BASE}/search").respond(json={"results": [
        {"url": "https://a.example/x", "title": "a\n  b\tc", "content": "s1\n\n s2",
         "engines": ["google"]},
        {"url": "https://a.example/y", "title": long_title, "content": "z", "engines": ["bing"]},
    ]})
    out = await run_search(client, BASE, ["q"], today=TODAY)
    assert "a b c\n" in out
    assert "\n    s1 s2" in out
    assert "T" * 149 + "…" in out and "T" * 150 not in out
