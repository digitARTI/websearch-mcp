import math
import re
from datetime import date

from .models import Hit, RawResult
from .sources import classify
from .urls import domain_of, normalize_url

RRF_K = 60
BM25_K1 = 1.2
BM25_B = 0.75
SNIPPET_MAX = 300


def _tokens(s: str) -> list[str]:
    return re.findall(r"\w+", s.casefold())


def _truncate(s: str) -> str:
    return s if len(s) <= SNIPPET_MAX else s[: SNIPPET_MAX - 1] + "…"


def _bm25(doc_tokens: list[list[str]], terms: list[str]) -> list[float]:
    n = len(doc_tokens)
    if n == 0 or not terms:
        return [0.0] * n
    avgdl = sum(len(d) for d in doc_tokens) / n or 1.0
    df = {t: sum(1 for d in doc_tokens if t in d) for t in terms}
    scores = []
    for d in doc_tokens:
        score = 0.0
        for t in terms:
            tf = d.count(t)
            if not tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * (BM25_K1 + 1) / (
                tf + BM25_K1 * (1 - BM25_B + BM25_B * len(d) / avgdl)
            )
        scores.append(score)
    return scores


def rank(
    raw: list[RawResult], queries: list[str], max_results: int, today: date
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

    query_sets = [set(_tokens(q)) for q in queries]
    terms = list(dict.fromkeys(t for q in queries for t in _tokens(q)))
    doc_tokens = [
        _tokens(m["best"].title + " " + m["best"].snippet) for m in merged
    ]
    scores = _bm25(doc_tokens, terms)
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
    hits = hits[:max_results]
    for i, h in enumerate(hits, 1):
        h.id = f"r{i}"
    return hits
