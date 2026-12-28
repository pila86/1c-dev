"""OpenCode helpers must init an isolated workspace, not the tool repo."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.helpers_opencode import (
    REPO_ROOT,
    new_run_dir,
    onec_dev_bin,
    prepare_workspace,
)


def test_prepare_workspace_isolated_from_tool_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """init + MCP config stay in a temp workspace outside the repository."""
    monkeypatch.setenv("LLM_MODEL", "opencode/dummy")
    repo_manifest = REPO_ROOT / ".1c-dev" / "project.yaml"
    repo_agents = REPO_ROOT / "AGENTS.md"
    repo_had_manifest = repo_manifest.is_file()
    repo_had_agents = repo_agents.is_file()
    repo_gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")

    run_dir = new_run_dir("workspace-isolation")
    try:
        assert not run_dir.resolve().is_relative_to(REPO_ROOT.resolve())

        workspace = prepare_workspace(
            run_dir,
            prompt="isolation smoke",
            steps=1,
        )
        manifest = workspace / ".1c-dev" / "project.yaml"
        assert manifest.is_file(), manifest
        cfg = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
        command = cfg["mcp"]["1c-dev"]["command"]
        assert command == [onec_dev_bin(), "mcp"]
        assert "poetry" not in command
        assert "-C" not in command

        if not repo_had_manifest:
            assert not repo_manifest.is_file()
        if not repo_had_agents:
            assert not repo_agents.is_file()
        assert (REPO_ROOT / ".gitignore").read_text(encoding="utf-8") == repo_gitignore
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
