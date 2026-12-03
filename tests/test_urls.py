import pytest

from websearch_mcp.urls import domain_of, normalize_url


@pytest.mark.parametrize(
    "raw,norm",
    [
        ("HTTP://WWW.Example.com/a/?utm_source=x&b=2#frag", "https://example.com/a?b=2"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com/p?gclid=1&fbclid=2&ref=hn", "https://example.com/p"),
        ("https://example.com/p?b=2&a=1", "https://example.com/p?a=1&b=2"),
        ("https://example.com:443/x", "https://example.com/x"),
    ],
)
def test_normalize_url(raw, norm):
    assert normalize_url(raw) == norm


def test_domain_of():
    assert domain_of("https://www.Docs.Python.org/3/") == "docs.python.org"


@pytest.mark.parametrize("bad", ["http://a:99999", "http://a:abc", "http://[abc/x"])
def test_malformed_urls_never_raise(bad):
    assert normalize_url("  " + bad + "  ") == bad
    assert domain_of(bad) in ("", "a")
