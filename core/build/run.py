"""Build orchestration: project + ibcmd adapter (ADR-008 / ADR-032 #155)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from adapters.edtcli import EdtCliError, EdtCliInfo
from adapters.edtcli import RunFn as EdtRunFn
from adapters.platform import DiscoveryResult, discover_environment
from adapters.platform_ibcmd import IbcmdError, RunFn, build_with_ibcmd
from adapters.platform_ibcmd.constants import (
    CODE_ARTIFACT,
    CODE_IBCMD_MISSING,
    CODE_PROJECT,
    CODE_SOURCE_FORMAT,
    CODE_SOURCE_MISSING,
    DEFAULT_ARTIFACT_REL,
    IBCMD_DATA_REL,
)
from core.build.edt_export import export_edt_to_xml
from core.build.result import BuildResult
from core.diagnostics import Diagnostic, error
from core.project.constants import HOME_MANIFEST_REL
from core.project.detect import detect_manifest
from core.project.load import load_manifest
from core.project.paths import scope_root_from_manifest
from core.project.resolve import resolve_config_runtime

BuildFn = Callable[..., list[str]]
EdtDiscoverFn = Callable[[], EdtCliInfo]

# name, abs_path, kind, staging_id, safe_mode
_NestedExt = tuple[str, Path, str, str, bool]


def _safe_mode_flag(obj: dict[str, object]) -> bool:
    """True only when manifest explicitly sets ``safeMode: true``."""
    return obj.get("safeMode") is True


def _nested_extensions(
    configuration: dict[str, object],
    *,
    root: Path,
) -> tuple[list[_NestedExt], list[Diagnostic]]:
    """
    Collect nested extensions[] for build.

    Returns (extensions as (name, abs_path, kind, staging_id, safe_mode), diagnostics).
    kind is \"xml\" / \"edt\" (directory) or \"cfe\" (file).
    staging_id is extensions[].id (fallback: name) for EDT export path.
    safe_mode defaults to False (build turns platform protection off).
    """
    raw = configuration.get("extensions")
    if not isinstance(raw, list) or not raw:
        return [], []

    result: list[_NestedExt] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            return [], [
                error(
                    "extensions[].name обязателен для build",
                    code=CODE_PROJECT,
                    source="runtime",
                )
            ]
        source = item.get("source")
        if not isinstance(source, dict):
            return [], [
                error(
                    f"extensions[{name!r}]: отсутствует source",
                    code=CODE_SOURCE_MISSING,
                    source="runtime",
                )
            ]
        fmt = source.get("format")
        if fmt not in ("xml", "cfe", "edt"):
            return [], [
                error(
                    f"extensions[{name!r}]: source.format={fmt!r}; "
                    "build поддерживает xml, cfe и edt",
                    code=CODE_SOURCE_FORMAT,
                    source="runtime",
                    suggestion=(
                        "Укажите format: xml (каталог), format: cfe (файл .cfe) "
                        "или format: edt (корень EDT-проекта); "
                        "либо добавьте расширение через extension add --from *.cfe"
                    ),
                )
            ]
        path = source.get("path")
        if not isinstance(path, str) or not path:
            return [], [
                error(
                    f"extensions[{name!r}]: отсутствует source.path",
                    code=CODE_SOURCE_MISSING,
                    source="runtime",
                )
            ]
        ext_path = (root / path).resolve()
        if fmt == "cfe":
            if not ext_path.is_file():
                return [], [
                    error(
                        f"Файл .cfe расширения не найден: {path}",
                        code=CODE_SOURCE_MISSING,
                        source="runtime",
                        suggestion="Укажите существующий путь к .cfe в source.path",
                    )
                ]
        elif not ext_path.is_dir():
            return [], [
                error(
                    f"Каталог исходников расширения не найден: {path}",
                    code=CODE_SOURCE_MISSING,
                    source="runtime",
                )
            ]
        raw_id = item.get("id")
        staging_id = raw_id if isinstance(raw_id, str) and raw_id else name
        result.append((name, ext_path, str(fmt), staging_id, _safe_mode_flag(item)))
    return result, []


def _primary_extension_name(
    data: dict[str, object],
    configuration: dict[str, object],
) -> str | None:
    """ibcmd --extension for standalone configurations[].type=extension."""
    if configuration.get("type") != "extension":
        return None
    project = data.get("project")
    if isinstance(project, dict):
        pname = project.get("name")
        if isinstance(pname, str) and pname:
            return pname
    cid = configuration.get("id")
    if isinstance(cid, str) and cid:
        return cid
    return None


def _primary_safe_mode(configuration: dict[str, object]) -> bool:
    """Manifest safeMode for standalone type=extension (default off)."""
    if configuration.get("type") != "extension":
        return False
    return _safe_mode_flag(configuration)


def run_build(
    start: Path | None = None,
    *,
    artifact: str | None = None,
    config_id: str | None = None,
    runtime_id: str | None = None,
    run: RunFn | None = None,
    build_fn: BuildFn | None = None,
    discover: Callable[[], DiscoveryResult] | None = None,
    edt_run: EdtRunFn | None = None,
    edt_discover: EdtDiscoverFn | None = None,
) -> BuildResult:
    """
    Load configuration (then nested extensions) into file IB via ibcmd.

    ``source.format: xml`` — load Designer XML from ``source.path``.
    ``source.format: edt`` — ``1cedtcli export`` → ``.1c-dev/export/<id>/`` → ibcmd.
    Nested ``extensions[].source.format: edt`` — export to
    ``.1c-dev/export/<config-id>/ext/<ext-id>/`` then ibcmd ``--extension`` (#161).

    artifact: None | \"cf\"
    config_id / runtime_id: selection from configurations[] / runtimes[] (#87).
    run / build_fn / discover / edt_*: injectable for tests.
    """
    started = time.perf_counter()
    start_path = (start or Path.cwd()).resolve()

    if artifact is not None and artifact != "cf":
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            diagnostics=[
                error(
                    f"Неизвестный тип артефакта: {artifact}",
                    code=CODE_ARTIFACT,
                    source="runtime",
                    suggestion="Используйте --artifact cf или опустите флаг",
                )
            ],
        )

    manifest_path = detect_manifest(start_path)
    if manifest_path is None:
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            diagnostics=[
                error(
                    f"Файл {HOME_MANIFEST_REL} не найден",
                    code=CODE_PROJECT,
                    source="runtime",
                    suggestion="Выполните 1c-dev init --type configuration",
                )
            ],
        )

    data, load_diags = load_manifest(manifest_path)
    if data is None:
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=scope_root_from_manifest(manifest_path),
            diagnostics=list(load_diags)
            or [
                error(
                    "Не удалось прочитать манифест",
                    code=CODE_PROJECT,
                    file=str(manifest_path.name),
                    source="runtime",
                )
            ],
        )

    root = scope_root_from_manifest(manifest_path)

    target, resolve_diags = resolve_config_runtime(
        data,
        config_id=config_id,
        runtime_id=runtime_id,
        require_runtime=True,
    )
    if target is None or target.runtime_rel is None:
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            diagnostics=list(resolve_diags)
            or [
                error(
                    "Не удалось разрешить --config/--runtime",
                    code=CODE_PROJECT,
                    source="runtime",
                )
            ],
        )

    fmt = target.source_format
    if fmt not in ("xml", "edt"):
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            diagnostics=[
                error(
                    f"source.format={fmt!r}: build поддерживает xml и edt",
                    code=CODE_SOURCE_FORMAT,
                    file=manifest_path.name,
                    source="runtime",
                    suggestion=(
                        "Укажите format: xml (Designer XML) или format: edt "
                        "(1cedtcli export → ibcmd)"
                    ),
                )
            ],
        )

    source_rel = target.source_rel
    source_dir = (root / source_rel).resolve()
    if not source_dir.is_dir():
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            diagnostics=[
                error(
                    f"Каталог исходников не найден: {source_rel}",
                    code=CODE_SOURCE_MISSING,
                    source="runtime",
                )
            ],
        )

    primary_extension = _primary_extension_name(data, target.configuration)
    primary_safe_mode = _primary_safe_mode(target.configuration)
    nested, ext_diags = _nested_extensions(target.configuration, root=root)
    if ext_diags:
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            diagnostics=list(ext_diags),
        )

    runtime_rel = target.runtime_rel
    db_path = (root / runtime_rel).resolve()
    data_path = (root / IBCMD_DATA_REL).resolve()

    steps_prefix: list[str] = []
    if fmt == "edt":
        try:
            source_dir, steps_prefix, _ = export_edt_to_xml(
                root=root,
                config_id=target.config_id,
                project_dir=source_dir,
                run=edt_run,
                discover=edt_discover,
            )
        except EdtCliError as exc:
            return BuildResult(
                status="failed",
                duration=time.perf_counter() - started,
                root=root,
                runtime_path=db_path,
                steps=list(steps_prefix),
                diagnostics=list(exc.diagnostics)
                or [
                    error(
                        exc.message,
                        code=exc.code,
                        source="edt",
                    )
                ],
            )

    # EDT nested extensions after main export so config prepare_export_dir
    # does not wipe ``export/<id>/ext/``.
    extensions: list[tuple[str, Path, str, bool]] = []
    for name, ext_path, kind, staging_id, safe_mode in nested:
        if kind != "edt":
            extensions.append((name, ext_path, kind, safe_mode))
            continue
        try:
            exported, ext_steps, _ = export_edt_to_xml(
                root=root,
                config_id=target.config_id,
                project_dir=ext_path,
                extension_id=staging_id,
                step_name=f"edt-export:{name}",
                run=edt_run,
                discover=edt_discover,
            )
        except EdtCliError as exc:
            return BuildResult(
                status="failed",
                duration=time.perf_counter() - started,
                root=root,
                runtime_path=db_path,
                steps=list(steps_prefix),
                diagnostics=list(exc.diagnostics)
                or [
                    error(
                        exc.message,
                        code=exc.code,
                        source="edt",
                    )
                ],
            )
        steps_prefix.extend(ext_steps)
        extensions.append((name, exported, "xml", safe_mode))

    discovery = (discover or discover_environment)()
    ibcmd_info = discovery.ibcmd
    if not ibcmd_info.found or ibcmd_info.path is None:
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            runtime_path=db_path,
            steps=list(steps_prefix),
            diagnostics=[
                error(
                    "ibcmd не найден",
                    code=CODE_IBCMD_MISSING,
                    source="platform",
                    suggestion=(
                        "Установите платформу 1С и добавьте ibcmd в PATH "
                        "(или в стандартный каталог установки)."
                    ),
                )
            ],
        )

    cf_path: Path | None = None
    artifact_rel: str | None = None
    if artifact == "cf":
        artifact_rel = DEFAULT_ARTIFACT_REL
        cf_path = (root / artifact_rel).resolve()

    try:
        if build_fn is not None:
            steps = build_fn(
                ibcmd_info.path,
                db_path=db_path,
                data_path=data_path,
                source_dir=source_dir,
                cf_path=cf_path,
                primary_extension=primary_extension,
                primary_safe_mode=primary_safe_mode,
                extensions=extensions,
                run=run,
            )
        else:
            steps = build_with_ibcmd(
                ibcmd_info.path,
                db_path=db_path,
                data_path=data_path,
                source_dir=source_dir,
                cf_path=cf_path,
                primary_extension=primary_extension,
                primary_safe_mode=primary_safe_mode,
                extensions=extensions,
                run=run,
            )
    except IbcmdError as exc:
        diags = list(exc.diagnostics) or [
            error(
                exc.message,
                code=exc.code,
                source="platform",
            )
        ]
        if any(kind == "cfe" for _, _, kind, _ in extensions):
            # Enrich first error with .cfe-specific suggestion when missing.
            for diag in diags:
                if diag.get("severity") == "error" and not diag.get("suggestion"):
                    diag["suggestion"] = (
                        "Проверьте, что ibcmd поддерживает "
                        "infobase config load --extension для .cfe; "
                        "альтернатива — source.format=xml и каталог выгрузки"
                    )
                    break
        return BuildResult(
            status="failed",
            duration=time.perf_counter() - started,
            root=root,
            runtime_path=db_path,
            steps=list(steps_prefix),
            diagnostics=diags,
        )

    return BuildResult(
        status="ok",
        duration=time.perf_counter() - started,
        root=root,
        runtime_path=db_path,
        artifact=artifact_rel,
        steps=[*steps_prefix, *steps],
    )

