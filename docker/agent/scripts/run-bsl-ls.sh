#!/usr/bin/env sh
# Shared BSL LS MCP for the agent compose stack (sibling of Canvas).
# Listens on 0.0.0.0 so conversation containers resolve http://bsl-ls:18767/mcp.
set -eu

PORT="${BSLLS_MCP_PORT:-18767}"
JAR="${BSLLS_JAR:-/opt/bsl-ls/bsl-language-server.jar}"
URL="${BSLLS_DOWNLOAD_URL:-https://github.com/1c-syntax/bsl-language-server/releases/download/v1.1.0-rc.9/bsl-language-server-1.1.0-rc.9-exec.jar}"
# Pin matches catalog/bsl-ls/tool.yaml (1.1.0-rc.9).
SHA256="${BSLLS_SHA256:-9d93da9964cc2e17eb1c790512666e1684ba12a396f1aac6b7fc3ec7ec25f227}"
TMP="${JAR}.download"

log() { printf '[bsl-ls] %s\n' "$*" >&2; }

die() {
  log "ERROR: $*"
  exit 1
}

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    die "need sha256sum or shasum to verify $1"
  fi
}

normalize_sha256() {
  printf '%s' "$1" | tr 'A-F' 'a-f'
}

jar_checksum_ok() {
  got="$(normalize_sha256 "$(sha256_file "$1")")"
  want="$(normalize_sha256 "$SHA256")"
  [ -n "$want" ] && [ "$got" = "$want" ]
}

cleanup_tmp() {
  rm -f "$TMP"
}

download_jar() {
  cleanup_tmp
  if command -v curl >/dev/null 2>&1; then
    if ! curl -fsSL -o "$TMP" "$URL"; then
      cleanup_tmp
      die "download failed: $URL"
    fi
  elif command -v wget >/dev/null 2>&1; then
    if ! wget -q -O "$TMP" "$URL"; then
      cleanup_tmp
      die "download failed: $URL"
    fi
  else
    die "need curl or wget to download $URL"
  fi

  if [ ! -s "$TMP" ]; then
    cleanup_tmp
    die "downloaded jar is empty: $URL"
  fi
  if ! jar_checksum_ok "$TMP"; then
    got="$(normalize_sha256 "$(sha256_file "$TMP")")"
    cleanup_tmp
    die "sha256 mismatch for downloaded jar: expected $(normalize_sha256 "$SHA256"), got $got"
  fi
  mv "$TMP" "$JAR"
}

[ -n "$SHA256" ] || die "BSLLS_SHA256 is empty"

mkdir -p "$(dirname "$JAR")"
if [ -f "$JAR" ] && [ -s "$JAR" ] && jar_checksum_ok "$JAR"; then
  :
else
  if [ -e "$JAR" ]; then
    log "existing jar missing, empty, or checksum mismatch; re-downloading"
    rm -f "$JAR"
  fi
  log "downloading jar → $JAR"
  download_jar
fi

log "starting on 0.0.0.0:${PORT} ($JAR)"
# server.address=0.0.0.0 — reachable from other containers on the compose network.
exec java -jar "$JAR" mcp \
  --protocol streamable \
  --server.port="${PORT}" \
  --server.address=0.0.0.0
