import hmac
import json
import os
import sys

import httpx
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .cache import TTLCache
from .enrich import Enricher
from .fetcher import fetch_page, fetch_with_meta
from .search_tool import search_with_meta

CACHE_TTL = 600
PAGE_CACHE_TTL = 3600

SEARCH_DESCRIPTION = (
    "Free web search via a private SearXNG metasearch. Returns ranked results with "
    "objective signals (engines and positions, RRF consensus score, lexical match 0-1, "
    "source type, age). These are signals, not verdicts: judge relevance and reliability "
    "yourself. Typical flow: search with 1-3 phrasings → pick 2-4 promising results → "
    "fetch them → compare sources → cite URLs."
)
FETCH_DESCRIPTION = (
    "Fetch 1-5 public URLs and return clean extracted text (HTML, PDF, plain). Output is "
    "capped at 12000 chars per call; use next_offset to continue a truncated page. "
    "Private/LAN addresses are refused."
)


def make_client() -> httpx.AsyncClient:
    # trust_env=False: a proxy env var would resolve hosts remotely and bypass the SSRF check.
    return httpx.AsyncClient(trust_env=False)


def build_server(searxng_url: str, client: httpx.AsyncClient) -> MCPServer:
    search_cache = TTLCache(CACHE_TTL)
    page_cache = TTLCache(PAGE_CACHE_TTL)  # fetch tool and pages read by search
    enricher = Enricher(client)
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
        categories: str = "general",
        time_range: str | None = None,
        language: str = "auto",
        max_results: int = 10,
        read: int = 0,
    ) -> str:
        args = dict(queries=queries, categories=categories, time_range=time_range,
                    language=language, max_results=max_results, read=read)
        return await cached(
            "search", args,
            lambda: search_with_meta(client, searxng_url, page_reader=page_reader, enricher=enricher, **args),
        )

    @mcp.tool(name="fetch", description=FETCH_DESCRIPTION)
    async def fetch(urls: list[str], max_chars: int = 4000, offset: int = 0) -> str:
        args = dict(urls=urls, max_chars=max_chars, offset=offset)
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
