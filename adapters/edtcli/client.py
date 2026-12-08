"""Subprocess wrappers for ``1cedtcli`` export/import (ADR-032 / #155 / #156)."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from adapters.edtcli.constants import (
    CODE_EDTCLI_COLLISION,
    CODE_EDTCLI_EMPTY_EXPORT,
    CODE_EDTCLI_FAILED,
    CODE_EDTCLI_MISSING,
    CODE_EDTCLI_VERSION,
    DEFAULT_EXPORT_TIMEOUT_SEC,
    DEFAULT_IMPORT_PLATFORM_VERSION,
    DEFAULT_IMPORT_TIMEOUT_SEC,
    EDTCLI_MISSING_HINT,
    MIN_EDT_MAJOR,
    MIN_EDT_MINOR,
)
from adapters.edtcli.discovery import EdtCliInfo, discover_edtcli
from adapters.source.edt.constants import CONFIGURATION_MDO_REL, PROJECT_FILE_NAME
from core.diagnostics import Diagnostic, error

# EDT metadata lives under ``<project>/src/``. If the project directory itself
# is also named ``src``, 1cedtcli CLEAN_IMPORT uses ProjectContext ``src`` and
# silently exports Designer XML without any ``.bsl`` module texts.
_EDT_METADATA_DIR_NAME = "src"
_DEFAULT_EXPORT_ALIAS = "edt-project"
_ALIAS_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


class EdtCliError(Exception):
    """1cedtcli step failure with structured diagnostics."""

    def __init__(
        self,
        message: str,
        *,
        code: str = CODE_EDTCLI_FAILED,
        diagnostics: list[Diagnostic] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.diagnostics = diagnostics or []


@dataclass(frozen=True)
class EdtCliRunResult:
    """Raw result of one 1cedtcli invocation."""

    returncode: int
    stdout: str
    stderr: str
    argv: list[str]


RunFn = Callable[[list[str]], EdtCliRunResult]


def version_tuple(version: str | None) -> tuple[int, ...] | None:
    """Parse ``2026.2.2+21`` → ``(2026, 2, 2, 21)``; ``None`` if unparsable."""
    if not version:
        return None
    base, _, build = version.partition("+")
    parts: list[int] = []
    for piece in base.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            return None
    if not parts:
        return None
    if build:
        try:
            parts.append(int(build))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def is_edt_version_supported(version: str | None) -> bool:
    """
    True if version is unknown (cannot decide) or ≥ 2025.1.

    Unknown versions are allowed: PATH installs may omit a version segment.
    """
    parsed = version_tuple(version)
    if parsed is None:
        return True
    major = parsed[0] if len(parsed) > 0 else 0
    minor = parsed[1] if len(parsed) > 1 else 0
    return (major, minor) >= (MIN_EDT_MAJOR, MIN_EDT_MINOR)


def require_edtcli(
    *,
    info: EdtCliInfo | None = None,
) -> EdtCliInfo:
    """Resolve ``1cedtcli`` or raise ``EdtCliError`` (1CS001 / 1CS002)."""
    resolved = info if info is not None else discover_edtcli()
    if not resolved.found or resolved.path is None:
        raise EdtCliError(
            "1cedtcli не найден",
            code=CODE_EDTCLI_MISSING,
            diagnostics=[
                error(
                    "1cedtcli не найден (нужен для build/check при source.format: edt)",
                    code=CODE_EDTCLI_MISSING,
                    source="edt",
                    suggestion=EDTCLI_MISSING_HINT,
                )
            ],
        )
    if not is_edt_version_supported(resolved.version):
        ver = resolved.version or "?"
        raise EdtCliError(
            f"1cedtcli {ver} ниже минимума {MIN_EDT_MAJOR}.{MIN_EDT_MINOR}",
            code=CODE_EDTCLI_VERSION,
            diagnostics=[
                error(
                    f"1cedtcli версии {ver}: нужен ≥{MIN_EDT_MAJOR}.{MIN_EDT_MINOR}",
                    code=CODE_EDTCLI_VERSION,
                    source="edt",
                    suggestion=EDTCLI_MISSING_HINT,
                )
            ],
        )
    return resolved


def default_run(
    argv: list[str],
    *,
    timeout: int = DEFAULT_EXPORT_TIMEOUT_SEC,
) -> EdtCliRunResult:
    """Execute 1cedtcli and capture output."""
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout + 60,
    )
    return EdtCliRunResult(
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        argv=list(argv),
    )


def _combined_output(result: EdtCliRunResult) -> str:
    return f"{result.stdout}\n{result.stderr}".strip()


def _validate_export_dir(export_dir: Path) -> None:
    """Fail on empty / incomplete Designer XML export (1CS007)."""
    configuration_xml = export_dir / "Configuration.xml"
    if not configuration_xml.is_file() or configuration_xml.stat().st_size == 0:
        raise EdtCliError(
            f"Пустой export: нет непустого Configuration.xml в {export_dir}",
            code=CODE_EDTCLI_EMPTY_EXPORT,
            diagnostics=[
                error(
                    "1cedtcli export завершился без Configuration.xml "
                    "(пустой или битый XML staging)",
                    code=CODE_EDTCLI_EMPTY_EXPORT,
                    source="edt",
                    suggestion=(
                        "Проверьте EDT-проект (.project / Configuration.mdo) "
                        "и повторите build"
                    ),
                )
            ],
        )
    text = configuration_xml.read_text(encoding="utf-8-sig", errors="replace")
    # MetaDataObject dump always has a ChildObjects section (may be empty).
    if "ChildObjects" not in text:
        raise EdtCliError(
            f"Пустой export: Configuration.xml без ChildObjects в {export_dir}",
            code=CODE_EDTCLI_EMPTY_EXPORT,
            diagnostics=[
                error(
                    "1cedtcli export: Configuration.xml без ChildObjects",
                    code=CODE_EDTCLI_EMPTY_EXPORT,
                    source="edt",
                    suggestion="Проверьте состав EDT-проекта и повторите export",
                )
            ],
        )


def _eclipse_project_name(project_dir: Path) -> str | None:
    """Read ``<name>`` from ``.project``, or ``None`` if missing/unreadable."""
    project_file = project_dir / PROJECT_FILE_NAME
    if not project_file.is_file():
        return None
    try:
        root = ElementTree.parse(project_file).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    name_el = root.find("name")
    if name_el is None:
        return None
    name = (name_el.text or "").strip()
    if not name:
        return None
    return name


def _sanitize_export_alias(name: str) -> str:
    """Filesystem-safe alias; never ``src`` (collides with EDT metadata dir)."""
    cleaned = _ALIAS_SAFE_RE.sub("-", name.strip()).strip(".-")
    if not cleaned or cleaned == _EDT_METADATA_DIR_NAME:
        return _DEFAULT_EXPORT_ALIAS
    return cleaned[:120]


def needs_export_project_alias(project_dir: Path) -> bool:
    """
    True when ``1cedtcli export --project`` would bind ProjectContext to ``src``
    while the tree also has the EDT metadata folder ``src/``.
    """
    resolved = project_dir.resolve()
    return (
        resolved.name == _EDT_METADATA_DIR_NAME
        and (resolved / _EDT_METADATA_DIR_NAME).is_dir()
    )


def export_project_alias_name(project_dir: Path) -> str:
    """Alias directory name for ``--project`` when ``needs_export_project_alias``."""
    resolved = project_dir.resolve()
    for candidate in (
        _eclipse_project_name(resolved),
        resolved.parent.name if resolved.parent != resolved else None,
    ):
        if candidate:
            alias = _sanitize_export_alias(candidate)
            if alias != _EDT_METADATA_DIR_NAME:
                return alias
    return _DEFAULT_EXPORT_ALIAS


@contextmanager
def export_project_path(project: Path) -> Iterator[Path]:
    """
    Path to pass as ``1cedtcli export --project``.

    When the EDT root directory is named ``src`` (typical ``source.path: src``)
    and contains the nested metadata ``src/``, yield a temporary symlink with a
    safe name so CLI ProjectContext does not collide with the metadata folder.
    Otherwise yield the resolved project path unchanged.
    """
    project_abs = project.resolve()
    if not needs_export_project_alias(project_abs):
        yield project_abs
        return

    alias = export_project_alias_name(project_abs)
    with tempfile.TemporaryDirectory(prefix="1c-dev-edt-proj-") as tmp:
        link = Path(tmp) / alias
        try:
            link.symlink_to(project_abs, target_is_directory=True)
        except OSError as exc:
            raise EdtCliError(
                "Не удалось создать symlink-alias для EDT export "
                f"(каталог проекта называется {_EDT_METADATA_DIR_NAME!r})",
                code=CODE_EDTCLI_FAILED,
                diagnostics=[
                    error(
                        "1cedtcli export: каталог проекта src/src даёт выгрузку "
                        "без Module.bsl; symlink-alias не создан: "
                        f"{exc}",
                        code=CODE_EDTCLI_FAILED,
                        source="edt",
                        suggestion=(
                            "Переименуйте корень EDT-проекта (не src) или "
                            "разрешите symlink для процесса 1c-dev"
                        ),
                    )
                ],
            ) from exc
        yield link


def export_configuration(
    edtcli: Path,
    *,
    project: Path,
    configuration_files: Path,
    timeout: int = DEFAULT_EXPORT_TIMEOUT_SEC,
    workspace: Path | None = None,
    run: RunFn | None = None,
) -> EdtCliRunResult:
    """
    ``1cedtcli -data <fresh> -timeout N -command export --project … --configuration-files …``.

    Always uses a fresh ``-data`` workspace (tmpdir unless ``workspace`` is set).
    Premature EOF on stderr with exit 0 + non-empty Configuration.xml is OK (ADR-032).

    If ``project`` is a directory named ``src`` with nested ``src/``, ``--project``
    is pointed at a temporary symlink alias (avoids silent loss of ``.bsl``).
    """
    export_abs = configuration_files.resolve()
    export_abs.mkdir(parents=True, exist_ok=True)

    runner = run or (lambda argv: default_run(argv, timeout=timeout))

    def _invoke(ws: Path, project_arg: Path) -> EdtCliRunResult:
        argv = [
            str(edtcli),
            "-data",
            str(ws),
            "-timeout",
            str(timeout),
            "-command",
            "export",
            "--project",
            str(project_arg),
            "--configuration-files",
            str(export_abs),
        ]
        return runner(argv)

    with export_project_path(project) as project_arg:
        if workspace is not None:
            workspace.mkdir(parents=True, exist_ok=True)
            result = _invoke(workspace.resolve(), project_arg)
        else:
            with tempfile.TemporaryDirectory(prefix="1c-dev-edt-ws-") as tmp:
                result = _invoke(Path(tmp), project_arg)

    if result.returncode == 204:
        raise EdtCliError(
            "1cedtcli: проект уже есть в workspace (rc 204)",
            code=CODE_EDTCLI_COLLISION,
            diagnostics=[
                error(
                    "1cedtcli export: workspace collision (rc 204)",
                    code=CODE_EDTCLI_COLLISION,
                    source="edt",
                    suggestion=(
                        "Используйте свежий -data (tmpdir); не шарьте bake-off workspace"
                    ),
                )
            ],
        )

    if result.returncode != 0:
        detail = _combined_output(result)
        raise EdtCliError(
            f"1cedtcli export завершился с кодом {result.returncode}",
            code=CODE_EDTCLI_FAILED,
            diagnostics=[
                error(
                    f"1cedtcli export failed (rc={result.returncode})"
                    + (f": {detail[:500]}" if detail else ""),
                    code=CODE_EDTCLI_FAILED,
                    source="edt",
                    suggestion="Проверьте логи -data workspace и версию EDT ≥2025.1",
                )
            ],
        )

    _validate_export_dir(export_abs)
    return result


def prepare_export_dir(export_dir: Path) -> Path:
    """Recreate export staging directory (cache under ``.1c-dev/export/<id>/``)."""
    if export_dir.exists():
        shutil.rmtree(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    return export_dir.resolve()


def _validate_import_project(project_dir: Path) -> None:
    """Fail if import did not produce an EDT project root."""
    project_file = project_dir / PROJECT_FILE_NAME
    configuration_mdo = project_dir / CONFIGURATION_MDO_REL
    if not project_file.is_file() and not configuration_mdo.is_file():
        raise EdtCliError(
            f"Пустой import: нет {PROJECT_FILE_NAME} / {CONFIGURATION_MDO_REL} в {project_dir}",
            code=CODE_EDTCLI_EMPTY_EXPORT,
            diagnostics=[
                error(
                    "1cedtcli import завершился без EDT-проекта "
                    f"({PROJECT_FILE_NAME} / {CONFIGURATION_MDO_REL})",
                    code=CODE_EDTCLI_EMPTY_EXPORT,
                    source="edt",
                    suggestion=(
                        "Проверьте Designer XML (Configuration.xml) и --version платформы"
                    ),
                )
            ],
        )


def import_configuration(
    edtcli: Path,
    *,
    configuration_files: Path,
    project: Path,
    platform_version: str = DEFAULT_IMPORT_PLATFORM_VERSION,
    timeout: int = DEFAULT_IMPORT_TIMEOUT_SEC,
    workspace: Path | None = None,
    run: RunFn | None = None,
) -> EdtCliRunResult:
    """
    ``1cedtcli -data <fresh> -timeout N -command import --version …``
    ``--configuration-files … --project …``.

    Always uses a fresh ``-data`` workspace (tmpdir unless ``workspace`` is set).
    """
    xml_abs = configuration_files.resolve()
    project_abs = project.resolve()
    project_abs.mkdir(parents=True, exist_ok=True)

    if not (xml_abs / "Configuration.xml").is_file():
        raise EdtCliError(
            f"Нет Configuration.xml в {xml_abs}",
            code=CODE_EDTCLI_FAILED,
            diagnostics=[
                error(
                    f"Нет Configuration.xml для 1cedtcli import: {xml_abs}",
                    code=CODE_EDTCLI_FAILED,
                    source="edt",
                    suggestion="Укажите каталог Designer XML с Configuration.xml",
                )
            ],
        )

    runner = run or (lambda argv: default_run(argv, timeout=timeout))
    version = (platform_version or DEFAULT_IMPORT_PLATFORM_VERSION).strip()

    def _invoke(ws: Path) -> EdtCliRunResult:
        argv = [
            str(edtcli),
            "-data",
            str(ws),
            "-timeout",
            str(timeout),
            "-command",
            "import",
            "--version",
            version,
            "--configuration-files",
            str(xml_abs),
            "--project",
            str(project_abs),
        ]
        return runner(argv)

    if workspace is not None:
        workspace.mkdir(parents=True, exist_ok=True)
        result = _invoke(workspace.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="1c-dev-edt-ws-") as tmp:
            result = _invoke(Path(tmp))

    if result.returncode == 204:
        raise EdtCliError(
            "1cedtcli: проект уже есть в workspace (rc 204)",
            code=CODE_EDTCLI_COLLISION,
            diagnostics=[
                error(
                    "1cedtcli import: workspace collision (rc 204)",
                    code=CODE_EDTCLI_COLLISION,
                    source="edt",
                    suggestion=(
                        "Используйте свежий -data (tmpdir); не шарьте bake-off workspace"
                    ),
                )
            ],
        )

    if result.returncode != 0:
        detail = _combined_output(result)
        raise EdtCliError(
            f"1cedtcli import завершился с кодом {result.returncode}",
            code=CODE_EDTCLI_FAILED,
            diagnostics=[
                error(
                    f"1cedtcli import failed (rc={result.returncode})"
                    + (f": {detail[:500]}" if detail else ""),
                    code=CODE_EDTCLI_FAILED,
                    source="edt",
                    suggestion="Проверьте логи -data workspace, XML и версию EDT ≥2025.1",
                )
            ],
        )

    _validate_import_project(project_abs)
    return result
