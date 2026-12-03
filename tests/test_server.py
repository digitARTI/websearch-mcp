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
        "queries", "categories", "time_range", "language", "max_results", "read",
    }
    assert tools["search"].input_schema["required"] == ["queries"]
    assert set(tools["fetch"].input_schema["properties"]) == {"urls", "max_chars", "offset"}
    assert tools["fetch"].input_schema["required"] == ["urls"]
    assert tools["search"].description.startswith("Free web search via a private SearXNG")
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
        assert "    == " + page in first.content[0].text
        assert route.call_count == 1
        # Different search-cache key, same page url/query/budget: page cache hit.
        await client.call_tool("search", {"queries": ["hello"], "read": 1, "max_results": 5})
        assert route.call_count == 1
