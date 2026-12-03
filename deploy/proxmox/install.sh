#!/usr/bin/env bash
# Runs inside the LXC (or any systemd host with Docker). Idempotent.
# Expects the repo already extracted in INSTALL_DIR (default /opt/websearch-mcp).
# Creates .env on first run (secrets generated, never printed), keeps an existing .env,
# installs the systemd unit and (re)starts the stack.
#
# Usage:  [INSTALL_DIR=/opt/websearch-mcp] ./deploy/proxmox/install.sh
set -euo pipefail

INSTALL_DIR=${INSTALL_DIR:-/opt/websearch-mcp}
ENV_FILE=$INSTALL_DIR/.env
UNIT=websearch-mcp.service
UNIT_DIR=${UNIT_DIR:-/etc/systemd/system}  # override is for tests only

case $INSTALL_DIR in
  /*) ;;
  *) echo "INSTALL_DIR must be an absolute path: $INSTALL_DIR" >&2; exit 1 ;;
esac
case $INSTALL_DIR in
  *[\&\|\\]*) echo "INSTALL_DIR must not contain & | or backslash: $INSTALL_DIR" >&2; exit 1 ;;
esac

[ -f "$INSTALL_DIR/compose.yaml" ] || { echo "repo not found in $INSTALL_DIR" >&2; exit 1; }

# An older stack (compose project "websearch", unit websearch.service) would hold port 8790.
if systemctl is-active --quiet websearch.service 2>/dev/null \
  || systemctl is-enabled --quiet websearch.service 2>/dev/null; then
  echo "WARNING: websearch.service is active or enabled and would hold the same port." >&2
  echo "         Stop and disable it first: systemctl disable --now websearch.service" >&2
fi

# set_var NAME VALUE: replace or append NAME=VALUE in .env (no sed -i, portable).
set_var() {
  local tmp
  tmp=$(mktemp "$ENV_FILE.XXXXXX")
  { grep -v "^$1=" "$ENV_FILE" || true; } > "$tmp"
  echo "$1=$2" >> "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$ENV_FILE"
}

fresh=0
if [ ! -f "$ENV_FILE" ]; then
  fresh=1
  [ -f "$INSTALL_DIR/.env.example" ] || { echo ".env.example missing in $INSTALL_DIR" >&2; exit 1; }
  (umask 077; cp "$INSTALL_DIR/.env.example" "$ENV_FILE")
fi
chmod 600 "$ENV_FILE"

# Server install: expose on the network (token is mandatory). An existing BIND_ADDR value
# is kept; only a missing key is set. (.env.example ships 127.0.0.1, so strip it on creation.)
if [ "$fresh" = 1 ] || ! grep -q '^BIND_ADDR=' "$ENV_FILE"; then
  set_var BIND_ADDR 0.0.0.0
fi

for var in WEBSEARCH_TOKEN SEARXNG_SECRET; do
  if ! grep -q "^${var}=." "$ENV_FILE"; then
    set_var "$var" "$(openssl rand -hex 32)"
  fi
done

# Substitute the directory into the unit (| delimiter: paths contain /).
sed "s|@INSTALL_DIR@|${INSTALL_DIR}|g" "$INSTALL_DIR/deploy/proxmox/websearch-mcp.service" \
  > "$UNIT_DIR/$UNIT"
chmod 0644 "$UNIT_DIR/$UNIT"
systemctl daemon-reload
systemctl enable "$UNIT"
systemctl restart "$UNIT"
echo "websearch-mcp deployed. Secrets live in $ENV_FILE (not printed)."
