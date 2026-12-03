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

`search_tool.py` validates input (1 to 5 non-empty queries, `time_range` in day/week/month/year, `max_results` 1 to 30), runs all queries in parallel (on the source's engines, minus paused ones) and then:

1. **Normalize** (`urls.py`): lower-case host, strip `www.`, `http` becomes `https`, drop default ports, trailing slash, fragment, and tracking parameters (`utm_*`, `fbclid`, `gclid`, `msclkid`, `ref`, `mc_cid`, `mc_eid`); sort remaining query parameters.
2. **Merge** (`ranking.py`): results with the same normalized URL form one group. The group keeps the best-ranked title and snippet, the best rank per engine, and the earliest publication date.
3. **RRF**: `rrf = sum(1 / (60 + rank))` over each distinct (engine, query) list in which the URL appears, using its best rank in that list. Agreement across engines and across phrasings raises the score.
4. **Lexical score**: BM25 (k1=1.2, b=0.75) of the merged query terms over `title + snippet`, divided by the best score in the set, giving 0 to 1. If a single query's terms are all present in the document, it gets 1.0.
5. **Source type** (`sources.py`): longest-suffix lookup of the host in `domains.json`, then rules (`docs.`/`developer.`/`devdocs.` prefixes, `readthedocs.io` and `.readthedocs.io` suffix, `.edu` and `ac.*` academic, `.gov`/`.mil`/`gov.*`/`europa.eu` gov), else `unknown`.
6. **Sort** by RRF, then lexical score, then number of queries matched.
7. **Shape** (`shaping.py`): with `fresh`, results with a known date older than `fresh` days move after the others (`stale`, order otherwise unchanged); for `web` and `news`, at most 2 results per registered domain are kept (the rest are counted in `+N more from <domain>` on the last kept one; single-site sources such as `github` or `reddit` are not capped); cut to `max_results` and number them `r1..rN`. Snippets are truncated to 300 characters. Nothing is dropped for age or source.
8. **Enrich and read** on the final list: `source=github` adds repo facts from the GitHub API, `source=wikipedia` the page summary (`enrich.py`, unauthenticated, 5 s, silent on failure); `read=N` fetches the top N pages with the query terms and appends their best passages (`passages.py`). URLs the fetcher would refuse are skipped without a request; a page that fails or answers non-2xx is replaced by the next result (at most 2 extra attempts per search, each with the same per-page budget), and its error is shown only when no replacement worked. The page header is left out when it repeats the result URL (kept as `== <final url> ==` after a redirect, `status N` for a non-2xx page).

`source` selects engines (`sources.py`): `github`, `wikipedia`, `stackoverflow`, `arxiv` send an explicit `engines=` list and no `categories` (SearXNG ignores `engines` when a category is sent); `news` sends `categories=news`; `reddit` is the general search with ` site:reddit.com` appended to each query, since the pinned SearXNG has no Reddit engine. `fresh` is mapped to the narrowest `time_range` and wins over an explicit one. Explicit-engine sources send no `time_range` at all, because SearXNG skips engines without time-range support (all four of them) and would return nothing; the output says `fresh: no time filter for source=<s>, stale marking only`. With `source=wikipedia`, SearXNG often returns the article only as an infobox: when there are no results, the first infobox with a `*.wikipedia.org` URL (its `id`, else its first such link) becomes `r1` (snippet: infobox text, 300 characters), so enrichment and `read` apply to it, and the `Infobox:` line is dropped. Most results have no publication date, so `time_range` does most of the work and `stale` is only a safety net.

Engine health (`engine_health.py`): one `EngineHealth` per app. A search counts at most one failure per engine and any answer resets the count; 3 failing searches in a row pause the engine for 5 minutes. Per category it remembers which engines were seen there (failing or answering) and which answered. A category search sends `disabled_engines=<name>__<category>` for every paused engine seen in that category, including engines that never answer (wikidata, for example), which saves their timeouts; if that would disable all of the category's answering engines, the one whose pause ends soonest stays active. Explicit-engine sources drop paused engines from `engines=` but never send an empty list. The `Paused engines:` line lists only paused engines whose absence costs results: answerers of the request's category, or engines in its explicit list. Pausing an engine that never answers is silent. The pause is shared by all sources and all searches, and does not by itself stop a result from being cached.

SearXNG failures are per query: a failed query is reported in the output and the others still count. If all fail, the tool says so.

### Output format

```
[rN] title
    url
    type=<source_type> engines=<engine:rank,...> rrf=<0.000> lex=<0.00> q=<matched>/<total> [age=<days>d] [stale] [+N more from <domain>]
    snippet
```

The output starts with `today: YYYY-MM-DD (TZ)`; `TZ` comes from the environment (default `UTC`). `brief=true` prints only title, URL and snippet (`(stale)` after the title, `+N more from <domain>` after the snippet). `age` is days since the earliest publication date and is omitted when none is known.

Titles are cut at 150 characters. Optional blocks around the list: direct answers, infobox (500 characters max), suggestions, engines that did not respond or are paused.

## Fetch

`fetcher.py` takes 1 to 5 URLs, fetched in parallel. Limits:

| Limit | Value |
|---|---|
| Total text per call | 12000 characters, split evenly across URLs (`max_chars` can only lower it) |
| Default `max_chars` | 4000 per URL |
| Response size | 10 MB (checked on `Content-Length` and while streaming) |
| Time per URL | 15 s, covering download and extraction |
| Redirects | 5, followed manually |

Content types: HTML and XHTML (trafilatura, with a plain-text fallback), PDF (pypdf), `text/*` and JSON (decoded with the declared charset). Anything else is an error block. With `query`, `passages.py` splits the page into passages, scores them with the same BM25 terms as search, and returns the best ones in page order within the budget (default 1500 characters per page); with no match it falls back to the page start and the header says `passages=0/n`. `offset` selects where in the extracted text to start; when text remains, the header has `truncated=true next_offset=N`. Each URL ends in either a content block or an error block, so one bad URL never fails the call. A page with a non-2xx status (a 429 bot block, for example) is shown as received but makes the call non-cacheable. A `query` that is only whitespace counts as no query.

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

`cache.py` is a TTL map (monotonic clock). When it holds `max_entries` (256 by default) it first sweeps expired entries, then evicts the oldest. Two instances: searches (600 s, 256 entries) and pages (3600 s, 512 entries). The page cache holds `fetch` results, keyed by tool name plus the sorted JSON arguments, and pages read by `search(read=...)`, keyed by URL, query and per-page budget; the two key spaces are separate, so a later `fetch` does not reuse a page that `search` read. For `search` the queries are stripped, case-folded and sorted before keying. A result is stored only if the tool marks it cacheable. A search is not cacheable on validation errors, when any query failed, when engines were unresponsive and there are no hits, when a read page failed with no replacement, or when GitHub data was skipped for the rate limit; a paused engine alone does not prevent caching. A fetch is not cacheable when any URL produced an error block or a non-2xx page; a page read by `search` is stored only when it came back 2xx. The enricher keeps GitHub and Wikipedia API answers for 3600 s, only the fields it prints.

## Deployment

`compose.yaml` runs two services. `searxng` (pinned image, `searxng/settings.yml`, no published port, dropped capabilities) and `websearch` (built from the `Dockerfile`, non-root, read-only root filesystem, `tmpfs` for `/tmp`). The MCP port is published on `${BIND_ADDR:-127.0.0.1}:${PORT:-8790}`. `TZ` (default `UTC`) is passed to the `websearch` container. `searxng/settings.yml` keeps the global `request_timeout` at 3 s and gives secondary engines (wikidata, lingva, dictzone, mymemory translated) a 2 s timeout so they cannot hold a search. Both secrets use Compose's `${VAR:?message}` form, so an empty value stops `docker compose up` with a message naming the variable. `deploy/proxmox/` is an optional wrapper that provisions an LXC and installs a systemd unit running Compose.
