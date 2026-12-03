import pytest

from websearch_mcp.sources import SOURCE_TYPES, classify


@pytest.mark.parametrize(
    "url,t",
    [
        ("https://docs.python.org/3/", "docs"),
        ("https://foo.readthedocs.io/x", "docs"),
        ("https://developer.mozilla.org/en-US/", "docs"),
        ("https://github.com/a/b", "code"),
        ("https://stackoverflow.com/q/1", "qa"),
        ("https://superuser.com/q/1", "qa"),
        ("https://www.reddit.com/r/x", "forum"),
        ("https://news.ycombinator.com/item?id=1", "forum"),
        ("https://it.wikipedia.org/wiki/X", "encyclopedia"),
        ("https://arxiv.org/abs/1", "academic"),
        ("https://mit.edu/x", "academic"),
        ("https://www.agenziaentrate.gov.it/", "gov"),
        ("https://ec.europa.eu/x", "gov"),
        ("https://www.ansa.it/x", "news"),
        ("https://www.youtube.com/watch?v=1", "video"),
        ("https://x.com/a", "social"),
        ("https://www.amazon.it/dp/1", "shop"),
        ("https://random-blog.net/p", "unknown"),
        ("https://www.ox.ac.uk/x", "academic"),
        ("https://www.whitehouse.gov/", "gov"),
        ("https://www.army.mil/", "gov"),
        ("https://devdocs.io/", "docs"),
        ("https://developer.apple.com/", "docs"),
        ("https://gist.github.com/x", "code"),
    ],
)
def test_classify(url, t):
    assert classify(url) == t


def test_longest_match_wins():
    # github.io is more specific than any shorter entry; readthedocs.io rule
    assert classify("https://user.github.io/x") == "code"
    assert classify("https://news.ycombinator.com/") == "forum"


def test_no_false_suffix_match():
    assert classify("https://notwikipedia.org/x") == "unknown"
    assert classify("https://fakegov.it/") == "unknown"
    assert classify("https://example.ac/") == "unknown"


@pytest.mark.parametrize(
    "bad", ["", "not a url", "example.com/x", "http://[::1", "https://a.com:99999999/x", "ftp://"]
)
def test_never_raises(bad):
    assert classify(bad) in SOURCE_TYPES


def test_schemeless_host():
    assert classify("stackoverflow.com/q/1") == "qa"
