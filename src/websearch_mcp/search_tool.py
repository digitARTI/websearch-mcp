import asyncio
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import httpx

from .enrich import Enricher
from .fetcher import is_fetchable
from .engine_health import EngineHealth, _categories, format_paused
from .ranking import rank
from .urls import registrable_domain
from .searxng import SearxResponse, query_searxng
from .shaping import fresh_to_time_range, shape

TIME_RANGES = {None, "day", "week", "month", "year"}


@dataclass(frozen=True)
class Source:
    engines: tuple[str, ...] | None = None  # explicit engines (sent without categories)
    category: str | None = None  # fixed category; None = use the categories param
    query_suffix: str = ""  # appended to the upstream query only
    domain_cap: bool = False  # max 2 per domain; off for single-site sources


SOURCES: dict[str, Source] = {
    "web": Source(domain_cap=True),
    "github": Source(engines=("github",)),
    "wikipedia": Source(engines=("wikipedia",)),
    # No reddit engine in SearXNG: general search restricted by a site: filter.
    "reddit": Source(category="general", query_suffix=" site:reddit.com"),
    "stackoverflow": Source(engines=("stackoverflow",)),
    "arxiv": Source(engines=("arxiv",)),
    "news": Source(category="news", domain_cap=True),
}


def _effective(
    src: Source, categories: str
) -> tuple[tuple[str, ...] | None, str | None]:
    """(engines, category) actually sent upstream; engines exclude categories."""
    if src.engines:
        return src.engines, None
    return None, src.category or categories


def _reason(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _merge(lists: list[list[str]]) -> list[str]:
    return list(dict.fromkeys(x for items in lists for x in items))


def _validate(
    queries, time_range, max_results, fresh=None, source="web", read=0
) -> str | None:
    if not isinstance(queries, list) or not 1 <= len(queries) <= 5:
        return "Error: 1 to 5 queries required."
    if any(not isinstance(q, str) or not q.strip() for q in queries):
        return "Error: queries must not be empty."
    if time_range not in TIME_RANGES:
        return "Error: time_range must be day, week, month or year."
    if not isinstance(max_results, int) or not 1 <= max_results <= 30:
        return "Error: max_results must be between 1 and 30."
    if fresh is not None and (
        isinstance(fresh, bool) or not isinstance(fresh, int) or not 1 <= fresh <= 3650
    ):
        return "Error: fresh must be a number of days between 1 and 3650."
    if source not in SOURCES:
        return f"Error: source must be one of {', '.join(SOURCES)}."
    if isinstance(read, bool) or not isinstance(read, int) or not 0 <= read <= 3:
        return "Error: read must be between 0 and 3."
    return None


def _zone(tz: str) -> tuple[object, str]:
    """Resolve tz; an unknown name falls back to UTC (server-level setting)."""
    try:
        return ZoneInfo(tz), tz
    except Exception:  # unknown key, malformed name, missing tz database
        return timezone.utc, "UTC"


def _clean(text: str) -> str:
    return " ".join(text.split())


def _title(text: str) -> str:
    t = _clean(text)
    return t if len(t) <= 150 else t[:149] + "…"


READ_BUDGET = 6000  # total chars of page text per search, split across read pages
READ_EXTRA = 2  # replacement attempts per search when a read page fails
_PAGE_HEADER = re.compile(r"^== (\S+?)(?: \(status (\d+)\))? ==$")


async def _read_page(page_reader, url: str, query: str, budget: int) -> tuple[str, bool]:
    try:
        return await page_reader(url, query, budget)
    except Exception as exc:  # a page failure must never fail the search
        return f"== {url} ==\nerror: {type(exc).__name__}", False


async def _read_pages(page_reader, hits, read: int, query: str) -> tuple[dict[int, str], bool]:
    """Read the top `read` fetchable hits; a failed page is replaced by the next hit
    (at most READ_EXTRA extra attempts). Returns ({hit index: block}, any failure left)."""
    budget = READ_BUDGET // read
    candidates = [i for i, h in enumerate(hits) if is_fetchable(h.url)]
    spare = candidates[read:]
    extra = READ_EXTRA
    shown: dict[int, str] = {}
    failed = False
    first_error: dict[int, str] = {}  # slot (first hit tried) -> its error block
    pending = [(i, i) for i in candidates[:read]]  # (slot, hit index to read)
    while pending:
        results = await asyncio.gather(
            *(_read_page(page_reader, hits[i].url, query, budget) for _, i in pending)
        )
        retry = []
        for (slot, i), (block, ok) in zip(pending, results):
            if ok:
                shown[i] = block
                continue
            first_error.setdefault(slot, block)
            if extra and spare:
                extra -= 1
                retry.append((slot, spare.pop(0)))
            else:  # no replacement left: show the first error, as without retries
                shown[slot] = first_error[slot]
                failed = True
        pending = retry
    return shown, failed


def _page_text(block: str | None, hit_url: str) -> str:
    """Indented page block; the header is dropped when it only repeats the hit URL."""
    if block is None:
        return ""
    lines = block.split("\n")
    m = _PAGE_HEADER.match(lines[0])
    if m:
        url, status = m.group(1), m.group(2)
        if status is not None and not status.startswith("2"):
            lines[0] = f"status {status}" if url == hit_url else lines[0]
        elif url == hit_url:
            lines = lines[1:]
        else:
            lines[0] = f"== {url} =="  # after a redirect
    return "".join("\n" + ("    " + line if line else "") for line in lines)


async def run_search(*args, **kwargs) -> str:
    return (await search_with_meta(*args, **kwargs))[0]


async def search_with_meta(
    client: httpx.AsyncClient,
    base_url: str,
    queries: list[str],
    categories: str = "general",
    time_range: str | None = None,
    language: str = "auto",
    max_results: int = 10,
    fresh: int | None = None,
    brief: bool = False,
    today: date | None = None,
    tz: str = "UTC",
    source: str = "web",
    health: EngineHealth | None = None,
    read: int = 0,
    page_reader=None,
    enricher: Enricher | None = None,
) -> tuple[str, bool]:
    """Return (text, cacheable): partial or failed results must not be cached."""
    error = _validate(queries, time_range, max_results, fresh, source, read)
    if error:
        return error, False
    zone, tz_label = _zone(tz)
    today = today or datetime.now(zone).date()
    notes: list[str] = [f"today: {today.isoformat()} ({tz_label})"]
    src = SOURCES[source]
    if source != "web" and categories != "general":
        notes.append(f"categories ignored: source={source}")
    time_filter_given = fresh is not None or time_range is not None
    if fresh is not None:
        if time_range is not None:
            notes.append(f"time_range ignored: fresh={fresh}")
        time_range = fresh_to_time_range(fresh)
    if src.engines and time_filter_given:
        # SearXNG skips engines without time-range support (github, wikipedia, ...).
        time_range = None
        notes.append(f"fresh: no time filter for source={source}, stale marking only")

    engines, category = _effective(src, categories)
    paused_before = health.paused() if health else {}
    send_engines = list(engines) if engines else None
    if health and send_engines:
        send_engines = health.allowed(send_engines)
    disabled = None
    if health and category:
        disabled = [
            f"{n}__{c}" for c in _categories(category) for n in health.disabled_for(c)
        ] or None

    outcomes = await asyncio.gather(
        *(
            query_searxng(
                client,
                base_url,
                q.rstrip() + src.query_suffix,
                i,
                category or categories,
                time_range,
                language,
                send_engines,
                disabled,
            )
            for i, q in enumerate(queries)
        ),
        return_exceptions=True,
    )
    ok: list[SearxResponse] = []
    failures: list[str] = []
    for i, o in enumerate(outcomes):
        if isinstance(o, BaseException):
            if not isinstance(o, Exception):
                raise o
            failures.append(f"query {i + 1} failed: {_reason(o)}")
        else:
            ok.append(o)

    if not ok:
        reasons = "; ".join(failures)
        return f"No engine responded: {reasons}", False

    raw = [r for resp in ok for r in resp.results]
    paused_now: dict[str, float] = {}
    if health:
        health.record(
            {n for resp in ok for n, _ in resp.unresponsive_pairs},
            {r.engine for r in raw},
            category,
        )
        paused_now = health.paused()
    infobox_hit = False
    if source == "wikipedia" and not raw:
        raw = [r.infobox_result for r in ok if r.infobox_result]
        infobox_hit = bool(raw)
    hits = shape(
        rank(raw, queries, None, today), max_results, fresh,
        per_domain=2 if src.domain_cap else None,
    )

    enrich_notes: list[str] = []
    if enricher and hits:
        try:
            if source == "github":
                enrich_notes = await enricher.github(hits)
            elif source == "wikipedia":
                await enricher.wikipedia(hits)
        except Exception:  # enrichment must never fail the search
            enrich_notes = []

    pages: dict[int, str] = {}
    page_failed = False
    if read and page_reader and hits:
        pages, page_failed = await _read_pages(page_reader, hits, read, " ".join(queries))

    parts: list[str] = ['\n'.join(notes)]
    answers = _merge([r.answers for r in ok])
    if answers:
        parts.append("Direct answers:\n" + "\n".join(f"- {a}" for a in answers))
    infobox = next((r.infobox for r in ok if r.infobox), None)
    if infobox and not infobox_hit:
        parts.append(f"Infobox: {infobox}")

    if hits:
        blocks = []
        for idx, h in enumerate(hits):
            more = (
                f"+{h.more_from_domain} more from {registrable_domain(h.url) or h.domain}"
                if h.more_from_domain
                else ""
            )
            page = _page_text(pages.get(idx), h.url)
            if brief:
                title = _title(h.title) + (" (stale)" if h.stale else "")
                extra = f"\n    {h.extra}" if h.extra else ""
                snippet = " ".join(x for x in (_clean(h.snippet), more) if x)
                blocks.append(f"[{h.id}] {title}\n    {h.url}{extra}\n    {snippet}" + page)
                continue
            engines = ",".join(f"{e}:{r}" for e, r in h.engines.items())
            signals = (
                f"type={h.source_type} engines={engines} rrf={h.rrf:.3f} "
                f"lex={h.lexical:.2f} q={h.queries_matched}/{len(queries)}"
            )
            if h.age_days is not None:
                signals += f" age={h.age_days}d"
            if h.stale:
                signals += " stale"
            if more:
                signals += f" {more}"
            blocks.append(
                f"[{h.id}] {_title(h.title)}\n"
                f"    {h.url}\n"
                f"    {signals}\n"
                + (f"    {h.extra}\n" if h.extra else "")
                + f"    {_clean(h.snippet)}"
                + page
            )
        parts.append("\n".join(blocks))
    else:
        parts.append("No results.")

    suggestions = _merge([r.suggestions for r in ok])
    if suggestions:
        parts.append("Suggestions: " + "; ".join(suggestions))
    unresponsive = _merge([r.unresponsive for r in ok])
    if unresponsive:
        parts.append("Unresponsive engines: " + "; ".join(unresponsive))
    if paused_now:
        parts.append(format_paused(paused_now))
    parts.extend(enrich_notes)
    parts.extend(failures)
    cacheable = (
        not failures
        and not (unresponsive and not hits)
        and not paused_before
        and not paused_now
        and not page_failed
        and not enrich_notes
    )
    return "\n\n".join(parts), cacheable
