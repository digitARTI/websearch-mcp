"""Offline size measurement for the search/fetch options (development only).

Runs the real tool code against the recorded SearXNG fixtures and sample pages
(respx, no network) and prints how many characters each call returns.

    uv run python scripts/measure.py
"""

import asyncio
import json
from pathlib import Path

import httpx
import respx

from websearch_mcp.fetcher import fetch_page, fetch_with_meta
from websearch_mcp.search_tool import search_with_meta

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"
SEARX = "http://searx.test"
PAGE = "https://93.184.216.34/{n}"  # public literal IP: no DNS lookup
QUERY = "python asyncio tutorial"
FETCH_QUERY = "sourdough starter feeding schedule"


async def public_resolver(host):
    return {"93.184.216.34"}


async def main() -> None:
    general = json.loads((FIX / "searxng_general.json").read_text())
    article = (FIX / "article.html").read_bytes()
    long_article = (FIX / "long_article.html").read_bytes()
    html = {"content-type": "text/html; charset=utf-8"}
    rows: list[tuple[str, int, str]] = []

    with respx.mock(assert_all_called=False) as router:
        payload = {"data": general}  # swapped below so read=3 points at our sample pages
        router.get(f"{SEARX}/search").mock(
            side_effect=lambda request: httpx.Response(200, json=payload["data"])
        )
        router.get(url__regex=r"https://93\.184\.216\.34/long").respond(
            200, content=long_article, headers=html
        )
        router.get(url__regex=r"https://93\.184\.216\.34/\d").respond(
            200, content=article, headers=html
        )

        async with httpx.AsyncClient(timeout=10) as client:
            async def search(**kw):
                return (await search_with_meta(client, SEARX, [QUERY], **kw))[0]

            async def fetch(urls, **kw):
                return (await fetch_with_meta(client, urls, resolver=public_resolver, **kw))[0]

            normal = await search()
            brief = await search(brief=True)
            rows.append(("search", len(normal), "normal"))
            rows.append(("search", len(brief), f"brief ({len(brief) * 100 // len(normal)}% of normal)"))

            long_url = PAGE.format(n="long")
            full_page = await fetch([long_url], max_chars=12000)
            focused = await fetch([long_url], query=FETCH_QUERY)
            rows.append(("fetch long page", len(full_page), "full text (max_chars=12000)"))
            rows.append(("fetch long page", len(focused), f"query ({len(focused) * 100 // len(full_page)}% of full)"))

            # "search + fetch x3" (2 calls, whole pages) vs "search read=3" (1 call)
            urls = [PAGE.format(n=i) for i in range(1, 4)]
            flow = normal + await fetch(urls)
            rows.append(("search + fetch x3", len(flow), "2 calls, whole pages"))

            async def page_reader(url, query, budget):
                return await fetch_page(client, url, query, budget, resolver=public_resolver)

            # fixture result URLs are not fetchable: point the first three at the sample pages
            patched = json.loads(json.dumps(general))
            for i, r in enumerate(patched["results"][:3], start=1):
                r["url"] = PAGE.format(n=i)
            payload["data"] = patched
            read3 = (
                await search_with_meta(client, SEARX, [QUERY], read=3, page_reader=page_reader)
            )[0]
            rows.append(("search read=3", len(read3), "1 call, best passages"))

    print(f"{'what':<20}{'chars':>8}  note")
    for what, n, note in rows:
        print(f"{what:<20}{n:>8}  {note}")


if __name__ == "__main__":
    asyncio.run(main())
