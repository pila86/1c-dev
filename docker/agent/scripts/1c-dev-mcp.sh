#!/usr/bin/env bash
# Stdio MCP entry for OpenHands: project lives at /workspace/<slug>.
# Conversation working_dir / process cwd should already be that path
# (oh-workdir-proxy + docker --workdir). Still discover if OH strips cwd.
set -euo pipefail

is_project_dir() {
  local d="${1%/}"
  # .git may be a file (git worktree) or a directory (normal checkout).
  [[ -f "${d}/.1c-dev/project.yaml" || -e "${d}/.git" ]]
}

pick_project() {
  local d
  # 1) Already in the project (preferred — matches conversation working_dir).
  if is_project_dir "$PWD"; then
    printf '%s\n' "$PWD"
    return 0
  fi
  # 2) AGENT_WORKSPACE from conversation container env (may be stripped).
  if [[ -n "${AGENT_WORKSPACE:-}" && -d "${AGENT_WORKSPACE}" ]] \
    && is_project_dir "${AGENT_WORKSPACE}"; then
    printf '%s\n' "${AGENT_WORKSPACE%/}"
    return 0
  fi
  # 3) Explicit slug from docker-wrapper.
  if [[ -n "${OH_PROJECT_SLUG:-}" && -d "/workspace/${OH_PROJECT_SLUG}" ]] \
    && is_project_dir "/workspace/${OH_PROJECT_SLUG}"; then
    printf '%s\n' "/workspace/${OH_PROJECT_SLUG}"
    return 0
  fi
  # 4) Scan nested checkouts under OH Files root.
  for d in /workspace/*/; do
    [[ -d "$d" ]] || continue
    if is_project_dir "$d"; then
      printf '%s\n' "${d%/}"
      return 0
    fi
  done
  printf '%s\n' "${PWD:-/workspace}"
}

cd "$(pick_project)"
exec 1c-dev mcp "$@"
