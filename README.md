<div align="center">

<img src="docs/assets/logo.svg" alt="websearch-mcp logo: a magnifying glass, open on the right, with four ranked result bars coming out of it" width="112" />

# websearch-mcp

**Free web search and safe page fetching for the model in your client, over MCP. No LLM in the tool, no paid API.**

![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![MCP](https://img.shields.io/badge/MCP-streamable%20HTTP-informational)
![License MIT](https://img.shields.io/badge/license-MIT-green)

</div>

<p align="center"><img src="https://raw.githubusercontent.com/digitARTI/websearch-mcp/glancecard/glancecard/websearch-mcp.svg" width="880" alt="websearch-mcp at a glance, updated every day: commits of the last 30 days, releases, stars, issues and pull requests, a year of commits, the rhythm of the week, the languages, the latest commits and releases, who contributed." /><br>
<sub>Card made with <a href="https://github.com/gfazioli/glancecard">glancecard</a> · updated every day</sub></p>

`websearch-mcp` is a small [MCP](https://modelcontextprotocol.io) server with two tools, `search` and `fetch`. Search goes through a self-hosted [SearXNG](https://github.com/searxng/searxng) instance that ships in the same Compose stack. Ranking and page extraction are deterministic code.

## Why

- **No LLM in the tool.** Ranking is RRF plus BM25, source typing is a lookup table. Same input, same output.
- **No paid search API.** SearXNG queries public engines for you. Nothing to sign up for.
- **Signals, not verdicts.** Every result carries the data a ranker used (which engines returned it and where, consensus score, lexical match, source type, age). The model in your client decides what to trust.
- **Safe fetch.** Private, loopback, link-local and similar addresses are refused, checked on every redirect hop.

## Tools

### `search`

| Parameter | Default | Notes |
|---|---|---|
| `queries` | required | 1 to 5 phrasings of the same question, run in parallel and merged |
| `source` | `web` | `web`, `github`, `reddit`, `stackoverflow`, `arxiv`, `news`. Other values query only that source's engines and ignore `categories` (the output says so). `reddit` is a general search with `site:reddit.com` added to every query: SearXNG 2026.11 has no Reddit engine |
| `fresh` | none | days (1 to 3650). Asks SearXNG for the narrowest `time_range` that covers them (up to 1 day: `day`, 7: `week`, 31: `month`, 366: `year`, more: no filter). Results with a known date older than `fresh` days stay but are marked `stale` and listed after the others. Wins over `time_range` (the output says so). With `github`, `stackoverflow`, `arxiv` no time filter is sent (those engines would return nothing), only `stale` marking applies, and the output says so |
| `read` | `0` | 0 to 3. Reads the top N results and puts their best passages for your queries under each one (6000 characters shared between pages). A page that fails or is not a 2xx answer is replaced by the next result (at most 2 extra tries) |
| `brief` | `false` | one entry per result: title, URL, snippet. No signals line |
| `categories` | `general` | SearXNG category, e.g. `it`, `science`, `news` |
| `time_range` | none | `day`, `week`, `month`, `year` |
| `language` | `auto` | SearXNG language code |
| `max_results` | `10` | 1 to 30 |

Results from all queries are de-duplicated by normalized URL, fused with Reciprocal Rank Fusion (k=60), scored 0 to 1 for lexical match (BM25), and typed by source, from a domain table plus host-pattern rules such as `docs.*`, `.edu`, `.gov` (`docs`, `code`, `qa`, `forum`, `encyclopedia`, `academic`, `gov`, `news`, `video`, `social`, `shop`, `unknown`). With `source` `web` or `news`, at most 2 results per registered domain are listed; the second one says `+N more from <domain>` and ids stay consecutive. Single-site sources (`github`, `reddit`, ...) are not capped. Snippets are cut at 300 characters. Direct answers and an infobox come first when SearXNG provides them; suggestions and unresponsive engines follow the list.

Example output (fake data):

```text
today: 2026-12-03 (UTC)
[r1] Example Library: getting started
    https://docs.example.com/library/start
    type=docs engines=duckduckgo:1,bing:2 rrf=0.033 lex=1.00 q=2/2 age=41d +2 more from docs.example.com
    Install the library and run your first query in five minutes.
[r2] How do I configure the example library? - Q&A
    https://qa.example.org/questions/12345
    type=qa engines=bing:4 rrf=0.016 lex=0.62 q=1/2
    I installed the example library but the config file is ignored.
[r3] Example library 0.9 release notes
    https://blog.example.net/old-release
    type=unknown engines=bing:7 rrf=0.015 lex=0.40 q=1/2 age=900d stale
    Changes in the 0.9 series.

Suggestions: example library tutorial; example library docker
```

The first line is today's date in the server's time zone (`TZ`, see below), so the model can judge the `age` values. `q=2/2` means the result appeared for 2 of the 2 queries. `age` is left out when SearXNG gave no publication date. `stale` (only with `fresh`) means a known date older than `fresh` days.

Short examples:

```text
search {"queries": ["fastapi lifespan events"], "source": "github"}
search {"queries": ["python 3.14 release date"], "fresh": 30, "brief": true}
search {"queries": ["asyncio taskgroup example"], "read": 2}
```

Notes:

- `fresh` works mostly through SearXNG's `time_range`. Most results (news engines in particular) carry no publication date, so `stale` marking only applies to the minority that do; undated results are never marked.
- `source: github` adds stars, forks, language, last push and license for the first three repositories, and the first repository's latest release, from the unauthenticated GitHub API (60 requests per hour per IP). These calls have a 5 s timeout and fail silently, apart from a one-line `GitHub data skipped: ...` note when the rate limit is hit.
- Engines that fail in 3 consecutive searches are paused for 5 minutes, for every `source`; the pause is global, not per source. Paused engines are left out of the search, but the last engine that gives results in a category, or a source's last engine, is kept. A `Paused engines:` line appears only when a paused engine normally gives results for that search; engines that never answer are paused silently.
- A search is not cached when a query failed, when engines were unresponsive and nothing was found, when a read page failed with no replacement, or when GitHub data was skipped for the rate limit. This applies to every `source`.

### `fetch`

| Parameter | Default | Notes |
|---|---|---|
| `urls` | required | 1 to 5 public `http`/`https` URLs, fetched in parallel |
| `query` | none | return only the passages that best match this question (default budget 1500 characters per page). If nothing matches, you get the start of the page and `passages=0/n` |
| `max_chars` | `4000` (`1500` with `query`) | per URL, capped so the total stays within 12000 characters per call |
| `offset` | `0` | continue a truncated page; the output gives `next_offset` |

HTML is extracted with trafilatura, PDF with pypdf, `text/*` and JSON are returned as text. Limits: 15 s per URL, 5 redirects, 10 MB response. Each page is a block with a header (`title`, `author`, `date`, `lang`, `words`, `truncated`, `next_offset`) followed by the text. A failing URL yields an error block and does not abort the others.

Searches are cached in memory for 600 seconds; the key ignores case, padding and order of `queries`. `fetch` results are cached for 3600 seconds; pages read by `search` are cached for 3600 seconds too, per URL, query and budget (a later `fetch` does not reuse them). Failed or partial answers and non-2xx pages are not cached. Nothing is written to disk.

Example: `fetch {"urls": ["https://docs.example.com/library/start"], "query": "install on windows"}`.

## Quick start

Requires Docker with Compose v2, `openssl` and `curl`.

```bash
git clone https://github.com/digitARTI/websearch-mcp.git
cd websearch-mcp
```

Create `.env` with two freshly generated secrets. This works on macOS and Linux, does not print them, and leaves an existing `.env` untouched:

```bash
[ -e .env ] && echo ".env exists, keeping it" || (umask 077; T=$(openssl rand -hex 32) S=$(openssl rand -hex 32) awk '
  /^WEBSEARCH_TOKEN=$/ { print "WEBSEARCH_TOKEN=" ENVIRON["T"]; next }
  /^SEARXNG_SECRET=$/  { print "SEARXNG_SECRET=" ENVIRON["S"]; next }
  { print }' .env.example > .env)
```

If either secret is left empty, Compose refuses to start and names the missing variable. Then start the stack and check it:

```bash
docker compose up -d --build
# wait up to 60 s, then without a token: expect 401
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
code=000
for i in $(seq 1 30); do
  code=$(curl -s --max-time 3 -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$PORT/mcp")
  [ "$code" = 401 ] && break
  sleep 2
done
echo "$code"
# with the token from .env (not printed): expect 200 and serverInfo in the body
printf 'Authorization: Bearer %s\n' "$(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-)" | curl -s -w '\nHTTP %{http_code}\n' \
  -H @- -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}' \
  "http://127.0.0.1:$PORT/mcp"
```

The commands read `PORT` from `.env`. By default the server listens on `127.0.0.1:8790`, path `/mcp`. SearXNG publishes no port and is reachable only from inside the Compose network.

To remove the stack later:

```bash
docker compose down   # no volumes to delete; add -p <name> after "docker compose" if you used a project name
```

## Install with a coding agent

If you use a coding agent, paste this into it:

```text
Install websearch-mcp by following AGENTS.md in https://github.com/digitARTI/websearch-mcp
```

The step-by-step procedure for agents lives in [AGENTS.md](AGENTS.md).

## Connect a client

The URL is `http://127.0.0.1:8790/mcp` and every request needs `Authorization: Bearer <WEBSEARCH_TOKEN>`. Some clients show tool names with a server prefix, for example `websearch.search` and `websearch.fetch`.

### opencode

In `~/.config/opencode/opencode.jsonc` (tested with opencode 2.4.3), turn off the built-in search and add the server next to your existing ones under `mcp.servers`:

```jsonc
"websearch": false,
"mcp": {
  "servers": {
    "websearch": {
      "type": "remote",
      "url": "http://127.0.0.1:8790/mcp",
      "headers": { "Authorization": "Bearer {env:WEBSEARCH_TOKEN}" }
    }
  }
}
```

- `"websearch": false` is a top-level option of the opencode config schema (`https://opencode.ai/config.json`); it disables the built-in, paid search. No `permission` rules or global instructions are needed.
- `{env:WEBSEARCH_TOKEN}` needs the variable in the environment of the opencode process (for example `export WEBSEARCH_TOKEN=...` in your shell profile). A background opencode service (`opencode serve --service`) does not read shell profiles: put the token directly in the header of the config file (permissions 0600) or in the `env` block of the service's `service.json`, then run `opencode service restart`. Never commit the token.
- Check with `opencode mcp list`: `websearch` should show as connected.

### Claude Code

```bash
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}   # run in the repo folder
claude mcp add --scope user --transport http websearch "http://127.0.0.1:$PORT/mcp" \
  --header "Authorization: Bearer $(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-)"
```

### Any other MCP client

Use the streamable HTTP transport with the URL and header above. The server is stateless and answers plain JSON, so no session handling is needed.

## Time zone

Search output starts with `today: YYYY-MM-DD (<zone>)`. The zone comes from the `TZ` environment variable (an IANA name such as `Europe/Rome`; default `UTC`). Set `TZ` in `.env`; Compose passes it to the container. An unknown name falls back to UTC.

## Run on a server

By default the port is published on `127.0.0.1` only. To reach it from other machines, set `BIND_ADDR=0.0.0.0` in `.env` and run `docker compose up -d` again. The token is then the only gate: use a long random one, and put TLS or a VPN in front if the network is not trusted. `PORT` in `.env` changes the host port; inside the container the app always listens on 8790.

### Proxmox LXC (optional)

`deploy/proxmox/` has two scripts and a systemd unit for a dedicated unprivileged Debian LXC. Nothing in them is site-specific: you pass your own values.

1. On the Proxmox host, from a checkout of this repo, run the provisioning script (it needs `pct`, so it runs on the PVE host itself). It creates the container and installs Docker. `TEMPLATE` must already be downloaded (for example with `pveam download`; list with `pveam list <storage>`). These variables are required, with no defaults: `VMID`, `IP_CIDR`, `GATEWAY`, `DNS`, `STORAGE`, `BRIDGE`, `TEMPLATE`. Optional: `LXC_HOSTNAME` (default `websearch-mcp`), `MEMORY` (1024), `CORES` (1), `DISK_GB` (8), `SWAP` (512), `SEARCHDOMAIN`.

   ```bash
   VMID=120 IP_CIDR=10.0.0.50/24 GATEWAY=10.0.0.1 DNS=10.0.0.1 \
   STORAGE=local-lvm BRIDGE=vmbr0 \
   TEMPLATE=local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst \
   deploy/proxmox/provision-lxc.sh
   ```

   It does nothing if the VMID exists, and refuses if the IP already answers ping.
2. Copy the repo into the container, default `/opt/websearch-mcp`. The container has no git: either ship a tarball (`git archive HEAD -o /tmp/ws.tar`, then `pct push <VMID> /tmp/ws.tar /tmp/ws.tar` and extract it inside), or `pct exec <VMID> -- apt-get install -y git` and clone there.
3. Inside the container run `deploy/proxmox/install.sh` (override the directory with `INSTALL_DIR`). It creates `.env` with generated secrets and `BIND_ADDR=0.0.0.0` on first run, keeps an existing `.env` as is, installs `websearch-mcp.service` and starts the stack. Re-running it redeploys and keeps the secrets. Secrets are never printed.
4. Check as in Quick start, using `<container-ip>` instead of `127.0.0.1` (run it where `.env` is, or substitute the token yourself): no token gives 401, a valid `initialize` gives 200.

If an older stack uses the unit `websearch.service`, the installer warns: disable it first (`systemctl disable --now websearch.service`) so two stacks do not fight for port 8790.

## Security

- Every request needs `Authorization: Bearer <token>`; comparison is constant-time. Without it the server answers 401.
- `fetch` refuses non-public addresses (private, loopback, link-local, CGNAT, multicast, reserved, IPv4 and IPv6, including IPv4 hidden in mapped, NAT64 and 6to4 forms). The check runs before every request and on every redirect hop. Proxy environment variables are ignored on purpose, since a proxy would resolve names remotely and bypass the check.
- SearXNG publishes no port. The MCP container runs as a non-root user with a read-only filesystem and no capabilities.
- The port stays on loopback unless you set `BIND_ADDR`.
- Server-side secrets live only in `.env` (git-ignored, 0600 when written by the installer). Clients and shell profiles that hold the token are yours to protect.

## Token rotation

Replace the `WEBSEARCH_TOKEN` line in `.env` with a new `openssl rand -hex 32` value, then restart the stack and update every client.

```bash
env -u WEBSEARCH_TOKEN docker compose up -d   # plain Compose
systemctl restart websearch-mcp               # Proxmox / systemd install
```

Compose prefers a `WEBSEARCH_TOKEN` exported in your shell over the one in `.env`, so `env -u` (or a shell without the variable) makes sure the new value is used. Then update every copy of the token: the client config, the shell profile or token file that exports it.

## Known limits

- DNS rebinding: between the address check and the connection there is a short window in which a hostile DNS server could answer with a different IP.
- Search engines may rate-limit or block requests (rate limits, CAPTCHAs). `search` then returns fewer results or reports that no engine answered.
- pypdf and trafilatura extraction runs in threads that cannot be cancelled when the timeout expires: the thread keeps running even though the answer has already been sent.
- Lexical scoring on CJK text (Chinese, Japanese, Korean) only counts terms separated by spaces.

How it works internally: [docs/design.md](docs/design.md).

## License

[MIT](LICENSE)

---

<p align="center">
  <a href="https://digitarti.github.io">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://digitarti.github.io/assets/brand/logo-orizzontale-negativo.svg" />
      <img src="https://digitarti.github.io/assets/brand/logo-orizzontale.svg" alt="digitARTI" width="150" />
    </picture>
  </a>
  <br>
  <sub>A digitARTI project. Human in the loop, agents in the build.</sub>
</p>
