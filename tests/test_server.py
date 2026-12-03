import httpx
import pytest
import respx
from mcp.client import Client

from websearch_mcp import server
from websearch_mcp.server import build_app, build_server, make_client

SEARX = "http://searx.test"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


async def _run_lifespan(app):
    """Drive ASGI lifespan startup so the MCP session manager is running."""
    import asyncio

    inbox: asyncio.Queue = asyncio.Queue()
    outbox: asyncio.Queue = asyncio.Queue()
    await inbox.put({"type": "lifespan.startup"})
    task = asyncio.create_task(app({"type": "lifespan"}, inbox.get, outbox.put))
    msg = await outbox.get()
    assert msg["type"] == "lifespan.startup.complete", msg

    async def stop():
        await inbox.put({"type": "lifespan.shutdown"})
        await outbox.get()
        await task

    return stop


async def test_auth():
    app = build_app("secret", SEARX)
    stop = await _run_lifespan(app)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            r = await c.post("/mcp", json=INIT, headers=MCP_HEADERS)
            assert r.status_code == 401
            assert r.json() == {"error": "unauthorized"}
            r = await c.post(
                "/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer wrong"}
            )
            assert r.status_code == 401
            r = await c.post(
                "/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Basic secret"}
            )
            assert r.status_code == 401
            r = await c.post(
                "/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer secret"}
            )
            assert r.status_code == 200
    finally:
        await stop()


async def test_tools_listed():
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"search", "fetch"}
    assert set(tools["search"].input_schema["properties"]) == {
        "queries", "source", "fresh", "read", "brief", "categories", "time_range",
        "language", "max_results",
    }
    props = tools["search"].input_schema["properties"]
    assert props["source"]["default"] == "web"
    assert props["read"]["default"] == 0
    assert props["brief"]["default"] is False
    assert tools["search"].input_schema["required"] == ["queries"]
    assert set(tools["fetch"].input_schema["properties"]) == {"urls", "query", "max_chars", "offset"}
    assert tools["fetch"].input_schema["required"] == ["urls"]
    assert tools["search"].description.startswith("Free web search")
    assert "next_offset" in tools["fetch"].description


@respx.mock
async def test_search_cached():
    route = respx.get(f"{SEARX}/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://a.example/x", "title": "A", "content": "hello",
                     "engines": ["duckduckgo"], "positions": [1]}
                ],
                "unresponsive_engines": [],
            },
        )
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        first = await client.call_tool("search", {"queries": ["hello"]})
        second = await client.call_tool("search", {"queries": ["hello"]})
        assert first.content[0].text == second.content[0].text
        assert route.call_count == 1
        await client.call_tool("search", {"queries": ["other"]})
        assert route.call_count == 2


@respx.mock
async def test_errors_not_cached():
    route = respx.get(f"{SEARX}/search").mock(return_value=httpx.Response(500))
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        r1 = await client.call_tool("search", {"queries": ["q"]})
        await client.call_tool("search", {"queries": ["q"]})
        assert "No engine responded" in r1.content[0].text
        assert route.call_count == 2
        v = await client.call_tool("search", {"queries": []})
        assert v.content[0].text.startswith("Error:")


def test_client_ignores_proxy_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    client = make_client()
    assert client._trust_env is False
    assert client._mounts == {}


def test_main_requires_token(monkeypatch, capsys):
    monkeypatch.delenv("WEBSEARCH_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 2
    assert "WEBSEARCH_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("WEBSEARCH_TOKEN", "")
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 2


@respx.mock
async def test_fetch_with_error_block_not_cached():
    route = respx.get("https://93.184.216.34/p").mock(side_effect=httpx.ConnectTimeout("t"))
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        for _ in range(2):
            r = await client.call_tool("fetch", {"urls": ["https://93.184.216.34/p"]})
            assert "error: timeout" in r.content[0].text
        assert route.call_count == 2


@respx.mock
async def test_fetch_success_cached():
    route = respx.get("https://93.184.216.34/q").respond(
        200, text="ciao", headers={"content-type": "text/plain"}
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        for _ in range(2):
            await client.call_tool("fetch", {"urls": ["https://93.184.216.34/q"]})
        assert route.call_count == 1


@respx.mock
async def test_search_with_failed_query_not_cached():
    ok = {"results": [{"url": "https://a.example/x", "title": "A", "content": "h",
                       "engines": ["duckduckgo"]}]}
    route = respx.get(f"{SEARX}/search").mock(
        side_effect=[httpx.Response(200, json=ok), httpx.Response(500)] * 2
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        r1 = await client.call_tool("search", {"queries": ["a", "b"]})
        assert "failed" in r1.content[0].text
        await client.call_tool("search", {"queries": ["a", "b"]})
        assert route.call_count == 4


@respx.mock
async def test_search_zero_hits_with_unresponsive_not_cached():
    route = respx.get(f"{SEARX}/search").respond(
        json={"results": [], "unresponsive_engines": [["brave", "timeout"]]}
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        await client.call_tool("search", {"queries": ["q"]})
        await client.call_tool("search", {"queries": ["q"]})
        assert route.call_count == 2


@respx.mock
async def test_search_read_page_shares_page_cache():
    page = "https://93.184.216.34/doc"
    route = respx.get(page).respond(
        200, text="hello world body", headers={"content-type": "text/plain"}
    )
    respx.get(f"{SEARX}/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [{"url": page, "title": "A", "content": "hello",
                             "engines": ["duckduckgo"], "positions": [1]}],
                "unresponsive_engines": [],
            },
        )
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        first = await client.call_tool("search", {"queries": ["hello"], "read": 1})
        assert "\n    hello world body" in first.content[0].text
        assert route.call_count == 1
        # Different search-cache key, same page url/query/budget: page cache hit.
        await client.call_tool("search", {"queries": ["hello"], "read": 1, "max_results": 5})
        assert route.call_count == 1


# Baseline measured on the pre-feature code (5f68996): descriptions 562 chars + compact
# JSON input schemas 717 chars. The new options may cost at most 1.4x that.
BASELINE_CHARS = 1279


async def test_description_budget():
    import json

    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    schemas = sum(
        len(json.dumps(t.input_schema, separators=(",", ":"))) for t in tools
    )
    total = len(server.SEARCH_DESCRIPTION) + len(server.FETCH_DESCRIPTION) + schemas
    assert total <= BASELINE_CHARS * 1.4, total
    assert "signals, not verdicts" in server.SEARCH_DESCRIPTION
    assert "judge" in server.SEARCH_DESCRIPTION
    assert "query" in server.FETCH_DESCRIPTION


@respx.mock
async def test_search_cache_key_normalized():
    route = respx.get(f"{SEARX}/search").respond(
        json={"results": [{"url": "https://a.example/x", "title": "A", "content": "h",
                           "engines": ["duckduckgo"], "positions": [1]}],
              "unresponsive_engines": []}
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        await client.call_tool("search", {"queries": ["Hello World", "foo"]})
        n = route.call_count
        await client.call_tool("search", {"queries": [" foo ", "hello world"]})
        assert route.call_count == n
        await client.call_tool("search", {"queries": ["foo", "hello world"], "brief": True})
        assert route.call_count > n


@respx.mock
async def test_engine_pause_persists_across_calls():
    seen: list[str | None] = []

    def result(engine: str) -> dict:
        return {"url": f"https://{engine[:3]}.example/x", "title": "A", "content": "h",
                "engine": engine, "engines": [engine], "positions": [1]}

    def handler(request):
        seen.append(request.url.params.get("disabled_engines"))
        if len(seen) == 1:  # both engines answer once, so the pause is allowed to bite
            body = {"results": [result("duckduckgo"), result("google cse")],
                    "unresponsive_engines": []}
        else:
            body = {"results": [result("duckduckgo")],
                    "unresponsive_engines": [["google cse", "timeout"]]}
        return httpx.Response(200, json=body)

    respx.get(f"{SEARX}/search").mock(side_effect=handler)
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        for i in range(5):  # one answered + three failures pause it; separate tool calls
            await client.call_tool("search", {"queries": [f"q{i}"]})
    assert seen[:4] == [None] * 4
    assert seen[4] == "google cse__general"


async def test_tz_from_env(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Rome")
    respx_mock = respx.mock(assert_all_called=False)
    with respx_mock:
        respx_mock.get(f"{SEARX}/search").respond(json={"results": [], "unresponsive_engines": []})
        mcp = build_server(SEARX, make_client())
        async with Client(mcp) as client:
            r = await client.call_tool("search", {"queries": ["x"]})
    assert "(Europe/Rome)" in r.content[0].text.splitlines()[0]


@respx.mock
async def test_fetch_passes_query():
    respx.get("https://93.184.216.34/doc").respond(
        200, text="alpha beta\n\nthe needle is here\n\n" + "filler " * 800,
        headers={"content-type": "text/plain"},
    )
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        r = await client.call_tool("fetch", {"urls": ["https://93.184.216.34/doc"], "query": "needle"})
    text = r.content[0].text
    assert "needle" in text and "passages=" in text


@respx.mock
async def test_fetch_non_2xx_not_cached():
    route = respx.get("https://93.184.216.34/busy").respond(
        429, text="rate limited", headers={"content-type": "text/plain"})
    mcp = build_server(SEARX, make_client())
    async with Client(mcp) as client:
        for _ in range(2):
            r = await client.call_tool("fetch", {"urls": ["https://93.184.216.34/busy"]})
            assert "(status 429)" in r.content[0].text
        assert route.call_count == 2


def test_page_cache_size():
    assert server.PAGE_CACHE_MAX == 512
