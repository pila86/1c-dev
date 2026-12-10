#!/usr/bin/env bash
# Stdio MCP entry for OpenHands: project lives at /workspace/<slug>, not /workspace.
# OH spawns MCP with a stripped env and cwd=/workspace — discover the checkout.
set -euo pipefail

pick_project() {
  local d
  if [[ -n "${OH_PROJECT_SLUG:-}" && -d "/workspace/${OH_PROJECT_SLUG}" ]]; then
    printf '%s\n' "/workspace/${OH_PROJECT_SLUG}"
    return 0
  fi
  for d in /workspace/*/; do
    [[ -d "$d" ]] || continue
    if [[ -f "${d}.1c-dev/project.yaml" || -d "${d}.git" ]]; then
      printf '%s\n' "${d%/}"
      return 0
    fi
  done
  printf '%s\n' /workspace
}

cd "$(pick_project)"
exec 1c-dev mcp "$@"
