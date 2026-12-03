from datetime import date, datetime

import pytest

from websearch_mcp.models import RawResult
from websearch_mcp.ranking import rank

TODAY = date(2026, 12, 3)


def R(url, engine="google", rank_=1, q=0, title="t", snippet="s", published=None):
    return RawResult(url, title, snippet, engine, rank_, q, published)


def test_merge_duplicates():
    raw = [
        R("https://www.example.com/a?utm_source=x", "google", 1),
        R("https://example.com/a", "bing", 3),
    ]
    hits = rank(raw, ["q"], 10, TODAY)
    assert len(hits) == 1
    assert hits[0].engines == {"google": 1, "bing": 3}
    assert hits[0].rrf == pytest.approx(1 / 61 + 1 / 63)


def test_multi_query():
    raw = [R("https://a.com/x", "google", 1, 0), R("https://a.com/x", "google", 2, 1)]
    hits = rank(raw, ["a", "b"], 10, TODAY)
    assert hits[0].queries_matched == 2
    assert hits[0].rrf == pytest.approx(1 / 61 + 1 / 62)
    assert hits[0].engines == {"google": 1}


def test_same_list_counts_best_rank_once():
    raw = [R("https://a.com/x", "google", 4), R("https://a.com/x/", "google", 2)]
    hits = rank(raw, ["q"], 10, TODAY)
    assert hits[0].rrf == pytest.approx(1 / 62)


def test_order_and_ids():
    raw = [
        R("https://a.com", "google", 3),
        R("https://b.com", "google", 1),
        R("https://c.com", "google", 2),
    ]
    hits = rank(raw, ["q"], 2, TODAY)
    assert [h.id for h in hits] == ["r1", "r2"]
    assert [h.domain for h in hits] == ["b.com", "c.com"]


def test_tiebreak_lexical_then_queries():
    raw = [
        R("https://a.com", "google", 1, title="nothing", snippet="here"),
        R("https://b.com", "bing", 1, title="python", snippet="python docs"),
    ]
    hits = rank(raw, ["python"], 10, TODAY)
    assert [h.domain for h in hits] == ["b.com", "a.com"]


def test_lexical_range():
    raw = [
        R("https://a.com", "google", 1, title="python tutorial", snippet="learn"),
        R("https://b.com", "google", 2, title="rust", snippet="nothing"),
        R("https://c.com", "google", 3, title="python", snippet="x"),
    ]
    hits = {h.domain: h for h in rank(raw, ["python tutorial"], 10, TODAY)}
    assert hits["a.com"].lexical == 1.0
    assert hits["b.com"].lexical == 0.0
    assert all(0.0 <= h.lexical <= 1.0 for h in hits.values())
    assert 0.0 < hits["c.com"].lexical <= 1.0


def test_lexical_unicode_and_empty():
    raw = [R("https://a.com", title="量子计算 入门", snippet="exact phrase example")]
    rank(raw, ["量子计算 入门"], 10, TODAY)
    rank(raw, ['"exact phrase" site:example.com'], 10, TODAY)
    hits = rank(raw + [R("https://b.com", "bing", 2)], ["!!! ???"], 10, TODAY)
    assert all(h.lexical == 0.0 for h in hits)


def test_snippet_truncated():
    hits = rank([R("https://a.com", snippet="x" * 1000)], ["q"], 10, TODAY)
    assert len(hits[0].snippet) == 300
    assert hits[0].snippet.endswith("…")


def test_age():
    raw = [
        R("https://a.com", published=datetime(2026, 11, 30, 10, 0)),
        R("https://b.com", "bing", 2),
        R("https://c.com", "bing", 3, published=datetime(2027, 1, 1)),
    ]
    hits = {h.domain: h for h in rank(raw, ["q"], 10, TODAY)}
    assert hits["a.com"].published == date(2026, 11, 30)
    assert hits["a.com"].age_days == 3
    assert hits["b.com"].age_days is None and hits["b.com"].published is None
    assert hits["c.com"].age_days == 0


def test_keeps_first_title():
    raw = [
        R("https://a.com/x", "bing", 5, title="worse", snippet="worse s"),
        R("https://www.a.com/x", "google", 1, title="best", snippet="best s"),
    ]
    h = rank(raw, ["q"], 10, TODAY)[0]
    assert (h.title, h.snippet, h.url) == ("best", "best s", "https://www.a.com/x")


def test_empty():
    assert rank([], ["q"], 10, TODAY) == []


def test_rank_none_does_not_truncate_and_leaves_ids_to_caller():
    raw = [R(f"https://s{i}.com", "google", i + 1) for i in range(15)]
    hits = rank(raw, ["q"], None, TODAY)
    assert len(hits) == 15
    assert all(h.id == "" for h in hits)
