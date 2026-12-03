# AGENTS.md

Instructions for coding agents (opencode, Codex, Claude Code, others). Two parts: how to install websearch-mcp and wire it into the client you are running in, and how to work on this repo.

## Installing websearch-mcp (for coding agents)

Follow the steps in order. Every step ends with a check and its exact expected result. If a check does not give the expected result, stop and report the exact output to the user.

### Rules

- Never print the token or `SEARXNG_SECRET` in chat, logs or command output. Read them from `.env` inside the command that needs them, as shown below. Do not `cat .env`.
- Your shell may not keep variables or the working directory between commands. Every command block below is self-contained: it sets `PORT` itself and starts with `cd` to the repo root. In step 2 note the absolute path of the repo root and put it in place of `<REPO>` in every block.
- Ask the user before setting `BIND_ADDR` to anything other than `127.0.0.1` (the token is then the only protection).
- Ask the user before editing the config of any other project, and before stopping or removing containers you did not create in this procedure.
- If a check fails, stop and report the exact output. Do not improvise fixes to the user's system (no killing foreign processes, no installing system packages, no `sudo` without asking, no editing unrelated config).
- Back up every config file before changing it, and keep the backup.

### 1. Prerequisites

```bash
docker compose version               # expect: Docker Compose version v2.x or newer
docker info >/dev/null 2>&1 && echo ok   # expect: ok
openssl version                      # expect: a version line (OpenSSL or LibreSSL)
curl --version | head -1             # expect: a version line
docker compose ls --all --filter name=websearch-mcp   # expect: only the header line, no row
```

If `docker info` does not print `ok` (daemon not running, permission denied), stop and tell the user; do not use `sudo` unless they say so. If Docker, Compose v2 or openssl is missing, stop; do not install them yourself.

If the last command lists a `websearch-mcp` row, look at the CONFIG FILES column. If it is this checkout's `compose.yaml`, it is your own earlier run: reuse it (skip the port check for it and continue). Otherwise it is a stack from another folder that already uses the default project name, and `docker compose up` here would recreate its containers. Ask the user. If they want a second instance, use `-p websearch-mcp-2` (any unused name) in every later `docker compose` command, placed right after `docker compose`, for example `docker compose -p websearch-mcp-2 up -d --build` and pick a different port (below). Never reuse the name of a stack you did not create.

Choose the host port. The default is 8790. Check that it is free:

```bash
PORT=8790
ss -ltn "sport = :$PORT"                  # Linux: expect only the header line
lsof -nP -iTCP:"$PORT" -sTCP:LISTEN       # macOS: expect NO output (on Linux lsof without root misses root-owned listeners; prefer ss)
```

If the port is busy, pick another free one and write it into `.env` in step 3. Do not stop whatever uses the port.

### 2. Get the code

If your working directory is already a checkout of this repo (it contains `compose.yaml` and `.env.example`), use it. Otherwise:

```bash
git clone https://github.com/digitARTI/websearch-mcp.git
cd websearch-mcp
```

Then record the absolute repo root and check it:

```bash
pwd                                       # note this path: it is <REPO> below
ls compose.yaml .env.example              # expect: both names listed, no error
```

### 3. Create `.env`

The command below creates `.env` with two fresh secrets and does nothing if `.env` already exists (then ask the user whether to keep it, and run the check below). Works on macOS and Linux and prints no secret:

```bash
cd "<REPO>" || exit 1
[ -e .env ] && echo ".env exists, keeping it" || (umask 077; T=$(openssl rand -hex 32) S=$(openssl rand -hex 32) awk '
  /^WEBSEARCH_TOKEN=$/ { print "WEBSEARCH_TOKEN=" ENVIRON["T"]; next }
  /^SEARXNG_SECRET=$/  { print "SEARXNG_SECRET=" ENVIRON["S"]; next }
  { print }' .env.example > .env)
chmod 600 .env
```

If you chose another port, set it (replace `<n>`):

```bash
cd "<REPO>" || exit 1
(umask 077; sed 's/^PORT=.*/PORT=<n>/' .env > .env.tmp && mv .env.tmp .env)
```

Leave `BIND_ADDR=127.0.0.1`. Check (prints counts and names, not secrets):

```bash
cd "<REPO>" || exit 1
grep -c '^WEBSEARCH_TOKEN=.' .env; grep -c '^SEARXNG_SECRET=.' .env   # expect: 1 and 1
ls -l .env                                                           # expect: -rw------- ...
git check-ignore .env                                                # git checkout: expect .env (rc 128 without .git, e.g. a tarball: skip this line)
```

### 4. Start the stack

```bash
cd "<REPO>" || exit 1
docker compose up -d --build
docker compose ps --format '{{.Service}} {{.State}}'   # expect: "searxng running" and "websearch running"
```

(With a different project name from step 1: `docker compose -p <name> up -d --build` and `docker compose -p <name> ps --format '{{.Service}} {{.State}}'`.) The first build takes a few minutes. If Compose complains that `WEBSEARCH_TOKEN` or `SEARXNG_SECRET` is not set, go back to step 3.

### 5. Verify the server

Wait up to 60 seconds for the server to answer, then check the unauthenticated and authenticated requests. `PORT` comes from `.env` (default 8790):

```bash
cd "<REPO>" || exit 1
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
code=000
for i in $(seq 1 30); do
  code=$(curl -s --max-time 3 -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$PORT/mcp")
  [ "$code" = 401 ] && break
  sleep 2
done
echo "$code"    # expect: 401  (no token is rejected)
```

If it still prints anything else after about 60 s, run `cd "<REPO>" && docker compose logs --tail 50 websearch` (with a non-default project name: `cd "<REPO>" && docker compose -p <name> logs --tail 50 websearch`) and report it.

```bash
cd "<REPO>" || exit 1
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
# with the token from .env (not printed): expect HTTP 200 and "serverInfo" in the body
printf 'Authorization: Bearer %s\n' "$(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-)" | curl -s -w '\nHTTP %{http_code}\n' \
  -H @- -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}' \
  "http://127.0.0.1:$PORT/mcp"
```

Expect: a body containing `"serverInfo"` and the last line `HTTP 200`.

Then a server-side search check that needs no client (the server is stateless, so `tools/call` works without a prior `initialize`):

```bash
cd "<REPO>" || exit 1
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
OUT=$(mktemp)
printf 'Authorization: Bearer %s\n' "$(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-)" | curl -s --max-time 60 -o "$OUT" -w 'HTTP %{http_code}\n' \
  -H @- -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"queries":["example search"]}}}' \
  "http://127.0.0.1:$PORT/mcp"
grep -o 'type=' "$OUT" | wc -l    # expect: a number of at least 1
rm -f "$OUT"
```

Expect `HTTP 200` and a count of at least 1 (one `type=` per result). If the text says no engine responded, the upstream search engines throttled the request: wait a minute and retry once. If it persists, report it.

### 6. Wire it into your client

Wire only the client you are running in. Below, `<PORT>` is the number from step 5. The token is never pasted into chat or into a command you echo.

#### opencode

Global config: `~/.config/opencode/opencode.jsonc` (or `opencode.json` in the same folder, whichever exists), or `opencode.json` / `opencode.jsonc` in a project. Ask the user which one to change if more than one exists. Set `F` to the chosen path in each block.

1. Back up (does nothing if the file does not exist yet):

```bash
F=~/.config/opencode/opencode.jsonc     # the chosen config file
mkdir -p "$(dirname "$F")"
[ -f "$F" ] && cp -p "$F" "$F.bak-$(date +%Y%m%d%H%M%S)"
ls "$(dirname "$F")"                    # expect: the .bak-... copy is listed (when the file existed)
```

2. Edit the file as text with a line-level edit (Edit/patch tool). Never parse and rewrite it with `jq` or a Python/JS JSON library: that strips comments and trailing commas. Keep every existing key and every existing server. Cases:
   - File missing: create it with exactly this content, then go on.
   - File exists, no `mcp` key: add the `"mcp"` block next to the other top-level keys.
   - `mcp` exists but no `servers` inside it: add `"servers": { ... }` inside `mcp`. If `servers` exists, insert the `"websearch"` entry inside it, next to the other servers.
   - A `websearch` server entry already exists, or a top-level `"websearch": true` exists: ask the user, then update that entry in place. Never produce duplicate keys.

```jsonc
{
  "websearch": false,
  "mcp": {
    "servers": {
      "websearch": {
        "type": "remote",
        "url": "http://127.0.0.1:<PORT>/mcp",
        "headers": { "Authorization": "Bearer {env:WEBSEARCH_TOKEN}" }
      }
    }
  }
}
```

   `"websearch": false` turns off opencode's built-in paid search. When merging into an existing file, add only the parts you are missing.

3. Give opencode the token. `{env:WEBSEARCH_TOKEN}` needs that variable in the environment of the opencode process. Shell profiles are not read by GUI or IDE launched apps or by a background opencode service. Ask the user which option they want:

   (a) Environment variable. The raw token never goes into the shell profile. With the user's consent, write it to a private file (0600, in a 0700 directory) without printing it, then back up the profile and add one line that reads the file (use `~/.bashrc` on bash):

```bash
cd "<REPO>" || exit 1
(umask 077; mkdir -p ~/.config/websearch-mcp \
  && grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2- > ~/.config/websearch-mcp/token)
chmod 700 ~/.config/websearch-mcp; chmod 600 ~/.config/websearch-mcp/token
if ! grep -q 'config/websearch-mcp/token' ~/.zshrc 2>/dev/null; then
  cp -p ~/.zshrc ~/.zshrc.bak-$(date +%Y%m%d%H%M%S) 2>/dev/null
  printf '%s\n' 'export WEBSEARCH_TOKEN="$(cat ~/.config/websearch-mcp/token)"' >> ~/.zshrc
fi
```

   The profile now holds no secret, so it is safe even if the user keeps their dotfiles in a git repo (the token file lives outside it). Do not copy the token file into a dotfiles repo.

   Then opencode must be restarted from a new shell. For a background service or a GUI app, the variable must be set in that service's own environment instead (for opencode's service: the `env` block of its `service.json`); if you cannot do that, use (b).

   (b) Token inline in the config file. Restrict the file first, then replace the placeholder with the token from `.env`, writing through a temp file (portable, no `sed -i`):

```bash
cd "<REPO>" || exit 1
F=~/.config/opencode/opencode.jsonc     # the chosen config file
[ -L "$F" ] && { echo "$F is a symlink: ask the user before touching it"; exit 1; }
chmod 600 "$F"
(umask 077; T=$(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-) awk '{ gsub(/\{env:WEBSEARCH_TOKEN\}/, ENVIRON["T"]); print }' "$F" > "$F.tmp" && mv "$F.tmp" "$F")
grep -c '{env:WEBSEARCH_TOKEN}' "$F"    # expect: 0
ls -l "$F"                              # expect: -rw-------
```

   If `$F` is a symlink (for example into a dotfiles repo), do not run this block: ask the user, and only operate on the resolved target after they agree. Never commit this file anywhere.

4. Restart or reload opencode (for a background service: `opencode service restart`).

Check: `opencode mcp list` shows `websearch` as connected (expect: connected). If opencode reports a config parse error, restore the backup (`cp -p <backup> "$F"`) and report; if there was no backup because you created the file, "restore" means deleting the file you created; `opencode debug config` shows what it parsed.

#### Claude Code

```bash
cd "<REPO>" || exit 1
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
claude mcp add --scope user --transport http websearch "http://127.0.0.1:$PORT/mcp" \
  --header "Authorization: Bearer $(grep '^WEBSEARCH_TOKEN=' .env | cut -d= -f2-)"
```

`--scope user` makes it available in all projects; `--scope local` (the default) limits it to the current project; `--scope project` writes a shared `.mcp.json`, which you must not use, since it would hold the token. Ask the user if unsure.

Two honest notes on the token: `--header "Authorization: Bearer $(...)"` puts it on the command line, so it is briefly visible in the process list of this machine; and Claude Code stores the header in its config (`~/.claude.json` for user scope), so that file must stay private to the user.

Do not run `claude mcp get websearch` unfiltered: it prints the `Authorization` header with the full token. To check the registered URL use `claude mcp get websearch | grep -E '^\s*(URL|Status|Type)'` or `claude mcp list`, which shows no headers.

Check: `claude mcp list` shows `websearch` as connected (expect: `✓ Connected`). Restart the session if the tools do not appear.

#### Codex

Codex reads `~/.codex/config.toml`. Syntax per Codex's docs, https://developers.openai.com/codex/mcp : a `[mcp_servers.<name>]` table with `url` and `bearer_token_env_var` naming the environment variable that holds the bearer token. The `codex mcp add --url ... --bearer-token-env-var ...` command was checked on codex-cli 0.169.0; verify against your Codex version (`codex mcp add --help`) if it is rejected.

1. Back up and check that no `websearch` server exists yet:

```bash
mkdir -p ~/.codex
[ -f ~/.codex/config.toml ] && cp -p ~/.codex/config.toml ~/.codex/config.toml.bak-$(date +%Y%m%d%H%M%S)
codex mcp get websearch    # expect: "No MCP server named 'websearch' found." and a non-zero exit
```

If it exists, ask the user before changing it.

2. Add it with the CLI:

```bash
cd "<REPO>" || exit 1
PORT=$(sed -n 's/^PORT=//p' .env); PORT=${PORT:-8790}
codex mcp add websearch --url "http://127.0.0.1:$PORT/mcp" --bearer-token-env-var WEBSEARCH_TOKEN
```

   Fallback only for Codex versions without these flags, and only if `~/.codex/config.toml` has no `[mcp_servers.websearch]` table (a second one makes the file invalid TOML): append

```toml
[mcp_servers.websearch]
url = "http://127.0.0.1:<PORT>/mcp"
bearer_token_env_var = "WEBSEARCH_TOKEN"
```

3. `WEBSEARCH_TOKEN` must be in the environment of the Codex process. Ask the user how they want to provide it: the profile export from the opencode option (a) works the same way. Do not write the token into `config.toml`.

Check: `codex mcp list` shows `websearch` as enabled with auth `Bearer token`. That proves registration, not connectivity; step 7 proves connectivity. Restart Codex after setting the variable.

#### Any other MCP client

Streamable HTTP transport, URL `http://127.0.0.1:<PORT>/mcp`, header `Authorization: Bearer <WEBSEARCH_TOKEN>`. The server is stateless and answers plain JSON. Have the user put the token in the client's secret store or environment; do not echo it.

### 7. Final check in the client

In the client (restarted if needed), confirm the tools `search` and `fetch` of the `websearch` server are listed (some clients prefix them, for example `websearch.search`). Then run one test search, for example `search` with `queries: ["python asyncio tutorial"]` and `max_results: 3` (optional extras: `source`, `fresh`, `read`, `brief`; `fetch` takes `query`).

Expect: a first line `today: YYYY-MM-DD (<zone>)`, then result blocks, each with a line containing `type=` (indented, under a title and a URL). If it reports that no engine answered, wait a minute and retry once; if it persists, run `cd "<REPO>" && docker compose logs --tail 50 searxng` (with a non-default project name: `cd "<REPO>" && docker compose -p <name> logs --tail 50 searxng`) and report.

To remove the stack later: `cd "<REPO>" && docker compose down` (with a non-default project name: `docker compose -p <name> down`). There are no volumes to delete.

Report to the user: the port used, which config file you changed and where the backup is, and that the token was never printed.

## Working on this repo

Python 3.12 with [uv](https://docs.astral.sh/uv/).

```bash
uv sync               # install dependencies into .venv
uv run pytest -q      # run the tests (expect all to pass)
```

Run the server locally without Docker: `WEBSEARCH_TOKEN=<test value> SEARXNG_URL=http://127.0.0.1:8080 PORT=8790 uv run websearch-mcp`. It listens on `0.0.0.0` (hard-coded in `server.py`), so use a throwaway token and a trusted network.

Layout:

- `src/websearch_mcp/`: `server.py` (MCP server, bearer auth, `search` and `fetch` tools), `search_tool.py`, `searxng.py`, `ranking.py`, `sources.py` + `domains.json`, `fetcher.py`, `enrich.py`, `engine_health.py`, `passages.py`, `shaping.py`, `safety.py` (public-address checks), `urls.py`, `cache.py`, `models.py`.
- `tests/`: pytest suite with fixtures in `tests/fixtures/`. `scripts/measure.py`: offline output-size measurement (`uv run python scripts/measure.py`).
- `compose.yaml`, `Dockerfile`, `searxng/settings.yml`, `.env.example`: the Docker stack.
- `deploy/proxmox/`: optional Proxmox LXC scripts and systemd unit.
- `docs/design.md`: how it works internally.

Keep `search` and `fetch` behaviour, limits and output format unchanged unless asked. Do not commit `.env` or any secret.
