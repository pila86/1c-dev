"""Ibcmd platform adapter: build, check, import from .cf (ADR-008, ADR-009, ADR-014)."""

from __future__ import annotations

from pathlib import Path

from adapters.platform_ibcmd.client import (
    ExtensionInfo,
    IbcmdError,
    RunFn,
    apply_config,
    check_config,
    create_infobase,
    export_xml,
    import_xml,
    list_extensions,
    load_cf,
    save_cf,
    server_config_init,
    update_extension_properties,
)
from adapters.platform_ibcmd.constants import IB_MARKER

__all__ = [
    "ExtensionInfo",
    "IbcmdError",
    "RunFn",
    "build_with_ibcmd",
    "check_config",
    "export_xml",
    "import_cf_with_ibcmd",
    "import_cfe_with_ibcmd",
    "infobase_exists",
    "list_extensions",
    "load_cf",
    "load_cf_with_ibcmd",
    "server_config_init",
    "update_extension_properties",
]


def infobase_exists(db_path: Path) -> bool:
    """True if file IB marker is present under db_path."""
    return (db_path / IB_MARKER).is_file()


def _extension_safe_mode_step(name: str, *, safe_mode: bool) -> str:
    return f"safe-mode-on:{name}" if safe_mode else f"safe-mode:{name}"


def _parse_nested_extension(item: tuple[object, ...]) -> tuple[str, Path, str, bool]:
    """Normalize nested extension tuple → (name, path, kind, safe_mode)."""
    name = str(item[0])
    path = item[1]
    assert isinstance(path, Path)
    kind = str(item[2]) if len(item) >= 3 else "xml"
    safe_mode = bool(item[3]) if len(item) >= 4 else False
    return name, path, kind, safe_mode


def build_with_ibcmd(
    ibcmd: Path,
    *,
    db_path: Path,
    data_path: Path,
    source_dir: Path,
    cf_path: Path | None = None,
    primary_extension: str | None = None,
    primary_safe_mode: bool = False,
    extensions: (
        list[tuple[str, Path]]
        | list[tuple[str, Path, str]]
        | list[tuple[str, Path, str, bool]]
        | None
    ) = None,
    run: RunFn | None = None,
) -> list[str]:
    """
    Create (if needed) → import XML → apply; then each nested extension; optionally save .cf.

    primary_extension: when set, the main source is an extension (standalone project).
    primary_safe_mode: platform safe-mode for primary_extension (default off).
    extensions: nested (ibcmd_name, path[, kind[, safe_mode]]) after the main configuration.
      kind defaults to \"xml\"; \"cfe\" uses config load --extension (#95).
      safe_mode defaults to False (``extension update --safe-mode=no``).
    Returns list of completed step names: create?, import|import:Name, apply|apply:Name,
    safe-mode|safe-mode-on:Name, …, save?.
    """
    steps: list[str] = []
    db_path.mkdir(parents=True, exist_ok=True)
    data_path.mkdir(parents=True, exist_ok=True)

    if not infobase_exists(db_path):
        create_infobase(ibcmd, db_path=db_path, data_path=data_path, run=run)
        steps.append("create")

    import_xml(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        source_dir=source_dir,
        extension=primary_extension,
        run=run,
    )
    steps.append(f"import:{primary_extension}" if primary_extension else "import")

    apply_config(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        extension=primary_extension,
        run=run,
    )
    steps.append(f"apply:{primary_extension}" if primary_extension else "apply")

    if primary_extension:
        update_extension_properties(
            ibcmd,
            db_path=db_path,
            data_path=data_path,
            name=primary_extension,
            safe_mode=primary_safe_mode,
            unsafe_action_protection=primary_safe_mode,
            run=run,
        )
        steps.append(
            _extension_safe_mode_step(primary_extension, safe_mode=primary_safe_mode)
        )

    for item in extensions or []:
        ext_name, ext_path, kind, safe_mode = _parse_nested_extension(item)
        if kind == "cfe":
            load_cf(
                ibcmd,
                db_path=db_path,
                data_path=data_path,
                cf_path=ext_path,
                extension=ext_name,
                run=run,
            )
            steps.append(f"load:{ext_name}")
        else:
            import_xml(
                ibcmd,
                db_path=db_path,
                data_path=data_path,
                source_dir=ext_path,
                extension=ext_name,
                run=run,
            )
            steps.append(f"import:{ext_name}")
        apply_config(
            ibcmd,
            db_path=db_path,
            data_path=data_path,
            extension=ext_name,
            run=run,
        )
        steps.append(f"apply:{ext_name}")
        update_extension_properties(
            ibcmd,
            db_path=db_path,
            data_path=data_path,
            name=ext_name,
            safe_mode=safe_mode,
            unsafe_action_protection=safe_mode,
            run=run,
        )
        steps.append(_extension_safe_mode_step(ext_name, safe_mode=safe_mode))

    if cf_path is not None:
        save_cf(
            ibcmd,
            db_path=db_path,
            data_path=data_path,
            cf_path=cf_path,
            extension=primary_extension,
            run=run,
        )
        steps.append("save")

    return steps


def load_cf_with_ibcmd(
    ibcmd: Path,
    *,
    db_path: Path,
    data_path: Path,
    cf_path: Path,
    extension: str | None = None,
    run: RunFn | None = None,
) -> list[str]:
    """
    Create (if needed) → load .cf/.cfe → apply (no export; ADR-015 / #95).

    extension: when set, load/apply use --extension (`.cfe` into IB).
    Returns list of completed step names: create?, load|load:Name, apply|apply:Name.
    """
    steps: list[str] = []
    db_path.mkdir(parents=True, exist_ok=True)
    data_path.mkdir(parents=True, exist_ok=True)

    if not infobase_exists(db_path):
        create_infobase(ibcmd, db_path=db_path, data_path=data_path, run=run)
        steps.append("create")

    load_cf(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        cf_path=cf_path,
        extension=extension,
        run=run,
    )
    steps.append(f"load:{extension}" if extension else "load")

    apply_config(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        extension=extension,
        run=run,
    )
    steps.append(f"apply:{extension}" if extension else "apply")

    return steps


def import_cfe_with_ibcmd(
    ibcmd: Path,
    *,
    db_path: Path,
    data_path: Path,
    cfe_path: Path,
    source_dir: Path,
    extension: str,
    run: RunFn | None = None,
) -> list[str]:
    """
    Create (if needed) → load .cfe --extension → apply → export XML (#95).

    On 8.3.25 ``config export --file=.cfe`` without IB does not work; use load/export.
    Returns: create?, load:Name, apply:Name, export.
    """
    steps = load_cf_with_ibcmd(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        cf_path=cfe_path,
        extension=extension,
        run=run,
    )
    export_xml(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        target_dir=source_dir,
        extension=extension,
        run=run,
    )
    steps.append("export")
    return steps


def import_cf_with_ibcmd(
    ibcmd: Path,
    *,
    db_path: Path,
    data_path: Path,
    cf_path: Path,
    source_dir: Path,
    run: RunFn | None = None,
) -> list[str]:
    """
    Create (if needed) → load .cf → apply → export XML (ADR-014).

    Returns list of completed step names: create?, load, apply, export.
    """
    steps = load_cf_with_ibcmd(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        cf_path=cf_path,
        run=run,
    )

    export_xml(
        ibcmd,
        db_path=db_path,
        data_path=data_path,
        target_dir=source_dir,
        run=run,
    )
    steps.append("export")

    return steps
