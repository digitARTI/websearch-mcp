#!/usr/bin/env bash
# Runs on the Proxmox VE host. Creates an unprivileged Debian LXC and installs Docker in it.
# Idempotent: does nothing if the VMID already exists.
#
# Required env vars (no defaults, they describe your site):
#   VMID IP_CIDR GATEWAY DNS STORAGE BRIDGE TEMPLATE
# Optional: LXC_HOSTNAME (websearch-mcp) MEMORY (1024) CORES (1) DISK_GB (8) SWAP (512)
#           SEARCHDOMAIN (unset = not passed)
# (LXC_HOSTNAME, not HOSTNAME: bash pre-sets HOSTNAME to the PVE host's own name.)
#
# Example:
#   VMID=120 IP_CIDR=10.0.0.50/24 GATEWAY=10.0.0.1 DNS=10.0.0.1 \
#   STORAGE=local-lvm BRIDGE=vmbr0 TEMPLATE=local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst \
#   ./provision-lxc.sh
set -euo pipefail

missing=()
for v in VMID IP_CIDR GATEWAY DNS STORAGE BRIDGE TEMPLATE; do
  [ -n "${!v:-}" ] || missing+=("$v")
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "ERROR: missing required variables: ${missing[*]}" >&2
  echo "See the usage header of $0." >&2
  exit 2
fi

LXC_HOSTNAME=${LXC_HOSTNAME:-websearch-mcp}
MEMORY=${MEMORY:-1024}
CORES=${CORES:-1}
DISK_GB=${DISK_GB:-8}
SWAP=${SWAP:-512}
IP=${IP_CIDR%%/*}

if pct status "$VMID" >/dev/null 2>&1; then
  echo "LXC $VMID already exists, nothing to do."
  exit 0
fi

if ping -c1 -W2 "$IP" >/dev/null 2>&1; then
  echo "ERROR: $IP already answers ping, refusing to create LXC $VMID." >&2
  exit 1
fi

extra=()
[ -z "${SEARCHDOMAIN:-}" ] || extra+=(--searchdomain "$SEARCHDOMAIN")

pct create "$VMID" "$TEMPLATE" \
  --hostname "$LXC_HOSTNAME" \
  --unprivileged 1 \
  --features nesting=1,keyctl=1 \
  --cores "$CORES" --memory "$MEMORY" --swap "$SWAP" \
  --rootfs "${STORAGE}:${DISK_GB}" \
  --net0 "name=eth0,bridge=${BRIDGE},ip=${IP_CIDR},gw=${GATEWAY}" \
  --nameserver "$DNS" \
  "${extra[@]}" \
  --onboot 1

pct start "$VMID"

# wait for network
for _ in $(seq 1 30); do
  pct exec "$VMID" -- getent hosts download.docker.com >/dev/null 2>&1 && break
  sleep 2
done

pct exec "$VMID" -- bash -euc '
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl openssl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
'
echo "LXC $VMID ready. Next: copy the repo into it (default /opt/websearch-mcp) and run deploy/proxmox/install.sh inside."
