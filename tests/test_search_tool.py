import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from websearch_mcp.search_tool import run_search, search_with_meta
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
    assert lines[0] == "today: 2026-12-03 (UTC)"
    assert lines[2] == "Direct answers:"
    assert "- asyncio is Python's standard async library" in out
    assert "Infobox: asyncio: asyncio is a library to write concurrent code." in out
    assert "[r1] " in out and "[r3] " in out
    assert "    https://docs.python.org/3/library/asyncio.html" in out
    assert "type=docs" in out
    assert "engines=google:1,bing:1" in out
    assert "q=1/1" in out
    assert "age=3d" in out  # realpython, 2026-11-30
    assert "age=?" not in out
    assert "Suggestions: python asyncio gather; python asyncio example" in out
    assert "Unresponsive engines: brave (HTTP error); qwant (timeout)" in out
    assert out.index("[r1]") < out.index("Suggestions:")
    import re
    assert re.search(r"rrf=\d\.\d{3} lex=\d\.\d{2} q=1/1", out)


@respx.mock
async def test_output_omits_empty_sections(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["ollama release"], categories="news", today=TODAY)
    assert out.startswith("today: 2026-12-03 (UTC)\n\n[r1] ")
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


def _hit_json(url, title, date=None):
    d = {"url": url, "title": title, "content": "snippet text", "engine": "google",
         "engines": ["google"], "positions": [1], "score": 1.0, "category": "general"}
    if date:
        d["publishedDate"] = date
    return d


def _payload(items):
    return {"query": "q", "results": items, "answers": [], "infoboxes": [],
            "suggestions": [], "unresponsive_engines": []}


@respx.mock
async def test_header_first_line_with_today_and_tz(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], today=TODAY, tz="Europe/Rome")
    assert out.splitlines()[0] == "today: 2026-12-03 (Europe/Rome)"


@respx.mock
async def test_header_default_tz_and_invalid_tz_falls_back_to_utc(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], today=TODAY)
    assert out.splitlines()[0] == "today: 2026-12-03 (UTC)"
    out = await run_search(client, BASE, ["a"], today=TODAY, tz="Not/AZone")
    assert out.splitlines()[0] == "today: 2026-12-03 (UTC)"
    assert "[r1]" in out


@respx.mock
async def test_header_date_computed_in_tz_when_today_not_given(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], tz="Pacific/Kiritimati")
    from datetime import datetime
    from zoneinfo import ZoneInfo

    expected = datetime.now(ZoneInfo("Pacific/Kiritimati")).date().isoformat()
    assert out.splitlines()[0] == f"today: {expected} (Pacific/Kiritimati)"


@respx.mock
async def test_age_omitted_when_unknown_and_header_present(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json("https://a.com/1", "one"),
        _hit_json("https://b.com/1", "two", "2026-11-30T08:00:00+00:00")]))
    out = await run_search(client, BASE, ["a"], today=TODAY)
    assert "age=?" not in out
    sig = [l for l in out.splitlines() if "rrf=" in l]
    assert "age=" not in sig[0] and sig[1].endswith("age=3d")


@respx.mock
async def test_fresh_marks_stale_reorders_and_leaves_undated(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json("https://old.com/1", "old", "2020-01-01T00:00:00+00:00"),
        _hit_json("https://undated.com/1", "undated"),
        _hit_json("https://new.com/1", "new", "2026-12-01T00:00:00+00:00")]))
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=30)
    titles = [l for l in out.splitlines() if l.startswith("[r")]
    assert [t.split("] ")[1] for t in titles] == ["undated", "new", "old"]
    sig = {l for l in out.splitlines() if "rrf=" in l}
    stale_lines = [l for l in sig if " stale" in l]
    assert len(stale_lines) == 1 and "age=" in stale_lines[0]
    assert "time_range ignored" not in out


@respx.mock
async def test_fresh_only_undated_nothing_stale(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json("https://a.com/1", "one"), _hit_json("https://b.com/1", "two")]))
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=1)
    assert "stale" not in out


@respx.mock
async def test_fresh_overrides_time_range_with_note(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=5, time_range="year")
    assert route.calls.last.request.url.params["time_range"] == "week"
    lines = out.splitlines()
    assert lines[0].startswith("today: ")
    assert "time_range ignored: fresh=5" in lines[1:3]


@respx.mock
async def test_fresh_passes_time_range_and_no_note_without_time_range(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=20)
    assert route.calls.last.request.url.params["time_range"] == "month"
    assert "time_range ignored" not in out
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=1000)
    assert "time_range" not in route.calls.last.request.url.params


@pytest.mark.parametrize("bad", [0, -1, 3651, "7", True, 1.5])
async def test_fresh_validation(client, bad):
    out = await run_search(client, BASE, ["a"], today=TODAY, fresh=bad)
    assert out.startswith("Error: fresh")


@respx.mock
async def test_domain_cap_in_output_and_ids_consecutive(client):
    items = [_hit_json(f"https://a.com/{i}", f"a{i}") for i in range(5)]
    items.append(_hit_json("https://b.com/1", "b1"))
    respx.get(f"{BASE}/search").respond(json=_payload(items))
    out = await run_search(client, BASE, ["a"], today=TODAY, max_results=30)
    ids = [l.split("]")[0] for l in out.splitlines() if l.startswith("[r")]
    assert ids == ["[r1", "[r2", "[r3"]
    assert out.count("+3 more from a.com") == 1
    second = out.index("[r2]")
    assert out.index("+3 more from a.com") > second
    assert out.index("+3 more from a.com") < out.index("[r3]")


@respx.mock
async def test_brief_rendering(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json("https://old.com/1", "old", "2020-01-01T00:00:00+00:00"),
        _hit_json("https://new.com/1", "new", "2026-12-01T00:00:00+00:00"),
        _hit_json("https://new.com/2", "new2"),
        _hit_json("https://new.com/3", "new3")]))
    out = await run_search(client, BASE, ["a"], today=TODAY, brief=True, fresh=30)
    assert "rrf=" not in out and "type=" not in out and "engines=" not in out
    assert "[r1] new\n    https://new.com/1\n    snippet text" in out
    assert "[r3] old (stale)\n    https://old.com/1\n    snippet text" in out
    assert "[r2] new2\n    https://new.com/2\n    snippet text +1 more from new.com" in out


@respx.mock
async def test_full_format_more_from_domain_on_signals_line(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json(f"https://a.com/{i}", f"a{i}") for i in range(3)]))
    out = await run_search(client, BASE, ["a"], today=TODAY)
    sig = [l for l in out.splitlines() if "rrf=" in l]
    assert len(sig) == 2 and sig[1].endswith("+1 more from a.com")
    assert "more from" not in sig[0]


@pytest.mark.parametrize("source", ["github", "wikipedia", "stackoverflow", "arxiv"])
@respx.mock
async def test_source_engines_sent_without_categories(client, source):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    await run_search(client, BASE, ["fastapi"], today=TODAY, source=source)
    params = route.calls.last.request.url.params
    assert params["engines"] == source
    assert "categories" not in params
    assert params["q"] == "fastapi"


@respx.mock
async def test_source_reddit_appends_site_upstream_only(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    await run_search(client, BASE, ["homelab", "nas"], today=TODAY, source="reddit")
    sent = {r.request.url.params["q"] for r in route.calls}
    assert sent == {"homelab site:reddit.com", "nas site:reddit.com"}
    params = route.calls.last.request.url.params
    assert params["categories"] == "general"
    assert "engines" not in params


@respx.mock
async def test_source_news_category(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    await run_search(client, BASE, ["openai"], today=TODAY, source="news")
    params = route.calls.last.request.url.params
    assert params["categories"] == "news"
    assert "engines" not in params


@respx.mock
async def test_source_web_uses_categories_param(client):
    route = respx.get(f"{BASE}/search").respond(json=fixture("searxng_news.json"))
    out = await run_search(client, BASE, ["a"], today=TODAY, categories="science")
    assert route.calls.last.request.url.params["categories"] == "science"
    assert "categories ignored" not in out


@respx.mock
async def test_source_unknown_is_validation_error(client):
    route = respx.get(f"{BASE}/search").respond(json={})
    out = await run_search(client, BASE, ["a"], source="bogus")
    assert out.startswith("Error: source must be one of web, github, wikipedia")
    assert "arxiv" in out and "news" in out
    assert not route.called


@respx.mock
async def test_source_categories_ignored_note(client):
    respx.get(f"{BASE}/search").respond(json=fixture("searxng_general.json"))
    out = await run_search(
        client, BASE, ["a"], today=TODAY, source="github", categories="science"
    )
    lines = out.split("\n")
    assert "categories ignored: source=github" in lines[:3]
    out = await run_search(client, BASE, ["a"], today=TODAY, source="github")
    assert "categories ignored" not in out


def _two_hits():
    return _payload([_hit_json("https://a.example/1", "A"), _hit_json("https://b.example/2", "B"),
                     _hit_json("https://c.example/3", "C")])


class FakeReader:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    async def __call__(self, url, query, budget):
        self.calls.append((url, query, budget))
        if url in self.fail:
            return f"== {url} ==\nerror: timeout", False
        return f"== {url} (status 200) ==\nmeta\n\nbody of {url}", True


@respx.mock
async def test_read_pages_follow_final_hits_and_split_budget(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    reader = FakeReader()
    text, cacheable = await search_with_meta(
        client, BASE, ["one", "two"], read=2, page_reader=reader, today=TODAY
    )
    assert cacheable
    assert len(reader.calls) == 2
    assert {c[1:] for c in reader.calls} == {("one two", 3000)}
    assert {c[0] for c in reader.calls} <= {
        "https://a.example/1", "https://b.example/2", "https://c.example/3"}
    for url, _, _ in reader.calls:
        assert f"\n    {url}\n" in text  # hit line; the page header is not repeated
        assert f"\n    meta\n\n    body of {url}" in text
    assert "== https://" not in text and text.count("body of https://") == 2


@respx.mock
async def test_read_failure_shows_error_and_not_cacheable(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    reader = FakeReader(fail={"https://a.example/1", "https://b.example/2", "https://c.example/3"})
    text, cacheable = await search_with_meta(
        client, BASE, ["q"], read=1, page_reader=reader, today=TODAY
    )
    assert not cacheable
    assert "    error: timeout" in text


@respx.mock
async def test_read_zero_makes_no_calls(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    reader = FakeReader()
    text, cacheable = await search_with_meta(
        client, BASE, ["q"], read=0, page_reader=reader, today=TODAY
    )
    assert reader.calls == [] and cacheable and "== https://" not in text


@pytest.mark.parametrize("bad", [-1, 4, True, "2"])
async def test_read_validation(client, bad):
    text, cacheable = await search_with_meta(client, BASE, ["q"], read=bad)
    assert text == "Error: read must be between 0 and 3." and not cacheable


# --- final fix wave ---------------------------------------------------------

@respx.mock
async def test_site_source_not_domain_capped_and_enrichment_reaches_three(client):
    from websearch_mcp.enrich import Enricher

    items = [dict(_hit_json(f"https://github.com/o/r{i}", f"repo {i}"),
                  engine="github", engines=["github"]) for i in range(5)]
    respx.get(f"{BASE}/search").respond(json=_payload(items))
    gh = respx.get(url__regex=r"https://api\.github\.com/repos/o/r\d$").respond(
        json={"stargazers_count": 1})
    respx.get(url__regex=r".*/releases/latest$").respond(404)
    out = await run_search(client, BASE, ["a"], today=TODAY, source="github",
                           enricher=Enricher(client))
    assert [l.split("]")[0] for l in out.splitlines() if l.startswith("[r")] == [
        "[r1", "[r2", "[r3", "[r4", "[r5"]
    assert "more from" not in out
    assert gh.call_count == 3
    assert out.count("    stars=1") == 3


@respx.mock
async def test_news_source_still_domain_capped(client):
    items = [_hit_json(f"https://a.com/{i}", f"a{i}") for i in range(4)]
    respx.get(f"{BASE}/search").respond(json=_payload(items))
    out = await run_search(client, BASE, ["a"], today=TODAY, source="news")
    assert "+2 more from a.com" in out


@pytest.mark.parametrize("kw", [{"fresh": 7}, {"time_range": "week"}])
@respx.mock
async def test_explicit_engine_source_sends_no_time_range(client, kw):
    route = respx.get(f"{BASE}/search").respond(json=_payload([
        dict(_hit_json("https://github.com/o/r", "r", "2020-01-01T00:00:00+00:00"),
             engines=["github"])]))
    out = await run_search(client, BASE, ["a"], today=TODAY, source="github", **kw)
    params = route.calls.last.request.url.params
    assert "time_range" not in params and params["engines"] == "github"
    assert "fresh: no time filter for source=github, stale marking only" in out.splitlines()
    if "fresh" in kw:
        assert " stale" in out


@respx.mock
async def test_explicit_engine_source_no_note_without_time_filter(client):
    respx.get(f"{BASE}/search").respond(json=_payload([_hit_json("https://x.com/1", "x")]))
    out = await run_search(client, BASE, ["a"], today=TODAY, source="arxiv")
    assert "no time filter" not in out


@respx.mock
async def test_category_source_keeps_time_range(client):
    route = respx.get(f"{BASE}/search").respond(json=_payload([_hit_json("https://x.com/1", "x")]))
    out = await run_search(client, BASE, ["a"], today=TODAY, source="news", fresh=7)
    assert route.calls.last.request.url.params["time_range"] == "week"
    assert "no time filter" not in out


WIKI_INFOBOX = {
    "query": "alan turing", "results": [], "answers": [], "suggestions": [],
    "unresponsive_engines": [],
    "infoboxes": [{
        "infobox": "Alan Turing",
        "id": "https://en.wikipedia.org/wiki/Alan_Turing",
        "content": "Alan Mathison Turing was an English mathematician. " * 10,
        "img_src": "https://upload.wikimedia.org/x.jpg",
        "urls": [{"title": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Alan_Turing"}],
        "engine": "wikipedia", "engines": ["wikipedia"],
    }],
}


@respx.mock
async def test_wikipedia_infobox_becomes_r1(client):
    respx.get(f"{BASE}/search").respond(json=WIKI_INFOBOX)
    out = await run_search(client, BASE, ["alan turing"], today=TODAY, source="wikipedia")
    assert "No results." not in out and "Infobox:" not in out
    assert "[r1] Alan Turing\n    https://en.wikipedia.org/wiki/Alan_Turing\n" in out
    assert "type=encyclopedia engines=wikipedia:1 " in out
    snippet = out.split("\n")[-1]
    assert snippet.startswith("    Alan Mathison Turing") and len(snippet.strip()) <= 300


@respx.mock
async def test_wikipedia_infobox_url_from_urls_and_enriched_and_read(client):
    from websearch_mcp.enrich import Enricher

    data = json.loads(json.dumps(WIKI_INFOBOX))
    data["infoboxes"][0]["id"] = "Q7251"
    data["infoboxes"][0]["urls"] = [
        {"title": "Official", "url": "https://turing.example/"},
        {"title": "Wikipedia", "url": "https://it.wikipedia.org/wiki/Alan_Turing"}]
    respx.get(f"{BASE}/search").respond(json=data)
    respx.get("https://it.wikipedia.org/api/rest_v1/page/summary/Alan_Turing").respond(
        json={"extract": "Summary from the API."})
    reader = FakeReader()
    out, _ = await search_with_meta(client, BASE, ["turing"], today=TODAY, source="wikipedia",
                                    enricher=Enricher(client), read=1, page_reader=reader)
    assert "    https://it.wikipedia.org/wiki/Alan_Turing\n" in out
    assert "    Summary from the API." in out
    assert reader.calls[0][0] == "https://it.wikipedia.org/wiki/Alan_Turing"


@respx.mock
async def test_wikipedia_infobox_without_wikipedia_url_keeps_line(client):
    data = json.loads(json.dumps(WIKI_INFOBOX))
    data["infoboxes"][0]["id"] = "https://www.wikidata.org/wiki/Q7251"
    data["infoboxes"][0]["urls"] = [{"title": "x", "url": "https://turing.example/"}]
    respx.get(f"{BASE}/search").respond(json=data)
    out = await run_search(client, BASE, ["turing"], today=TODAY, source="wikipedia")
    assert "Infobox: Alan Turing:" in out and "No results." in out


@respx.mock
async def test_web_source_never_synthesizes_from_infobox(client):
    respx.get(f"{BASE}/search").respond(json=WIKI_INFOBOX)
    out = await run_search(client, BASE, ["turing"], today=TODAY)
    assert "Infobox: Alan Turing:" in out and "No results." in out


@respx.mock
async def test_brief_more_from_domain_on_snippet_line(client):
    respx.get(f"{BASE}/search").respond(json=_payload([
        _hit_json(f"https://a.com/{i}", f"a{i}") for i in range(3)]))
    out = await run_search(client, BASE, ["a"], today=TODAY, brief=True)
    assert "[r2] a1\n    https://a.com/1\n    snippet text +1 more from a.com" in out


@respx.mock
async def test_read_block_header_dropped_and_blank_lines_not_indented(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    text, _ = await search_with_meta(
        client, BASE, ["q"], read=1, page_reader=FakeReader(), today=TODAY)
    assert "(status 200)" not in text
    assert "\n    meta\n\n    body of https://a.example/1" in text
    assert not any(l.strip() == "" and l for l in text.splitlines())


class RedirectReader(FakeReader):
    async def __call__(self, url, query, budget):
        self.calls.append((url, query, budget))
        return f"== {url}/final (status 200) ==\nmeta\n\nbody", True


@respx.mock
async def test_read_block_keeps_compact_header_after_redirect(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    text, _ = await search_with_meta(
        client, BASE, ["q"], read=1, page_reader=RedirectReader(), today=TODAY)
    assert "\n    == https://a.example/1/final ==\n    meta\n" in text


@respx.mock
async def test_read_replaces_failed_page_with_next_hit(client):
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    reader = FakeReader(fail={"https://a.example/1"})
    text, cacheable = await search_with_meta(
        client, BASE, ["q"], read=1, page_reader=reader, today=TODAY)
    assert [c[0] for c in reader.calls] == ["https://a.example/1", "https://b.example/2"]
    assert {c[2] for c in reader.calls} == {6000}
    assert "error:" not in text
    assert "    body of https://b.example/2" in text
    assert text.index("    body of https://b.example/2") > text.index("[r2]")
    assert cacheable


@respx.mock
async def test_read_at_most_two_extra_attempts_then_error_line(client):
    items = [_hit_json(f"https://h{i}.example/p", f"h{i}") for i in range(5)]
    respx.get(f"{BASE}/search").respond(200, json=_payload(items))
    reader = FakeReader(fail={f"https://h{i}.example/p" for i in range(5)})
    text, cacheable = await search_with_meta(
        client, BASE, ["q"], read=1, page_reader=reader, today=TODAY)
    assert len(reader.calls) == 3
    assert text.count("error: timeout") == 1
    assert not cacheable


@respx.mock
async def test_read_skips_unfetchable_urls_without_network(client, monkeypatch):
    from websearch_mcp import search_tool
    from websearch_mcp.fetcher import is_fetchable

    assert not is_fetchable("ftp://a.example/x") and not is_fetchable("https:///x")
    assert is_fetchable("https://a.example/1")
    monkeypatch.setattr(search_tool, "is_fetchable", lambda u: "a.example" not in u)
    respx.get(f"{BASE}/search").respond(200, json=_two_hits())
    reader = FakeReader()
    await search_with_meta(client, BASE, ["q"], read=1, page_reader=reader, today=TODAY)
    assert reader.calls[0][0] != "https://a.example/1" and len(reader.calls) == 1
