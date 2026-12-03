# Design

How `websearch-mcp` works. Source is in `src/websearch_mcp/`.

## Shape

One stateless MCP server (streamable HTTP, JSON responses, path `/mcp`) with two tools, `search` and `fetch`. An ASGI middleware (`BearerAuth` in `server.py`) checks the Bearer token on every HTTP request before MCP sees it. Search queries go to a SearXNG instance over its JSON API; page fetches go straight to the target site with `httpx`. The app has no LLM and no state besides an in-memory cache.

```
client --Bearer--> BearerAuth --> MCP tool --+--> searxng.py --> SearXNG --> engines
                                             +--> fetcher.py --> safety check --> site
```

The HTTP client is created with `trust_env=False`, so proxy variables cannot make a remote proxy resolve a hostname and skip the address check. The MCP DNS-rebinding Host allow-list is disabled because the server is reached by IP or LAN name; the token is the gate.

## Search pipeline

`search_tool.py` validates input (1 to 5 non-empty queries, `time_range` in day/week/month/year, `max_results` 1 to 30), runs all queries in parallel and then:

1. **Normalize** (`urls.py`): lower-case host, strip `www.`, `http` becomes `https`, drop default ports, trailing slash, fragment, and tracking parameters (`utm_*`, `fbclid`, `gclid`, `msclkid`, `ref`, `mc_cid`, `mc_eid`); sort remaining query parameters.
2. **Merge** (`ranking.py`): results with the same normalized URL form one group. The group keeps the best-ranked title and snippet, the best rank per engine, and the earliest publication date.
3. **RRF**: `rrf = sum(1 / (60 + rank))` over each distinct (engine, query) list in which the URL appears, using its best rank in that list. Agreement across engines and across phrasings raises the score.
4. **Lexical score**: BM25 (k1=1.2, b=0.75) of the merged query terms over `title + snippet`, divided by the best score in the set, giving 0 to 1. If a single query's terms are all present in the document, it gets 1.0.
5. **Source type** (`sources.py`): longest-suffix lookup of the host in `domains.json`, then rules (`docs.`/`developer.`/`devdocs.` prefixes, `readthedocs.io` and `.readthedocs.io` suffix, `.edu` and `ac.*` academic, `.gov`/`.mil`/`gov.*`/`europa.eu` gov), else `unknown`.
6. **Sort** by RRF, then lexical score, then number of queries matched; cut to `max_results` and number them `r1..rN`. Snippets are truncated to 300 characters.

SearXNG failures are per query: a failed query is reported in the output and the others still count. If all fail, the tool says so.

### Output format

```
[rN] title
    url
    type=<source_type> engines=<engine:rank,...> rrf=<0.000> lex=<0.00> q=<matched>/<total> age=<days>d|?
    snippet
```

Titles are cut at 150 characters. Optional blocks around the list: direct answers, infobox (500 characters max), suggestions, engines that did not respond. `age` is days since the earliest publication date, `?` if none.

## Fetch

`fetcher.py` takes 1 to 5 URLs, fetched in parallel. Limits:

| Limit | Value |
|---|---|
| Total text per call | 12000 characters, split evenly across URLs (`max_chars` can only lower it) |
| Default `max_chars` | 4000 per URL |
| Response size | 10 MB (checked on `Content-Length` and while streaming) |
| Time per URL | 15 s, covering download and extraction |
| Redirects | 5, followed manually |

Content types: HTML and XHTML (trafilatura, with a plain-text fallback), PDF (pypdf), `text/*` and JSON (decoded with the declared charset). Anything else is an error block. `offset` selects where in the extracted text to start; when text remains, the header has `truncated=true next_offset=N`. Each URL ends in either a content block or an error block, so one bad URL never fails the call.

## SSRF rules

`safety.py` and `_download` in `fetcher.py`:

- Only `http` and `https` URLs with a host.
- Redirects are not left to httpx. Every hop, the first included, is checked **before** it is requested, then the next `Location` is resolved against the current URL and checked again. A redirect to another scheme is refused.
- The host that is checked is `httpx.URL(...).raw_host`, the IDNA2008 punycode form httpx will actually connect to, not the Unicode form that `getaddrinfo` could re-encode differently.
- The host is resolved with `getaddrinfo`; **every** returned address must be public, or the fetch is refused. Literal IPs skip DNS.
- Public means `is_global` and not multicast, after unwrapping IPv6 forms that embed IPv4: IPv4-mapped (`::ffff:a.b.c.d`), NAT64 (`64:ff9b::/96`) and 6to4 (`2002::/16`) are judged by the embedded IPv4 address. IPv4-compatible, IPv4-translated, site-local and local-use NAT64 ranges are rejected outright.
- Refused hosts return the generic reason "non-public address" and never expose what the name resolved to.

Accepted limit: the name is resolved once for the check and again by httpx when it connects, so DNS rebinding is possible in that window.

## Cache and caching rules

`cache.py` is a TTL map (600 s, monotonic clock, expired entries swept once it holds 256). The key is the tool name plus the sorted JSON arguments. A result is stored only if the tool marks it cacheable: not on validation errors, not when any search query failed or engines were unresponsive with no hits, not when any fetched URL produced an error.

## Deployment

`compose.yaml` runs two services. `searxng` (pinned image, `searxng/settings.yml`, no published port, dropped capabilities) and `websearch` (built from the `Dockerfile`, non-root, read-only root filesystem, `tmpfs` for `/tmp`). The MCP port is published on `${BIND_ADDR:-127.0.0.1}:${PORT:-8790}`. Both secrets use Compose's `${VAR:?message}` form, so an empty value stops `docker compose up` with a message naming the variable. `deploy/proxmox/` is an optional wrapper that provisions an LXC and installs a systemd unit running Compose.
