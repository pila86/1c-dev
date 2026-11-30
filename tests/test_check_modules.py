"""Unit tests for Designer /CheckModules adapter (ADR-030)."""

from __future__ import annotations

from pathlib import Path

import pytest

from adapters.platform_1cv8.check_modules import (
    CheckModulesError,
    ProcessRunResult,
    build_check_modules_argv,
    check_modules,
    normalize_modes,
    parse_check_modules_out,
    prepare_linux_display,
    resolve_display,
)
from adapters.platform_ibcmd.constants import CODE_CHECK_FAILED


def test_normalize_modes_default() -> None:
    assert normalize_modes(None) == ["Server"]
    assert normalize_modes([]) == ["Server"]


def test_normalize_modes_dedupe_and_strip() -> None:
    assert normalize_modes(["-Server", "ThinClient", "Server"]) == [
        "Server",
        "ThinClient",
    ]


def test_normalize_modes_empty_raises() -> None:
    with pytest.raises(CheckModulesError) as exc:
        normalize_modes(["  ", "-"])
    assert exc.value.code == CODE_CHECK_FAILED


def test_build_check_modules_argv(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    ib = tmp_path / "ib"
    out = tmp_path / "out.log"
    argv = build_check_modules_argv(
        onecv8,
        ib_path=ib,
        out_log=out,
        modes=["Server", "ThinClient"],
    )
    assert argv[0] == str(onecv8)
    assert argv[1] == "DESIGNER"
    assert f"/F{ib.resolve()}" in argv
    assert "/CheckModules" in argv
    assert "-Server" in argv
    assert "-ThinClient" in argv
    assert "/Out" in argv
    assert str(out.resolve()) in argv
    assert "-Extension" not in argv


def test_build_check_modules_argv_with_extension(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    ib = tmp_path / "ib"
    out = tmp_path / "out.log"
    argv = build_check_modules_argv(
        onecv8,
        ib_path=ib,
        out_log=out,
        modes=["Server"],
        extension="ShopExt",
    )
    check_idx = argv.index("/CheckModules")
    assert argv[check_idx : check_idx + 4] == [
        "/CheckModules",
        "-Extension",
        "ShopExt",
        "-Server",
    ]


def test_parse_success_ru() -> None:
    text = "\ufeffСинтаксических ошибок не обнаружено!\n"
    assert parse_check_modules_out(text) == []


def test_parse_syntax_error() -> None:
    text = (
        "\ufeff{ОбщийМодуль.BrokenServer.Модуль(2,8)}: Ожидается выражение\n"
        "    А =<<?>> ; (Проверка: Сервер)\n"
    )
    diags = parse_check_modules_out(text)
    assert len(diags) == 1
    d = diags[0]
    assert d["object"] == "CommonModule.BrokenServer"
    assert d["module"] == "Module"
    assert d["line"] == 2
    assert d["column"] == 8
    assert d["code"] == CODE_CHECK_FAILED
    assert d["source"] == "platform"
    assert "Ожидается выражение" in d["message"]
    assert "relatedObject" not in d


def test_parse_extension_prefix() -> None:
    text = (
        "{ShopExt ОбщийМодуль.BrokenExtServer.Модуль(2,8)}: "
        "Ожидается выражение\n"
    )
    diags = parse_check_modules_out(text)
    assert len(diags) == 1
    d = diags[0]
    assert d["object"] == "CommonModule.BrokenExtServer"
    assert d["line"] == 2
    assert d["relatedObject"] == "Extension.ShopExt"


def test_parse_unclosed() -> None:
    text = (
        "{ОбщийМодуль.BrokenServer.Модуль(3,1)}: "
        "Ожидается ключевое слово 'КонецПроцедуры' ('EndProcedure') "
        "(Проверка: Сервер)\n"
    )
    diags = parse_check_modules_out(text)
    assert len(diags) == 1
    assert diags[0]["line"] == 3
    assert diags[0]["column"] == 1


def test_parse_multiple_and_english() -> None:
    text = (
        "{CommonModule.A.Module(1,1)}: err one\n"
        "{ОбщийМодуль.B.Модуль(4,2)}: err two\n"
    )
    diags = parse_check_modules_out(text)
    assert len(diags) == 2
    assert diags[0]["object"] == "CommonModule.A"
    assert diags[1]["object"] == "CommonModule.B"


def test_check_modules_ok(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    onecv8.write_text("", encoding="utf-8")
    ib = tmp_path / "ib"
    ib.mkdir()
    out = tmp_path / "out.log"

    def run(argv: list[str], timeout: float) -> ProcessRunResult:
        out.write_text("Синтаксических ошибок не обнаружено!\n", encoding="utf-8-sig")
        return ProcessRunResult(returncode=0, argv=argv)

    check_modules(onecv8, ib_path=ib, out_log=out, run=run)


def test_check_modules_passes_extension_to_run(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    onecv8.write_text("", encoding="utf-8")
    ib = tmp_path / "ib"
    ib.mkdir()
    out = tmp_path / "out.log"
    seen: list[str] = []

    def run(argv: list[str], timeout: float) -> ProcessRunResult:
        seen.extend(argv)
        out.write_text("Синтаксических ошибок не обнаружено!\n", encoding="utf-8-sig")
        return ProcessRunResult(returncode=0, argv=argv)

    check_modules(
        onecv8,
        ib_path=ib,
        out_log=out,
        extension="ShopExt",
        run=run,
    )
    assert "-Extension" in seen
    assert "ShopExt" in seen


def test_check_modules_failure_parses_out(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    onecv8.write_text("", encoding="utf-8")
    ib = tmp_path / "ib"
    ib.mkdir()
    out = tmp_path / "out.log"

    def run(argv: list[str], timeout: float) -> ProcessRunResult:
        out.write_text(
            "{ОбщийМодуль.BrokenServer.Модуль(2,8)}: Ожидается выражение\n",
            encoding="utf-8-sig",
        )
        return ProcessRunResult(returncode=101, argv=argv)

    with pytest.raises(CheckModulesError) as exc:
        check_modules(onecv8, ib_path=ib, out_log=out, run=run)
    assert len(exc.value.diagnostics) == 1
    assert exc.value.diagnostics[0]["line"] == 2


def test_resolve_display_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEC_CHECK_DISPLAY", raising=False)
    monkeypatch.delenv("ONEC_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert resolve_display() is None

    monkeypatch.setenv("DISPLAY", ":0")
    assert resolve_display() == ":0"

    monkeypatch.setenv("ONEC_DISPLAY", ":98")
    assert resolve_display() == ":98"

    monkeypatch.setenv("ONEC_CHECK_DISPLAY", ":99")
    assert resolve_display() == ":99"


def test_prepare_linux_display_injects_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setenv("ONEC_DISPLAY", ":99")
    argv = [str(tmp_path / "1cv8"), "DESIGNER"]
    wrapped, env = prepare_linux_display(argv)
    assert wrapped == argv
    assert env["DISPLAY"] == ":99"


def test_prepare_linux_display_wraps_xvfb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("ONEC_CHECK_DISPLAY", raising=False)
    monkeypatch.delenv("ONEC_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    # Package __init__ shadows submodule name ``check_modules``; patch shutil.
    monkeypatch.setattr(
        "shutil.which",
        lambda name: "/usr/bin/xvfb-run" if name == "xvfb-run" else None,
    )
    argv = [str(tmp_path / "1cv8"), "DESIGNER"]
    wrapped, _env = prepare_linux_display(argv)
    assert wrapped[:3] == ["/usr/bin/xvfb-run", "-a", str(tmp_path / "1cv8")]


def test_check_modules_255_empty_out_suggests_display(tmp_path: Path) -> None:
    onecv8 = tmp_path / "1cv8"
    onecv8.write_text("", encoding="utf-8")
    ib = tmp_path / "ib"
    ib.mkdir()
    out = tmp_path / "out.log"

    def run(argv: list[str], timeout: float) -> ProcessRunResult:
        return ProcessRunResult(returncode=255, argv=argv)

    with pytest.raises(CheckModulesError) as exc:
        check_modules(onecv8, ib_path=ib, out_log=out, run=run)
    assert exc.value.code == CODE_CHECK_FAILED
    assert "255" in exc.value.message
    diag = exc.value.diagnostics[0]
    assert "suggestion" in diag
    assert "DISPLAY" in diag["suggestion"]
