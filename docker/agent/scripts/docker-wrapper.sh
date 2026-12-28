#!/usr/bin/env bash
# Wrap docker CLI inside Agent Canvas. Docker conversation runtime uses an
# isolated empty /workspace (uploads, OH Files root). Keep that mount and nest the
# checkout at /workspace/<slug> + /workspaces/<slug> (bsl-ls path parity).
#
# Conversation working_dir is rewritten to /workspace/<slug> by oh-workdir-proxy
# (Canvas still sends /workspace). --workdir matches that for process cwd / MCP.
#
# Also join the compose project network so conversation resolves sibling MCP
# DNS names (bsl-ls, v8std, …).
#
# IMPORTANT: -v paths are resolved by the *host* dockerd via the mounted
# socket. The path does NOT need to exist inside the Canvas container.
# Do NOT strip OH's /workspace — Canvas uploads write to /workspace/<file>;
# only the project bind is nested under /workspace/<slug>.
#
# Conversation runs as OH_HOST_UID:OH_HOST_GID so new files keep host ownership.
set -euo pipefail

REAL_DOCKER="${REAL_DOCKER:-/usr/bin/docker}"
RESOLVE_PY="${OH_RESOLVE_WORKSPACE_PY:-/usr/local/bin/resolve-oh-workspace.py}"

if [[ "${1:-}" != "run" ]]; then
  exec "$REAL_DOCKER" "$@"
fi

WORKSPACES_ROOT="${OH_INJECT_WORKSPACES_ROOT:-${OH_WORKSPACES_ROOT:-}}"
IMAGE_RE="${OH_INJECT_IMAGE_MATCH:-1c-agent-oh}"
CACHE_HOST="${OH_INJECT_TOOLCHAIN_CACHE_HOST:-}"
SHARE_HOST="${OH_INJECT_TOOLS_SHARE_HOST:-}"
# Compose project network (name: 1c-agent → 1c-agent_default)
COMPOSE_NET="${OH_INJECT_COMPOSE_NETWORK:-1c-agent_default}"
HOST_UID="${OH_HOST_UID:-}"
HOST_GID="${OH_HOST_GID:-${OH_HOST_UID:-}}"

ours=0
for a in "$@"; do
  if [[ "$a" == *"$IMAGE_RE"* && "$a" != -* ]]; then
    ours=1
    break
  fi
done
if [[ "$ours" -eq 0 ]]; then
  exec "$REAL_DOCKER" "$@"
fi

# Nothing to inject → passthrough
if [[ -z "$WORKSPACES_ROOT" && -z "$CACHE_HOST" && -z "$SHARE_HOST" && -z "$COMPOSE_NET" ]]; then
  exec "$REAL_DOCKER" "$@"
fi

if [[ -z "$HOST_UID" || -z "$HOST_GID" ]]; then
  printf '[docker-wrapper] ERROR: OH_HOST_UID and OH_HOST_GID are required\n' >&2
  exit 1
fi

# Canvas passes `-e OH_RUNTIME_LAUNCHED_PROFILE` *without* `=value`.
# Docker then copies the var from this process environment into the container.
# The JSON is therefore available here as $OH_RUNTIME_LAUNCHED_PROFILE.
extract_launched_profile_id() {
  local raw="${OH_RUNTIME_LAUNCHED_PROFILE:-}"
  if [[ -z "$raw" ]]; then
    return 1
  fi
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d.get("agent_profile_id") or "")' \
    "$raw" 2>/dev/null || return 1
}

# Compact conversation id in OH_CONVERSATION_WORKTREE_ROOT (.../runtime-data/<32hex>/…)
extract_conversation_id_from_env() {
  local val="${OH_CONVERSATION_WORKTREE_ROOT:-}"
  if [[ "$val" =~ runtime-data/([0-9a-fA-F]{32})(/|$) ]]; then
    printf '%s\n' "${BASH_REMATCH[1]}"
    return 0
  fi
  # Volume path also contains compact id.
  local i=1 a
  while [[ $i -le $# ]]; do
    a="${!i}"
    if [[ "$a" =~ runtime-data/([0-9a-fA-F]{32})/ ]]; then
      printf '%s\n' "${BASH_REMATCH[1]}"
      return 0
    fi
    i=$((i + 1))
  done
  return 1
}

resolve_repo_host() {
  local profile_id="${1:-}"
  local conv_id="${2:-}"
  local path=""
  local args=()
  if [[ ! -f "$RESOLVE_PY" ]]; then
    printf '[docker-wrapper] ERROR: resolve script missing (%s)\n' "$RESOLVE_PY" >&2
    return 1
  fi
  if [[ -n "$profile_id" ]]; then
    args+=(--profile-id "$profile_id")
  fi
  if [[ -n "$conv_id" ]]; then
    args+=(--conversation-id "$conv_id")
  fi
  if [[ ${#args[@]} -eq 0 ]]; then
    printf '[docker-wrapper] ERROR: cannot resolve workspace (no profile id, no conversation id)\n' >&2
    return 1
  fi
  if path="$(python3 "$RESOLVE_PY" "${args[@]}")"; then
    if [[ -n "$path" ]]; then
      printf '%s\n' "$path"
      return 0
    fi
  fi
  printf '[docker-wrapper] ERROR: resolve-oh-workspace failed\n' >&2
  return 1
}

# Canvas persistence is 10001-owned; conversation runs as host uid and must write
# there. Chown this conversation's runtime-data tree before docker run.
# Keep toolchain/share mounts OUTSIDE /var/openhands/.openhands so dockerd does
# not create root-owned .cache/.local under Canvas persistence.
# /rt/workspace is OH's empty Files root (uploads land here, not under <slug>).
prepare_runtime_for_host_uid() {
  local conv_id="$1"
  local data_root="${OPENHANDS_DATA_DIR:-/home/openhands/.openhands}"
  local rt="${data_root%/}/runtime-data/${conv_id}"
  if [[ -z "$conv_id" ]]; then
    printf '[docker-wrapper] WARN: no conv_id — skip runtime chown\n' >&2
    return 0
  fi
  printf '[docker-wrapper] runtime chown %s:%s <- %s\n' \
    "$HOST_UID" "$HOST_GID" "$rt" >&2
  # Host dockerd resolves -v; create dirs + chown as root in a helper container.
  if ! "$REAL_DOCKER" run --rm \
    -v "${rt}:/rt" \
    alpine:3.20 \
    sh -c "mkdir -p /rt/persistence /rt/worktrees /rt/workspace && chown -R ${HOST_UID}:${HOST_GID} /rt"; then
    printf '[docker-wrapper] ERROR: failed to prepare runtime dir %s\n' "$rt" >&2
    return 1
  fi
}

REPO_HOST=""
REPO_SLUG=""
PROFILE_ID="$(extract_launched_profile_id "$@" || true)"
CONV_ID="$(extract_conversation_id_from_env "$@" || true)"
printf '[docker-wrapper] resolve profile_id=%q conv_id=%q\n' \
  "${PROFILE_ID:-}" "${CONV_ID:-}" >&2
if [[ -n "$WORKSPACES_ROOT" ]]; then
  if ! REPO_HOST="$(resolve_repo_host "$PROFILE_ID" "$CONV_ID")"; then
    exit 1
  fi
  REPO_SLUG="${REPO_HOST##*/}"
fi
if ! prepare_runtime_for_host_uid "$CONV_ID"; then
  exit 1
fi

out=()
injected=0
i=1
while [[ $i -le $# ]]; do
  a="${!i}"
  # Drop OH's --network so we can attach to the compose stack network.
  if [[ -n "$COMPOSE_NET" && ( "$a" == "--network" || "$a" == "--net" ) ]]; then
    i=$((i + 2))
    continue
  fi
  if [[ -n "$COMPOSE_NET" && "$a" == --network=* ]]; then
    i=$((i + 1))
    continue
  fi
  if [[ -n "$COMPOSE_NET" && "$a" == --net=* ]]; then
    i=$((i + 1))
    continue
  fi
  # Drop Canvas/image --user; we inject OH_HOST_UID:OH_HOST_GID.
  if [[ "$a" == "-u" || "$a" == "--user" ]]; then
    i=$((i + 2))
    continue
  fi
  if [[ "$a" == -u* || "$a" == --user=* ]]; then
    i=$((i + 1))
    continue
  fi
  # Drop Canvas --workdir / -w; we set --workdir /workspace/<slug>.
  if [[ "$a" == "-w" || "$a" == "--workdir" ]]; then
    i=$((i + 2))
    continue
  fi
  if [[ "$a" == -w* || "$a" == --workdir=* ]]; then
    i=$((i + 1))
    continue
  fi
  # Canvas often launches with OH_ENABLE_BROWSER=0 (Settings → Runtime
  # container_browser off, or per-conversation option). Strip it; we force 1
  # below so BrowserToolSet registers when Chrome is in the image.
  if [[ "$a" == "-e" || "$a" == "--env" ]]; then
    next=$((i + 1))
    if [[ $next -le $# ]]; then
      case "${!next}" in
        OH_ENABLE_BROWSER | OH_ENABLE_BROWSER=*)
          i=$((i + 2))
          continue
          ;;
      esac
    fi
  fi
  if [[ "$a" == -eOH_ENABLE_BROWSER=* || "$a" == --env=OH_ENABLE_BROWSER=* ]]; then
    i=$((i + 1))
    continue
  fi
  # Insert mounts / network / user immediately before the conversation image.
  if [[ "$injected" -eq 0 && "$a" == *"$IMAGE_RE"* && "$a" != -* ]]; then
    printf '[docker-wrapper] --user %s:%s\n' "$HOST_UID" "$HOST_GID" >&2
    out+=(--user "${HOST_UID}:${HOST_GID}")
    if [[ -n "$REPO_HOST" ]]; then
      printf '[docker-wrapper] /workspace/%s <- %s\n' "$REPO_SLUG" "$REPO_HOST" >&2
      printf '[docker-wrapper] /workspaces/%s <- %s\n' "$REPO_SLUG" "$REPO_HOST" >&2
      out+=(
        -v "${REPO_HOST}:/workspace/${REPO_SLUG}"
        -v "${REPO_HOST}:/workspaces/${REPO_SLUG}"
        --workdir "/workspace/${REPO_SLUG}"
        -e "OH_PROJECT_SLUG=${REPO_SLUG}"
        -e "AGENT_WORKSPACE=/workspace/${REPO_SLUG}"
        -e "OH_WORKDIR_PROXY=1"
        -e "OH_HOST_UID=${HOST_UID}"
        -e "OH_HOST_GID=${HOST_GID}"
        -e "GIT_AUTHOR_NAME=${GIT_AUTHOR_NAME:-OpenHands Agent}"
        -e "GIT_AUTHOR_EMAIL=${GIT_AUTHOR_EMAIL:-openhands@local}"
        -e "GIT_COMMITTER_NAME=${GIT_COMMITTER_NAME:-${GIT_AUTHOR_NAME:-OpenHands Agent}}"
        -e "GIT_COMMITTER_EMAIL=${GIT_COMMITTER_EMAIL:-${GIT_AUTHOR_EMAIL:-openhands@local}}"
      )
    fi
    if [[ -n "$CACHE_HOST" ]]; then
      # Host path or named volume (e.g. 1c-agent_toolchain_cache).
      if [[ "$CACHE_HOST" == /* ]]; then
        mkdir -p "$CACHE_HOST" 2>/dev/null || true
      fi
      printf '[docker-wrapper] toolchain cache <- %s\n' "$CACHE_HOST" >&2
      # Outside Canvas persistence — avoids root-owned .cache under runtime-data.
      out+=(-v "${CACHE_HOST}:/var/1c-agent/cache/1c-dev")
    fi
    if [[ -n "$SHARE_HOST" ]]; then
      if [[ "$SHARE_HOST" == /* ]]; then
        mkdir -p "$SHARE_HOST" 2>/dev/null || true
      fi
      printf '[docker-wrapper] tools share <- %s\n' "$SHARE_HOST" >&2
      out+=(-v "${SHARE_HOST}:/var/1c-agent/share/1c-dev")
    fi
    if [[ -n "$COMPOSE_NET" ]]; then
      printf '[docker-wrapper] network <- %s\n' "$COMPOSE_NET" >&2
      out+=(--network "$COMPOSE_NET")
    fi
    # Sibling MCP live in compose. NO_PROXY: Settings 127.0.0.1 + compose DNS.
    _no_proxy="${NO_PROXY:-localhost,127.0.0.1,::1,.local,host.docker.internal,bsl-ls,v8std-mcp,v8std,v8std-site,mcp,mcp-atlassian,bsl-search,search-api,elasticsearch}"
    # Runtime proxy from Canvas/compose (.env) — not from image bake.
    _http_proxy="${HTTP_PROXY:-${http_proxy:-}}"
    _https_proxy="${HTTPS_PROXY:-${https_proxy:-${_http_proxy}}}"
    # DISPLAY for 1cv8 DESIGNER /CheckModules (Xvfb started by conversation entrypoint).
    _display="${DISPLAY:-:99}"
    # ibsrv: Docker default RLIMIT_MEMLOCK≈8MiB → mlock core; pids.max=512 + many
    # CPUs → thread-pool exhaust → std::terminate. Raise both; 1c-dev also pins
    # affinity when pids headroom is tight.
    # Chromium (BrowserToolSet): default 64MiB /dev/shm is too small → shm-size.
    # x11vnc listens on :5900 inside; publish with host port 0 so dockerd
    # assigns an ephemeral localhost port (see: docker port <ctr> 5900).
    # HOME/XDG outside image 10001 home and outside Canvas persistence bind.
    printf '[docker-wrapper] ulimit memlock=-1 pids-limit=4096 shm-size=1g -p 127.0.0.1::5900\n' >&2
    out+=(
      --ulimit "memlock=-1"
      --pids-limit "4096"
      --shm-size "1g"
      -p "127.0.0.1::5900"
      -e "HOME=/tmp/oh-home"
      -e "XDG_CACHE_HOME=/var/1c-agent/cache"
      -e "XDG_DATA_HOME=/var/1c-agent/share"
      -e "XDG_STATE_HOME=/tmp/oh-home/.local/state"
      -e "OH_ENABLE_BROWSER=1"
      -e "ONEC_TOOLCHAIN_BAKE=${ONEC_TOOLCHAIN_BAKE:-/opt/1c-dev-cache/1c-dev}"
      -e "DISPLAY=${_display}"
      -e "CHROME_BIN=${CHROME_BIN:-/usr/bin/chromium}"
      -e "PUPPETEER_EXECUTABLE_PATH=${PUPPETEER_EXECUTABLE_PATH:-/usr/bin/chromium}"
      -e "CHROMIUM_FLAGS=${CHROMIUM_FLAGS:---no-sandbox --disable-setuid-sandbox --disable-dev-shm-usage --disable-gpu}"
      -e "MCP_LOCAL_FORWARD=${MCP_LOCAL_FORWARD:-1}"
      -e "BSLLS_MCP_PORT=${BSLLS_MCP_PORT:-18767}"
      -e "V8STD_MCP_PORT=${V8STD_MCP_PORT:-18766}"
      -e "MCP_ATLASSIAN_PORT=${MCP_ATLASSIAN_PORT:-18768}"
      -e "BSL_SEARCH_MCP_PORT=${BSL_SEARCH_MCP_PORT:-18769}"
      -e "NO_PROXY=${_no_proxy}"
      -e "no_proxy=${_no_proxy}"
    )
    if [[ -n "${_http_proxy}" ]]; then
      printf '[docker-wrapper] HTTP_PROXY=%s\n' "${_http_proxy}" >&2
      out+=(
        -e "HTTP_PROXY=${_http_proxy}"
        -e "http_proxy=${_http_proxy}"
        -e "HTTPS_PROXY=${_https_proxy}"
        -e "https_proxy=${_https_proxy}"
      )
    fi
    # Canvas does not forward these. Runtime .env must reach conversation:
    # VNC auth and HASP without image rebuild. Empty values stay unset so
    # VNC keeps -nopw and HASP can fall back to the image bake.
    if [[ -n "${VNC_PASSWORD:-}" ]]; then
      printf '[docker-wrapper] VNC_PASSWORD forwarded\n' >&2
      out+=(-e "VNC_PASSWORD=${VNC_PASSWORD}")
    fi
    if [[ -n "${HASP_SERVER_ADDR:-}" ]]; then
      printf '[docker-wrapper] HASP_SERVER_ADDR forwarded\n' >&2
      out+=(-e "HASP_SERVER_ADDR=${HASP_SERVER_ADDR}")
    fi
    # Host entrypoint / scripts override (MCP forwarders etc.). Paths are
    # resolved by *host* dockerd via the socket — absolute on the host.
    if [[ -n "${OH_INJECT_OH_ENTRYPOINT:-}" ]]; then
      printf '[docker-wrapper] entrypoint <- %s\n' "$OH_INJECT_OH_ENTRYPOINT" >&2
      out+=(-v "${OH_INJECT_OH_ENTRYPOINT}:/usr/local/bin/agent-entrypoint-oh.sh:ro")
    fi
    if [[ -n "${OH_INJECT_OH_SCRIPTS:-}" ]]; then
      printf '[docker-wrapper] scripts <- %s\n' "$OH_INJECT_OH_SCRIPTS" >&2
      out+=(-v "${OH_INJECT_OH_SCRIPTS}:/opt/1c-agent/scripts:ro")
    fi
    injected=1
  fi
  out+=("$a")
  i=$((i + 1))
done

exec "$REAL_DOCKER" "${out[@]}"
