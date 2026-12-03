import asyncio
from datetime import date

import httpx

from .ranking import rank
from .searxng import SearxResponse, query_searxng

TIME_RANGES = {None, "day", "week", "month", "year"}


def _reason(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _merge(lists: list[list[str]]) -> list[str]:
    return list(dict.fromkeys(x for items in lists for x in items))


def _validate(queries, time_range, max_results) -> str | None:
    if not isinstance(queries, list) or not 1 <= len(queries) <= 5:
        return "Error: 1 to 5 queries required."
    if any(not isinstance(q, str) or not q.strip() for q in queries):
        return "Error: queries must not be empty."
    if time_range not in TIME_RANGES:
        return "Error: time_range must be day, week, month or year."
    if not isinstance(max_results, int) or not 1 <= max_results <= 30:
        return "Error: max_results must be between 1 and 30."
    return None


def _clean(text: str) -> str:
    return " ".join(text.split())


def _title(text: str) -> str:
    t = _clean(text)
    return t if len(t) <= 150 else t[:149] + "…"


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
    today: date | None = None,
) -> tuple[str, bool]:
    """Return (text, cacheable): partial or failed results must not be cached."""
    error = _validate(queries, time_range, max_results)
    if error:
        return error, False
    today = today or date.today()

    outcomes = await asyncio.gather(
        *(
            query_searxng(client, base_url, q, i, categories, time_range, language)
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
    hits = rank(raw, queries, max_results, today)

    parts: list[str] = []
    answers = _merge([r.answers for r in ok])
    if answers:
        parts.append("Direct answers:\n" + "\n".join(f"- {a}" for a in answers))
    infobox = next((r.infobox for r in ok if r.infobox), None)
    if infobox:
        parts.append(f"Infobox: {infobox}")

    if hits:
        blocks = []
        for h in hits:
            engines = ",".join(f"{e}:{r}" for e, r in h.engines.items())
            age = f"{h.age_days}d" if h.age_days is not None else "?"
            blocks.append(
                f"[{h.id}] {_title(h.title)}\n"
                f"    {h.url}\n"
                f"    type={h.source_type} engines={engines} rrf={h.rrf:.3f} "
                f"lex={h.lexical:.2f} q={h.queries_matched}/{len(queries)} age={age}\n"
                f"    {_clean(h.snippet)}"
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
    parts.extend(failures)
    cacheable = not failures and not (unresponsive and not hits)
    return "\n\n".join(parts), cacheable
