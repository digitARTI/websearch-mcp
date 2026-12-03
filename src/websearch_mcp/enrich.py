"""Free enrichment from GitHub's and Wikipedia's public APIs (no keys, no accounts)."""
import asyncio
import json
import math
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from .cache import TTLCache
from .models import Hit

USER_AGENT = "websearch-mcp (+https://github.com/digitARTI/websearch-mcp)"
CACHE_TTL = 3600
CALL_TIMEOUT = 5.0
MAX_ITEMS = 3
RATE_FLOOR = 5  # skip GitHub when fewer requests than this remain
EXTRACT_MAX = 600

# github.com/<owner>/... paths that are site sections, not user or org names.
RESERVED_OWNERS = frozenset({
    "topics", "orgs", "features", "marketplace", "settings", "sponsors", "apps",
    "collections", "trending", "explore", "login", "logout", "signup", "join",
    "about", "pricing", "enterprise", "search", "notifications", "pulls", "issues",
    "new", "organizations", "customer-stories", "readme", "security", "site",
    "contact", "events", "codespaces", "copilot", "resources", "solutions",
    "premium-support", "team", "users", "stars", "watching", "dashboard",
})

_GH_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
REPO_FIELDS = ("stargazers_count", "forks_count", "language", "pushed_at", "license",
               "archived", "description")
RELEASE_FIELDS = ("tag_name", "published_at")
SUMMARY_FIELDS = ("extract",)
_WIKI_HOST = re.compile(r"^([a-z]{2,3}(?:-[a-z0-9]+)*|simple)(?:\.m)?\.wikipedia\.org$")


def parse_repo(url: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None
    owner, repo = segs[0], segs[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if owner.lower() in RESERVED_OWNERS:
        return None
    for name in (owner, repo):  # both go into an API URL path
        if not _GH_NAME.match(name) or name in (".", ".."):
            return None
    return owner, repo


def parse_wikipedia(url: str) -> tuple[str, str] | None:
    """(language host, percent-encoded title) for a wikipedia article URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    m = _WIKI_HOST.match((parts.hostname or "").lower())
    if not m or m.group(1) == "www" or not parts.path.startswith("/wiki/"):
        return None
    title = parts.path[len("/wiki/"):].replace("/", "%2F")
    if not title:
        return None
    return f"{m.group(1)}.wikipedia.org", title


def _slim(data, fields: tuple[str, ...]):
    """Keep only the fields the output uses (smaller cache entries)."""
    if not isinstance(data, dict):
        return data
    out = {k: data[k] for k in fields if k in data}
    if isinstance(out.get("license"), dict):
        out["license"] = {k: out["license"][k] for k in ("spdx_id", "name")
                          if k in out["license"]}
    return out


def _date(value) -> str:
    return value[:10] if isinstance(value, str) else ""


class Enricher:
    def __init__(self, client: httpx.AsyncClient, clock=time.monotonic):
        self._client = client
        self._clock = clock
        self._cache = TTLCache(CACHE_TTL, clock)
        self._skip_until: float | None = None  # clock value when GitHub may be used again
        self._reset_epoch: float = 0.0

    # --- GitHub rate state -------------------------------------------------
    def _rate_limited(self) -> bool:
        if self._skip_until is None:
            return False
        if self._clock() >= self._skip_until:
            self._skip_until = None
            return False
        return True

    def _note_rate(self, resp: httpx.Response) -> None:
        try:
            remaining = int(resp.headers["X-RateLimit-Remaining"])
        except (KeyError, ValueError):
            return
        if remaining >= RATE_FLOOR:
            return
        try:
            reset = float(resp.headers["X-RateLimit-Reset"])
        except (KeyError, ValueError):
            reset = math.nan
        if not math.isfinite(reset):
            reset = time.time() + 3600
        self._reset_epoch = reset
        self._skip_until = self._clock() + max(reset - time.time(), 0.0)

    def _rate_note(self) -> str:
        at = datetime.fromtimestamp(self._reset_epoch, timezone.utc).strftime("%H:%M")
        return f"GitHub data skipped: rate limit (resets {at} UTC)"

    # --- HTTP --------------------------------------------------------------
    async def _get(self, url: str, accept: str, fields: tuple[str, ...], github: bool = False):
        """Parsed JSON, or None (404, errors, rate limit). Never raises."""
        cached = self._cache.get(url)
        if cached is not None:
            return json.loads(cached)
        try:
            async with asyncio.timeout(CALL_TIMEOUT):
                resp = await self._client.get(
                    url,
                    headers={"Accept": accept, "User-Agent": USER_AGENT},
                    timeout=CALL_TIMEOUT,
                )
            if github:
                self._note_rate(resp)
            if resp.status_code == 404 and github:
                self._cache.set(url, "null")
                return None
            if resp.status_code != 200:
                return None
            data = _slim(resp.json(), fields)
            self._cache.set(url, json.dumps(data))
            return data
        except Exception:
            return None

    # --- GitHub ------------------------------------------------------------
    async def github(self, hits: list[Hit]) -> list[str]:
        repos: dict[tuple[str, str], Hit] = {}
        for h in hits:
            key = parse_repo(h.url)
            if key and (key[0].lower(), key[1].lower()) not in {
                (o.lower(), r.lower()) for o, r in repos
            }:
                repos[key] = h
            if len(repos) == MAX_ITEMS:
                break
        if not repos:
            return []
        if self._rate_limited():
            return [self._rate_note()]

        async def one(i: int, owner: str, repo: str, hit: Hit) -> None:
            base = f"https://api.github.com/repos/{owner}/{repo}"
            accept = "application/vnd.github+json"
            if i == 0:
                data, rel = await asyncio.gather(
                    self._get(base, accept, REPO_FIELDS, True),
                    self._get(base + "/releases/latest", accept, RELEASE_FIELDS, True),
                )
            else:
                data, rel = await self._get(base, accept, REPO_FIELDS, True), None
            if not isinstance(data, dict):
                return
            hit.extra = _repo_line(data, rel)
            desc = data.get("description")
            if isinstance(desc, str) and desc.strip() and not hit.snippet.strip():
                hit.snippet = desc.strip()

        await asyncio.gather(
            *(one(i, o, r, h) for i, ((o, r), h) in enumerate(repos.items())),
            return_exceptions=True,
        )
        return [self._rate_note()] if self._rate_limited() else []

    # --- Wikipedia ---------------------------------------------------------
    async def wikipedia(self, hits: list[Hit]) -> None:
        targets: dict[str, Hit] = {}
        for h in hits:
            parsed = parse_wikipedia(h.url)
            if parsed:
                host, title = parsed
                targets.setdefault(
                    f"https://{host}/api/rest_v1/page/summary/{title}", h
                )
            if len(targets) == MAX_ITEMS:
                break

        async def one(api_url: str, hit: Hit) -> None:
            data = await self._get(api_url, "application/json", SUMMARY_FIELDS)
            extract = data.get("extract") if isinstance(data, dict) else None
            if isinstance(extract, str) and extract.strip():
                hit.snippet = " ".join(extract.split())[:EXTRACT_MAX]

        await asyncio.gather(
            *(one(u, h) for u, h in targets.items()), return_exceptions=True
        )


def _repo_line(data: dict, release) -> str:
    fields: list[str] = []
    if isinstance(data.get("stargazers_count"), int):
        fields.append(f"stars={data['stargazers_count']}")
    if isinstance(data.get("forks_count"), int):
        fields.append(f"forks={data['forks_count']}")
    if data.get("language"):
        fields.append(f"lang={data['language']}")
    if _date(data.get("pushed_at")):
        fields.append(f"pushed={_date(data['pushed_at'])}")
    lic = data.get("license")
    name = lic.get("spdx_id") or lic.get("name") if isinstance(lic, dict) else None
    if name and name != "NOASSERTION":
        fields.append(f"license={name}")
    if data.get("archived") is True:
        fields.append("archived")
    if isinstance(release, dict) and release.get("tag_name"):
        when = _date(release.get("published_at"))
        fields.append(f"release={release['tag_name']}" + (f" ({when})" if when else ""))
    return " ".join(fields)
