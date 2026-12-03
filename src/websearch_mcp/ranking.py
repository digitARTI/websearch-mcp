from datetime import date

from .models import Hit, RawResult
from .sources import classify
from .textscore import bm25, tokens
from .urls import domain_of, normalize_url

RRF_K = 60
SNIPPET_MAX = 300


def _truncate(s: str) -> str:
    return s if len(s) <= SNIPPET_MAX else s[: SNIPPET_MAX - 1] + "…"


def rank(
    raw: list[RawResult],
    queries: list[str],
    max_results: int | None,
    today: date,
) -> list[Hit]:
    groups: dict[str, list[RawResult]] = {}
    for r in raw:
        groups.setdefault(normalize_url(r.url), []).append(r)

    merged = []
    for items in groups.values():
        best_per_list: dict[tuple[str, int], int] = {}
        engines: dict[str, int] = {}
        for r in items:
            key = (r.engine, r.query_idx)
            best_per_list[key] = min(best_per_list.get(key, r.rank), r.rank)
            engines[r.engine] = min(engines.get(r.engine, r.rank), r.rank)
        rrf = sum(1 / (RRF_K + rk) for rk in best_per_list.values())
        best = min(items, key=lambda r: r.rank)  # min() keeps first on ties
        pubs = [r.published.date() for r in items if r.published is not None]
        published = min(pubs) if pubs else None
        age = max(0, (today - published).days) if published else None
        merged.append(
            dict(
                best=best,
                engines=engines,
                rrf=rrf,
                qm=len({r.query_idx for r in items}),
                published=published,
                age=age,
            )
        )

    query_sets = [set(tokens(q)) for q in queries]
    terms = list(dict.fromkeys(t for q in queries for t in tokens(q)))
    doc_tokens = [
        tokens(m["best"].title + " " + m["best"].snippet) for m in merged
    ]
    scores = bm25(doc_tokens, terms)
    top = max(scores, default=0.0)
    lexical = [s / top if top > 0 else 0.0 for s in scores]
    for i, d in enumerate(doc_tokens):
        ds = set(d)
        if any(qs and qs <= ds for qs in query_sets):
            lexical[i] = 1.0

    hits = []
    for m, lex in zip(merged, lexical):
        b = m["best"]
        hits.append(
            Hit(
                id="",
                url=b.url,
                title=b.title,
                snippet=_truncate(b.snippet),
                domain=domain_of(b.url),
                source_type=classify(b.url),
                engines=m["engines"],
                rrf=m["rrf"],
                lexical=lex,
                queries_matched=m["qm"],
                published=m["published"],
                age_days=m["age"],
            )
        )
    hits.sort(key=lambda h: (-h.rrf, -h.lexical, -h.queries_matched))
    if max_results is None:  # caller shapes the list and assigns ids
        return hits
    hits = hits[:max_results]
    for i, h in enumerate(hits, 1):
        h.id = f"r{i}"
    return hits
