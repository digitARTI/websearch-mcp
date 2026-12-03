from dataclasses import dataclass, field
from datetime import datetime

import httpx

from .models import RawResult

TIMEOUT_S = 10.0
INFOBOX_MAX = 500
INFOBOX_SNIPPET_MAX = 300


@dataclass
class SearxResponse:
    results: list[RawResult] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    infobox: str | None = None
    suggestions: list[str] = field(default_factory=list)
    unresponsive: list[str] = field(default_factory=list)  # "engine (reason)"
    unresponsive_pairs: list[tuple[str, str]] = field(default_factory=list)  # (engine, reason)
    # The first infobox as a wikipedia result (url on *.wikipedia.org), else None.
    infobox_result: RawResult | None = None


def _parse_date(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _answer_text(a) -> str | None:
    if isinstance(a, str):
        return a.strip() or None
    if isinstance(a, dict):
        text = a.get("answer")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _infobox_text(boxes) -> str | None:
    if not isinstance(boxes, list) or not boxes or not isinstance(boxes[0], dict):
        return None
    box = boxes[0]
    title = str(box.get("infobox") or "").strip()
    content = str(box.get("content") or "").strip()
    text = f"{title}: {content}" if title and content else (title or content)
    return text[:INFOBOX_MAX] or None


def _wikipedia_url(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = httpx.URL(value)
    except Exception:
        return None
    host = parsed.host.lower()
    if parsed.scheme not in ("http", "https") or not (
        host == "wikipedia.org" or host.endswith(".wikipedia.org")
    ):
        return None
    return value


def _infobox_result(boxes, query_idx: int) -> RawResult | None:
    """SearXNG often answers engines=wikipedia with only an infobox: make it a result."""
    if not isinstance(boxes, list) or not boxes or not isinstance(boxes[0], dict):
        return None
    box = boxes[0]
    url = _wikipedia_url(box.get("id"))
    if url is None:
        links = box.get("urls") if isinstance(box.get("urls"), list) else []
        url = next(
            (u for link in links if isinstance(link, dict)
             and (u := _wikipedia_url(link.get("url")))),
            None,
        )
    title = str(box.get("infobox") or "").strip()
    if url is None or not title:
        return None
    content = " ".join(str(box.get("content") or "").split())[:INFOBOX_SNIPPET_MAX]
    return RawResult(
        url=url, title=title, snippet=content, engine="wikipedia", rank=1,
        query_idx=query_idx,
    )


def _unresponsive(items) -> list[tuple[str, str]]:
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, (list, tuple)) and item:
            reason = str(item[1]) if len(item) > 1 and item[1] else ""
            out.append((str(item[0]), reason))
        elif isinstance(item, str):
            out.append((item, ""))
    return out


def _parse_item(item):
    """Return (url, title, snippet, engines, published) or None for an unusable item."""
    if not isinstance(item, dict):
        return None
    url = item.get("url")
    if not isinstance(url, str) or not url:
        return None
    parsed = httpx.URL(url)  # may raise InvalidURL: caller skips the item
    if parsed.scheme not in ("http", "https") or not parsed.host:
        return None
    engines = item.get("engines")
    if not (isinstance(engines, list) and engines and all(isinstance(e, str) for e in engines)):
        engine = item.get("engine")
        if not isinstance(engine, str) or not engine:
            return None
        engines = [engine]
    title = str(item.get("title") or "")
    snippet = str(item.get("content") or "")
    return url, title, snippet, engines, _parse_date(item.get("publishedDate"))


async def query_searxng(
    client: httpx.AsyncClient,
    base_url: str,
    q: str,
    query_idx: int,
    categories: str,
    time_range: str | None,
    language: str,
    engines: list[str] | None = None,
    disabled_engines: list[str] | None = None,
) -> SearxResponse:
    params = {
        "q": q,
        "format": "json",
        "language": language,
    }
    if engines:
        # SearXNG ignores engines= when categories= is also present.
        params["engines"] = ",".join(engines)
    else:
        params["categories"] = categories
        if disabled_engines:
            # Entries are "<engine name>__<category>"; the bare name has no effect.
            params["disabled_engines"] = ",".join(disabled_engines)
    if time_range is not None:
        params["time_range"] = time_range
    resp = await client.get(
        f"{base_url.rstrip('/')}/search", params=params, timeout=TIMEOUT_S
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected JSON")

    next_rank: dict[str, int] = {}
    results: list[RawResult] = []
    for item in data.get("results") or []:
        try:
            parsed = _parse_item(item)
        except Exception:
            continue
        if parsed is None:
            continue
        url, title, snippet, engines, published = parsed
        for engine in dict.fromkeys(engines):
            next_rank[engine] = next_rank.get(engine, 0) + 1
            results.append(
                RawResult(
                    url=url,
                    title=title,
                    snippet=snippet,
                    engine=engine,
                    rank=next_rank[engine],
                    query_idx=query_idx,
                    published=published,
                )
            )

    answers = [t for a in data.get("answers") or [] if (t := _answer_text(a))]
    suggestions = [s for s in data.get("suggestions") or [] if isinstance(s, str)]
    pairs = _unresponsive(data.get("unresponsive_engines"))
    return SearxResponse(
        results=results,
        answers=answers,
        infobox=_infobox_text(data.get("infoboxes")),
        suggestions=suggestions,
        unresponsive=[f"{n} ({r})" if r else n for n, r in pairs],
        unresponsive_pairs=pairs,
        infobox_result=_infobox_result(data.get("infoboxes"), query_idx),
    )
