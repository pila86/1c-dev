"""Tests for environment doctor / platform discovery."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource
from typer.testing import CliRunner

from adapters.platform.discovery import discover_environment, version_from_path
from cli.main import app
from core.doctor import run_doctor
from core.exit_codes import ENV_UNAVAILABLE, SUCCESS
from core.metadata.types import WRITE_OBJECT_TYPES_SORTED

runner = CliRunner()
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "doctor.schema.json"


def _make_install(root: Path, version: str, *, tools: tuple[str, ...] = ("ibcmd", "1cv8")) -> Path:
    """Create fake platform tree: root/<version>/{ibcmd,1cv8}."""
    install = root / version
    install.mkdir(parents=True)
    for name in tools:
        binary = install / name
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)
    return install


def _clear_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")


def test_discover_ibsrv_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "ibsrv"))
    result = discover_environment(search_roots=[tmp_path])
    assert result.ibcmd.found is True
    assert result.ibsrv.found is True
    assert result.ibsrv.path is not None
    assert result.ibsrv.path.name == "ibsrv"


def test_run_doctor_memlock_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.publish.memlock import MemlockLimits

    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-edtcli"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "ibsrv"))
    monkeypatch.setattr(
        "core.doctor.run.get_memlock_limits",
        lambda: MemlockLimits(soft=8 * 1024 * 1024, hard=8 * 1024 * 1024),
    )
    monkeypatch.setattr("core.doctor.run.needs_cpu_affinity", lambda _=None: False)
    result = run_doctor(search_roots=[tmp_path])
    codes = {d.get("code") for d in result.diagnostics}
    assert "1CD022" in codes
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD022")
    assert diag["severity"] == "warning"
    assert "ulimit" in (diag.get("suggestion") or "")


def test_run_doctor_pids_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.publish.pids import PidsSnapshot

    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-edtcli"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "ibsrv"))
    monkeypatch.setattr(
        "core.doctor.run.get_memlock_limits",
        lambda: None,
    )
    monkeypatch.setattr(
        "core.doctor.run.pids_snapshot",
        lambda: PidsSnapshot(max=512, current=30, cpus=16),
    )
    result = run_doctor(search_roots=[tmp_path])
    codes = {d.get("code") for d in result.diagnostics}
    assert "1CD023" in codes
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD023")
    assert diag["severity"] == "warning"
    assert "pids" in (diag.get("suggestion") or "")


def test_version_from_path() -> None:
    assert version_from_path(Path("/opt/1cv8/x86_64/8.3.27.1549/ibcmd")) == "8.3.27.1549"
    assert version_from_path(Path("/tmp/no-version/ibcmd")) is None


def test_discover_from_search_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    result = discover_environment(search_roots=[tmp_path])
    assert result.platform.found is True
    assert result.platform.version == "8.3.27.1549"
    assert result.ibcmd.found is True
    assert result.onecv8.found is True
    assert result.onecv8c.found is False
    assert result.ibcmd.path is not None
    assert result.ibcmd.path.name == "ibcmd"


def test_discover_onecv8c_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8", "1cv8c"))
    result = discover_environment(search_roots=[tmp_path])
    assert result.onecv8.found is True
    assert result.onecv8c.found is True
    assert result.onecv8c.path is not None
    assert result.onecv8c.path.name == "1cv8c"
    assert result.onecv8.path is not None
    assert result.onecv8c.path.parent == result.onecv8.path.parent


def test_discover_picks_newest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.25.1000")
    _make_install(tmp_path, "8.3.27.1549")
    result = discover_environment(search_roots=[tmp_path])
    assert result.platform.version == "8.3.27.1549"


def test_discover_ibcmd_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd",))
    result = discover_environment(search_roots=[tmp_path])
    assert result.ibcmd.found is True
    assert result.onecv8.found is False
    assert result.platform.found is True


def test_discover_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    result = discover_environment(search_roots=[tmp_path])
    assert result.platform.found is False
    assert result.ibcmd.found is False
    assert result.onecv8.found is False
    assert result.onecv8c.found is False


def test_discover_via_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install = _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd",))
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(install))
    result = discover_environment(search_roots=[empty])
    assert result.ibcmd.found is True
    assert result.platform.found is True
    assert result.platform.version == "8.3.27.1549"


def test_run_doctor_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    result = run_doctor(search_roots=[tmp_path])
    assert result.status == "ok"
    assert result.capabilities["build"]["available"] is True
    assert result.capabilities["check"]["available"] is True
    assert result.capabilities["configuration.import"]["available"] is True
    # metadata.create may be unavailable without java/xml-gen; platform ok ≠ no gaps
    caps = {"build", "check", "configuration.import"}
    assert not any(g["capability"] in caps for g in result.gaps)
    assert not any(d.get("code") == "1CD002" for d in result.diagnostics)


def test_run_doctor_supported_write_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    result = run_doctor(search_roots=[tmp_path])
    payload = result.to_payload()
    create = payload["capabilities"]["metadata.create"]
    update = payload["capabilities"]["metadata.update"]
    delete = payload["capabilities"]["metadata.delete"]
    assert create["supportedTypes"] == list(WRITE_OBJECT_TYPES_SORTED)
    assert update["supportedTypes"] == list(WRITE_OBJECT_TYPES_SORTED)
    assert delete["supportedTypes"] == list(WRITE_OBJECT_TYPES_SORTED)
    assert "supportedTypes" not in payload["capabilities"]["build"]
    assert "supportedTypes" not in payload["capabilities"]["check"]
    assert "supportedTypes" not in payload["capabilities"]["configuration.import"]
    assert "supportedTypes" not in payload["capabilities"]["metadata.read"]
    # Types are advertised even when tools are missing (available may be false).
    assert "supportedTypes" in result.capabilities["metadata.create"]


def test_run_doctor_metadata_create_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.delenv("ONEC_XMLGEN_JAR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    _make_install(tmp_path, "8.3.27.1549")
    result = run_doctor(search_roots=[tmp_path])
    assert result.status == "ok"
    assert result.capabilities["metadata.create"]["available"] is False
    gap = next(g for g in result.gaps if g["capability"] == "metadata.create")
    assert "java" in gap["missing"] or "xml-gen" in gap["missing"]
    codes = {d.get("code") for d in result.diagnostics}
    assert "1CD004" in codes or "1CD005" in codes
    jar_diags = [d for d in result.diagnostics if d.get("code") in {"1CD005", "1CD006", "1CD007"}]
    assert jar_diags
    assert any(
        "doctor --fix" in (d.get("suggestion") or "") or "tools sync" in (d.get("suggestion") or "")
        for d in jar_diags
    )


def test_run_doctor_reports_all_toolchain_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    # Force edt discovery miss even if /opt/1C has a real install.
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-1cedtcli"))
    for key in (
        "ONEC_XMLGEN_JAR",
        "ONEC_MDREADER_JAR",
        "ONEC_MDSPARROW_JAR",
        "ONEC_BSLLS_JAR",
        "ONEC_DOCS_FACADE_JAR",
        "ONEC_YAXUNIT_CFE",
    ):
        monkeypatch.delenv(key, raising=False)
    _make_install(tmp_path, "8.3.27.1549")
    result = run_doctor(search_roots=[tmp_path])
    for key in (
        "cli",
        "ibcmd",
        "ibsrv",
        "webinst",
        "apache",
        "1cv8",
        "dbgs",
        "templates",
        "java",
        "xml-gen",
        "md-reader",
        "md-sparrow",
        "bsl-language-server",
        "docs-facade",
        "yaxunit",
        "1cedtcli",
        "docker",
        "external-tools",
    ):
        assert key in result.tools
        assert "found" in result.tools[key]
    codes = {d.get("code") for d in result.diagnostics}
    assert "1CD008" in codes  # docs-facade missing
    assert "1CD011" in codes  # ibsrv missing (not in _make_install default)
    assert "1CD013" in codes  # webinst missing
    assert "1CD014" in codes  # apache missing (empty cache)
    assert "1CD015" in codes  # yaxunit.cfe missing (empty cache)
    assert "1CD017" in codes  # dbgs missing (not in _make_install default)
    assert "1CD019" in codes  # 1cedtcli missing (forced via ONEC_EDTCLI)
    assert "1CD021" in codes  # md-sparrow missing (empty cache)
    docs_diag = next(d for d in result.diagnostics if d.get("code") == "1CD008")
    assert docs_diag["severity"] == "warning"
    ibsrv_diag = next(d for d in result.diagnostics if d.get("code") == "1CD011")
    assert ibsrv_diag["severity"] == "warning"
    assert result.capabilities["ibsrv"]["available"] is False
    assert result.capabilities["webinst"]["available"] is False
    assert result.capabilities["debug.http"]["available"] is False
    assert result.capabilities["edt"]["available"] is False
    assert "templates" in result.capabilities
    assert result.status == "ok"  # soft gaps must not hard-fail doctor


def test_run_doctor_dbgs_missing_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["dbgs"]["found"] is False
    assert result.capabilities["debug.http"]["available"] is False
    assert result.capabilities["debug.http"]["requires"] == ["dbgs", "dbgs-listening"]
    gap = next(g for g in result.gaps if g["capability"] == "debug.http")
    assert "dbgs" in gap["missing"]
    assert "dbgs" in gap["suggestion"].lower() or "PATH" in gap["suggestion"]
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD017")
    assert diag["severity"] == "warning"
    assert result.status == "ok"  # мягкий компонент


def test_run_doctor_dbgs_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8", "dbgs"))
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["dbgs"]["found"] is True
    assert result.tools["dbgs"]["path"] is not None
    assert result.capabilities["debug.http"]["available"] is True
    assert not any(g["capability"] == "debug.http" for g in result.gaps)
    assert not any(d.get("code") == "1CD017" for d in result.diagnostics)
    assert result.status == "ok"


def test_run_doctor_dbgs_listening_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Project with debug.port but unreachable dbgs → soft gap 1CD018."""
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8", "dbgs"))
    project = tmp_path / "proj"
    home = project / ".1c-dev"
    home.mkdir(parents=True)
    (home / "project.yaml").write_text(
        "schema: \"2\"\n"
        "configurations: [{id: main, source: {path: src, format: xml}}]\n"
        "runtimes: [{id: local, type: file, path: .1c-dev/runtime/local}]\n"
        "debug:\n"
        "  host: 127.0.0.1\n"
        "  port: 15999\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        "core.doctor.run._probe_dbgs_listening",
        lambda **_kwargs: (False, "http://127.0.0.1:15999"),
    )
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["dbgs"]["found"] is True
    assert result.capabilities["debug.http"]["available"] is False
    gap = next(g for g in result.gaps if g["capability"] == "debug.http")
    assert gap["missing"] == ["dbgs-listening"]
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD018")
    assert diag["severity"] == "warning"
    assert "15999" in (diag.get("message") or "")
    assert result.status == "ok"


def test_run_doctor_dbgs_listening_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8", "dbgs"))
    monkeypatch.setattr(
        "core.doctor.run._probe_dbgs_listening",
        lambda **_kwargs: (True, "http://127.0.0.1:2550"),
    )
    result = run_doctor(search_roots=[tmp_path])
    assert result.capabilities["debug.http"]["available"] is True
    assert not any(g["capability"] == "debug.http" for g in result.gaps)
    assert not any(d.get("code") == "1CD018" for d in result.diagnostics)


def test_run_doctor_yaxunit_missing_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.delenv("ONEC_YAXUNIT_CFE", raising=False)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["yaxunit"]["found"] is False
    assert result.capabilities["test.yaxunit"]["available"] is False
    assert result.capabilities["test.yaxunit"]["requires"] == ["1cv8", "ibcmd", "yaxunit"]
    gap = next(g for g in result.gaps if g["capability"] == "test.yaxunit")
    assert gap["missing"] == ["yaxunit"]
    assert "tools sync" in gap["suggestion"]
    assert "ONEC_YAXUNIT_CFE" in gap["suggestion"]
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD015")
    assert diag["severity"] == "warning"
    assert result.status == "ok"  # мягкий компонент


def test_run_doctor_yaxunit_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    cfe = tmp_path / "custom.cfe"
    cfe.write_bytes(b"cfe")
    monkeypatch.setenv("ONEC_YAXUNIT_CFE", str(cfe))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    yaxunit = result.tools["yaxunit"]
    assert yaxunit["found"] is True
    assert yaxunit["source"] == "env"
    assert yaxunit["path"] == str(cfe.resolve())
    assert result.capabilities["test.yaxunit"]["available"] is True
    assert not any(g["capability"] == "test.yaxunit" for g in result.gaps)
    assert not any(d.get("code") == "1CD015" for d in result.diagnostics)


def test_run_doctor_yaxunit_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    cache = tmp_path / "cache"
    tools_dir = cache / "1c-dev" / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "yaxunit.cfe").write_bytes(b"cfe")
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("ONEC_YAXUNIT_CFE", raising=False)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["yaxunit"]["found"] is True
    assert result.tools["yaxunit"]["source"] == "cache"
    assert result.tools["yaxunit"]["version"] == "25.12"
    assert result.capabilities["test.yaxunit"]["available"] is True


def test_run_doctor_edtcli_missing_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from adapters.edtcli import EDTCLI_MISSING_HINT

    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-1cedtcli"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["1cedtcli"]["found"] is False
    assert result.capabilities["edt"]["available"] is False
    assert result.capabilities["edt"]["requires"] == ["1cedtcli"]
    gap = next(g for g in result.gaps if g["capability"] == "edt")
    assert gap["missing"] == ["1cedtcli"]
    assert gap["suggestion"] == EDTCLI_MISSING_HINT
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD019")
    assert diag["severity"] == "warning"
    assert result.status == "ok"  # soft: XML CLI без EDT не hard-fail


def test_run_doctor_edtcli_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    binary = tmp_path / "1c-edt-2026.2.2+21-x86_64" / "1cedtcli"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("ONEC_EDTCLI", str(binary))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "1cv8"))
    result = run_doctor(search_roots=[tmp_path])
    edt = result.tools["1cedtcli"]
    assert edt["found"] is True
    assert edt["path"] == str(binary.resolve())
    assert edt["version"] == "2026.2.2+21"
    assert result.capabilities["edt"]["available"] is True
    assert not any(g["capability"] == "edt" for g in result.gaps)
    assert not any(d.get("code") == "1CD019" for d in result.diagnostics)
    assert result.status == "ok"


def test_run_doctor_md_sparrow_jdk_soft_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from adapters.edtcli import MD_SPARROW_JDK_HINT, MD_SPARROW_MIN_JAVA_MAJOR
    from adapters.source.xmlgen.resolve import ToolResolve

    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-1cedtcli"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd",))
    monkeypatch.setattr(
        "core.doctor.run.resolve_java",
        lambda **_kwargs: ToolResolve(
            found=True, path=tmp_path / "java", version="21"
        ),
    )
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["java"]["found"] is True
    assert result.tools["java"]["version"] == "21"
    diag = next(d for d in result.diagnostics if d.get("code") == "1CD020")
    assert diag["severity"] == "warning"
    assert str(MD_SPARROW_MIN_JAVA_MAJOR) in (diag.get("message") or "")
    assert diag.get("suggestion") == MD_SPARROW_JDK_HINT
    assert result.status == "ok"


def test_run_doctor_md_sparrow_jdk_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from adapters.source.xmlgen.resolve import ToolResolve

    _clear_path(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("ONEC_EDTCLI", str(tmp_path / "missing-1cedtcli"))
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd",))
    monkeypatch.setattr(
        "core.doctor.run.resolve_java",
        lambda **_kwargs: ToolResolve(
            found=True, path=tmp_path / "java", version="25"
        ),
    )
    result = run_doctor(search_roots=[tmp_path])
    assert result.tools["java"]["version"] == "25"
    assert not any(d.get("code") == "1CD020" for d in result.diagnostics)
    assert result.status == "ok"


def test_discover_webinst_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd", "webinst"))
    result = discover_environment(search_roots=[tmp_path])
    assert result.webinst.found is True
    assert result.webinst.path is not None
    assert result.webinst.path.name == "webinst"


def test_run_doctor_env_override_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    jar = tmp_path / "custom-xml-gen.jar"
    jar.write_bytes(b"pk\x03\x04")
    monkeypatch.setenv("ONEC_XMLGEN_JAR", str(jar))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    result = run_doctor(search_roots=[tmp_path])
    xmlgen = result.tools["xml-gen"]
    assert xmlgen["found"] is True
    assert xmlgen["source"] == "env"
    assert xmlgen["path"] == str(jar.resolve())


def test_run_doctor_bsl_ls_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.tools.install import install_tool

    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    install_tool("bsl-ls", pull=False)
    result = run_doctor(search_roots=[tmp_path])
    bsl = result.tools["bsl-language-server"]
    assert bsl["found"] is True
    assert bsl["source"] == "external-tools"
    assert bsl["path"] == "http://127.0.0.1:18767/mcp"
    ext = result.tools["external-tools"]["tools"]["bsl-ls"]
    assert ext["installed"] is True
    assert ext["runtime"] == "process"
    assert not any(d.get("code") == "1CD007" for d in result.diagnostics)


def test_run_doctor_missing_ibcmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    result = run_doctor(search_roots=[tmp_path])
    assert result.status == "error"
    assert result.capabilities["build"]["available"] is False
    assert any(g["capability"] == "build" for g in result.gaps)
    codes = {d.get("code") for d in result.diagnostics}
    assert "1CD001" in codes
    assert "1CD002" in codes
    assert "1CD003" in codes


def test_run_doctor_warning_without_1cv8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549", tools=("ibcmd",))
    result = run_doctor(search_roots=[tmp_path])
    assert result.status == "ok"
    warn = next(d for d in result.diagnostics if d.get("code") == "1CD003")
    assert warn["severity"] == "warning"


def test_doctor_payload_matches_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    payload = run_doctor(search_roots=[tmp_path]).to_payload()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    diagnostics = json.loads(
        (SCHEMA_PATH.parent / "diagnostics.schema.json").read_text(encoding="utf-8")
    )
    registry = Registry().with_resources(
        [
            ("diagnostics.schema.json", Resource.from_contents(diagnostics)),
            (diagnostics["$id"], Resource.from_contents(diagnostics)),
        ]
    )
    jsonschema.Draft202012Validator(schema, registry=registry).validate(payload)


def test_cli_doctor_json_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_path(monkeypatch)
    monkeypatch.setattr(
        "cli.doctor.run_doctor",
        lambda: run_doctor(search_roots=[tmp_path]),
    )
    result = runner.invoke(app, ["--output", "json", "doctor"])
    assert result.exit_code == ENV_UNAVAILABLE
    payload = json.loads(result.stdout)
    assert payload["status"] == "error"
    assert payload["tools"]["ibcmd"]["found"] is False
    assert any(g["capability"] == "build" for g in payload["gaps"])


def test_cli_doctor_json_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    monkeypatch.setattr(
        "cli.doctor.run_doctor",
        lambda: run_doctor(search_roots=[tmp_path]),
    )
    result = runner.invoke(app, ["--output", "json", "doctor"])
    assert result.exit_code == SUCCESS
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    assert payload["platform"]["version"] == "8.3.27.1549"
    assert payload["capabilities"]["build"]["available"] is True


def test_cli_doctor_text_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    monkeypatch.setattr(
        "cli.doctor.run_doctor",
        lambda: run_doctor(search_roots=[tmp_path]),
    )
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == SUCCESS
    assert "1C Dev Runtime" in result.stdout
    assert "8.3.27.1549" in result.stdout
    assert "build: available" in result.stdout
    assert "metadata.create:" in result.stdout
    assert "md-reader:" in result.stdout
    assert "bsl-language-server:" in result.stdout
    assert "docs-facade:" in result.stdout
    assert "cli:" in result.stdout
    expected_types = "types: " + ", ".join(WRITE_OBJECT_TYPES_SORTED)
    assert expected_types in result.stdout


def test_cli_doctor_fix_runs_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from core.toolchain.result import ComponentResult, SyncResult

    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")
    called: list[bool] = []

    def fake_sync(**_kwargs: object) -> SyncResult:
        called.append(True)
        return SyncResult(
            status="ok",
            components=[
                ComponentResult(id="xml-gen", status="ok", path="/tmp/xml-gen.jar"),
                ComponentResult(id="md-reader", status="ok"),
                ComponentResult(id="bsl-language-server", status="ok"),
                ComponentResult(id="docs-facade", status="ok"),
            ],
        )

    monkeypatch.setattr("cli.doctor.sync_tools", fake_sync)
    monkeypatch.setattr(
        "cli.doctor.run_doctor",
        lambda: run_doctor(search_roots=[tmp_path]),
    )
    result = runner.invoke(app, ["--output", "json", "doctor", "--fix"])
    assert result.exit_code == SUCCESS
    assert called == [True]
    payload = json.loads(result.stdout)
    assert payload["fix"]["status"] == "ok"
    assert payload["doctor"]["status"] == "ok"
    assert "xml-gen" in payload["doctor"]["tools"]


def test_cli_doctor_fix_sync_error_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from core.toolchain.result import ComponentResult, SyncResult

    _clear_path(monkeypatch)
    _make_install(tmp_path, "8.3.27.1549")

    def fake_sync(**_kwargs: object) -> SyncResult:
        return SyncResult(
            status="error",
            components=[ComponentResult(id="xml-gen", status="error")],
        )

    monkeypatch.setattr("cli.doctor.sync_tools", fake_sync)
    monkeypatch.setattr(
        "cli.doctor.run_doctor",
        lambda: run_doctor(search_roots=[tmp_path]),
    )
    result = runner.invoke(app, ["doctor", "--fix"])
    assert result.exit_code == ENV_UNAVAILABLE
    assert "Toolchain sync" in result.stdout
