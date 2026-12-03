import time

import httpx
import pytest
import respx

from websearch_mcp.enrich import Enricher, parse_repo, parse_wikipedia
from websearch_mcp.models import Hit
from websearch_mcp.search_tool import run_search, search_with_meta

BASE = "http://searx.test"
GH = "https://api.github.com/repos"
UA = "websearch-mcp (+https://github.com/digitARTI/websearch-mcp)"


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


def hit(url, snippet="engine snippet"):
    return Hit(id="r1", url=url, title="t", snippet=snippet, domain="d",
               source_type="x", engines={"e": 1}, rrf=0.1, lexical=0.5,
               queries_matched=1, published=None, age_days=None)


REPO = {
    "stargazers_count": 1234, "forks_count": 56, "language": "Python",
    "pushed_at": "2026-11-30T10:00:00Z", "license": {"spdx_id": "MIT"},
    "archived": False, "description": "A great repo",
}


def payload(items):
    return {"query": "q", "results": items, "answers": [], "infoboxes": [],
            "suggestions": [], "unresponsive_engines": []}


def item(url, content="snippet text"):
    return {"url": url, "title": "title", "content": content, "engine": "github",
            "engines": ["github"], "positions": [1], "score": 1.0, "category": "it"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_parse_repo():
    assert parse_repo("https://github.com/psf/requests") == ("psf", "requests")
    assert parse_repo("https://github.com/psf/requests/issues/12") == ("psf", "requests")
    assert parse_repo("https://github.com/psf/requests.git") == ("psf", "requests")
    for bad in ("https://github.com/topics/python", "https://github.com/orgs/x/people",
                "https://github.com/psf", "https://github.com/", "https://example.com/a/b",
                "https://github.com/marketplace/foo", "https://github.com/sponsors/x"):
        assert parse_repo(bad) is None


def test_parse_wikipedia():
    assert parse_wikipedia("https://en.wikipedia.org/wiki/Python_(language)") == (
        "en.wikipedia.org", "Python_(language)")
    assert parse_wikipedia("https://it.m.wikipedia.org/wiki/Caff%C3%A8#x") == (
        "it.wikipedia.org", "Caff%C3%A8")
    assert parse_wikipedia("https://en.wikipedia.org/w/index.php?x=1") is None
    assert parse_wikipedia("https://example.com/wiki/X") is None


@respx.mock
async def test_github_happy_path(client):
    route = respx.get(f"{GH}/psf/requests").respond(json=REPO)
    rel = respx.get(f"{GH}/psf/requests/releases/latest").respond(
        json={"tag_name": "v2.32.0", "published_at": "2026-05-01T00:00:00Z"})
    h = hit("https://github.com/psf/requests", snippet="")
    notes = await Enricher(client).github([h])
    assert notes == []
    assert h.extra == ("stars=1234 forks=56 lang=Python pushed=2026-11-30 "
                       "license=MIT release=v2.32.0 (2026-05-01)")
    assert h.snippet == "A great repo"
    req = route.calls.last.request
    assert req.headers["accept"] == "application/vnd.github+json"
    assert req.headers["user-agent"] == UA
    assert rel.called


@respx.mock
async def test_github_omissions_archived_and_snippet_kept(client):
    respx.get(f"{GH}/a/b").respond(json={
        "stargazers_count": 0, "forks_count": 2, "language": None,
        "pushed_at": None, "license": None, "archived": True, "description": "d"})
    respx.get(f"{GH}/a/b/releases/latest").respond(404)
    h = hit("https://github.com/a/b")
    await Enricher(client).github([h])
    assert h.extra == "stars=0 forks=2 archived"
    assert h.snippet == "engine snippet"


@respx.mock
async def test_release_only_for_first_repo_and_max_three(client):
    for n in "abcd":
        respx.get(f"{GH}/o/{n}").respond(json=REPO)
    rel = respx.get(url__regex=r".*/releases/latest").respond(404)
    hits = [hit(f"https://github.com/o/{n}") for n in "abcd"]
    hits.insert(1, hit("https://github.com/o/a/issues/3"))  # duplicate repo
    await Enricher(client).github(hits)
    assert rel.call_count == 1
    assert "releases" in str(rel.calls.last.request.url) and "/o/a/" in str(rel.calls.last.request.url)
    assert hits[3].extra and not hits[4].extra  # a, b, c enriched; d not
    assert respx.calls.call_count == 4  # 3 repos + 1 release


@respx.mock
async def test_reserved_paths_ignored(client):
    h = hit("https://github.com/topics/python")
    assert await Enricher(client).github([h]) == []
    assert respx.calls.call_count == 0 and h.extra == ""


@respx.mock
async def test_rate_limit_403_note_and_skip_until_reset(client, monkeypatch):
    clock = Clock()
    now = 1_000_000.0
    monkeypatch.setattr(time, "time", lambda: now)
    reset = now + 600  # 1_000_600 -> 1970-01-12 13:56:40 UTC
    route = respx.get(f"{GH}/a/b").respond(
        403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(reset))})
    rel = respx.get(f"{GH}/a/b/releases/latest").respond(
        403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(reset))})
    e = Enricher(client, clock=clock)
    h = hit("https://github.com/a/b")
    notes = await e.github([h])
    assert notes == ["GitHub data skipped: rate limit (resets 13:56 UTC)"]
    assert h.extra == ""
    calls = respx.calls.call_count
    assert await e.github([hit("https://github.com/c/d")]) == notes
    assert respx.calls.call_count == calls  # skipped
    # a search without repos has no note
    assert await e.github([hit("https://example.com")]) == []
    clock.t += 601  # past reset
    route.respond(json=REPO)
    rel.respond(404)
    h2 = hit("https://github.com/a/b")
    assert await e.github([h2]) == []
    assert h2.extra.startswith("stars=1234")


@respx.mock
async def test_low_remaining_on_200_skips_later_calls(client):
    clock = Clock()
    respx.get(f"{GH}/a/b").respond(json=REPO, headers={
        "X-RateLimit-Remaining": "4", "X-RateLimit-Reset": str(int(time.time()) + 900)})
    respx.get(f"{GH}/a/b/releases/latest").respond(404)
    e = Enricher(client, clock=clock)
    await e.github([hit("https://github.com/a/b")])
    n = respx.calls.call_count
    notes = await e.github([hit("https://github.com/c/d")])
    assert notes and notes[0].startswith("GitHub data skipped: rate limit (resets ")
    assert respx.calls.call_count == n


@respx.mock
async def test_timeout_is_silent(client):
    respx.get(url__regex=r".*api\.github\.com.*").mock(side_effect=httpx.ReadTimeout("slow"))
    h = hit("https://github.com/a/b")
    assert await Enricher(client).github([h]) == []
    assert h.extra == "" and h.snippet == "engine snippet"


@respx.mock
async def test_api_responses_cached_one_hour(client):
    clock = Clock()
    route = respx.get(f"{GH}/a/b").respond(json=REPO)
    respx.get(f"{GH}/a/b/releases/latest").respond(404)
    e = Enricher(client, clock=clock)
    await e.github([hit("https://github.com/a/b")])
    await e.github([hit("https://github.com/a/b")])
    assert route.call_count == 1
    clock.t += 3601
    await e.github([hit("https://github.com/a/b")])
    assert route.call_count == 2


@respx.mock
async def test_wikipedia_non_english_host_and_cap(client):
    route = respx.get("https://it.wikipedia.org/api/rest_v1/page/summary/Caff%C3%A8").respond(
        json={"extract": "x" * 900})
    h = hit("https://it.m.wikipedia.org/wiki/Caff%C3%A8")
    await Enricher(client).wikipedia([h])
    assert h.snippet == "x" * 600
    assert route.calls.last.request.headers["user-agent"] == UA


@respx.mock
async def test_wikipedia_404_keeps_snippet(client):
    respx.get(url__regex=r".*wikipedia\.org/api.*").respond(404)
    h = hit("https://en.wikipedia.org/wiki/Nope")
    await Enricher(client).wikipedia([h])
    assert h.snippet == "engine snippet"


@respx.mock
async def test_search_github_renders_extra_line_and_brief(client):
    respx.get(f"{BASE}/search").respond(json=payload([item("https://github.com/a/b")]))
    respx.get(f"{GH}/a/b").respond(json=REPO)
    respx.get(f"{GH}/a/b/releases/latest").respond(404)
    e = Enricher(client)
    out = await run_search(client, BASE, ["q"], source="github", enricher=e)
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if "rrf=" in l)
    assert lines[i + 1] == "    stars=1234 forks=56 lang=Python pushed=2026-11-30 license=MIT"
    assert lines[i + 2] == "    snippet text"
    out = await run_search(client, BASE, ["q"], source="github", enricher=e, brief=True)
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("[r1]"))
    assert lines[i + 1] == "    https://github.com/a/b"
    assert lines[i + 2].startswith("    stars=1234")


@respx.mock
async def test_search_rate_limit_note_not_cacheable(client):
    respx.get(f"{BASE}/search").respond(json=payload([item("https://github.com/a/b")]))
    respx.get(url__regex=r".*api\.github\.com.*").respond(
        403, headers={"X-RateLimit-Remaining": "0",
                      "X-RateLimit-Reset": str(int(time.time()) + 600)})
    out, cacheable = await search_with_meta(
        client, BASE, ["q"], source="github", enricher=Enricher(client))
    assert "[r1]" in out and "GitHub data skipped: rate limit (resets " in out
    assert not cacheable


@respx.mock
async def test_search_web_source_makes_no_enrichment_calls(client):
    respx.get(f"{BASE}/search").respond(json=payload([
        item("https://github.com/a/b"), item("https://en.wikipedia.org/wiki/X")]))
    out, cacheable = await search_with_meta(
        client, BASE, ["q"], source="web", enricher=Enricher(client))
    assert respx.calls.call_count == 1 and cacheable
    assert "stars=" not in out


@respx.mock
async def test_search_wikipedia_replaces_snippet(client):
    respx.get(f"{BASE}/search").respond(
        json=payload([item("https://en.wikipedia.org/wiki/Python")]))
    respx.get("https://en.wikipedia.org/api/rest_v1/page/summary/Python").respond(
        json={"extract": "Python is a language."})
    out = await run_search(client, BASE, ["q"], source="wikipedia", enricher=Enricher(client))
    assert "    Python is a language." in out and "snippet text" not in out


@pytest.mark.parametrize("bad", ["inf", "nan", "-inf"])
@respx.mock
async def test_non_finite_reset_uses_one_hour(client, monkeypatch, bad):
    clock = Clock()
    monkeypatch.setattr(time, "time", lambda: 1_000_000.0)
    respx.get(f"{GH}/a/b").respond(403, headers={
        "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": bad})
    respx.get(f"{GH}/a/b/releases/latest").respond(403)
    e = Enricher(client, clock=clock)
    notes = await e.github([hit("https://github.com/a/b")])
    assert notes == ["GitHub data skipped: rate limit (resets 14:46 UTC)"]
    clock.t += 3599
    assert e._rate_limited()
    clock.t += 2
    assert not e._rate_limited()


def test_parse_repo_rejects_unsafe_names():
    for bad in ("https://github.com/../x", "https://github.com/a/..",
                "https://github.com/a/.", "https://github.com/a%2Fb/c",
                "https://github.com/a/b%3Fc", "https://github.com/a b/c"):
        assert parse_repo(bad) is None, bad
    assert parse_repo("https://github.com/a.b_c-d/e.f") == ("a.b_c-d", "e.f")


@respx.mock
async def test_cache_keeps_only_used_fields(client):
    respx.get(f"{GH}/a/b").respond(json={**REPO, "owner": {"login": "a" * 500},
                                         "license": {"spdx_id": "MIT", "url": "u" * 300}})
    respx.get(f"{GH}/a/b/releases/latest").respond(
        json={"tag_name": "v1", "published_at": "2026-01-01T00:00:00Z", "body": "b" * 900})
    respx.get("https://en.wikipedia.org/api/rest_v1/page/summary/X").respond(
        json={"extract": "Ex.", "content_urls": {"desktop": "d" * 400}})
    e = Enricher(client)
    h = hit("https://github.com/a/b")
    await e.github([h])
    await e.wikipedia([hit("https://en.wikipedia.org/wiki/X")])
    cached = "".join(v for _, v in e._cache._data.values())
    assert "owner" not in cached and "body" not in cached and "content_urls" not in cached
    assert '"url"' not in cached
    h2 = hit("https://github.com/a/b")
    await e.github([h2])  # from cache
    assert h2.extra == h.extra and "release=v1 (2026-01-01)" in h.extra
    assert "license=MIT" in h.extra
