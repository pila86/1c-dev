#!/usr/bin/env bash
# Bootstrap (best-effort) then OpenHands agent-server.
# Must work as non-root: Agent Canvas docker runtime uses
#   --user $(id -u):$(id -g) --cap-drop ALL --security-opt no-new-privileges
set -uo pipefail
# Do NOT use set -e: bootstrap steps may fail without root.

OH_PORT="${OH_PORT:-8000}"
OH_USERNAME="${OH_USERNAME:-openhands}"
export SKIP_DOCTOR="${SKIP_DOCTOR:-1}"
export AGENT_WORKSPACE="${AGENT_WORKSPACE:-/workspace}"
export ORG_CERTS_DIR="${ORG_CERTS_DIR:-/certs}"

log() { printf '[agent-oh] %s\n' "$*"; }

EUID_NUM="$(id -u)"
is_root() { [[ "$EUID_NUM" -eq 0 ]]; }

# Writable HOME/XDG for host-uid conversations (image dirs may be 10001-owned).
export HOME="${HOME:-/tmp/oh-home}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-${HOME}/.cache}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
export XDG_STATE_HOME="${XDG_STATE_HOME:-${HOME}/.local/state}"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$XDG_STATE_HOME" \
  "${XDG_CACHE_HOME}/1c-dev" 2>/dev/null || true
log "uid=$EUID_NUM HOME=$HOME XDG_CACHE_HOME=$XDG_CACHE_HOME"

# --- proxy / certs (never abort) ---
if [[ -x /opt/1c-agent/scripts/apply-proxy.sh ]]; then
  # shellcheck disable=SC1091
  source /opt/1c-agent/scripts/apply-proxy.sh || true
fi
if [[ -f /etc/1c-agent/proxy.env.runtime ]]; then
  # shellcheck disable=SC1091
  source /etc/1c-agent/proxy.env.runtime || true
fi
if is_root && [[ -x /opt/1c-agent/scripts/apply-certs.sh ]]; then
  /opt/1c-agent/scripts/apply-certs.sh || true
elif [[ -f /etc/1c-agent/certs.env ]]; then
  # shellcheck disable=SC1091
  source /etc/1c-agent/certs.env || true
fi

# Corp / MITM proxies: some org CAs omit critical Basic Constraints;
# OpenSSL 3 + LiteLLM/aiohttp then fail verify even when the CA is in the store.
# Match tests/.env.integration (LLM_VERIFY_SSL=false). Override with SSL_VERIFY=true.
if [[ "${SSL_VERIFY:-False}" =~ ^([Ff]alse|0|no|NO)$ ]]; then
  export SSL_VERIFY=False
  export LITELLM_SSL_VERIFY=False
  export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-}"
  # Keep REQUESTS/SSL_CERT_FILE from certs.env when present; LiteLLM still
  # honors SSL_VERIFY=False for outbound LLM calls.
fi

# --- nethasp (conf dir is writable by openhands in the image) ---
if [[ -n "${HASP_SERVER_ADDR:-}" ]]; then
  conf_dir="${NETHASP_DIR:-/opt/1cv8/conf}"
  mkdir -p "$conf_dir" 2>/dev/null || conf_dir="${HOME:-/tmp}/.1cv8/conf"
  mkdir -p "$conf_dir" 2>/dev/null || true
  dest="$conf_dir/nethasp.ini"
  if [[ -f /opt/1c-agent/nethasp.ini.template ]]; then
    sed "s/\${HASP_SERVER_ADDR}/${HASP_SERVER_ADDR}/g" \
      /opt/1c-agent/nethasp.ini.template >"$dest" 2>/dev/null \
      && log "nethasp.ini → $dest (HASP_SERVER_ADDR=$HASP_SERVER_ADDR)" \
      || log "nethasp.ini write skipped (no permission)"
  fi
fi

# --- display (optional; may fail under cap-drop — ignore) ---
DISPLAY="${DISPLAY:-:99}"
export DISPLAY
if [[ "${SKIP_DISPLAY:-0}" != "1" ]]; then
  if ! pgrep -x Xvfb >/dev/null 2>&1; then
    log "Starting Xvfb $DISPLAY"
    Xvfb "$DISPLAY" -screen 0 "${DISPLAY_WIDTH:-1440}x${DISPLAY_HEIGHT:-900}x24" \
      -ac +extension GLX +render -noreset >/tmp/Xvfb.log 2>&1 &
    sleep 0.3
  fi
  if ! pgrep -x openbox >/dev/null 2>&1; then
    openbox >/tmp/openbox.log 2>&1 &
  fi
  if ! pgrep -x x11vnc >/dev/null 2>&1; then
    vnc_args=(-forever -shared -rfbport 5900 -display "$DISPLAY" -nopw)
    if [[ -n "${VNC_PASSWORD:-}" ]]; then
      passfile="$(mktemp /tmp/vncpass.XXXXXX 2>/dev/null || echo /tmp/vncpass.$$)"
      x11vnc -storepasswd "$VNC_PASSWORD" "$passfile" >/dev/null 2>&1 || true
      vnc_args=(-forever -shared -rfbport 5900 -display "$DISPLAY" -rfbauth "$passfile")
    fi
    log "Starting x11vnc :5900"
    x11vnc "${vnc_args[@]}" >/tmp/x11vnc.log 2>&1 &
  fi
fi

mkdir -p "$AGENT_WORKSPACE/project" 2>/dev/null || true
# Never chown AGENT_WORKSPACE: host git checkout bind-mount; conversation runs as OH_HOST_UID.

# Git identity for local commits on the bind-mounted host checkout.
# (No push from entrypoint. remote push stays a manual/host decision.)
if command -v git >/dev/null 2>&1; then
  git config --global --add safe.directory "${AGENT_WORKSPACE}" 2>/dev/null || true
  git config --global --add safe.directory '*' 2>/dev/null || true
  if [[ -n "${GIT_AUTHOR_NAME:-}" ]]; then
    git config --global user.name "${GIT_AUTHOR_NAME}" 2>/dev/null || true
  fi
  if [[ -n "${GIT_AUTHOR_EMAIL:-}" ]]; then
    git config --global user.email "${GIT_AUTHOR_EMAIL}" 2>/dev/null || true
  fi
  export GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-OpenHands Agent}"
  export GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-openhands@local}"
  export GIT_COMMITTER_NAME="${GIT_COMMITTER_NAME:-$GIT_AUTHOR_NAME}"
  export GIT_COMMITTER_EMAIL="${GIT_COMMITTER_EMAIL:-$GIT_AUTHOR_EMAIL}"
fi
if [[ -d "${AGENT_WORKSPACE}/.git" ]]; then
  log "workspace git: $(git -C "$AGENT_WORKSPACE" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?') @ $(git -C "$AGENT_WORKSPACE" remote get-url origin 2>/dev/null || echo 'no-origin')"
fi

# Ensure 1c-dev on PATH for non-login shells
if [[ ! -e /usr/local/bin/1c-dev && -x /opt/1c-dev-venv/bin/1c-dev ]]; then
  ln -sfn /opt/1c-dev-venv/bin/1c-dev /usr/local/bin/1c-dev 2>/dev/null || true
fi
export PATH="/opt/1cv8/current:/opt/1C/1CE/components/1cedtcli:/opt/1C/1CE/components/1c-enterprise-ring:/opt/1c-dev-venv/bin:/usr/local/bin:${PATH}"

# Seed baked toolchain (md-reader/docs-facade/apache/…) into user cache.
# Avoids Gradle into read-only site-packages (1CT014) and gcc build on every start.
# Cache volume must be writable by OH_HOST_UID (openhands-init chowns toolchain_cache).
if [[ -x /opt/1c-agent/scripts/seed-toolchain-cache.sh ]]; then
  if /opt/1c-agent/scripts/seed-toolchain-cache.sh; then
    log "seed-toolchain ok (XDG_CACHE_HOME=$XDG_CACHE_HOME)"
  else
    log "ERROR: seed-toolchain failed — md-reader/jars may be missing"
  fi
fi

# Bridge Settings URLs http://127.0.0.1:<port>/mcp → sibling compose DNS.
# Canvas Test uses host-published 127.0.0.1; conversation uses the same URL via forward.
if [[ "${MCP_LOCAL_FORWARD:-1}" == "1" && -f /opt/1c-agent/scripts/mcp-local-forward.py ]]; then
  if getent hosts bsl-ls >/dev/null 2>&1; then
    # Listen = Settings/host publish port; remote = fixed container port 18767.
    python3 /opt/1c-agent/scripts/mcp-local-forward.py \
      "${BSLLS_MCP_PORT:-18767}" bsl-ls 18767 \
      >/tmp/mcp-fwd-bsl-ls.log 2>&1 &
    log "mcp-forward bsl-ls on 127.0.0.1:${BSLLS_MCP_PORT:-18767} → bsl-ls:18767"
  fi
  if getent hosts v8std-mcp >/dev/null 2>&1; then
    python3 /opt/1c-agent/scripts/mcp-local-forward.py \
      "${V8STD_MCP_PORT:-18766}" v8std-mcp 8000 \
      >/tmp/mcp-fwd-v8std.log 2>&1 &
    log "mcp-forward v8std on 127.0.0.1:${V8STD_MCP_PORT:-18766}"
  fi
  if getent hosts mcp-atlassian >/dev/null 2>&1; then
    python3 /opt/1c-agent/scripts/mcp-local-forward.py \
      "${MCP_ATLASSIAN_PORT:-18768}" mcp-atlassian 9000 \
      >/tmp/mcp-fwd-atlassian.log 2>&1 &
    log "mcp-forward atlassian on 127.0.0.1:${MCP_ATLASSIAN_PORT:-18768}"
  fi
fi

# Sibling MCP live in compose (bsl-ls / v8std / mcp-atlassian) — no in-container tools bootstrap.
# Optional doctor gate (default off for OH — slow); set SKIP_DOCTOR=0 to enable.
if [[ "${SKIP_DOCTOR:-1}" != "1" ]] && command -v 1c-dev >/dev/null 2>&1; then
  log "Running 1c-dev doctor"
  1c-dev doctor || log "doctor reported issues (continuing)"
fi

# OH docker runtime appends: --host 0.0.0.0 --port 8000
# If no args, supply defaults ourselves.
args=("$@")
if [[ ${#args[@]} -eq 0 ]]; then
  args=(--host 0.0.0.0 --port "$OH_PORT")
fi

log "Starting openhands-agent-server as uid=$EUID_NUM: ${args[*]}"
if is_root && command -v runuser >/dev/null 2>&1 && id "$OH_USERNAME" >/dev/null 2>&1; then
  exec runuser -u "$OH_USERNAME" -- /usr/local/bin/openhands-agent-server "${args[@]}"
fi
exec /usr/local/bin/openhands-agent-server "${args[@]}"
