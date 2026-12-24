#!/usr/bin/env bash
# Build md-reader jar into the local 1c-dev tools cache (ADR-012).
# Requires: JDK 25+ (единый toolchain; MDClasses 0.20.0).
# Uses tools/md-reader/gradlew (Gradle 9.1+).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${ROOT}/tools/md-reader"
VERSION="0.1.0"
PIN="mdclasses-0.20.0"

if [[ -n "${XDG_CACHE_HOME:-}" ]]; then
  CACHE_DIR="${XDG_CACHE_HOME}/1c-dev/tools"
else
  CACHE_DIR="${HOME}/.cache/1c-dev/tools"
fi
PINNED_JAR="${CACHE_DIR}/md-reader-${PIN}.jar"
STABLE_JAR="${CACHE_DIR}/md-reader.jar"

pick_java() {
  local candidates=()
  if [[ -n "${JAVA_HOME:-}" ]]; then
    candidates+=("${JAVA_HOME}/bin/java")
  fi
  if command -v java >/dev/null 2>&1; then
    candidates+=("$(command -v java)")
  fi
  # Common Linux JDK 25 installs when PATH still points at older java
  for home in \
    /usr/lib/jvm/java-25-openjdk-amd64 \
    /usr/lib/jvm/java-1.25.0-openjdk-amd64 \
    /usr/lib/jvm/temurin-25-jdk-amd64 \
    /usr/lib/jvm/zulu-25*
  do
    if [[ -x "${home}/bin/java" ]]; then
      candidates+=("${home}/bin/java")
    fi
  done

  local bin major
  for bin in "${candidates[@]}"; do
    [[ -x "${bin}" ]] || continue
    major="$("${bin}" -version 2>&1 | sed -n 's/.*version "\([0-9]*\).*/\1/p' | head -1)"
    [[ -n "${major}" ]] || continue
    if [[ "${major}" -ge 25 ]]; then
      echo "${bin}"
      return 0
    fi
  done
  return 1
}

JAVA_BIN="$(pick_java || true)"
if [[ -z "${JAVA_BIN}" ]]; then
  echo "ERROR: Java 25+ required for md-reader / MDClasses (set JAVA_HOME or install JDK 25)" >&2
  exit 1
fi
export JAVA_HOME="$(cd "$(dirname "${JAVA_BIN}")/.." && pwd)"

mkdir -p "${CACHE_DIR}"

need_rebuild=1
if [[ "${FORCE:-}" != "1" && -f "${PINNED_JAR}" && -f "${SRC}/src/main/java/dev/onec/mdreader/Main.java" ]]; then
  # Skip Gradle when pin is newer than Main.java (FORCE=1 to rebuild always).
  if [[ ! "${SRC}/src/main/java/dev/onec/mdreader/Main.java" -nt "${PINNED_JAR}" ]]; then
    need_rebuild=0
  fi
fi

if [[ "${need_rebuild}" -eq 0 ]]; then
  cp -f "${PINNED_JAR}" "${STABLE_JAR}"
  echo "md-reader already built: ${STABLE_JAR}"
  exit 0
fi

if [[ ! -f "${SRC}/gradlew" ]]; then
  echo "ERROR: gradlew not found in ${SRC}" >&2
  exit 1
fi

echo "Building md-reader (${PIN}) with Java ${JAVA_HOME}..."
(
  cd "${SRC}"
  chmod +x ./gradlew
  ./gradlew fatJar --no-daemon -q
)

BUILT="${SRC}/build/libs/md-reader.jar"
if [[ ! -f "${BUILT}" ]]; then
  echo "ERROR: built jar not found at ${BUILT}" >&2
  exit 1
fi

cp -f "${BUILT}" "${PINNED_JAR}"
cp -f "${PINNED_JAR}" "${STABLE_JAR}"
echo "Installed: ${STABLE_JAR}"
