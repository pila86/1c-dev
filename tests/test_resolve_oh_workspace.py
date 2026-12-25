"""Tests for docker/agent OH workspace resolver."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "docker"
    / "agent"
    / "scripts"
    / "resolve-oh-workspace.py"
)


def _load_resolver():
    spec = importlib.util.spec_from_file_location("resolve_oh_workspace", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    module = _load_resolver()
    root = tmp_path / "workspaces"
    (root / "erp").mkdir(parents=True)
    (root / "zup").mkdir()
    monkeypatch.setenv("OH_WORKSPACES_ROOT", str(root))
    monkeypatch.setenv("OH_DEFAULT_PROJECT", "erp")
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module, root


def test_default_profile_uses_default_project(resolver, monkeypatch, capsys) -> None:
    module, root = resolver
    monkeypatch.setattr(module, "profile_name_by_id", lambda *_args: "default")
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--profile-id", "prof-default"],
    )
    assert module.main() == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == str((root / "erp").resolve())


def test_named_profile_uses_matching_slug(resolver, monkeypatch, capsys) -> None:
    module, root = resolver
    monkeypatch.setattr(module, "profile_name_by_id", lambda *_args: "zup")
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--profile-id", "prof-zup"],
    )
    assert module.main() == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == str((root / "zup").resolve())


def test_missing_profile_id_fails_closed(resolver, monkeypatch, capsys) -> None:
    module, _root = resolver
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--conversation-id", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
    )
    monkeypatch.setattr(module, "conversation_profile_id", lambda *_args: None)
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refuse OH_DEFAULT_PROJECT fallback" in captured.err


def test_unresolved_profile_name_fails_closed(resolver, monkeypatch, capsys) -> None:
    module, _root = resolver
    monkeypatch.setattr(module, "profile_name_by_id", lambda *_args: None)
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--profile-id", "prof-missing"],
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot resolve agent profile name" in captured.err


def test_unsafe_profile_slug_is_rejected(resolver, monkeypatch, capsys) -> None:
    module, _root = resolver
    monkeypatch.setattr(module, "profile_name_by_id", lambda *_args: "../outside")
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--profile-id", "prof-escape"],
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "escapes OH_WORKSPACES_ROOT" in captured.err


def test_symlink_escape_is_rejected(
    resolver, monkeypatch, tmp_path: Path, capsys
) -> None:
    module, root = resolver
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "evil").symlink_to(outside)
    monkeypatch.setattr(module, "profile_name_by_id", lambda *_args: "evil")
    monkeypatch.setattr(
        "sys.argv",
        ["resolve-oh-workspace.py", "--profile-id", "prof-evil"],
    )
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "escapes OH_WORKSPACES_ROOT" in captured.err
