import hmac
import json
import os
import sys

import httpx
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .cache import TTLCache
from .engine_health import EngineHealth
from .enrich import Enricher
from .fetcher import fetch_page, fetch_with_meta
from .search_tool import search_with_meta

CACHE_TTL = 600
PAGE_CACHE_TTL = 3600
PAGE_CACHE_MAX = 512

SEARCH_DESCRIPTION = (
    "Free web search (private SearXNG). Results carry objective signals (engines, RRF, "
    "lexical match, source type, age): signals, not verdicts, so judge relevance and "
    "reliability yourself. source: github, wikipedia, reddit, stackoverflow, arxiv, news "
    "(default web). fresh=days for prices, versions, news, latest/current. read=1-3 "
    "returns the best passages of the top results, saving fetch calls. brief=true "
    "drops signals. Flow: search 1-3 phrasings, read or fetch the best, cite URLs."
)
FETCH_DESCRIPTION = (
    "Fetch 1-5 public URLs as clean text (HTML, PDF, plain), max 12000 chars per call; "
    "next_offset continues a page. Pass query to get only the relevant passages. "
    "Private/LAN addresses are refused."
)


def make_client() -> httpx.AsyncClient:
    # trust_env=False: a proxy env var would resolve hosts remotely and bypass the SSRF check.
    return httpx.AsyncClient(trust_env=False)


def build_server(searxng_url: str, client: httpx.AsyncClient) -> MCPServer:
    search_cache = TTLCache(CACHE_TTL)
    page_cache = TTLCache(PAGE_CACHE_TTL, max_entries=PAGE_CACHE_MAX)  # fetch + search reads
    enricher = Enricher(client)
    health = EngineHealth()  # one per app: pauses persist across tool calls
    tz = os.environ.get("TZ") or "UTC"
    mcp = MCPServer("websearch")

    async def cached(tool: str, args: dict, call) -> str:
        cache = page_cache if tool == "fetch" else search_cache
        key = tool + json.dumps(args, sort_keys=True)
        hit = cache.get(key)
        if hit is not None:
            return hit
        result, cacheable = await call()
        if cacheable:
            cache.set(key, result)
        return result

    async def page_reader(url: str, query: str, budget: int) -> tuple[str, bool]:
        key = f"fetch-page|{url}|{query}|{budget}"
        hit = page_cache.get(key)
        if hit is not None:
            return hit, True
        block, ok = await fetch_page(client, url, query, budget)
        if ok:
            page_cache.set(key, block)
        return block, ok

    @mcp.tool(name="search", description=SEARCH_DESCRIPTION)
    async def search(
        queries: list[str],
        source: str = "web",
        fresh: int | None = None,
        read: int = 0,
        brief: bool = False,
        categories: str = "general",
        time_range: str | None = None,
        language: str = "auto",
        max_results: int = 10,
    ) -> str:
        args = dict(queries=queries, source=source, fresh=fresh, read=read, brief=brief,
                    categories=categories, time_range=time_range, language=language,
                    max_results=max_results)
        # Same question in another case, order or padding is the same search.
        key_args = {**args, "queries": sorted(q.strip().casefold() for q in queries)}
        return await cached(
            "search", key_args,
            lambda: search_with_meta(
                client, searxng_url, page_reader=page_reader, enricher=enricher,
                health=health, tz=tz, **args,
            ),
        )

    @mcp.tool(name="fetch", description=FETCH_DESCRIPTION)
    async def fetch(
        urls: list[str],
        query: str | None = None,
        max_chars: int | None = None,
        offset: int = 0,
    ) -> str:
        args = dict(urls=urls, query=query, max_chars=max_chars, offset=offset)
        return await cached("fetch", args, lambda: fetch_with_meta(client, **args))

    return mcp


class BearerAuth:
    """ASGI middleware: every HTTP request must carry the Bearer token."""

    def __init__(self, app, token: str, client: httpx.AsyncClient | None = None):
        self.app = app
        self._token = token.encode()
        self.client = client

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = b""
        for name, value in scope["headers"]:
            if name == b"authorization":
                prefix = b"Bearer "
                if value[: len(prefix)].lower() == prefix.lower():
                    supplied = value[len(prefix):]
                break
        if not supplied or not hmac.compare_digest(supplied, self._token):
            body = b'{"error":"unauthorized"}'
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b"Bearer"),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_app(token: str, searxng_url: str) -> BearerAuth:
    client = make_client()
    mcp = build_server(searxng_url, client)
    # The server is reached by LAN IP, so the Host-header allow-list is disabled;
    # the Bearer check above is the gate.
    inner = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return BearerAuth(inner, token, client)


def main() -> None:
    token = os.environ.get("WEBSEARCH_TOKEN", "")
    if not token:
        print("WEBSEARCH_TOKEN is missing or empty", file=sys.stderr)
        raise SystemExit(2)
    searxng_url = os.environ.get("SEARXNG_URL", "http://searxng:8080")
    port = int(os.environ.get("PORT", "8790"))
    uvicorn.run(build_app(token, searxng_url), host="0.0.0.0", port=port)
