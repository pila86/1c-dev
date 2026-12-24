"""Run environment doctor (ADR-005/007/012/013; debug.http #142; edt #151)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from adapters.debug_http import DebugHttpClient, DebugHttpError
from adapters.edtcli import (
    EDTCLI_MISSING_HINT,
    MD_SPARROW_JDK_HINT,
    MD_SPARROW_MIN_JAVA_MAJOR,
    discover_edtcli,
)
from adapters.platform.discovery import DiscoveryResult, discover_environment
from adapters.platform.templates import discover_template_roots
from adapters.source.mdclasses.resolve import resolve_jar as resolve_mdreader_jar
from adapters.source.mdsparrow.constants import MDSPARROW_JAR_ENV
from adapters.source.mdsparrow.resolve import resolve_jar as resolve_mdsparrow_jar
from adapters.source.xmlgen.resolve import resolve_jar as resolve_xmlgen_jar
from adapters.source.xmlgen.resolve import resolve_java
from core.debug.state import resolve_debugger_url
from core.diagnostics import Diagnostic, error, warning
from core.doctor.capabilities import resolve_capabilities
from core.doctor.result import DoctorResult
from core.project.detect import detect_manifest
from core.project.load import load_manifest as load_project_manifest
from core.project.paths import scope_root_from_manifest
from core.publish.memlock import (
    format_memlock_human,
    get_memlock_limits,
    memlock_insufficient,
)
from core.publish.pids import (
    PIDS_SUGGESTION,
    format_pids_human,
    needs_cpu_affinity,
    pids_snapshot,
)
from core.toolchain.manifest import load_manifest
from core.toolchain.resolve import (
    JarResolve,
    YaxunitResolve,
    resolve_apache_home,
    resolve_component_jar,
    resolve_yaxunit_cfe,
    sync_suggestion,
)

_PLATFORM_HINT = (
    "Установите платформу 1С 8.3.x в стандартный каталог "
    "(/opt/1cv8/x86_64 на Linux или Program Files\\1cv8 на Windows)."
)
_IBCMD_HINT = (
    "Установите платформу 1С и добавьте ibcmd в PATH "
    "(или используйте стандартный каталог установки)."
)
_IBSRV_HINT = (
    "Опционально для publish: добавьте ibsrv в PATH "
    "(рядом с ibcmd в каталоге платформы)."
)
_MEMLOCK_HINT = (
    "HTTP-публикация (ibsrv / сервер 1С) в контейнере требует "
    "`--ulimit memlock=-1` (или memlock=268435456:268435456); "
    "иначе ibsrv падает с core dump при mlock."
)
_PIDS_HINT = (
    "HTTP-публикация ibsrv в контейнере с низким pids.max: "
    f"{PIDS_SUGGESTION}."
)
_WEBINST_HINT = (
    "Опционально: бинарь webinst в PATH (1c-dev пишет vrd/conf сам; "
    "нужны wsap24.so у платформы и Apache в cache)."
)
_APACHE_HINT = (
    "Опционально для publish backend webinst: 1c-dev tools sync "
    "или ONEC_APACHE_HOME (user-owned httpd, без /etc)."
)
_TEMPLATES_HINT = (
    "Опционально для templates.list / import --from-template: "
    "установите шаблоны конфигураций (tmplts) "
    "или задайте ConfigurationTemplatesLocation в 1cestart.cfg."
)
_ONECV8_HINT = (
    "Опционально для M1: добавьте 1cv8 в PATH, если нужен конфигуратор/толстый клиент."
)
_JAVA_HINT = (
    "Установите JDK 25+ (единый для xml-gen / md-reader / BSL LS / md-sparrow) "
    "и добавьте java в PATH (или задайте JAVA_HOME)."
)
_JAVA25_HINT = (
    "Для md-reader, docs-facade и BSL Language Server нужен JDK 25+ "
    "(JAVA_HOME / java в PATH)."
)
_CLI_HINT = (
    "Установите CLI: uv tool install git+https://github.com/pila86/1c-dev "
    "(или poetry install для разработки)."
)
_DBGS_HINT = (
    "Установите платформу 1С с HTTP Debug Server и добавьте dbgs в PATH "
    "(рядом с ibcmd / 1cv8)."
)
_DBGS_LISTENING_HINT = (
    "Запустите debug-сервер: 1c-dev debug server start "
    "(или укажите debug.host/port в .1c-dev/project.yaml)."
)
_XMLGEN_ENV = "ONEC_XMLGEN_JAR"
_MDREADER_ENV = "ONEC_MDREADER_JAR"
_MDSPARROW_ENV = MDSPARROW_JAR_ENV
_DBGS_PROBE_TIMEOUT_SEC = 1.0


def _tool_payload(
    found: bool,
    path: Path | None,
    *,
    version: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "found": found,
        "path": str(path) if path is not None else None,
    }
    if version is not None:
        payload["version"] = version
    if source is not None:
        payload["source"] = source
    return payload


def _jar_payload(resolved: JarResolve) -> dict[str, Any]:
    return _tool_payload(
        resolved.found,
        resolved.path,
        source=resolved.source,
    )


def _adapter_jar_payload(
    found: bool,
    path: Path | None,
    *,
    env_name: str,
    env: dict[str, str] | None,
) -> dict[str, Any]:
    """Build tool payload for xml-gen / md-reader with env|cache source."""
    environ = env if env is not None else os.environ
    source: str | None = None
    if found and path is not None:
        override = environ.get(env_name, "").strip()
        if override:
            source = "env"
        else:
            source = "cache"
    elif environ.get(env_name, "").strip():
        source = "env"
    return _tool_payload(found, path, source=source)


def _yaxunit_payload(resolved: YaxunitResolve) -> dict[str, Any]:
    payload = _tool_payload(resolved.found, resolved.path, source=resolved.source)
    if resolved.pin:
        payload["version"] = resolved.pin
    return payload


def _platform_payload(discovery: DiscoveryResult) -> dict[str, Any]:
    p = discovery.platform
    return {
        "found": p.found,
        "version": p.version,
        "path": str(p.path) if p.path is not None else None,
    }


def _resolve_cli() -> dict[str, Any]:
    which = shutil.which("1c-dev")
    if which:
        return _tool_payload(True, Path(which))
    return _tool_payload(False, None)


def _probe_dbgs_listening(
    *,
    start: Path | None = None,
    timeout: float = _DBGS_PROBE_TIMEOUT_SEC,
) -> tuple[bool, str | None]:
    """Check whether a resolvable dbgs URL answers HTTP test.

    Returns ``(listening_ok, url_or_none)``. When no project/URL is known,
    listening is treated as vacuous ok (``True``, ``None``) so capability
    depends only on the ``dbgs`` binary outside a project context.
    """
    manifest_path = detect_manifest(start)
    if manifest_path is None:
        return True, None
    data, diags = load_project_manifest(manifest_path)
    if data is None or diags:
        return True, None
    root = scope_root_from_manifest(manifest_path)
    url = resolve_debugger_url(root, data)
    if not url:
        return True, None
    try:
        DebugHttpClient(url, timeout=timeout).test()
    except DebugHttpError:
        return False, url
    except OSError:
        return False, url
    return True, url


def _external_tools_doctor() -> tuple[dict[str, Any], dict[str, Any], list[Diagnostic]]:
    """Docker availability + installed external tools health (ADR-033)."""
    from core.services.compose import docker_available
    from core.services.health import check_http
    from core.tools.install import (
        expand_template,
        list_installed,
        load_installed_recipe,
        resolve_env_vars,
    )

    docker_found = docker_available()
    docker_path = shutil.which("docker")
    docker_payload = _tool_payload(
        docker_found,
        Path(docker_path) if docker_path else None,
    )

    installed_ids = list_installed()
    tools_map: dict[str, Any] = {}
    diags: list[Diagnostic] = []
    needs_docker = False

    for tool_id in installed_ids:
        entry: dict[str, Any] = {
            "installed": True,
            "healthy": None,
            "healthUrl": None,
            "mcpUrl": None,
        }
        try:
            recipe = load_installed_recipe(tool_id)
            runtime = str(recipe.runtime.get("type") or "compose")
            entry["runtime"] = runtime
            if (
                recipe.lifecycle == "managed"
                and recipe.service_enabled
                and runtime == "compose"
            ):
                needs_docker = True
            env_vars = resolve_env_vars(recipe.recipe_dir)
            if recipe.health_url_template:
                health_url = expand_template(recipe.health_url_template, env_vars)
                entry["healthUrl"] = health_url
                probe = check_http(health_url, timeout_sec=2.0)
                entry["healthy"] = probe.reachable
                if not probe.reachable:
                    diags.append(
                        warning(
                            f"external tool «{tool_id}» health unreachable: {health_url}",
                            code="1CX005",
                            source="doctor",
                            suggestion=f"1c-dev services up {tool_id}",
                        )
                    )
            if recipe.mcp_url_template:
                entry["mcpUrl"] = expand_template(recipe.mcp_url_template, env_vars)
        except (OSError, ValueError, FileNotFoundError) as exc:
            entry["error"] = str(exc)
            diags.append(
                warning(
                    f"external tool «{tool_id}»: {exc}",
                    code="1CX007",
                    source="doctor",
                )
            )
        tools_map[tool_id] = entry

    if needs_docker and not docker_found:
        diags.append(
            warning(
                "docker не найден (нужен для compose external tools)",
                code="1CX003",
                source="doctor",
                suggestion="Установите Docker / Docker Compose",
            )
        )

    external_payload: dict[str, Any] = {
        "found": bool(installed_ids),
        "installed": installed_ids,
        "tools": tools_map,
    }
    return docker_payload, external_payload, diags


def run_doctor(
    *,
    search_roots: list[Path] | None = None,
    env: dict[str, str] | None = None,
    template_cfg_paths: list[Path] | None = None,
    template_default_roots: list[Path] | None = None,
) -> DoctorResult:
    """Discover environment and build doctor report."""
    discovery = discover_environment(search_roots=search_roots)
    java = resolve_java(env=env)
    xmlgen = resolve_xmlgen_jar(env=env)
    mdreader = resolve_mdreader_jar(env=env)
    mdsparrow = resolve_mdsparrow_jar(env=env)
    cli = _resolve_cli()
    tmplts = discover_template_roots(
        cfg_paths=template_cfg_paths,
        default_roots=template_default_roots,
    )
    templates_found = bool(tmplts.roots)
    templates_path = tmplts.roots[0] if tmplts.roots else None

    manifest = load_manifest()
    docs_spec = manifest.get("docs-facade")
    docs = (
        resolve_component_jar(docs_spec, env=env)
        if docs_spec is not None
        else JarResolve(found=False)
    )
    apache = resolve_apache_home(env=env)
    yaxunit = resolve_yaxunit_cfe(env=env, manifest=manifest)
    dbgs_listening, dbgs_url = _probe_dbgs_listening()
    edtcli = discover_edtcli(env=env)
    docker_payload, external_tools_payload, external_diags = _external_tools_doctor()
    bsl_ext = (external_tools_payload.get("tools") or {}).get("bsl-ls") or {}
    # installed counts as present even if currently down (health → separate field).
    bsl_installed = bool(bsl_ext.get("installed"))
    bsl_payload = {
        "found": bsl_installed,
        "path": bsl_ext.get("mcpUrl"),
        "healthy": bsl_ext.get("healthy"),
        "source": "external-tools",
    }

    tools = {
        "cli": cli,
        "ibcmd": _tool_payload(discovery.ibcmd.found, discovery.ibcmd.path),
        "ibsrv": _tool_payload(discovery.ibsrv.found, discovery.ibsrv.path),
        "webinst": _tool_payload(discovery.webinst.found, discovery.webinst.path),
        "apache": _tool_payload(
            apache.found,
            apache.home,
            source=apache.source,
        ),
        "1cv8": _tool_payload(discovery.onecv8.found, discovery.onecv8.path),
        "dbgs": _tool_payload(discovery.dbgs.found, discovery.dbgs.path),
        "templates": _tool_payload(templates_found, templates_path),
        "java": _tool_payload(java.found, java.path, version=java.version),
        "xml-gen": _adapter_jar_payload(
            xmlgen.found, xmlgen.path, env_name=_XMLGEN_ENV, env=env
        ),
        "md-reader": _adapter_jar_payload(
            mdreader.found, mdreader.path, env_name=_MDREADER_ENV, env=env
        ),
        "md-sparrow": _adapter_jar_payload(
            mdsparrow.found, mdsparrow.path, env_name=_MDSPARROW_ENV, env=env
        ),
        "bsl-language-server": bsl_payload,
        "docs-facade": _jar_payload(docs),
        "yaxunit": _yaxunit_payload(yaxunit),
        "1cedtcli": _tool_payload(edtcli.found, edtcli.path, version=edtcli.version),
        "docker": docker_payload,
        "external-tools": external_tools_payload,
    }
    tools_found = {
        "ibcmd": discovery.ibcmd.found,
        "ibsrv": discovery.ibsrv.found,
        "webinst": discovery.webinst.found,
        "apache": apache.found,
        "1cv8": discovery.onecv8.found,
        "dbgs": discovery.dbgs.found,
        "dbgs-listening": dbgs_listening,
        "templates": templates_found,
        "java": java.found,
        "xml-gen": xmlgen.found,
        "md-reader": mdreader.found,
        "md-sparrow": mdsparrow.found,
        "bsl-language-server": bsl_installed,
        "docs-facade": docs.found,
        "yaxunit": yaxunit.found,
        "cli": bool(cli.get("found")),
        "1cedtcli": edtcli.found,
    }
    capabilities, gaps = resolve_capabilities(tools_found)

    hint = sync_suggestion()
    diagnostics: list[Diagnostic] = []
    if not discovery.platform.found:
        diagnostics.append(
            error(
                "Платформа 1С не найдена",
                code="1CD001",
                source="doctor",
                suggestion=_PLATFORM_HINT,
            )
        )
    if not discovery.ibcmd.found:
        diagnostics.append(
            error(
                "ibcmd не найден",
                code="1CD002",
                source="doctor",
                suggestion=_IBCMD_HINT,
            )
        )
    if not discovery.ibsrv.found:
        diagnostics.append(
            warning(
                "ibsrv не найден (нужен для publish.up)",
                code="1CD011",
                source="doctor",
                suggestion=_IBSRV_HINT,
            )
        )
    else:
        memlock = get_memlock_limits()
        if memlock is not None and memlock_insufficient(memlock.soft, memlock.hard):
            diagnostics.append(
                warning(
                    "RLIMIT_MEMLOCK слишком мал для publish ibsrv "
                    f"({format_memlock_human(memlock)})",
                    code="1CD022",
                    source="doctor",
                    suggestion=_MEMLOCK_HINT,
                )
            )
        snap = pids_snapshot()
        if needs_cpu_affinity(snap):
            diagnostics.append(
                warning(
                    "cgroup pids.max может быть мал для ibsrv на всех CPU "
                    f"({format_pids_human(snap)}); publish.up ограничит affinity",
                    code="1CD023",
                    source="doctor",
                    suggestion=_PIDS_HINT,
                )
            )
    if not discovery.webinst.found:
        diagnostics.append(
            warning(
                "webinst не найден (бинарь опционален; publish пишет vrd/conf сам)",
                code="1CD013",
                source="doctor",
                suggestion=_WEBINST_HINT,
            )
        )
    if not apache.found:
        diagnostics.append(
            warning(
                "Apache httpd (user cache) не найден (нужен для publish/webinst)",
                code="1CD014",
                source="doctor",
                suggestion=_APACHE_HINT,
            )
        )
    if not templates_found:
        diagnostics.append(
            warning(
                "Каталог шаблонов платформы (tmplts) не найден",
                code="1CD012",
                source="doctor",
                suggestion=_TEMPLATES_HINT,
            )
        )
    if not discovery.onecv8.found:
        diagnostics.append(
            warning(
                "1cv8 не найден",
                code="1CD003",
                source="doctor",
                suggestion=_ONECV8_HINT,
            )
        )
    java_major: int | None = None
    if java.found and java.version is not None:
        try:
            java_major = int(java.version)
        except ValueError:
            java_major = None
    if not java.found:
        diagnostics.append(
            warning(
                "Java 25+ не найдена (нужна для xml-gen / md-reader / BSL LS / md-sparrow)",
                code="1CD004",
                source="doctor",
                suggestion=_JAVA_HINT,
            )
        )
    elif java_major is not None and java_major < 25:
        diagnostics.append(
            warning(
                (
                    f"Java {java_major} найдена; для md-reader, docs-facade "
                    "и BSL Language Server нужен JDK 25+"
                ),
                code="1CD010",
                source="doctor",
                suggestion=_JAVA25_HINT,
            )
        )
    if java_major is None or java_major < MD_SPARROW_MIN_JAVA_MAJOR:
        version_note = (
            f"Java {java_major} найдена; "
            if java_major is not None
            else "JDK не найден; "
        )
        diagnostics.append(
            warning(
                f"{version_note}для md-sparrow (EDT write) нужен JDK {MD_SPARROW_MIN_JAVA_MAJOR}+",
                code="1CD020",
                source="doctor",
                suggestion=MD_SPARROW_JDK_HINT,
            )
        )
    if not xmlgen.found:
        diagnostics.append(
            warning(
                "xml-gen jar не найден (нужен для metadata.create)",
                code="1CD005",
                source="doctor",
                suggestion=f"{hint} (или задайте {_XMLGEN_ENV}).",
            )
        )
    if not mdreader.found:
        diagnostics.append(
            warning(
                "md-reader jar не найден (нужен для metadata.list/get/find)",
                code="1CD006",
                source="doctor",
                suggestion=f"{hint} (или задайте {_MDREADER_ENV}).",
            )
        )
    if not mdsparrow.found:
        diagnostics.append(
            warning(
                "md-sparrow jar не найден (нужен для metadata.* при source.format: edt)",
                code="1CD021",
                source="doctor",
                suggestion=f"{hint} (или задайте {_MDSPARROW_ENV}).",
            )
        )
    if not bsl_installed:
        diagnostics.append(
            warning(
                "bsl-ls не установлен (нужен для BSL LS MCP)",
                code="1CD007",
                source="doctor",
                suggestion=(
                    "1c-dev tools install bsl-ls && 1c-dev services up bsl-ls "
                    "(или ONEC_BSLLS_JAR + services up)."
                ),
            )
        )
    if not docs.found:
        env_name = (docs_spec.env if docs_spec else None) or "ONEC_DOCS_FACADE_JAR"
        diagnostics.append(
            warning(
                "docs-facade jar не найден (нужен для docs.search/get)",
                code="1CD008",
                source="doctor",
                suggestion=f"{hint} (или задайте {env_name}).",
            )
        )
    if not yaxunit.found:
        env_name = yaxunit.env_name or "ONEC_YAXUNIT_CFE"
        diagnostics.append(
            warning(
                "YAxUnit.cfe не найден в user cache (нужен для test run)",
                code="1CD015",
                source="doctor",
                suggestion=f"{hint} (или задайте {env_name}).",
            )
        )
    if not discovery.dbgs.found:
        diagnostics.append(
            warning(
                "dbgs не найден (нужен для debug.http / HTTP Debug Protocol)",
                code="1CD017",
                source="doctor",
                suggestion=_DBGS_HINT,
            )
        )
    if not dbgs_listening and dbgs_url is not None:
        diagnostics.append(
            warning(
                f"dbgs не отвечает на {dbgs_url} (нужен для debug.http)",
                code="1CD018",
                source="doctor",
                suggestion=_DBGS_LISTENING_HINT,
            )
        )
    if not edtcli.found:
        diagnostics.append(
            warning(
                "1cedtcli не найден (нужен для capability edt / source.convert / EDT build)",
                code="1CD019",
                source="doctor",
                suggestion=EDTCLI_MISSING_HINT,
            )
        )
    if not cli.get("found"):
        diagnostics.append(
            warning(
                "CLI 1c-dev не найден в PATH",
                code="1CD009",
                source="doctor",
                suggestion=_CLI_HINT,
            )
        )
    diagnostics.extend(external_diags)

    ok = discovery.platform.found and discovery.ibcmd.found
    return DoctorResult(
        status="ok" if ok else "error",
        platform=_platform_payload(discovery),
        tools=tools,
        capabilities=capabilities,
        gaps=gaps,
        diagnostics=diagnostics,
    )
