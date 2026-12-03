from datetime import date

import pytest

from websearch_mcp.models import Hit
from websearch_mcp.shaping import fresh_to_time_range, shape
from websearch_mcp.urls import registrable_domain


def H(url, age=None, n=0):
    host = url.split("/")[2]
    return Hit(
        id="", url=url, title=f"t{n}", snippet="s", domain=host, source_type="other",
        engines={"g": 1}, rrf=0.0, lexical=0.0, queries_matched=1,
        published=None, age_days=age,
    )


@pytest.mark.parametrize(
    "days,expected",
    [(1, "day"), (2, "week"), (7, "week"), (8, "month"), (31, "month"),
     (32, "year"), (366, "year"), (367, None), (3650, None)],
)
def test_fresh_to_time_range(days, expected):
    assert fresh_to_time_range(days) == expected


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.example.com/a", "example.com"),
        ("https://docs.python.org/3/", "python.org"),
        ("https://news.bbc.co.uk/x", "bbc.co.uk"),
        ("https://shop.example.com.au/x", "example.com.au"),
        ("https://www.sito.gov.it/x", "sito.gov.it"),
        ("https://a.b.example.co.jp/", "example.co.jp"),
        ("http://localhost:8080/", "localhost"),
        ("http://10.1.2.3/x", "10.1.2.3"),
        ("https://example.com./x", "example.com"),
        ("not a url", ""),
    ],
)
def test_registrable_domain(url, expected):
    assert registrable_domain(url) == expected


def test_stale_marking_and_reorder_keeps_relative_order():
    hits = [H("https://a.com/1", 400, 1), H("https://b.com/1", None, 2),
            H("https://c.com/1", 10, 3), H("https://d.com/1", 500, 4)]
    out = shape(hits, 10, fresh=30)
    assert [h.title for h in out] == ["t2", "t3", "t1", "t4"]
    assert [h.stale for h in out] == [False, False, True, True]
    assert [h.id for h in out] == ["r1", "r2", "r3", "r4"]


def test_undated_never_stale_and_boundary_not_stale():
    out = shape([H("https://a.com/1", None), H("https://b.com/1", 30)], 10, fresh=30)
    assert not any(h.stale for h in out)


def test_no_fresh_means_no_stale_and_no_reorder():
    out = shape([H("https://a.com/1", 9999, 1), H("https://b.com/1", 1, 2)], 10, fresh=None)
    assert [h.title for h in out] == ["t1", "t2"]
    assert not any(h.stale for h in out)


def test_domain_cap_counts_overflow_on_last_kept():
    hits = [H(f"https://a.com/{i}", n=i) for i in range(5)] + [H("https://b.com/x", n=9)]
    out = shape(hits, 10, fresh=None)
    assert [h.title for h in out] == ["t0", "t1", "t9"]
    assert [h.more_from_domain for h in out] == [0, 3, 0]
    assert [h.id for h in out] == ["r1", "r2", "r3"]


def test_cap_applies_before_truncation_so_slots_are_refilled():
    hits = [H(f"https://a.com/{i}", n=i) for i in range(4)] + [
        H("https://b.com/1", n=10), H("https://c.com/1", n=11)]
    out = shape(hits, 4, fresh=None)
    assert [h.title for h in out] == ["t0", "t1", "t10", "t11"]
    assert out[1].more_from_domain == 2


def test_max_results_larger_than_available_ids_consecutive():
    hits = [H("https://a.com/1", n=1), H("https://a.com/2", n=2), H("https://a.com/3", n=3)]
    out = shape(hits, 30, fresh=None)
    assert [h.id for h in out] == ["r1", "r2"]
    assert out[1].more_from_domain == 1


def test_subdomains_share_registrable_domain_and_empty_input():
    hits = [H("https://x.a.com/1", n=1), H("https://y.a.com/1", n=2), H("https://www.a.com/1", n=3)]
    out = shape(hits, 10, fresh=None)
    assert len(out) == 2 and out[1].more_from_domain == 1
    assert shape([], 5, fresh=7) == []


def test_stale_domain_cap_after_reorder():
    # a.com stale ones go behind; cap counted in the reordered sequence
    hits = [H("https://a.com/old", 900, 1), H("https://a.com/new1", 1, 2),
            H("https://a.com/new2", 1, 3)]
    out = shape(hits, 10, fresh=30)
    assert [h.title for h in out] == ["t2", "t3"]
    assert out[1].more_from_domain == 1


def test_more_note_survives_truncation():
    hits = [H(f"https://a.com/{i}", n=i) for i in range(4)] + [
        H("https://b.com/1", n=10), H("https://b.com/2", n=11)]
    out = shape(hits, 1, fresh=None)
    assert [h.title for h in out] == ["t0"]
    assert out[0].more_from_domain == 2


def test_truncated_hits_not_counted_as_excluded():
    hits = [H("https://a.com/1", n=1), H("https://a.com/2", n=2), H("https://b.com/1", n=3)]
    out = shape(hits, 1, fresh=None)
    assert out[0].more_from_domain == 0


def test_unparsable_hosts_not_capped_together():
    hits = [H(f"https://x/{i}", n=i) for i in range(3)]
    for h in hits:
        h.url = f"nohost{h.title}"
    assert len(shape(hits, 10, fresh=None)) == 3


def test_no_domain_cap_when_per_domain_none():
    hits = [H(f"https://github.com/o/r{i}", n=i) for i in range(5)]
    out = shape(hits, 10, fresh=None, per_domain=None)
    assert len(out) == 5 and all(h.more_from_domain == 0 for h in out)
