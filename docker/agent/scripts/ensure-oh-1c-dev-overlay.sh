#!/usr/bin/env bash
# Ensure per-conversation .1c-dev overlay under OH_WORKSPACES_ROOT/.oh-runtime.
#
# Layout:
#   $root/.oh-runtime/<slug>/<conv_id>/  → mounted at /workspace/.1c-dev
#
# On first create: seed project.yaml / tools.yaml from checkout .1c-dev (if any).
# Never copies runtime/, publish/, debug/, test/, export/.
#
# Stdout: absolute host path of the overlay directory.
# Usage:
#   ensure-oh-1c-dev-overlay.sh --root DIR --slug SLUG --conv-id HEX --repo DIR
set -euo pipefail

ROOT=""
SLUG=""
CONV_ID=""
REPO=""
AGENT_UID="${OH_WORKSPACE_UID:-10001}"
HOST_UID="${OH_HOST_UID:-}"

log() { printf '[ensure-oh-1c-dev-overlay] %s\n' "$*" >&2; }

usage() {
  printf 'usage: %s --root DIR --slug SLUG --conv-id HEX --repo DIR\n' "$0" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --root)
      ROOT="${2:-}"
      shift 2
      ;;
    --slug)
      SLUG="${2:-}"
      shift 2
      ;;
    --conv-id)
      CONV_ID="${2:-}"
      shift 2
      ;;
    --repo)
      REPO="${2:-}"
      shift 2
      ;;
    -h | --help)
      usage
      ;;
    *)
      log "ERROR: unknown arg: $1"
      usage
      ;;
  esac
done

ROOT="${ROOT%/}"
REPO="${REPO%/}"
CONV_ID="${CONV_ID//-/}"
CONV_ID="$(printf '%s' "$CONV_ID" | tr 'A-F' 'a-f')"

if [[ -z "$ROOT" || -z "$SLUG" || -z "$CONV_ID" || -z "$REPO" ]]; then
  log "ERROR: --root, --slug, --conv-id, --repo are required"
  usage
fi
if [[ ! "$CONV_ID" =~ ^[0-9a-f]{32}$ ]]; then
  log "ERROR: --conv-id must be 32 hex chars (got: $CONV_ID)"
  exit 1
fi
if [[ ! -d "$ROOT" ]]; then
  log "ERROR: workspaces root is not a directory: $ROOT"
  exit 1
fi
if [[ ! -d "$REPO" ]]; then
  log "ERROR: repo is not a directory: $REPO"
  exit 1
fi
# Slug is a single path segment (agent profile name).
case "$SLUG" in
  "" | *[!a-zA-Z0-9._-]* | .* | */*)
    log "ERROR: invalid slug: $SLUG"
    exit 1
    ;;
esac

OVERLAY="${ROOT}/.oh-runtime/${SLUG}/${CONV_ID}"
created=0
if [[ ! -d "$OVERLAY" ]]; then
  mkdir -p "$OVERLAY"
  created=1
  log "created $OVERLAY"
fi

# Empty = no entries (including hidden). Seed only once.
is_empty() {
  local d="$1"
  [[ -z "$(find "$d" -mindepth 1 -maxdepth 1 2>/dev/null | head -n 1)" ]]
}

if is_empty "$OVERLAY"; then
  src="${REPO}/.1c-dev"
  if [[ -d "$src" ]]; then
    for name in project.yaml tools.yaml; do
      if [[ -f "${src}/${name}" ]]; then
        cp -a "${src}/${name}" "${OVERLAY}/${name}"
        log "seeded ${name}"
      fi
    done
  else
    log "no checkout .1c-dev at $src — empty overlay"
  fi
elif [[ "$created" -eq 0 ]]; then
  log "reuse existing overlay $OVERLAY"
fi

apply_acl() {
  local target="$1"
  if ! command -v setfacl >/dev/null 2>&1; then
    log "WARN: setfacl not found — skip ACL on $target"
    return 0
  fi
  setfacl -R -m "u:${AGENT_UID}:rwX" "$target" 2>/dev/null || true
  setfacl -R -d -m "u:${AGENT_UID}:rwX" "$target" 2>/dev/null || true
  if [[ -n "$HOST_UID" ]]; then
    setfacl -R -m "u:${HOST_UID}:rwX" "$target" 2>/dev/null || true
    setfacl -R -d -m "u:${HOST_UID}:rwX" "$target" 2>/dev/null || true
  fi
}

# ACL on .oh-runtime root (default inherit) + this overlay.
mkdir -p "${ROOT}/.oh-runtime"
apply_acl "${ROOT}/.oh-runtime"
apply_acl "$OVERLAY"

printf '%s\n' "$OVERLAY"
