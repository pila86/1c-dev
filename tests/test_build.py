"""Tests for ibcmd build (ADR-008)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from adapters.platform.discovery import DiscoveryResult, PlatformInfo, ToolInfo
from adapters.platform_ibcmd.client import IbcmdRunResult
from adapters.platform_ibcmd.constants import (
    CODE_IBCMD_FAILED,
    CODE_IBCMD_MISSING,
    CODE_PROJECT,
    CODE_SOURCE_MISSING,
    IB_MARKER,
)
from cli.main import app
from core.build import run_build
from core.exit_codes import BUILD_FAILURE, ENV_UNAVAILABLE, PROJECT_ERROR, SUCCESS
from tests.helpers_project import bootstrap_configuration_project

runner = CliRunner()
SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"


def _fake_discovery(*, ibcmd: Path | None) -> DiscoveryResult:
    return DiscoveryResult(
        platform=PlatformInfo(found=True, version="8.3.25.1560", path=Path("/opt/1cv8")),
        ibcmd=ToolInfo(found=ibcmd is not None, path=ibcmd),
        onecv8=ToolInfo(found=False, path=None),
        onecv8c=ToolInfo(found=False, path=None),
        ibsrv=ToolInfo(found=False, path=None),
        webinst=ToolInfo(found=False, path=None),
    )


def _ok_run(argv: list[str]) -> IbcmdRunResult:
    # Simulate create writing IB marker when create is invoked
    if "create" in argv:
        db_path = None
        for arg in argv:
            if arg.startswith("--db-path="):
                db_path = Path(arg.split("=", 1)[1])
        if db_path is not None:
            db_path.mkdir(parents=True, exist_ok=True)
            (db_path / IB_MARKER).write_bytes(b"")
    if "save" in argv:
        # last path-like arg after --db is the cf path? argv: ... --db /path.cf
        try:
            idx = argv.index("--db")
            cf = Path(argv[idx + 1])
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_bytes(b"CF")
        except (ValueError, IndexError):
            pass
    return IbcmdRunResult(returncode=0, stdout="ok", stderr="", argv=argv)


def _fail_run(argv: list[str]) -> IbcmdRunResult:
    return IbcmdRunResult(
        returncode=1,
        stdout="",
        stderr="simulated ibcmd failure",
        argv=argv,
    )


def test_run_build_no_project(tmp_path: Path) -> None:
    result = run_build(tmp_path, discover=lambda: _fake_discovery(ibcmd=Path("/fake/ibcmd")))
    assert result.status == "failed"
    assert any(d.get("code") == CODE_PROJECT for d in result.diagnostics)


def test_run_build_missing_ibcmd(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    result = run_build(target, discover=lambda: _fake_discovery(ibcmd=None))
    assert result.status == "failed"
    assert any(d.get("code") == CODE_IBCMD_MISSING for d in result.diagnostics)


def test_run_build_happy_mock(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("#!/bin/sh\n", encoding="utf-8")

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=_ok_run,
    )
    assert result.status == "ok"
    assert result.steps == ["create", "import", "apply"]
    assert (target / ".1c-dev" / "runtime" / "main" / IB_MARKER).is_file()
    payload = result.to_payload()
    assert payload["status"] == "ok"
    assert payload["runtimePath"] == ".1c-dev/runtime/main"
    assert "duration" in payload


def test_run_build_skips_create_when_ib_exists(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ib_dir = target / ".1c-dev" / "runtime" / "main"
    ib_dir.mkdir(parents=True, exist_ok=True)
    (ib_dir / IB_MARKER).write_bytes(b"")
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=_ok_run,
    )
    assert result.status == "ok"
    assert result.steps == ["import", "apply"]


def test_run_build_artifact_cf(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")

    result = run_build(
        target,
        artifact="cf",
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=_ok_run,
    )
    assert result.status == "ok"
    assert result.steps == ["create", "import", "apply", "save"]
    assert result.artifact == "build/out/configuration.cf"
    assert (target / "build" / "out" / "configuration.cf").is_file()


def test_run_build_ibcmd_failure(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=_fail_run,
    )
    assert result.status == "failed"
    assert any(d.get("code") == CODE_IBCMD_FAILED for d in result.diagnostics)
    assert any(d.get("source") == "platform" for d in result.diagnostics)


def test_run_build_invalid_artifact(tmp_path: Path) -> None:
    result = run_build(tmp_path, artifact="epf")
    assert result.status == "failed"
    assert any(d.get("code") == "1CB006" for d in result.diagnostics)


def test_build_payload_matches_schema(tmp_path: Path) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=_ok_run,
    )
    schema = json.loads((SCHEMAS / "build.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    # Resolve $ref to diagnostics locally
    diag = json.loads((SCHEMAS / "diagnostics.schema.json").read_text(encoding="utf-8"))
    schema["properties"]["diagnostics"]["items"] = diag
    Draft202012Validator(schema).validate(result.to_payload())


def test_cli_build_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")

    monkeypatch.chdir(target)

    def fake_discover() -> DiscoveryResult:
        return _fake_discovery(ibcmd=ibcmd)

    monkeypatch.setattr("core.build.run.discover_environment", fake_discover)
    monkeypatch.setattr("core.build.run.build_with_ibcmd", _fake_build_ok)

    result = runner.invoke(app, ["build", "--output", "json"])
    assert result.exit_code == SUCCESS
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    assert "import" in payload["steps"]


def _fake_build_ok(
    ibcmd: Path,
    *,
    db_path: Path,
    data_path: Path,
    source_dir: Path,
    cf_path: Path | None = None,
    primary_extension: str | None = None,
    primary_safe_mode: bool = False,
    extensions: list[tuple[Any, ...]] | None = None,
    run: Any = None,
) -> list[str]:
    del ibcmd, data_path, source_dir, primary_safe_mode, run
    db_path.mkdir(parents=True, exist_ok=True)
    (db_path / IB_MARKER).write_bytes(b"")
    if primary_extension:
        steps = [
            f"import:{primary_extension}",
            f"apply:{primary_extension}",
            f"safe-mode:{primary_extension}",
        ]
    else:
        steps = ["create", "import", "apply"]
    for item in extensions or []:
        name = item[0]
        steps.append(f"import:{name}")
        steps.append(f"apply:{name}")
        steps.append(f"safe-mode:{name}")
    if cf_path is not None:
        cf_path.parent.mkdir(parents=True, exist_ok=True)
        cf_path.write_bytes(b"CF")
        steps.append("save")
    return steps


def test_cli_build_missing_ibcmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    monkeypatch.chdir(target)
    monkeypatch.setattr(
        "core.build.run.discover_environment",
        lambda: _fake_discovery(ibcmd=None),
    )
    result = runner.invoke(app, ["build", "--output", "json"])
    assert result.exit_code == ENV_UNAVAILABLE
    payload = json.loads(result.stdout)
    assert payload["status"] == "failed"


def test_cli_build_failure_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    monkeypatch.chdir(target)
    monkeypatch.setattr(
        "core.build.run.discover_environment",
        lambda: _fake_discovery(ibcmd=ibcmd),
    )
    monkeypatch.setattr("core.build.run.build_with_ibcmd", _fake_build_fail)
    result = runner.invoke(app, ["build", "--output", "json"])
    assert result.exit_code == BUILD_FAILURE


def _fake_build_fail(*_args: Any, **_kwargs: Any) -> list[str]:
    from adapters.platform_ibcmd import IbcmdError
    from core.diagnostics import error

    raise IbcmdError(
        "boom",
        diagnostics=[error("boom", code=CODE_IBCMD_FAILED, source="platform")],
        step="import",
    )


def test_cli_build_no_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["build", "--output", "json"])
    assert result.exit_code == PROJECT_ERROR


@pytest.mark.integration
def test_integration_ibcmd_build(tmp_path: Path) -> None:
    """Real ibcmd build; skip if platform unavailable."""
    from adapters.platform import discover_environment

    discovery = discover_environment()
    if not discovery.ibcmd.found or discovery.ibcmd.path is None:
        pytest.skip("ibcmd не найден — integration build пропущен")

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"

    result = run_build(target)
    assert result.status == "ok", result.to_payload()
    assert "import" in result.steps
    assert "apply" in result.steps
    assert (target / ".1c-dev" / "runtime" / "main" / IB_MARKER).is_file()


def test_run_build_with_nested_extensions(tmp_path: Path) -> None:
    """Build loads configuration then nested extensions with --extension."""
    import yaml

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"

    # Add extension sources + manifest entry
    ext_dir = target / "src" / "cfe" / "custom"
    ext_dir.mkdir(parents=True)
    (ext_dir / "Configuration.xml").write_text(
        '<?xml version="1.0"?><MetaDataObject/>',
        encoding="utf-8",
    )
    manifest_path = target / ".1c-dev" / "project.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    data["configurations"][0]["extensions"] = [
        {
            "id": "custom",
            "name": "CustomExt",
            "purpose": "product",
            "source": {"format": "xml", "path": "src/cfe/custom"},
        }
    ]
    manifest_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    captured: list[list[str]] = []

    def run(argv: list[str]) -> IbcmdRunResult:
        captured.append(argv)
        return _ok_run(argv)

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=run,
    )
    assert result.status == "ok", result.to_payload()
    assert result.steps == [
        "create",
        "import",
        "apply",
        "import:CustomExt",
        "apply:CustomExt",
        "safe-mode:CustomExt",
    ]
    ext_imports = [
        a for a in captured if "import" in a and "--extension=CustomExt" in a
    ]
    assert len(ext_imports) == 1
    ext_applies = [
        a for a in captured if "apply" in a and "--extension=CustomExt" in a
    ]
    assert len(ext_applies) == 1
    updates = [
        a
        for a in captured
        if a[:3] == [str(ibcmd), "extension", "update"] and "--name=CustomExt" in a
    ]
    assert len(updates) == 1
    assert "--safe-mode=no" in updates[0]
    assert "--unsafe-action-protection=no" in updates[0]


def test_run_build_nested_extension_safe_mode_on(tmp_path: Path) -> None:
    """Manifest safeMode: true keeps platform protection after build."""
    import yaml

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"

    ext_dir = target / "src" / "cfe" / "locked"
    ext_dir.mkdir(parents=True)
    (ext_dir / "Configuration.xml").write_text(
        '<?xml version="1.0"?><MetaDataObject/>',
        encoding="utf-8",
    )
    manifest_path = target / ".1c-dev" / "project.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    data["configurations"][0]["extensions"] = [
        {
            "id": "locked",
            "name": "LockedExt",
            "purpose": "product",
            "safeMode": True,
            "source": {"format": "xml", "path": "src/cfe/locked"},
        }
    ]
    manifest_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    captured: list[list[str]] = []

    def run(argv: list[str]) -> IbcmdRunResult:
        captured.append(argv)
        return _ok_run(argv)

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=run,
    )
    assert result.status == "ok", result.to_payload()
    assert "safe-mode-on:LockedExt" in result.steps
    updates = [
        a
        for a in captured
        if a[:3] == [str(ibcmd), "extension", "update"] and "--name=LockedExt" in a
    ]
    assert len(updates) == 1
    assert "--safe-mode=yes" in updates[0]
    assert "--unsafe-action-protection=yes" in updates[0]


def test_run_build_standalone_extension_clears_safe_mode(tmp_path: Path) -> None:
    """Standalone type=extension gets extension update after apply (default off)."""
    from core.project.init import init_project

    target = tmp_path / "ext"
    target.mkdir()
    assert init_project(target, project_type="extension", name="MyExt").status == "ok"

    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    captured: list[list[str]] = []

    def run(argv: list[str]) -> IbcmdRunResult:
        captured.append(argv)
        return _ok_run(argv)

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=run,
    )
    assert result.status == "ok", result.to_payload()
    assert "safe-mode:MyExt" in result.steps
    updates = [a for a in captured if a[:3] == [str(ibcmd), "extension", "update"]]
    assert len(updates) == 1
    assert "--name=MyExt" in updates[0]
    assert "--safe-mode=no" in updates[0]


def test_run_build_missing_extension_source(tmp_path: Path) -> None:
    import yaml

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    manifest_path = target / ".1c-dev" / "project.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    data["configurations"][0]["extensions"] = [
        {
            "id": "custom",
            "name": "CustomExt",
            "source": {"format": "xml", "path": "src/cfe/missing"},
        }
    ]
    manifest_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    result = run_build(target, discover=lambda: _fake_discovery(ibcmd=ibcmd), run=_ok_run)
    assert result.status == "failed"
    assert any(d.get("code") == CODE_SOURCE_MISSING for d in result.diagnostics)


def test_run_build_with_cfe_extension(tmp_path: Path) -> None:
    """Build loads nested extension from .cfe via config load --extension (#95)."""
    import yaml

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"

    cfe_path = target / "src" / "cfe" / "custom.cfe"
    cfe_path.parent.mkdir(parents=True)
    cfe_path.write_bytes(b"CFE")
    manifest_path = target / ".1c-dev" / "project.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    data["configurations"][0]["extensions"] = [
        {
            "id": "custom",
            "name": "CustomExt",
            "purpose": "product",
            "source": {"format": "cfe", "path": "src/cfe/custom.cfe"},
        }
    ]
    manifest_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    captured: list[list[str]] = []

    def run(argv: list[str]) -> IbcmdRunResult:
        captured.append(argv)
        return _ok_run(argv)

    result = run_build(
        target,
        discover=lambda: _fake_discovery(ibcmd=ibcmd),
        run=run,
    )
    assert result.status == "ok", result.to_payload()
    assert result.steps == [
        "create",
        "import",
        "apply",
        "load:CustomExt",
        "apply:CustomExt",
        "safe-mode:CustomExt",
    ]
    loads = [a for a in captured if "load" in a and "--extension=CustomExt" in a]
    assert len(loads) == 1
    assert str(cfe_path.resolve()) in loads[0]
    assert not any(
        "import" in a and "--extension=CustomExt" in a for a in captured
    )
    assert any(
        a[:3] == [str(ibcmd), "extension", "update"] and "--safe-mode=no" in a
        for a in captured
    )


def test_run_build_missing_cfe_file(tmp_path: Path) -> None:
    import yaml

    target = tmp_path / "shop"
    target.mkdir()
    assert bootstrap_configuration_project(target, name="Shop").status == "ok"
    manifest_path = target / ".1c-dev" / "project.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    data["configurations"][0]["extensions"] = [
        {
            "id": "custom",
            "name": "CustomExt",
            "source": {"format": "cfe", "path": "src/cfe/missing.cfe"},
        }
    ]
    manifest_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    ibcmd = tmp_path / "ibcmd"
    ibcmd.write_text("", encoding="utf-8")
    result = run_build(target, discover=lambda: _fake_discovery(ibcmd=ibcmd), run=_ok_run)
    assert result.status == "failed"
    assert any(d.get("code") == CODE_SOURCE_MISSING for d in result.diagnostics)