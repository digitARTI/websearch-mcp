import json
from functools import lru_cache
from importlib import resources

from .urls import domain_of

SOURCE_TYPES = (
    "docs", "code", "qa", "forum", "encyclopedia", "academic",
    "gov", "news", "video", "social", "shop", "unknown",
)
_DOC_PREFIXES = ("docs.", "developer.", "devdocs.")


@lru_cache(maxsize=1)
def _table() -> dict[str, str]:
    raw = json.loads(
        resources.files("websearch_mcp").joinpath("domains.json").read_text("utf-8")
    )
    return {d.lower(): t for t, domains in raw.items() for d in domains}


def _host(url: str) -> str:
    host = domain_of(url)
    if not host and "://" not in url:
        host = domain_of("//" + url)
    return host


def _lookup(host: str) -> str | None:
    table = _table()
    labels = host.split(".")
    # longest suffix first
    for i in range(len(labels)):
        t = table.get(".".join(labels[i:]))
        if t:
            return t
    return None


def _by_rules(host: str) -> str:
    labels = host.split(".")
    if host.startswith(_DOC_PREFIXES) or host == "readthedocs.io" or host.endswith(".readthedocs.io"):
        return "docs"
    if labels[-1] == "edu" or (len(labels) >= 3 and labels[-2] == "ac"):
        return "academic"
    if (
        labels[-1] in ("gov", "mil")
        or (len(labels) >= 3 and labels[-2] == "gov")
        or host == "europa.eu"
        or host.endswith(".europa.eu")
    ):
        return "gov"
    return "unknown"


def classify(url: str) -> str:
    try:
        host = _host(url)
        if not host:
            return "unknown"
        return _lookup(host) or _by_rules(host)
    except Exception:
        return "unknown"
