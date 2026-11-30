#!/usr/bin/env bash
# Bidirectional POSIX ACL on host checkouts:
#   - conversation uid 10001 (openhands) can write developer-owned trees
#   - OH_HOST_UID can read/write files the agent creates (still owned by 10001)
# Optionally restores OH_HOST_UID ownership first (fixes dubious ownership / nobody).
#
# Normally openhands-init does the same on every `compose up`.
# Use this script to refresh without restarting the stack (e.g. after a new clone).
#
# Usage:
#   ./grant-workspace-acl.sh                  # projects + .oh-runtime under OH_WORKSPACES_ROOT
#   ./grant-workspace-acl.sh /path/to/one     # single checkout or overlay tree
set -euo pipefail
AGENT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$AGENT_DIR/.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

uid="${OH_WORKSPACE_UID:-10001}"
host_uid="${OH_HOST_UID:-}"
host_gid="${OH_HOST_GID:-${OH_HOST_UID:-}}"
workspaces_root="${OH_WORKSPACES_ROOT:-}"
allowlist="${OH_PROJECT_SLUGS:-}"

if ! command -v setfacl >/dev/null 2>&1; then
  echo "setfacl not found — install acl package" >&2
  exit 1
fi

grant_one() {
  local target="$1"
  if [[ ! -d "$target" ]]; then
    echo "[acl] skip missing dir: $target" >&2
    return 0
  fi
  if [[ -n "$host_uid" ]]; then
    echo "[acl] restore owner ${host_uid}:${host_gid} on $target"
    if [[ "$(id -u)" -eq 0 ]]; then
      chown -R "${host_uid}:${host_gid}" "$target" || true
    elif command -v docker >/dev/null 2>&1; then
      # Prefer docker-as-root over interactive sudo (works in non-TTY agent shells).
      docker run --rm -v "$target:/workspace" alpine:3.20 \
        chown -R "${host_uid}:${host_gid}" /workspace || true
    elif command -v sudo >/dev/null 2>&1; then
      sudo chown -R "${host_uid}:${host_gid}" "$target" || true
    else
      echo "[acl] WARN: cannot restore owner (need root, docker, or sudo)" >&2
    fi
  fi
  echo "[acl] grant u:${uid}:rwX (default+access) on $target"
  # Some trees have root-owned / immutable bits — best-effort.
  setfacl -R -m "u:${uid}:rwX" "$target" || true
  setfacl -R -d -m "u:${uid}:rwX" "$target" || true
  if [[ -n "$host_uid" ]]; then
    echo "[acl] grant u:${host_uid}:rwX (default+access) on $target"
    setfacl -R -m "u:${host_uid}:rwX" "$target" || true
    setfacl -R -d -m "u:${host_uid}:rwX" "$target" || true
  fi
  docker run --rm --user "${uid}:${uid}" -v "$target:/workspace" alpine:3.20 \
    sh -c 'touch /workspace/.oh-acl-ok && rm /workspace/.oh-acl-ok && echo OK'
  if [[ -n "$host_uid" ]]; then
    docker run --rm --user "${host_uid}:${host_gid}" -v "$target:/workspace" alpine:3.20 \
      sh -c 'touch /workspace/.oh-host-acl-ok && rm /workspace/.oh-host-acl-ok && echo OK'
  fi
}

if [[ $# -ge 1 ]]; then
  grant_one "$1"
  echo "[acl] done — commits as uid ${uid} should work; push remains your choice on the host"
  exit 0
fi

if [[ -z "$workspaces_root" || ! -d "$workspaces_root" ]]; then
  echo "usage: $0 [/path/to/checkout]" >&2
  echo "  or set OH_WORKSPACES_ROOT (and optional OH_PROJECT_SLUGS) in .env" >&2
  exit 1
fi

mapfile -t dirs < <(
  if [[ -n "$allowlist" ]]; then
    IFS=',' read -r -a slugs <<< "$allowlist"
    for s in "${slugs[@]}"; do
      s="${s// /}"
      [[ -n "$s" ]] || continue
      printf '%s\n' "$workspaces_root/$s"
    done
  else
    find "$workspaces_root" -mindepth 1 -maxdepth 1 -type d ! -name '.*' | sort
  fi
)

if [[ ${#dirs[@]} -eq 0 ]]; then
  echo "[acl] no project dirs under $workspaces_root" >&2
  exit 1
fi

for d in "${dirs[@]}"; do
  grant_one "$d"
done

# Per-conversation .1c-dev overlays (created by docker-wrapper / ensure script).
runtime_root="${workspaces_root}/.oh-runtime"
mkdir -p "$runtime_root"
grant_one "$runtime_root"

echo "[acl] done — commits as uid ${uid} should work; push remains your choice on the host"
