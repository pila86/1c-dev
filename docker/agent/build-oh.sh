#!/usr/bin/env bash
# Build 1c-agent-base (if needed) and 1c-agent-oh.
#
# Build-time proxy only (apt/pip/curl during docker build). Does NOT bake into
# the image ENV. Runtime proxy for conversations comes from compose .env via
# docker-wrapper.
#
# Priority: CLI > env already exported > docker/agent/.env > proxy.env
#   ./build-oh.sh --proxy http://host:8118
#   ./build-oh.sh --http-proxy URL --https-proxy URL --no-proxy 'localhost,.corp'
#   ./build-oh.sh --direct          # build without HTTP(S)_PROXY (PyPI/apt direct)
#   HTTP_PROXY=... ./build-oh.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

usage() {
  cat <<'EOF'
Build 1c-agent-base (if needed) and 1c-agent-oh.

Build-time proxy (apt/pip only; NOT written into image ENV):
  ./build-oh.sh --proxy http://host:8118
  ./build-oh.sh --proxy host:8118          # схема http:// добавится сама
  ./build-oh.sh --http-proxy URL --https-proxy URL --no-proxy 'localhost,.corp'
  ./build-oh.sh --direct          # без HTTP(S)_PROXY (PyPI/apt напрямую)
  HTTP_PROXY=... ./build-oh.sh

Runtime proxy for chats: HTTP_PROXY in docker/agent/.env (compose → docker-wrapper).

Other:
  SKIP_BASE=1 ./build-oh.sh       # только OH-слой
  ENV_FILE=path ./build-oh.sh
EOF
  exit "${1:-0}"
}

CLI_HTTP_PROXY=""
CLI_HTTPS_PROXY=""
CLI_NO_PROXY=""
DIRECT_PROXY=0
HAVE_CLI_HTTP=0
HAVE_CLI_HTTPS=0
HAVE_CLI_NO=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage 0 ;;
    --direct|--no-build-proxy)
      DIRECT_PROXY=1
      shift
      ;;
    --proxy)
      [[ $# -ge 2 ]] || { echo "ERROR: $1 needs a value" >&2; usage 1; }
      CLI_HTTP_PROXY="$2"
      CLI_HTTPS_PROXY="$2"
      HAVE_CLI_HTTP=1
      HAVE_CLI_HTTPS=1
      shift 2
      ;;
    --http-proxy)
      [[ $# -ge 2 ]] || { echo "ERROR: $1 needs a value" >&2; usage 1; }
      CLI_HTTP_PROXY="$2"
      HAVE_CLI_HTTP=1
      shift 2
      ;;
    --https-proxy)
      [[ $# -ge 2 ]] || { echo "ERROR: $1 needs a value" >&2; usage 1; }
      CLI_HTTPS_PROXY="$2"
      HAVE_CLI_HTTPS=1
      shift 2
      ;;
    --no-proxy)
      [[ $# -ge 2 ]] || { echo "ERROR: $1 needs a value" >&2; usage 1; }
      CLI_NO_PROXY="$2"
      HAVE_CLI_NO=1
      shift 2
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      usage 1
      ;;
  esac
done

# Snapshot env values before sourcing files (so explicit export wins over .env).
ENV_HTTP_PROXY="${HTTP_PROXY:-}"
ENV_HTTPS_PROXY="${HTTPS_PROXY:-}"
ENV_NO_PROXY="${NO_PROXY:-}"

ENV_FILE="${ENV_FILE:-$ROOT/docker/agent/.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

# Optional companion file (same keys); used when .env only points at PROXY_ENV_FILE.
PROXY_ENV_FILE_PATH="${PROXY_ENV_FILE:-$ROOT/docker/agent/proxy.env}"
if [[ -n "${PROXY_ENV_FILE_PATH}" && -f "$PROXY_ENV_FILE_PATH" ]]; then
  # Resolve relative to docker/agent when path is not absolute.
  if [[ "$PROXY_ENV_FILE_PATH" != /* ]]; then
    PROXY_ENV_FILE_PATH="$ROOT/docker/agent/$PROXY_ENV_FILE_PATH"
  fi
  if [[ -f "$PROXY_ENV_FILE_PATH" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$PROXY_ENV_FILE_PATH"
    set +a
  fi
fi

# Restore pre-source exports (higher priority than files).
[[ -n "$ENV_HTTP_PROXY" ]] && HTTP_PROXY="$ENV_HTTP_PROXY"
[[ -n "$ENV_HTTPS_PROXY" ]] && HTTPS_PROXY="$ENV_HTTPS_PROXY"
[[ -n "$ENV_NO_PROXY" ]] && NO_PROXY="$ENV_NO_PROXY"

# CLI overrides everything.
if [[ "$HAVE_CLI_HTTP" -eq 1 ]]; then HTTP_PROXY="$CLI_HTTP_PROXY"; fi
if [[ "$HAVE_CLI_HTTPS" -eq 1 ]]; then HTTPS_PROXY="$CLI_HTTPS_PROXY"; fi
if [[ "$HAVE_CLI_NO" -eq 1 ]]; then NO_PROXY="$CLI_NO_PROXY"; fi

if [[ "$DIRECT_PROXY" -eq 1 ]]; then
  HTTP_PROXY=""
  HTTPS_PROXY=""
  # keep NO_PROXY harmless even when unused
  NO_PROXY="${NO_PROXY:-localhost,127.0.0.1,::1,.local,host.docker.internal}"
fi

# Default HTTPS to HTTP when only one side is set.
if [[ -n "${HTTP_PROXY:-}" && -z "${HTTPS_PROXY:-}" ]]; then
  HTTPS_PROXY="$HTTP_PROXY"
fi
if [[ -n "${HTTPS_PROXY:-}" && -z "${HTTP_PROXY:-}" ]]; then
  HTTP_PROXY="$HTTPS_PROXY"
fi

# apt/pip need a scheme. Accept host:port and rewrite to http://host:port.
normalize_proxy_url() {
  local u="${1:-}"
  [[ -z "$u" ]] && { printf '%s' ""; return 0; }
  case "$u" in
    http://*|https://*|socks5://*|socks5h://*|socks4://*) printf '%s' "$u" ;;
    *) printf 'http://%s' "$u" ;;
  esac
}
HTTP_PROXY="$(normalize_proxy_url "${HTTP_PROXY:-}")"
HTTPS_PROXY="$(normalize_proxy_url "${HTTPS_PROXY:-}")"

ONEC_VERSION="${ONEC_VERSION:-8.5.1.1529}"
EDT_VERSION="${EDT_VERSION:-2026.2.2}"
OH_AGENT_SERVER_VERSION="${OH_AGENT_SERVER_VERSION:-1.64.1}"
BASE_TAG="${BASE_IMAGE_TAG:-1c-agent-base:8.5.1-edt2026.2}"
OH_TAG="${OH_IMAGE_TAG:-1c-agent-oh:8.5.1-edt2026.2}"
DEFAULT_NO_PROXY="localhost,127.0.0.1,::1,.local,host.docker.internal"
NO_PROXY="${NO_PROXY:-$DEFAULT_NO_PROXY}"

# BuildKit also reads client env for predefined proxy ARGs — export explicitly
# so RUN steps (pip/apt) and --build-arg stay in sync; empty clears a bad proxy.
export HTTP_PROXY="${HTTP_PROXY:-}"
export HTTPS_PROXY="${HTTPS_PROXY:-}"
export NO_PROXY
export http_proxy="${HTTP_PROXY}"
export https_proxy="${HTTPS_PROXY}"
export no_proxy="${NO_PROXY}"

if [[ "${SKIP_BASE:-0}" != "1" ]]; then
  echo "==> Building $BASE_TAG (toolchain sync needs network/proxy)"
  if [[ -n "${HTTP_PROXY}" ]]; then
    echo "    HTTP_PROXY=${HTTP_PROXY}"
    echo "    HTTPS_PROXY=${HTTPS_PROXY}"
    echo "    NO_PROXY=${NO_PROXY}"
  else
    echo "    proxy: direct (no HTTP_PROXY; use --proxy URL or set in .env)"
  fi
  docker build \
    --build-arg ONEC_VERSION="$ONEC_VERSION" \
    --build-arg EDT_VERSION="$EDT_VERSION" \
    --build-arg HTTP_PROXY="${HTTP_PROXY}" \
    --build-arg HTTPS_PROXY="${HTTPS_PROXY}" \
    --build-arg http_proxy="${HTTP_PROXY}" \
    --build-arg https_proxy="${HTTPS_PROXY}" \
    --build-arg NO_PROXY="${NO_PROXY}" \
    --build-arg no_proxy="${NO_PROXY}" \
    -t "$BASE_TAG" \
    -f docker/agent/Dockerfile.base \
    .
fi

echo "==> Building $OH_TAG (agent-server $OH_AGENT_SERVER_VERSION)"
if [[ -n "${HTTP_PROXY}" ]]; then
  echo "    build-proxy=${HTTP_PROXY} (RUN only; not image ENV) HASP_SERVER_ADDR=${HASP_SERVER_ADDR:-<empty>}"
else
  echo "    build-proxy: direct  HASP_SERVER_ADDR=${HASP_SERVER_ADDR:-<empty>}"
fi
# Proxy build-args feed apt/curl in RUN only. Runtime proxy: compose → docker-wrapper.
# HASP may still be baked. Workspace is host bind-mount, not baked.
docker build \
  --build-arg BASE_IMAGE="$BASE_TAG" \
  --build-arg OH_AGENT_SERVER_VERSION="$OH_AGENT_SERVER_VERSION" \
  --build-arg HTTP_PROXY="${HTTP_PROXY}" \
  --build-arg HTTPS_PROXY="${HTTPS_PROXY}" \
  --build-arg http_proxy="${HTTP_PROXY}" \
  --build-arg https_proxy="${HTTPS_PROXY}" \
  --build-arg NO_PROXY="${NO_PROXY}" \
  --build-arg no_proxy="${NO_PROXY}" \
  --build-arg HASP_SERVER_ADDR="${HASP_SERVER_ADDR:-}" \
  -t "$OH_TAG" \
  -f docker/agent/Dockerfile.openhands \
  docker/agent

echo "OK: $OH_TAG"
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' \
  | grep -E "^(${BASE_TAG}|${OH_TAG}) " || true
echo "Next: ./docker/agent/oh up"
