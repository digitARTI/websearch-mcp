from pathlib import Path

import httpx
import pytest
import respx

from websearch_mcp.fetcher import run_fetch

FIX = Path(__file__).parent / "fixtures"


async def public_resolver(host):
    return {"93.184.216.34"}


async def fetch(client, urls, **kw):
    return await run_fetch(client, urls, resolver=public_resolver, **kw)


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c


@respx.mock
async def test_html_extraction(client):
    html = (FIX / "article.html").read_bytes()
    respx.get("https://blog.test/lievito").respond(
        200, content=html, headers={"content-type": "text/html; charset=utf-8"}
    )
    out = await fetch(client, ["https://blog.test/lievito"], max_chars=12000)
    assert out.startswith("== https://blog.test/lievito (status 200) ==")
    head = out.split("\n\n", 1)[0]
    assert "title=Come funziona il lievito madre" in head
    assert "author=Giulia Rossi" in head
    assert "date=2025-03-14" in head
    assert "lang=it" in head
    assert "words=" in head
    assert "coltura di lieviti e batteri lattici" in out
    assert "premia la pazienza" in out
    for junk in ("MENUVOCE", "FOOTER", "SIDEBAR"):
        assert junk not in out


@respx.mock
async def test_pdf(client):
    respx.get("https://x.test/a.pdf").respond(
        200, content=(FIX / "sample.pdf").read_bytes(), headers={"content-type": "application/pdf"}
    )
    out = await fetch(client, ["https://x.test/a.pdf"])
    assert "Hello PDF fetch test 12345" in out


@respx.mock
async def test_plain_passthrough(client):
    respx.get("https://x.test/t").respond(200, text="ciao\nmondo", headers={"content-type": "text/plain"})
    respx.get("https://x.test/j").respond(200, content=b'{"a": 1}', headers={"content-type": "application/json"})
    out = await fetch(client, ["https://x.test/t", "https://x.test/j"])
    assert "ciao\nmondo" in out
    assert '{"a": 1}' in out


@respx.mock
async def test_redirect_to_private_blocked(client):
    respx.get("http://example.test/").respond(302, headers={"location": "http://10.1.2.3:8006/"})
    private = respx.get("http://10.1.2.3:8006/").respond(200, text="secret")
    out = await fetch(client, ["http://example.test/"])
    assert "== http://example.test/ ==\nerror: non-public address" in out
    assert not private.called


@respx.mock
async def test_redirect_to_hostname_resolving_private_blocked(client):
    async def resolver(host):
        return {"10.0.0.9"} if host == "evil.test" else {"93.184.216.34"}

    respx.get("http://example.test/").respond(302, headers={"location": "http://evil.test/"})
    evil = respx.get("http://evil.test/").respond(200, text="secret")
    out = await run_fetch(client, ["http://example.test/"], resolver=resolver)
    assert "error: non-public address" in out
    assert not evil.called


@respx.mock
async def test_initial_private_url_never_requested(client):
    route = respx.get("http://10.1.2.3:8006/").respond(200, text="secret")
    out = await fetch(client, ["http://10.1.2.3:8006/"])
    assert "error: non-public address" in out
    assert not route.called


@respx.mock
async def test_relative_redirect_and_too_many(client):
    respx.get("https://r.test/start").respond(302, headers={"location": "/next"})
    respx.get("https://r.test/next").respond(200, text="ok", headers={"content-type": "text/plain"})
    assert "ok" in await fetch(client, ["https://r.test/start"])

    respx.get("https://loop.test/").respond(302, headers={"location": "https://loop.test/"})
    out = await fetch(client, ["https://loop.test/"])
    assert "error: too many redirects" in out
    assert respx.calls.call_count == 2 + 6  # 6 requests for the loop: 5 redirects followed, 6th refused


@respx.mock
async def test_five_redirects_allowed(client):
    for i in range(5):
        respx.get(f"https://c.test/{i}").respond(302, headers={"location": f"/{i + 1}"})
    respx.get("https://c.test/5").respond(200, text="fine", headers={"content-type": "text/plain"})
    assert "fine" in await fetch(client, ["https://c.test/0"])


@respx.mock
async def test_unsupported_and_size(client):
    respx.get("https://x.test/z").respond(200, content=b"PK", headers={"content-type": "application/zip"})
    big = b"a" * (11 * 1024 * 1024)
    respx.get("https://x.test/big").respond(200, content=big, headers={"content-type": "text/plain"})
    respx.get("https://x.test/ok").respond(200, text="va bene", headers={"content-type": "text/plain"})
    out = await fetch(client, ["https://x.test/z", "https://x.test/big", "https://x.test/ok"])
    assert "== https://x.test/z ==\nerror: unsupported content type application/zip" in out
    assert "== https://x.test/big ==\nerror: response over 10 MB" in out
    assert "va bene" in out


@respx.mock
async def test_content_length_rejected_early(client):
    respx.get("https://x.test/cl").respond(
        200, content=b"x", headers={"content-type": "text/plain", "content-length": str(50 * 1024 * 1024)}
    )
    out = await fetch(client, ["https://x.test/cl"])
    assert "error: response over 10 MB" in out


@respx.mock
async def test_other_errors_isolated(client):
    respx.get("https://x.test/to").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get("https://x.test/ce").mock(side_effect=httpx.ConnectError("no"))
    out = await fetch(client, ["https://x.test/to", "https://x.test/ce"])
    assert "== https://x.test/to ==\nerror: timeout" in out
    assert "== https://x.test/ce ==\nerror: ConnectError" in out


async def test_dns_failure_is_error_block(client):
    import socket

    async def bad(host):
        raise socket.gaierror(-2, "nope")

    out = await run_fetch(client, ["https://nx.test/"], resolver=bad)
    assert "error: gaierror" in out


@respx.mock
async def test_budget_and_offset(client):
    text = "".join(f"{i:05d} " for i in range(5000))  # 30000 chars
    for i in range(5):
        respx.get(f"https://b.test/{i}").respond(200, text=text, headers={"content-type": "text/plain"})
    urls = [f"https://b.test/{i}" for i in range(5)]
    out = await fetch(client, urls, max_chars=4000)
    assert len(out.split("== https://b.test/")) == 6
    assert out.count("truncated=true next_offset=2400") == 5
    body = sum(len(p.split("\n\n")[1]) for p in out.split("== https://b.test/")[1:])
    assert body <= 12000
    assert text[:2400] in out

    out2 = await fetch(client, urls[:1], max_chars=4000, offset=2400)
    assert "next_offset=6400" in out2
    assert text[2400:6400] in out2
    assert text[:50] not in out2

    single = await fetch(client, urls[:1], max_chars=100000)
    assert "next_offset=12000" in single


@respx.mock
async def test_not_truncated_has_no_marker(client):
    respx.get("https://x.test/s").respond(200, text="breve", headers={"content-type": "text/plain"})
    assert "truncated" not in await fetch(client, ["https://x.test/s"])


@respx.mock
@pytest.mark.parametrize(
    "urls,kw",
    [
        ([], {}),
        (["https://x.test/"] * 6, {}),
        (["https://x.test/"], {"max_chars": 0}),
        (["https://x.test/"], {"offset": -1}),
    ],
)
async def test_validation(client, urls, kw):
    out = await fetch(client, urls, **kw)
    assert out.startswith("Error:")
    assert respx.calls.call_count == 0


@respx.mock
async def test_idna_checks_punycode_host(client):
    seen = []

    async def resolver(host):
        seen.append(host)
        return {"10.0.0.9"} if host == "xn--fa-hia.de" else {"93.184.216.34"}

    route = respx.get(url__regex=r"http://.*").respond(200, text="x", headers={"content-type": "text/plain"})
    out = await run_fetch(client, ["http://faß.de/"], resolver=resolver)
    assert seen == ["xn--fa-hia.de"]
    assert "error: non-public address" in out
    assert not route.called


@respx.mock
async def test_ipv6_literal_url_blocked(client):
    out = await fetch(client, ["http://[::1]:8080/", "http://[64:ff9b::c0a8:101]/"])
    assert out.count("error: non-public address") == 2


@respx.mock
async def test_bad_urls_are_per_url_errors(client):
    respx.get("https://good.test/a").respond(200, text="contenuto buono", headers={"content-type": "text/plain"})
    out = await fetch(client, ["https://good.test/a", "http:///go/v1/abc", "ftp://x.org/a"])
    assert not out.startswith("Error:")
    assert "contenuto buono" in out
    assert "== http:///go/v1/abc ==\nerror: invalid URL" in out
    assert "== ftp://x.org/a ==\nerror: unsupported scheme" in out


@respx.mock
async def test_invalid_url_is_per_url_error(client):
    out = await fetch(client, ["http://0177.0.0.1/", "not a url"])
    assert not out.startswith("Error:")
    assert "error: invalid URL" in out
    assert respx.calls.call_count == 0


@respx.mock
async def test_offset_beyond_end(client):
    respx.get("https://x.test/s").respond(200, text="breve", headers={"content-type": "text/plain"})
    out = await fetch(client, ["https://x.test/s"], offset=100)
    assert "offset past end (len=5)" in out


@respx.mock
async def test_query_mode_selects_relevant_passages(client):
    html = (FIX / "long_article.html").read_bytes()
    respx.get("https://blog.test/long").respond(
        200, content=html, headers={"content-type": "text/html; charset=utf-8"}
    )
    full = await fetch(client, ["https://blog.test/long"], max_chars=12000)
    out = await fetch(client, ["https://blog.test/long"], query="sourdough hydration")
    assert "75 percent hydration" in out
    head = out.split("\n\n", 1)[0]
    assert "passages=" in head
    assert "next_offset" not in out and "truncated" not in out
    from websearch_mcp.fetcher import _extract_html

    text_len = len(_extract_html(html)[0])
    assert text_len >= 20000
    assert len(out.split("\n\n", 1)[1]) <= 0.4 * text_len
    assert len(full) > 0


@respx.mock
async def test_query_mode_no_match_falls_back_to_start(client):
    html = (FIX / "long_article.html").read_bytes()
    respx.get("https://blog.test/long").respond(
        200, content=html, headers={"content-type": "text/html"}
    )
    out = await fetch(client, ["https://blog.test/long"], query="zzzqqq")
    assert "passages=0/" in out
    assert "Slow Bakery" in out


async def test_query_with_offset_is_error(client):
    out = await fetch(client, ["https://blog.test/long"], query="x", offset=5)
    assert out == "Error: offset cannot be used with query."


@respx.mock
async def test_fetch_page_helper(client):
    from websearch_mcp.fetcher import fetch_page

    html = (FIX / "long_article.html").read_bytes()
    respx.get("https://blog.test/long").respond(
        200, content=html, headers={"content-type": "text/html"}
    )
    block, ok = await fetch_page(
        client, "https://blog.test/long", "sourdough hydration", 1500, resolver=public_resolver
    )
    assert ok and block.startswith("== https://blog.test/long (status 200) ==")
    assert "passages=" in block


@respx.mock
async def test_non_2xx_page_shown_but_not_cacheable(client):
    from websearch_mcp.fetcher import fetch_page, fetch_with_meta

    respx.get("https://x.test/busy").respond(
        429, text="Too many requests", headers={"content-type": "text/plain"})
    respx.get("https://x.test/ok").respond(200, text="fine", headers={"content-type": "text/plain"})
    out, cacheable = await fetch_with_meta(client, ["https://x.test/busy"], resolver=public_resolver)
    assert "(status 429)" in out and "Too many requests" in out and not cacheable
    out, cacheable = await fetch_with_meta(client, ["https://x.test/ok"], resolver=public_resolver)
    assert cacheable
    block, ok = await fetch_page(client, "https://x.test/busy", "requests", 1000,
                                 resolver=public_resolver)
    assert "(status 429)" in block and not ok


@respx.mock
async def test_whitespace_query_is_none(client):
    respx.get("https://x.test/t").respond(200, text="a" * 50, headers={"content-type": "text/plain"})
    out = await fetch(client, ["https://x.test/t"], query="   ", offset=10)
    assert not out.startswith("Error") and "passages=" not in out
    assert "a" * 40 in out and "a" * 41 not in out
