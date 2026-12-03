#!/usr/bin/env bash
# Installs mcp-gateway as a systemd service on a Debian-based Linux host (e.g. Debian,
# Ubuntu) and publishes it through a Cloudflare Tunnel. Safe to re-run: it
# installs the version it is run from, keeps the sign-in passphrase, the OAuth tokens and
# the settings below, and reuses the existing tunnel.
#
# Shipped in the package and run by it, as yourself (it runs this with sudo):
#   uv tool install claude-remote-mcp-gateway
#   PUBLIC_HOST=mcp.example.com mcp-gateway setup
# Its arguments are the Python version and the exact packages to install for the service.
# On a re-run, values not given are taken from /etc/mcp-gateway/env; pass one to change
# it. Only PUBLIC_HOST is asked for, if missing. At the end the script opens a 30-minute
# enrollment window and prints the string for `agent-bridge enroll` on each agent host; open another
# later with `sudo mcp-gateway enroll`, which this script installs. The gateway listens on
# every interface for that; the tunnel publishes only /mcp and the OAuth paths.
# Don't put tokens on the command line (shell history, process list): let the script ask,
# or export them; mcp-gateway setup passes them on. Optional: AGENT_BRIDGE_URL
# (an agent host to add now; its token is asked for, or AGENT_BRIDGE_TOKEN), PROJECTS_ROOT (only for an agent-bridge without /info: the
# folder on the agent host that project names given to start_agent resolve against), TUNNEL_NAME
# (claude-remote), PORT (8766), MCP_GATEWAY_OAUTH_PASSPHRASE (use this sign-in passphrase
# instead of generating one), ROTATE_PASSPHRASE=1, MCP_GATEWAY_TOKEN (also accept this
# static token, from before OAuth), REMOVE_TOKEN=1 (stop accepting the static token).

set -euo pipefail

APP_DIR=/opt/mcp-gateway
VENV="$APP_DIR/venv"
# Where an install from a checkout ran the gateway from.
OLD_APP_DIR=/opt/claude-remote-mcp
ENV_DIR=/etc/mcp-gateway
ENV_FILE="$ENV_DIR/env"
# systemd's StateDirectory=; holds the OAuth clients and token hashes.
STATE_DIR=/var/lib/mcp-gateway
SERVICE_USER=mcp-gateway
CF_DIR=/etc/cloudflared
CF_USER=cloudflared
TUNNEL_NAME="${TUNNEL_NAME:-claude-remote}"
PORT="${PORT:-8766}"
ORIGIN_CERT="$CF_DIR/cert.pem"
CREDENTIALS="$CF_DIR/$TUNNEL_NAME.json"
TUNNEL_CONFIG="$CF_DIR/$TUNNEL_NAME.yml"
TUNNEL_SERVICE="cloudflared-$TUNNEL_NAME"
# The MCP endpoint and the OAuth sign-in: its metadata, registration, the sign-in page,
# tokens and revocation. Keep in sync with mcp-gateway/README.md.
INGRESS_PATH='^/(mcp|authorize|login|token|register|revoke|\.well-known/oauth-(authorization-server|protected-resource/mcp))$'

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

ask() { # ask VAR "prompt" [secret]
  local var=$1 prompt=$2 secret=${3:-}
  if [[ -z "${!var:-}" ]]; then
    if [[ -n $secret ]]; then read -rsp "$prompt: " "${var?}"; echo; else read -rp "$prompt: " "${var?}"; fi
  fi
  [[ -n "${!var}" ]] || die "$var is required"
}

env_value() { # env_value KEY: KEY's value in $ENV_FILE, or nothing
  [[ -f $ENV_FILE ]] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1
}

[[ $EUID -eq 0 ]] || die "run with sudo"
if ! command -v apt-get >/dev/null || ! command -v systemctl >/dev/null; then
  die "this script needs a Debian-based Linux with systemd; see mcp-gateway/README.md to install by hand"
fi
[[ $# -ge 2 && $1 =~ ^3\.[0-9]+$ ]] || die "run it with: mcp-gateway setup (uv tool install claude-remote-mcp-gateway)"
PYTHON_VERSION=$1
shift
REQUIREMENTS=("$@")

# A re-run keeps the last run's values for anything not given: updating the code needs no
# retyping, and a typo can't move the hostname.
kept=()
for name in PUBLIC_HOST PROJECTS_ROOT; do
  [[ -z ${!name:-} ]] || continue
  value="$(env_value "MCP_GATEWAY_$name")"
  [[ -n $value ]] || continue
  printf -v "$name" '%s' "$value"
  kept+=("$name=$value")
done
# The one agent-bridge from before bridges.json: kept in the env file until the gateway
# has imported it into the registry at its first start, then dropped (see the end).
LEGACY_URL=""
LEGACY_TOKEN=""
if [[ ! -e $STATE_DIR/bridges.json ]]; then
  LEGACY_URL="$(env_value MCP_GATEWAY_BRIDGE_URL)"
  LEGACY_TOKEN="$(env_value MCP_GATEWAY_BRIDGE_TOKEN)"
  # The legacy bridge is imported with a new AGENT_BRIDGE_TOKEN if given, with or without
  # its URL given again. Another URL is refused before anything changes: replacing the
  # legacy bridge here would lose it, and its token, if adding the new one then failed.
  if [[ -n $LEGACY_URL ]]; then
    [[ -z ${AGENT_BRIDGE_URL:-} || ${AGENT_BRIDGE_URL%/} == "${LEGACY_URL%/}" ]] \
      || die "$ENV_FILE still has the agent-bridge at $LEGACY_URL. Re-run without AGENT_BRIDGE_URL to import it, then change it with: sudo mcp-gateway bridges remove <name>, sudo mcp-gateway bridges add $AGENT_BRIDGE_URL"
    LEGACY_TOKEN="${AGENT_BRIDGE_TOKEN:-$LEGACY_TOKEN}"
    unset AGENT_BRIDGE_URL AGENT_BRIDGE_TOKEN
  fi
  [[ -z $LEGACY_URL ]] || kept+=("MCP_GATEWAY_BRIDGE_URL=$LEGACY_URL, to import as an agent host")
fi
if [[ ${#kept[@]} -gt 0 ]]; then
  log "Keeping from $ENV_FILE (pass a variable to change it):"
  printf '    %s\n' "${kept[@]}"
fi
# Kept from before agent-bridge had /info, it now does nothing there: say so, since names
# then resolve under the agent host's allowed roots, which may hold other folders.
if [[ -n ${PROJECTS_ROOT:-} ]]; then
  log "PROJECTS_ROOT is only used with an agent-bridge without /info. A newer one looks project names up in its own AGENT_BRIDGE_ALLOWED_ROOTS (the first root that has the folder)."
fi

ask PUBLIC_HOST "Public hostname for the MCP server (e.g. mcp.example.com)"
# Hostnames are case-insensitive, but the SDK's Host check compares them exactly.
PUBLIC_HOST="${PUBLIC_HOST,,}"

if [[ -n ${MCP_GATEWAY_OAUTH_PASSPHRASE:-} ]]; then
  [[ -z ${ROTATE_PASSPHRASE:-} ]] || die "set MCP_GATEWAY_OAUTH_PASSPHRASE or ROTATE_PASSPHRASE, not both"
  [[ ${#MCP_GATEWAY_OAUTH_PASSPHRASE} -ge 16 ]] \
    || die "MCP_GATEWAY_OAUTH_PASSPHRASE must be at least 16 characters"
  # No quotes, backslashes or $: systemd would interpret them in the env file.
  [[ $MCP_GATEWAY_OAUTH_PASSPHRASE =~ ^[A-Za-z0-9\ ._~+/=:,!?@#%^\&*()-]+$ ]] \
    || die "MCP_GATEWAY_OAUTH_PASSPHRASE may only contain letters, digits, spaces and . _ ~ + / = : , ! ? @ # % ^ & * ( ) -"
  # systemd strips them from the env file, so the passphrase typed with them would be wrong.
  [[ $MCP_GATEWAY_OAUTH_PASSPHRASE != " "* && $MCP_GATEWAY_OAUTH_PASSPHRASE != *" " ]] \
    || die "MCP_GATEWAY_OAUTH_PASSPHRASE can't start or end with a space"
fi
if [[ -n ${MCP_GATEWAY_TOKEN:-} ]]; then
  [[ -z ${REMOVE_TOKEN:-} ]] || die "set MCP_GATEWAY_TOKEN or REMOVE_TOKEN, not both"
  [[ ${#MCP_GATEWAY_TOKEN} -ge 32 ]] || die "MCP_GATEWAY_TOKEN must be at least 32 characters"
  # The characters a bearer token may have (RFC 6750), which also keep the env file plain.
  [[ $MCP_GATEWAY_TOKEN =~ ^[A-Za-z0-9._~+/-]+=*$ ]] \
    || die "MCP_GATEWAY_TOKEN may only contain letters, digits, . _ ~ + / - and trailing ="
fi

# --- Packages ------------------------------------------------------------------------

log "Installing system packages"
apt-get update -qq
# git for a gateway installed from a git URL.
apt-get install -y -qq curl ca-certificates gnupg openssl python3 git >/dev/null

if ! command -v uv >/dev/null; then
  log "Installing uv"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
else
  # An older uv may not know the Python the tool runs on, which the venv below needs.
  log "Updating uv"
  uv self update --quiet || echo "warning: couldn't update $(command -v uv); if the venv below fails, update it"
fi

if ! command -v cloudflared >/dev/null; then
  log "Installing cloudflared from Cloudflare's apt repository"
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
    >/etc/apt/sources.list.d/cloudflared.list
  apt-get update -qq
  apt-get install -y -qq cloudflared >/dev/null
fi

# --- mcp-gateway ----------------------------------------------------------------------

log "Installing mcp-gateway into $APP_DIR"
id "$SERVICE_USER" &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
install -d -m 0755 "$APP_DIR"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
printf '%s\n' "${REQUIREMENTS[@]}" >"$STAGE/requirements.txt"
# Its own copy, owned by root: the service can't read the tool's environment in a home
# folder (ProtectHome=yes), and can run this code but not change it. The same for Python,
# when uv has to download it.
export UV_PYTHON_INSTALL_DIR="$APP_DIR/python"
venv_python="$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
if [[ $venv_python != "$PYTHON_VERSION" ]]; then
  uv venv --quiet --clear --python "$PYTHON_VERSION" "$VENV"
fi
# uv takes any installed copy of a version as that version, wherever it came from. So
# mcp-gateway itself is installed again every time, or the service would keep a build from
# a path or URL after the tool moved to the release of the same version; and so is any
# build from a path or URL, which may have changed under the same version.
rebuild=(--reinstall-package claude-remote-mcp-gateway)
for requirement in "${REQUIREMENTS[@]}"; do
  [[ $requirement != *" @ "* ]] || rebuild+=(--reinstall-package "${requirement%% @ *}")
done
# Exactly these packages, so an upgrade also drops the ones no longer needed. Bytecode is
# compiled now: the sandboxed service can't write it into $APP_DIR, so without it every
# start compiles the dependencies again, which takes seconds on a small board.
uv pip sync --quiet --python "$VENV/bin/python" --compile-bytecode "${rebuild[@]}" "$STAGE/requirements.txt"
echo "Installed $("$VENV/bin/mcp-gateway" --version)"

log "Writing $ENV_FILE"
install -d -m 0750 -g "$SERVICE_USER" "$ENV_DIR"
# A passphrase passed in wins; otherwise keep the existing one, unless rotating.
PASSPHRASE="${MCP_GATEWAY_OAUTH_PASSPHRASE:-}"
PASSPHRASE_SOURCE=given
if [[ -z $PASSPHRASE && -z ${ROTATE_PASSPHRASE:-} ]]; then
  PASSPHRASE="$(env_value MCP_GATEWAY_OAUTH_PASSPHRASE)"
  PASSPHRASE_SOURCE=kept
fi
if [[ -z $PASSPHRASE ]]; then
  # 96 random bits in groups of four, e.g. 3f9a-0c41-…: typed once, on a phone.
  PASSPHRASE="$(openssl rand -hex 12 | sed 's/..../&-/g; s/-$//')"
  PASSPHRASE_SOURCE=new
fi
# The static token is only kept for connectors added before OAuth; none is made any more.
TOKEN="${MCP_GATEWAY_TOKEN:-}"
if [[ -z $TOKEN && -z ${REMOVE_TOKEN:-} ]]; then
  TOKEN="$(env_value MCP_GATEWAY_TOKEN)"
fi
umask 027
cat >"$ENV_FILE" <<EOF
MCP_GATEWAY_OAUTH_PASSPHRASE=$PASSPHRASE
MCP_GATEWAY_STATE_DIR=$STATE_DIR
${TOKEN:+MCP_GATEWAY_TOKEN=$TOKEN}
MCP_GATEWAY_PUBLIC_HOST=$PUBLIC_HOST
${LEGACY_URL:+MCP_GATEWAY_BRIDGE_URL=$LEGACY_URL}
${LEGACY_URL:+MCP_GATEWAY_BRIDGE_TOKEN=$LEGACY_TOKEN}
${PROJECTS_ROOT:+MCP_GATEWAY_PROJECTS_ROOT=$PROJECTS_ROOT}
EOF
umask 022
chown root:"$SERVICE_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"
# Now as well as at the end: a run that stops before the end keeps it, and later runs only
# say where it is.
[[ $PASSPHRASE_SOURCE != new ]] || echo "Sign-in passphrase (new): $PASSPHRASE"

# `sudo mcp-gateway bridges …` runs as the service user, so bridges.json stays its own.
# AGENT_BRIDGE_TOKEN, if set, is passed on for `bridges add` without a terminal;
# MCP_GATEWAY_PORT is the port `enroll` puts in the string.
# setup itself is the tool's own, which installs its version: this one is the service's.
cat >/usr/local/bin/mcp-gateway <<EOF
#!/bin/sh
# Installed by mcp-gateway setup: mcp-gateway's commands, on the service's state.
if [ "\$1" = setup ]; then
  echo 'Run setup as yourself, without sudo, from the mcp-gateway that uv tool installed: ~/.local/bin/mcp-gateway setup' >&2
  exit 1
fi
exec sudo --preserve-env=AGENT_BRIDGE_TOKEN -u $SERVICE_USER /usr/bin/env MCP_GATEWAY_PORT=$PORT $VENV/bin/mcp-gateway --state-dir $STATE_DIR "\$@"
EOF
chmod 0755 /usr/local/bin/mcp-gateway

cat >/etc/systemd/system/mcp-gateway.service <<EOF
[Unit]
Description=mcp-gateway (claude-remote MCP server)
After=network-online.target
Wants=network-online.target

[Service]
User=$SERVICE_USER
Group=$SERVICE_USER
EnvironmentFile=$ENV_FILE
WorkingDirectory=$APP_DIR
# One process (no --workers): it reads oauth.json only at startup and keeps sign-ins in progress
# and wrong-passphrase counts in memory.
# Every interface: agent-bridges on the LAN enroll here. The tunnel still connects to
# 127.0.0.1; other callers reach only the enrollment and /webhook routes, which refuse what it forwards.
# --no-proxy-headers: uvicorn would otherwise take the tunnel's caller from X-Forwarded-For,
# and the gateway, seeing a caller other than 127.0.0.1, would answer 404 to everything.
ExecStart=$VENV/bin/uvicorn mcp_gateway.server:main --factory --host 0.0.0.0 --port $PORT --no-server-header --no-proxy-headers
Restart=on-failure
RestartSec=5
# $STATE_DIR, the one place the service can write (ProtectSystem=strict).
StateDirectory=mcp-gateway
StateDirectoryMode=0700
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF

# --- Cloudflare Tunnel ---------------------------------------------------------------

install -d -m 0755 "$CF_DIR"
id "$CF_USER" &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin "$CF_USER"

if [[ ! -f $ORIGIN_CERT ]]; then
  # Left from an earlier login; tunnel login wouldn't overwrite it anyway.
  if [[ -f /root/.cloudflared/cert.pem ]]; then
    log "Using the existing Cloudflare login cert /root/.cloudflared/cert.pem"
    echo "If it isn't for the zone that contains $PUBLIC_HOST, delete $ORIGIN_CERT and re-run."
  else
    log "Log in to Cloudflare: open the URL below, pick the zone that contains $PUBLIC_HOST and click Authorize"
    HOME=/root cloudflared tunnel login || die "the Cloudflare login didn't finish. Re-run mcp-gateway setup for \
a new URL; after logging in, pick the zone and click Authorize. If your browser downloaded cert.pem, copy it to \
/root/.cloudflared/cert.pem first: setup then uses it."
  fi
  mv /root/.cloudflared/cert.pem "$ORIGIN_CERT"
  chmod 0600 "$ORIGIN_CERT"
fi
export TUNNEL_ORIGIN_CERT="$ORIGIN_CERT"

tunnel_id() {
  local tunnels
  tunnels="$(cloudflared tunnel list --name "$TUNNEL_NAME" --output json)" \
    || die "cannot list tunnels; if $ORIGIN_CERT is stale, delete it and re-run to log in again"
  python3 -c 'import json, sys; t = json.loads(sys.argv[1]) or []; print(t[0]["id"] if t else "")' "$tunnels"
}

TUNNEL_ID="$(tunnel_id)"
if [[ -z $TUNNEL_ID ]]; then
  log "Creating tunnel $TUNNEL_NAME"
  cloudflared tunnel create --credentials-file "$CREDENTIALS" "$TUNNEL_NAME"
  TUNNEL_ID="$(tunnel_id)"
elif [[ ! -f $CREDENTIALS ]]; then
  log "Fetching credentials for existing tunnel $TUNNEL_NAME"
  cloudflared tunnel token --credentials-file "$CREDENTIALS" "$TUNNEL_NAME"
fi
[[ -n $TUNNEL_ID ]] || die "could not find tunnel $TUNNEL_NAME"
chown "$CF_USER":"$CF_USER" "$CREDENTIALS"
chmod 0600 "$CREDENTIALS"

log "Routing $PUBLIC_HOST to tunnel $TUNNEL_NAME"
# Never overwrites an existing DNS record: it may be another service's.
# DNS_ROUTE: ok (created now, or already this tunnel's) or failed.
if route="$(cloudflared tunnel route dns "$TUNNEL_NAME" "$PUBLIC_HOST" 2>&1)"; then
  echo "$route"
  DNS_ROUTE=ok
else
  echo "$route"
  DNS_ROUTE=failed
  if [[ $route == *"already exists"* ]]; then
    cat <<EOF
error: $PUBLIC_HOST already has a DNS record for something else, e.g. a tunnel deleted
before. Delete it in the Cloudflare dashboard (your domain -> DNS -> Records), or point it
at this tunnel with:
  sudo TUNNEL_ORIGIN_CERT=$ORIGIN_CERT cloudflared tunnel route dns --overwrite-dns $TUNNEL_NAME $PUBLIC_HOST
then re-run mcp-gateway setup.
EOF
  else
    echo "error: the DNS route for $PUBLIC_HOST wasn't created (above); fix that and re-run mcp-gateway setup."
  fi
fi

# Only /mcp and the OAuth sign-in are published; the health check and anything else stay
# on this host.
cat >"$TUNNEL_CONFIG" <<EOF
tunnel: $TUNNEL_ID
credentials-file: $CREDENTIALS
ingress:
  - hostname: $PUBLIC_HOST
    path: $INGRESS_PATH
    service: http://127.0.0.1:$PORT
  - service: http_status:404
EOF
cloudflared tunnel --config "$TUNNEL_CONFIG" ingress validate

# A dedicated unit, so it can sit next to any other cloudflared service on this host. The
# binary is the one found above, which isn't always the apt package's /usr/bin/cloudflared.
CLOUDFLARED="$(command -v cloudflared)"
cat >/etc/systemd/system/"$TUNNEL_SERVICE".service <<EOF
[Unit]
Description=Cloudflare Tunnel $TUNNEL_NAME for mcp-gateway
After=network-online.target mcp-gateway.service
Wants=network-online.target

[Service]
User=$CF_USER
Group=$CF_USER
ExecStart=$CLOUDFLARED --no-autoupdate tunnel --config $TUNNEL_CONFIG run
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF

# --- Start and check -----------------------------------------------------------------

port_holder() { # the PID listening on TCP $PORT, or nothing
  # || true: lsof exits 1 when nothing listens, which pipefail would make fatal.
  if command -v ss >/dev/null; then
    ss -Hltnp "sport = :$PORT" | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true
  elif command -v lsof >/dev/null; then
    lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t | head -n 1 || true
  fi
}
# Taken only by the gateway being updated, which the restart below replaces.
HOLDER="$(port_holder)"
if [[ -n $HOLDER && $HOLDER != "$(systemctl show -p MainPID --value mcp-gateway.service 2>/dev/null)" ]]; then
  die "port $PORT is in use by $(ps -o comm= -p "$HOLDER" || echo "PID $HOLDER"); stop it, or re-run with PORT=<another port>"
fi

log "Starting services"
systemctl daemon-reload
systemctl enable --now mcp-gateway.service "$TUNNEL_SERVICE".service
systemctl restart mcp-gateway.service "$TUNNEL_SERVICE".service

FAILED=()
check() { # check [-w SECONDS] "label" expected-status curl-args...
  # -w retries for up to SECONDS while the status is wrong (curl args must not read stdin).
  local wait=0
  if [[ $1 == -w ]]; then wait=$2; shift 2; fi
  local label=$1 expected=$2; shift 2
  local status deadline=$((SECONDS + wait))
  while :; do
    status="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$@" || true)"
    [[ $status != "$expected" && $SECONDS -lt $deadline ]] || break
    sleep 1
  done
  if [[ $status == "$expected" ]]; then
    echo "ok    $label ($status)"
  else
    echo "FAIL  $label (got $status, want $expected)"
    FAILED+=("$label")
  fi
}

log "Checks"
check -w 30 "mcp-gateway is up" 200 "http://127.0.0.1:$PORT/healthz"
# Kept until the service runs from $APP_DIR.
if [[ ${#FAILED[@]} -eq 0 && -d $OLD_APP_DIR ]]; then
  rm -rf "$OLD_APP_DIR"
  echo "ok    removed $OLD_APP_DIR, the install from a checkout"
fi
[[ $DNS_ROUTE != failed ]] || FAILED+=("DNS route for $PUBLIC_HOST")
# Without mcp-gateway or the DNS route the tunnel can't answer: then don't wait for it below.
tunnel_wait=30
[[ ${#FAILED[@]} -eq 0 ]] || tunnel_wait=0
# The gateway imports the legacy agent-bridge before it answers: once it is in
# bridges.json, the env file no longer needs it.
if [[ -n $LEGACY_URL && -e $STATE_DIR/bridges.json ]]; then
  sed -i '/^MCP_GATEWAY_BRIDGE_URL=/d; /^MCP_GATEWAY_BRIDGE_TOKEN=/d' "$ENV_FILE"
  echo "ok    imported $LEGACY_URL as an agent host; dropped it from $ENV_FILE"
elif [[ -n $LEGACY_URL ]]; then
  echo "FAIL  importing $LEGACY_URL as an agent host (see the logs; it is kept in $ENV_FILE)"
  FAILED+=("import of the agent host")
fi
if [[ ${#FAILED[@]} -eq 0 ]]; then
  if [[ -z ${AGENT_BRIDGE_URL:-} && -n ${AGENT_BRIDGE_TOKEN:-} ]]; then
    echo "FAIL  AGENT_BRIDGE_TOKEN is only used with AGENT_BRIDGE_URL, to add that host"
    FAILED+=("AGENT_BRIDGE_TOKEN without AGENT_BRIDGE_URL")
  elif [[ -n ${AGENT_BRIDGE_URL:-} ]] \
    && /usr/local/bin/mcp-gateway bridges list | awk '{print $2}' | grep -xF "${AGENT_BRIDGE_URL%/}" >/dev/null; then
    # A re-run with the same URL: nothing to add. A new token for it isn't taken silently.
    if [[ -n ${AGENT_BRIDGE_TOKEN:-} ]]; then
      echo "FAIL  $AGENT_BRIDGE_URL is already an agent host; to give it a new token:"
      echo "      sudo mcp-gateway bridges remove <name>, then sudo mcp-gateway bridges add $AGENT_BRIDGE_URL"
      FAILED+=("new token for $AGENT_BRIDGE_URL")
    else
      echo "ok    $AGENT_BRIDGE_URL is already an agent host"
    fi
  elif [[ -n ${AGENT_BRIDGE_URL:-} ]]; then
    /usr/local/bin/mcp-gateway bridges add "$AGENT_BRIDGE_URL" || FAILED+=("adding $AGENT_BRIDGE_URL")
  fi
  echo "Agent hosts:"
  /usr/local/bin/mcp-gateway bridges list | sed 's/^/  /' || true
fi
# The tunnel takes a few seconds to register at Cloudflare's edge; until then it answers 530,
# and for a while after its first answer still does now and then, so every check waits.
check -w "$tunnel_wait" "tunnel refuses requests without a token" 401 -X POST "https://$PUBLIC_HOST/mcp"
check -w "$tunnel_wait" "tunnel serves the OAuth metadata" 200 "https://$PUBLIC_HOST/.well-known/oauth-protected-resource/mcp"
check -w "$tunnel_wait" "tunnel hides the rest" 404 "https://$PUBLIC_HOST/healthz"
check -w "$tunnel_wait" "tunnel hides enrollment" 404 -X POST "https://$PUBLIC_HOST/enroll"
check -w "$tunnel_wait" "tunnel hides webhook" 404 -X POST "https://$PUBLIC_HOST/webhook"

if [[ ${#FAILED[@]} -eq 0 ]]; then
  cat <<EOF

Done. Add the connector in claude.ai -> Customize -> Connectors -> Add -> Add custom connector
(on Team and Enterprise, an Owner adds it in Organization settings -> Connectors):
  URL:  https://$PUBLIC_HOST/mcp
  Authentication: Sign in now. OAuth client: Register automatically (or leave the client
  ID and secret empty). Then click Add, then Connect, and sign in with the sign-in passphrase.
EOF
else
  printf '\nNot working yet: %d check(s) failed:\n' "${#FAILED[@]}"
  printf '  - %s\n' "${FAILED[@]}"
  echo "Fix the cause (see the logs below) and re-run mcp-gateway setup; it keeps the passphrase and tokens."
  # Also on a re-run: the record made by the run before may still be on its way.
  if [[ $DNS_ROUTE == ok ]]; then
    cat <<EOF
If only the tunnel checks failed, DNS for a new hostname may need a few more minutes:
  curl -i -X POST https://$PUBLIC_HOST/mcp    should answer 401.
EOF
  fi
fi
case $PASSPHRASE_SOURCE in
  new) echo "Sign-in passphrase (new): $PASSPHRASE" ;;
  given) echo "The sign-in passphrase is the one you passed in." ;;
  kept) echo "The sign-in passphrase is unchanged; read it with: sudo grep PASSPHRASE $ENV_FILE" ;;
esac
# A new passphrase only guards the next sign-in; tokens issued before stay valid.
if [[ $PASSPHRASE_SOURCE != kept && -s $STATE_DIR/oauth.json ]]; then
  # Stopped first: a running gateway writes the file back from memory on its next save.
  echo "Connectors already signed in stay signed in. To sign them out:"
  echo "  sudo systemctl stop mcp-gateway && sudo rm -f $STATE_DIR/oauth.json && sudo systemctl start mcp-gateway"
fi
if [[ -n $TOKEN ]]; then
  echo "The static MCP_GATEWAY_TOKEN is still accepted. Once the connector is signed in with"
  echo "OAuth, re-run with REMOVE_TOKEN=1 to stop accepting it."
fi
echo "Agent hosts: sudo mcp-gateway enroll (lets them add themselves), or bridges add <url> | list | rename <name> <new name> | remove <name>"
echo "Webhook: sudo mcp-gateway webhook key (the key to register a consumer with)"
echo "Logs: journalctl -u mcp-gateway -u $TUNNEL_SERVICE -f"
[[ ${#FAILED[@]} -eq 0 ]] || exit 1
echo
/usr/local/bin/mcp-gateway enroll --port "$PORT" || echo "Couldn't open an enrollment window; run: sudo mcp-gateway enroll"
