"""MCP tools: thin wrappers over core API (ADR-010 / #26 / #29)."""

from __future__ import annotations

from typing import Any, cast

from mcp.server.fastmcp import FastMCP

from adapters.source.xmlgen import EditOp, edit_op_from_dict
from adapters.test_yaxunit.constants import DEFAULT_TIMEOUT_SEC as DEFAULT_TEST_RUN_TIMEOUT_SEC
from core.build import run_build
from core.check import run_check
from core.configuration import (
    add_configuration,
    get_configuration,
    list_configurations,
    remove_configuration,
    set_default_configuration,
)
from core.debug import (
    CODE_PROJECT,
    DEFAULT_WAIT_TIMEOUT_SEC,
    SOURCE_DEBUG,
    DebugResult,
    run_attach,
    run_breakpoint_clear,
    run_breakpoint_set,
    run_continue,
    run_detach,
    run_evaluate,
    run_force_detach,
    run_pause,
    run_reload_metadata,
    run_server_start,
    run_server_status,
    run_server_stop,
    run_stack,
    run_step_in,
    run_step_out,
    run_step_over,
    run_targets,
    run_variables,
    run_wait,
)
from core.debug import (
    run_status as run_debug_status,
)
from core.diagnostics import error as diag_error
from core.docs import get_docs, search_docs
from core.exit_codes import PROJECT_ERROR
from core.extension import add_extension, run_extension_list
from core.import_cf import run_import
from core.metadata import (
    IrError,
    MetadataResult,
    catalog_from_json,
    create_metadata,
    delete_metadata,
    find_metadata,
    get_metadata,
    list_metadata,
    update_metadata,
)
from core.metadata.types import WRITE_OBJECT_TYPES_HELP
from core.project import (
    configure_ide,
    init_project,
    list_projects,
    run_clean,
    validate_project,
)
from core.publish import (
    run_down as run_publish_down,
)
from core.publish import (
    run_status as run_publish_status,
)
from core.publish import (
    run_up as run_publish_up,
)
from core.publish import (
    run_url as run_publish_url,
)
from core.runtime import run_start, run_status, run_stop
from core.source import ConvertTarget, run_convert
from core.templates import templates_get, templates_list, templates_roots
from core.test import (
    discover_tests,
    list_tests,
    report_tests,
    run_one_test,
    run_tests,
    wait_tests,
)
from core.test.constants import DEFAULT_WAIT_TIMEOUT_SEC as DEFAULT_TEST_WAIT_TIMEOUT_SEC
from mcp_server._path import resolve_path

_NO_SHELL = (
    " Do not use shell, Designer/Configurator, or raw ibcmd for this operation — use this tool."
)
_PATH_SCOPE = (
    " Argument path is the scope root (parent of .1c-dev), not the home directory itself."
)
_CONFIG_RUNTIME = (
    " Optional config_id / runtime_id select configurations[] / runtimes[] "
    "(defaults: configuration default:true or sole; runtime global default:true)."
)
_EXTENSION = (
    " Optional extension_id selects nested configurations[].extensions[] "
    "by id or name (metadata on src/cfe/…; #112). "
    "Standalone type=extension uses config_id (source already under src/cfe)."
)
_PUBLISH_PROFILE = (
    " Optional profile selects publish.profiles id (default: publish.default)."
    " Optional backend (ibsrv|webinst) selects/ensures a profile by backend:"
    " on publish.up creates local-<backend> in project.yaml if missing."
)
_TEST_SUITE = (
    " Optional suite selects configurations[].tests[] id "
    "(without it — all suites of the selected config)."
)
_WRITE_TYPES = (
    "Write types (23 Meta DSL + Subsystem): " + WRITE_OBJECT_TYPES_HELP + "."
)
_DEBUG_STATEFUL = (
    " Stateful debug session under .1c-dev/debug/ (session.json + ping worker). "
    "One active session per project; use debug.forceDetach if stuck. "
    "Does not auto-start runtime — call runtime.start(debug=true) first when needed."
)
_DEBUG_COMMON = _DEBUG_STATEFUL + _CONFIG_RUNTIME + _PATH_SCOPE + _NO_SHELL


def _parse_breakpoint_lines(lines: str | list[int]) -> list[int] | DebugResult:
    """Normalize MCP lines (CSV string or int list) for run_breakpoint_set."""
    if isinstance(lines, list):
        try:
            return [int(n) for n in lines]
        except (TypeError, ValueError):
            return DebugResult(
                status="failed",
                diagnostics=[
                    diag_error(
                        "lines must be integers or a comma-separated string",
                        code=CODE_PROJECT,
                        source=SOURCE_DEBUG,
                    )
                ],
                exit_code=PROJECT_ERROR,
            )
    parsed: list[int] = []
    for part in str(lines).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            parsed.append(int(part))
        except ValueError:
            return DebugResult(
                status="failed",
                diagnostics=[
                    diag_error(
                        f"invalid breakpoint line: {part!r}",
                        code=CODE_PROJECT,
                        source=SOURCE_DEBUG,
                    )
                ],
                exit_code=PROJECT_ERROR,
            )
    return parsed


def _parse_update_operations(
    operations: list[dict[str, Any]] | None,
) -> list[EditOp] | MetadataResult:
    """Parse MCP operations[] into EditOp list, or return an error result."""
    if not operations:
        return MetadataResult(
            status="error",
            diagnostics=[
                {
                    "severity": "error",
                    "code": "1CM002",
                    "message": "Список операций пуст",
                    "source": "metadata",
                }
            ],
        )
    result: list[EditOp] = []
    for item in operations:
        if not isinstance(item, dict):
            return MetadataResult(
                status="error",
                diagnostics=[
                    {
                        "severity": "error",
                        "code": "1CM002",
                        "message": "Элемент operations должен быть объектом {op, value}",
                        "source": "metadata",
                    }
                ],
            )
        try:
            result.append(edit_op_from_dict(item))
        except ValueError as exc:
            return MetadataResult(
                status="error",
                diagnostics=[
                    {
                        "severity": "error",
                        "code": "1CM002",
                        "message": str(exc),
                        "source": "metadata",
                    }
                ],
            )
    return result


def register_tools(server: FastMCP) -> None:
    """Register agent-facing tools on the given FastMCP server."""

    @server.tool(
        name="project.get",
        description=(
            "Read and validate the 1C project (.1c-dev/project.yaml) and return "
            "structured JSON including home, root, "
            "manifest_path, runtimes, summary (configurations/runtimes/defaults), "
            "and the full manifest."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def project_get(path: str | None = None) -> dict[str, Any]:
        result = validate_project(resolve_path(path))
        return result.to_payload(include_manifest=True)

    @server.tool(
        name="project.list",
        description=(
            "Scan downward from path for nested 1C projects (.1c-dev/project.yaml) "
            "with a limited depth (monorepo discovery). "
            "Returns a list of projects with root/home/manifest_path."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def project_list_tool(
        path: str | None = None,
        depth: int = 4,
    ) -> dict[str, Any]:
        results = list_projects(resolve_path(path), max_depth=depth)
        return {
            "status": "ok",
            "projects": [r.to_payload(include_manifest=False) for r in results],
        }

    @server.tool(
        name="project.init",
        description=(
            "Bootstrap an empty 1C project scope "
            "(.1c-dev/project.yaml schema 2 with empty configurations[]/runtimes[], "
            "AGENTS/gitignore, IDE MCP + rules). Does NOT create XML configuration — "
            "use configuration.add (or pass config=name for DX sugar). "
            "type: configuration (default) or extension (standalone). "
            "ide_target: all (default), cursor, kilocode, or none."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def project_init(
        path: str | None = None,
        type: str = "configuration",
        name: str | None = None,
        config: str | None = None,
        force: bool = False,
        ide_target: str = "all",
    ) -> dict[str, Any]:
        result = init_project(
            resolve_path(path),
            project_type=type,
            name=name,
            force=force,
            ide_target=ide_target,
            config=config,
        )
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="configuration.add",
        description=(
            "Add a configuration to the project scope: scaffold XML under "
            "src/<id>/ (or path), append configurations[], and create linked "
            "runtime under .1c-dev/runtime/<id> (with_runtime default true). "
            "First configuration becomes default."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_add_tool(
        path: str | None = None,
        id: str | None = None,
        name: str | None = None,
        source_path: str | None = None,
        set_default: bool = False,
        with_runtime: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        result = add_configuration(
            resolve_path(path),
            config_id=id,
            name=name,
            source_path=source_path,
            set_default=True if set_default else None,
            with_runtime=with_runtime,
            force=force,
        )
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="configuration.import",
        description=(
            "Import a .cf configuration into XML source via ibcmd "
            "(load → apply → export). Ensures empty .1c-dev/project.yaml "
            "(schema 2) if missing; registers configuration + runtime when "
            "needed (same path as configuration.add, without empty XML scaffold). "
            "Provide either from_path (.cf file) or from_template (id from "
            "templates.list with Source .cf). Refuses to overwrite existing "
            "Configuration.xml unless force=true. "
            "Set break_support=true to strip ParentConfigurations* support "
            "artifacts after export (vendor update will no longer be possible). "
            "Does not write AGENTS.md, IDE MCP configs, or rules "
            "(use ide.configure for that)."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_import_tool(
        from_path: str | None = None,
        from_template: str | None = None,
        path: str | None = None,
        id: str | None = None,
        source_path: str | None = None,
        force: bool = False,
        break_support: bool = False,
        with_runtime: bool = True,
    ) -> dict[str, Any]:
        result = run_import(
            resolve_path(path),
            from_path=from_path,
            from_template=from_template,
            force=force,
            break_support=break_support,
            config_id=id,
            source_path=source_path,
            with_runtime=with_runtime,
        )
        return result.to_payload()

    @server.tool(
        name="configuration.list",
        description=(
            "List configurations in the project scope "
            "(id, path, default, extension ids)."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_list_tool(path: str | None = None) -> dict[str, Any]:
        return list_configurations(resolve_path(path)).to_payload()

    @server.tool(
        name="configuration.get",
        description=(
            "Get one configuration and its linked runtimes by id."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_get_tool(
        path: str | None = None,
        id: str = "",
    ) -> dict[str, Any]:
        result = get_configuration(resolve_path(path), config_id=id)
        return result.to_payload(include_manifest=True)

    @server.tool(
        name="configuration.remove",
        description=(
            "Remove a configuration from the manifest. Requires yes=true. "
            "Optional wipe_source / wipe_runtime."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_remove_tool(
        path: str | None = None,
        id: str = "",
        yes: bool = False,
        wipe_source: bool = False,
        wipe_runtime: bool = False,
    ) -> dict[str, Any]:
        result = remove_configuration(
            resolve_path(path),
            config_id=id,
            yes=yes,
            wipe_source=wipe_source,
            wipe_runtime=wipe_runtime,
        )
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="configuration.set-default",
        description=(
            "Set the default configuration (and align default runtime) by id."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def configuration_set_default_tool(
        path: str | None = None,
        id: str = "",
    ) -> dict[str, Any]:
        result = set_default_configuration(resolve_path(path), config_id=id)
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="extension.add",
        description=(
            "Add an extension to an existing configuration project. "
            "Default: scaffold src/cfe/<id>/ (XML) and append "
            "configurations[].extensions[]. "
            "With from_cfe: load .cfe into a scratch IB via ibcmd "
            "(config load --extension → apply → export) into src/cfe/<id>/ "
            "as source.format=xml (binary .cfe is not copied into src). "
            "With source_path: register existing XML/EDT layout without scaffold "
            "(external path allowed only for purpose=tests, ADR-034). "
            "Mutually exclusive with from_cfe. "
            "format: xml (default) or edt — edt runs source.convert after "
            "XML scaffold/.cfe export (extensions[].source.format=edt, "
            "path stays src/cfe/<id>/). "
            "purpose: product (default), tests, or other. "
            "suite: when purpose=tests, wire configurations[].tests (default unit). "
            "Requires at least one configuration (use configuration.add first)."
            + _PATH_SCOPE
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def extension_add_tool(
        path: str | None = None,
        id: str | None = None,
        name: str | None = None,
        purpose: str = "product",
        config_id: str | None = None,
        force: bool = False,
        from_cfe: str | None = None,
        source_path: str | None = None,
        format: str = "xml",
        suite: str | None = "unit",
    ) -> dict[str, Any]:
        result = add_extension(
            resolve_path(path),
            ext_id=id,
            name=name,
            purpose=purpose,
            config_id=config_id,
            force=force,
            from_cfe=from_cfe,
            source_path=source_path,
            format=format,
            suite=suite,
        )
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="extension.list",
        description=(
            "List extensions installed in the selected/default file IB "
            "(ibcmd extension list)."
            + _PATH_SCOPE
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def extension_list_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_extension_list(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="templates.roots",
        description=(
            "List platform configuration template directories (tmplts): "
            "ConfigurationTemplatesLocation from 1cestart.cfg plus OS defaults. "
            "Not related to git templates/configuration/ in this monorepo."
            + _NO_SHELL
        ),
    )
    def templates_roots_tool() -> dict[str, Any]:
        return templates_roots().to_payload()

    @server.tool(
        name="templates.list",
        description=(
            "List installed platform configuration templates by scanning *.mft "
            "under tmplts roots. Returns id, vendor, name, version, Source "
            "(.cf/.dt/.cfu), sourcePath. Optional filters: vendor, name, version, "
            "source_kind (cf|dt|cfu), query. Use id with templates.get or later "
            "configuration.import --from-template."
            + _NO_SHELL
        ),
    )
    def templates_list_tool(
        vendor: str | None = None,
        name: str | None = None,
        version: str | None = None,
        source_kind: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        return templates_list(
            vendor=vendor,
            name=name,
            version=version,
            source_kind_filter=source_kind,
            query=query,
        ).to_payload()

    @server.tool(
        name="templates.get",
        description=(
            "Get one platform template by stable id from templates.list "
            "(vendor/name/version/section + Source path)."
            + _NO_SHELL
        ),
    )
    def templates_get_tool(id: str = "") -> dict[str, Any]:
        return templates_get(id).to_payload()

    @server.tool(
        name="ide.configure",
        description=(
            "Configure IDE MCP configs and rules (cursor/kilocode), AGENTS.md, "
            "and .gitignore for an existing 1C project. "
            "path = scope root (manifest / gitignore / AGENTS). "
            "ide_root = where to write .cursor/.kilo (default = path). "
            "agents: auto (AGENTS only when ide_root=path), scope (always in path), "
            "none (skip AGENTS). "
            "target: all (default), cursor, kilocode, or none. "
            "Without force: merge AGENTS managed block (<!-- BEGIN 1c-dev -->), "
            "merge missing MCP servers and .gitignore lines, create/update managed "
            "IDE rules (managedBy / managed-by markers); skip foreign same-name rules."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def ide_configure_tool(
        path: str | None = None,
        ide_root: str | None = None,
        target: str = "all",
        force: bool = False,
        agents: str = "auto",
    ) -> dict[str, Any]:
        result = configure_ide(
            resolve_path(path),
            ide_root=resolve_path(ide_root) if ide_root else None,
            target=target,
            force=force,
            agents=agents,
        )
        return result.to_payload(include_manifest=False)

    @server.tool(
        name="project.clean",
        description=(
            "DESTRUCTIVE: wipe project XML source (default configuration source.path) "
            "and the entire .1c-dev/runtime/ directory (file IB, ibcmd-data, client state). "
            "Requires yes=true. Does not touch .1c-dev/project.yaml, AGENTS.md, IDE MCP "
            "configs, IDE rules, .gitignore, or git. Stops a live runtime client first. "
            "Idempotent if already empty. Typical follow-up: configuration.import or init."
            " Optional config_id/runtime_id wipe only that source/runtime; "
            "without them wipe default source and entire .1c-dev/runtime/."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def project_clean_tool(
        yes: bool = False,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_clean(
            resolve_path(path),
            yes=yes,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.list",
        description=(
            "List metadata objects in project XML source as IR summaries "
            "({type, name, qname, synonym?}). Use to survey the configuration "
            "before get/update/create/delete. Works from source without the 1C platform."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def metadata_list(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        result = list_metadata(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.get",
        description=(
            "Get full Metadata IR for one object by qualified name "
            "(e.g. Catalog.Products). Call before metadata.update to inspect "
            "existing attributes/tabular sections/values. Works from source "
            "without the 1C platform."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _NO_SHELL
        ),
    )
    def metadata_get(
        qualified_name: str,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        result = get_metadata(
            resolve_path(path),
            qualified_name,
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.find",
        description=(
            "Find metadata objects by substring of name or synonym. "
            "Returns IR summaries like metadata.list. Prefer over list when "
            "looking for a specific object."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _NO_SHELL
        ),
    )
    def metadata_find(
        query: str,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        result = find_metadata(
            resolve_path(path),
            query,
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.create",
        description=(
            "Create a new metadata object in XML source (does not modify existing "
            "objects — use metadata.update for that). "
            + _WRITE_TYPES
            + " Pass qualified_name "
            "(e.g. Catalog.Products, Enum.Statuses, CommonModule.SalesServer, "
            "Subsystem.Main, Constant.VATRate, DefinedType.CounterpartyRef, "
            "Report.Sales, DataProcessor.ImportData, ScheduledJob.Cleanup, "
            "EventSubscription.ProductsBeforeWrite, HTTPService.API, "
            "WebService.DataExchange, AccountingRegister.Accounting, "
            "CalculationRegister.Salary, ChartOfCharacteristicTypes.Properties, "
            "ChartOfAccounts.MainAccounts, ChartOfCalculationTypes.MainCalcs, "
            "BusinessProcess.Approval, Task.Todo, ExchangePlan.Main, "
            "DocumentJournal.Docs); "
            "optional synonym; "
            "attribute/dimension/resource shape: "
            "{name, type, length?/precision?/scale?/reference?, synonym?}; "
            "type enum: String|Number|Boolean|Date|Ref "
            "(Ref requires reference QName, e.g. Catalog.Products — "
            "not CatalogRef.Products in type); "
            'example Ref: {"name":"Product","type":"Ref",'
            '"reference":"Catalog.Products"}; '
            "for Catalog/Document/Report/DataProcessor/Charts/BusinessProcess/"
            "Task/ExchangePlan: "
            "attributes and tabular_sections; "
            "for Enum: values [{name, synonym?}]; "
            "for registers: dimensions and resources (same shape as attributes); "
            "for AccountingRegister: required chart_of_accounts "
            "(ChartOfAccounts.Name); "
            "for CalculationRegister: required chart_of_calculation_types "
            "(ChartOfCalculationTypes.Name); "
            "for ChartOfCharacteristicTypes: optional value_type / value_types; "
            "for ChartOfAccounts: optional accounting_flags and "
            "ext_dimension_accounting_flags (same shape as attributes); "
            "for BusinessProcess: optional task (Task.Name); "
            "for Task: optional addressing_attributes (same shape as attributes); "
            "for ExchangePlan: optional content [Type.Name] "
            "(applied via add-exchange-content; AutoRecord=Deny in xml-gen); "
            "for DocumentJournal: optional registered_documents [Document.Name] "
            "and columns [{name, references[]}]; "
            "for CommonModule: optional flags server, client "
            "(→ clientManagedApplication), client_ordinary_application, "
            "server_call, external_connection, privileged, global, "
            "return_values_reuse (DontUse|DuringRequest|DuringSession). "
            "BSL body is not written (empty Module.bsl). "
            "for Subsystem: optional content [Type.Name], children [Name], "
            "include_in_command_interface; "
            "for Constant: optional value_type {type, length?/precision?/…}; "
            "for DefinedType: value_type or value_types "
            "[{type, …}, …] (required); "
            "for ScheduledJob: optional method_name "
            "(CommonModule.Name.Method), use, description, key, predefined, "
            "restart_count_on_failure, restart_interval_on_failure; "
            "for EventSubscription: optional handler "
            "(CommonModule.Name.Method), event, source [Type.Name, …]; "
            "for HTTPService: optional root_url, reuse_sessions "
            "(DontUse|Use|AutoUse), session_max_age, url_templates "
            "{Name: {template, methods{Name: GET|POST|…}}}; "
            "for WebService: optional namespace, xdto_packages, reuse_sessions, "
            "session_max_age, operations "
            "{Name: {returnType?, handler?, parameters?}}."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _NO_SHELL
        ),
    )
    def metadata_create(
        qualified_name: str,
        synonym: str | None = None,
        attributes: list[dict[str, Any]] | None = None,
        tabular_sections: list[dict[str, Any]] | None = None,
        values: list[dict[str, Any]] | None = None,
        dimensions: list[dict[str, Any]] | None = None,
        resources: list[dict[str, Any]] | None = None,
        server: bool | None = None,
        client: bool | None = None,
        client_ordinary_application: bool | None = None,
        server_call: bool | None = None,
        external_connection: bool | None = None,
        privileged: bool | None = None,
        global_: bool | None = None,
        return_values_reuse: str | None = None,
        content: list[str] | None = None,
        children: list[str] | None = None,
        include_in_command_interface: bool | None = None,
        value_type: dict[str, Any] | str | None = None,
        value_types: list[dict[str, Any] | str] | None = None,
        method_name: str | None = None,
        use: bool | None = None,
        description: str | None = None,
        key: str | None = None,
        predefined: bool | None = None,
        restart_count_on_failure: int | None = None,
        restart_interval_on_failure: int | None = None,
        handler: str | None = None,
        event: str | None = None,
        source: list[str] | None = None,
        root_url: str | None = None,
        reuse_sessions: str | None = None,
        session_max_age: int | None = None,
        url_templates: dict[str, Any] | None = None,
        namespace: str | None = None,
        xdto_packages: str | None = None,
        operations: dict[str, Any] | None = None,
        chart_of_accounts: str | None = None,
        chart_of_calculation_types: str | None = None,
        accounting_flags: list[dict[str, Any]] | None = None,
        ext_dimension_accounting_flags: list[dict[str, Any]] | None = None,
        task: str | None = None,
        addressing_attributes: list[dict[str, Any]] | None = None,
        columns: list[dict[str, Any]] | None = None,
        registered_documents: list[str] | None = None,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            data: dict[str, Any] = {}
            if attributes:
                data["attributes"] = list(attributes)
            if synonym:
                data["synonym"] = synonym
            if tabular_sections:
                data["tabularSections"] = list(tabular_sections)
            if values:
                data["values"] = list(values)
            if dimensions:
                data["dimensions"] = list(dimensions)
            if resources:
                data["resources"] = list(resources)
            if accounting_flags:
                data["accountingFlags"] = list(accounting_flags)
            if ext_dimension_accounting_flags:
                data["extDimensionAccountingFlags"] = list(
                    ext_dimension_accounting_flags
                )
            if task is not None:
                data["task"] = task
            if addressing_attributes:
                data["addressingAttributes"] = list(addressing_attributes)
            if columns:
                data["columns"] = list(columns)
            if registered_documents:
                data["registeredDocuments"] = list(registered_documents)
            if server is not None:
                data["server"] = server
            if client is not None:
                data["client"] = client
            if client_ordinary_application is not None:
                data["clientOrdinaryApplication"] = client_ordinary_application
            if server_call is not None:
                data["serverCall"] = server_call
            if external_connection is not None:
                data["externalConnection"] = external_connection
            if privileged is not None:
                data["privileged"] = privileged
            if global_ is not None:
                data["global"] = global_
            if return_values_reuse is not None:
                data["returnValuesReuse"] = return_values_reuse
            if content:
                data["content"] = list(content)
            if children:
                data["children"] = list(children)
            if include_in_command_interface is not None:
                data["includeInCommandInterface"] = include_in_command_interface
            if value_type is not None:
                data["valueType"] = value_type
            if value_types:
                data["valueTypes"] = list(value_types)
            if method_name is not None:
                data["methodName"] = method_name
            if use is not None:
                data["use"] = use
            if description is not None:
                data["description"] = description
            if key is not None:
                data["key"] = key
            if predefined is not None:
                data["predefined"] = predefined
            if restart_count_on_failure is not None:
                data["restartCountOnFailure"] = restart_count_on_failure
            if restart_interval_on_failure is not None:
                data["restartIntervalOnFailure"] = restart_interval_on_failure
            if handler is not None:
                data["handler"] = handler
            if event is not None:
                data["event"] = event
            if source:
                data["source"] = list(source)
            if root_url is not None:
                data["rootURL"] = root_url
            if reuse_sessions is not None:
                data["reuseSessions"] = reuse_sessions
            if session_max_age is not None:
                data["sessionMaxAge"] = session_max_age
            if url_templates:
                data["urlTemplates"] = dict(url_templates)
            if namespace is not None:
                data["namespace"] = namespace
            if xdto_packages is not None:
                data["xdtoPackages"] = xdto_packages
            if operations:
                data["operations"] = dict(operations)
            if chart_of_accounts is not None:
                data["chartOfAccounts"] = chart_of_accounts
            if chart_of_calculation_types is not None:
                data["chartOfCalculationTypes"] = chart_of_calculation_types
            # type/name come from qualified_name (validated inside catalog_from_json)
            catalog = catalog_from_json(data, qualified_name=qualified_name)
            if synonym and not catalog.synonym:
                catalog.synonym = synonym
        except IrError as exc:
            return MetadataResult(
                status="error",
                diagnostics=[
                    {
                        "severity": "error",
                        "code": exc.code,
                        "message": exc.message,
                        "source": "metadata",
                    }
                ],
            ).to_payload()
        result = create_metadata(
            resolve_path(path),
            catalog,
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.update",
        description=(
            "Apply edit operations to an existing metadata object. Prefer "
            "metadata.get first. "
            + _WRITE_TYPES
            + " Pass operations as [{op, value}, …]: "
            "add-attribute / modify-attribute / remove-attribute; "
            "add-ts / modify-ts / remove-ts; add-ts-attribute / remove-ts-attribute; "
            "add-enumValue / modify-enumValue / remove-enumValue; "
            "add-dimension / modify-dimension / remove-dimension; "
            "add-resource / modify-resource / remove-resource; "
            "modify-property; set-flag (CommonModule sugar → modify-property); "
            "for Subsystem: add-content / remove-content / add-child / "
            "remove-child / set-property; "
            "for ExchangePlan: add-exchange-content (value Type.Name; "
            "AutoRecord=Deny in pinned xml-gen). "
            "Examples: {op:'add-attribute', value:'Price:Number(15,2)'}, "
            "{op:'modify-attribute', value:'Price: synonym=Цена'}, "
            "{op:'set-flag', value:'server=true'}, "
            "{op:'modify-property', value:'registerRecords=AccumulationRegister.X'} "
            "(XML: RegisterRecords; camelCase registerRecords нормализуется; "
            "EDT: registerRecords — известный gap 1CS010). "
            "(EDT: value = one qname, comma-separated list, or JSON array; "
            "scalar CommonModule flags unchanged), "
            "{op:'add-content', value:'Catalog.Products'}, "
            "{op:'add-exchange-content', value:'Catalog.Products'}. "
            "Does not create new objects — use metadata.create."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _NO_SHELL
        ),
    )
    def metadata_update(
        qualified_name: str,
        operations: list[dict[str, Any]] | None = None,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        parsed = _parse_update_operations(operations)
        if isinstance(parsed, MetadataResult):
            parsed.object = qualified_name
            return parsed.to_payload()
        result = update_metadata(
            resolve_path(path),
            qualified_name,
            parsed,
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="metadata.delete",
        description=(
            "Delete a whole metadata object from XML source by qualified name "
            "(e.g. Catalog.Products, Subsystem.Main, Constant.VATRate). "
            + _WRITE_TYPES
            + " Removes object artifacts and Configuration.xml registration. "
            "Does not cascade references. Prefer metadata.get first. "
            "To remove attributes/tabular sections/values use metadata.update "
            "remove-* ops instead."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _NO_SHELL
        ),
    )
    def metadata_delete(
        qualified_name: str,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        extension_id: str | None = None,
    ) -> dict[str, Any]:
        result = delete_metadata(
            resolve_path(path),
            qualified_name,
            config_id=config_id,
            runtime_id=runtime_id,
            extension_id=extension_id,
        )
        return result.to_payload()

    @server.tool(
        name="source.convert",
        description=(
            "Convert configuration or nested extension source between Designer "
            "XML and EDT (1cedtcli import/export) and update source.format in "
            "the manifest. to: 'edt' or 'xml'. Without extension_id — only "
            "configurations[].source. With extension_id (id or name) — only "
            "that extensions[].source (main config untouched; no silent "
            "all-extensions). Optional force=true for idempotent no-op when "
            "format already matches. Optional platform_version for 1cedtcli "
            "import (default: platform.version from the manifest). source.path "
            "is preserved (extension EDT root is typically src/cfe/<id>/); "
            "when path is '.' preserves .1c-dev/.git while swapping format "
            "contents. After convert use the same metadata.*/build/check tools "
            "(no rename). Requires 1cedtcli ≥2025.1. Diagnostics codes match "
            "CLI (1CS001/1CS002 env; 1CS009/layout project; 1CS005/6/7 runtime)."
            + _CONFIG_RUNTIME
            + _EXTENSION
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def source_convert_tool(
        to: str,
        path: str | None = None,
        config_id: str | None = None,
        extension_id: str | None = None,
        force: bool = False,
        platform_version: str | None = None,
    ) -> dict[str, Any]:
        result = run_convert(
            resolve_path(path),
            to=cast(ConvertTarget, to),
            config_id=config_id,
            extension_id=extension_id,
            force=force,
            platform_version=platform_version,
        )
        return result.to_payload()

    @server.tool(
        name="build",
        description=(
            "Load configuration into a file infobase via ibcmd, then each "
            "nested configurations[].extensions[] (XML import or .cfe load) "
            "with --extension. For source.format=edt: 1cedtcli export to "
            ".1c-dev/export/<config-id>/ then the same ibcmd path. "
            "Optional artifact='cf' exports a .cf file for the main configuration."
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def build_tool(
        path: str | None = None,
        artifact: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_build(
            resolve_path(path),
            artifact=artifact,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="check",
        description=(
            "Run platform check on an existing file IB: ibcmd metadata check, then "
            "Designer /CheckModules (default mode Server). Single pass without "
            "platform -Extension; what is covered (main vs extensions) is up to "
            "the platform. Requires a prior successful build, ibcmd, and 1cv8. "
            "Optional modes: list of CheckModules contexts "
            "(Server, ThinClient, WebClient, …). "
            "Do not invoke Designer/Configurator manually — use this tool."
            + _NO_SHELL
        ),
    )
    def check_tool(
        path: str | None = None,
        modes: list[str] | None = None,
    ) -> dict[str, Any]:
        result = run_check(resolve_path(path), modes=modes)
        return result.to_payload()

    @server.tool(
        name="runtime.start",
        description=(
            "Detach-start the 1C ENTERPRISE client against the project file IB. "
            "client=thick uses 1cv8; client=thin uses 1cv8c (default thick). "
            "Requires a prior build or runtime load. "
            "With debug=true: ensure dbgs + attach, then spawn with HTTP "
            "/Debug -http -attach + DebuggerURL. Optional breakpoints like "
            "'path/to.bsl:line' (set BP + arm targets); breakpoints requires "
            "debug=true. Optional debugger_url override."
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def runtime_start_tool(
        path: str | None = None,
        client: str = "thick",
        debug: bool = False,
        debugger_url: str | None = None,
        breakpoints: list[str] | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_start(
            resolve_path(path),
            client=client,
            debug=debug,
            debugger_url=debugger_url,
            breakpoints=breakpoints,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="runtime.stop",
        description=(
            "Stop the detached ENTERPRISE client previously started via runtime.start."
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def runtime_stop_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_stop(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="runtime.status",
        description=(
            "Report whether the detached ENTERPRISE client is running "
            "(pid, mode, client, debug.enabled)."
            + _CONFIG_RUNTIME
            + _NO_SHELL
        ),
    )
    def runtime_status_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_status(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="publish.up",
        description=(
            "Start publish backend for a file IB (ibsrv HTTP or webinst+user Apache). "
            "Idempotent: if pid is alive, returns existing url. "
            "Pass backend=ibsrv|webinst to select or auto-create local-<backend> profile."
            + _PUBLISH_PROFILE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def publish_up_tool(
        path: str | None = None,
        profile: str | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        result = run_publish_up(
            resolve_path(path), profile_id=profile, backend=backend
        )
        return result.to_payload()

    @server.tool(
        name="publish.down",
        description=(
            "Stop publish backend for the profile (TERM/KILL) and clear stale pid; "
            "webinst also unpublishes from httpd.conf."
            + _PUBLISH_PROFILE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def publish_down_tool(
        path: str | None = None,
        profile: str | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        result = run_publish_down(
            resolve_path(path), profile_id=profile, backend=backend
        )
        return result.to_payload()

    @server.tool(
        name="publish.status",
        description=(
            "Report whether publish backend for the profile is running (pid, url)."
            + _PUBLISH_PROFILE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def publish_status_tool(
        path: str | None = None,
        profile: str | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        result = run_publish_status(
            resolve_path(path), profile_id=profile, backend=backend
        )
        return result.to_payload()

    @server.tool(
        name="publish.url",
        description=(
            "Return the HTTP publish URL for the profile "
            "(ibsrv: http://{host}:{port}{base}; "
            "webinst: http://{host}:{port}/{wsdir}; "
            "host is 127.0.0.1 when profile.address is a wildcard bind)."
            + _PUBLISH_PROFILE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def publish_url_tool(
        path: str | None = None,
        profile: str | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        result = run_publish_url(
            resolve_path(path), profile_id=profile, backend=backend
        )
        return result.to_payload()

    @server.tool(
        name="docs.search",
        description=(
            "Search the local platform syntax-help index (bsl-context) for the "
            "project's platform.version. Builds the index lazily on first use. "
            "Returns hits with name/kind/snippet. Prefer over guessing API names."
            + _NO_SHELL
        ),
    )
    def docs_search_tool(
        query: str,
        path: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        result = search_docs(resolve_path(path), query, limit=limit)
        return result.to_payload()

    @server.tool(
        name="docs.get",
        description=(
            "Get a full syntax-help entry by name or Owner.Member "
            "(e.g. Массив, Массив.Добавить). Uses the project's platform.version "
            "index; builds it lazily on first use."
            + _NO_SHELL
        ),
    )
    def docs_get_tool(
        name: str,
        path: str | None = None,
    ) -> dict[str, Any]:
        result = get_docs(resolve_path(path), name)
        return result.to_payload()

    @server.tool(
        name="test.discover",
        description=(
            "Static inventory of test suites / extensions / modules with "
            "exported ИсполняемыеСценарии from purpose:tests sources. "
            "Does not touch the platform or IB. Does not call build."
            + _CONFIG_RUNTIME
            + _TEST_SUITE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_discover_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        suite: str | None = None,
    ) -> dict[str, Any]:
        result = discover_tests(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
            suite_id=suite,
        )
        return result.to_payload()

    @server.tool(
        name="test.list",
        description=(
            "Best-effort list of tests: prefer the last saved report, else "
            "discover modules (may be incomplete on a clean project)."
            + _CONFIG_RUNTIME
            + _TEST_SUITE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_list_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        suite: str | None = None,
    ) -> dict[str, Any]:
        result = list_tests(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
            suite_id=suite,
        )
        return result.to_payload()

    @server.tool(
        name="test.run",
        description=(
            "Run selected (or all) YaXUnit suites in one 1cv8 process. "
            "Does not call build — prepare the IB with build first. "
            "Implicit ensure loads YAXUNIT from toolchain cache and clears "
            "safe-mode unless no_runner_ensure=true. "
            "With debug=true: non-blocking (status=running + pid); optional "
            "breakpoints like 'path/to.bsl:line'; then debug.wait for stops "
            "and test.wait for jUnit. breakpoints requires debug=true. "
            "Needs live DISPLAY (no xvfb) when debug=true. "
            "Optional timeout overrides RunUnitTests wall-clock limit "
            f"(default {DEFAULT_TEST_RUN_TIMEOUT_SEC:g}s)."
            + _CONFIG_RUNTIME
            + _TEST_SUITE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_run_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        suite: str | None = None,
        no_runner_ensure: bool = False,
        debug: bool = False,
        debugger_url: str | None = None,
        breakpoints: list[str] | None = None,
        timeout: float = DEFAULT_TEST_RUN_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        result = run_tests(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
            suite_id=suite,
            timeout=timeout,
            skip_runner_ensure=no_runner_ensure,
            debug=debug,
            debugger_url=debugger_url,
            breakpoints=breakpoints,
        )
        return result.to_payload()

    @server.tool(
        name="test.runOne",
        description=(
            "Run a single test Module.Method[.Context] via YaXUnit filter.tests. "
            "Does not call build — prepare the IB with build first. "
            "Pass suite when the module name is ambiguous across extensions. "
            "Implicit ensure loads YAXUNIT from toolchain cache unless "
            "no_runner_ensure=true. "
            "debug=true / breakpoints / debugger_url — same as test.run (#147). "
            "Optional timeout overrides RunUnitTests wall-clock limit "
            f"(default {DEFAULT_TEST_RUN_TIMEOUT_SEC:g}s)."
            + _CONFIG_RUNTIME
            + _TEST_SUITE
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_run_one_tool(
        name: str,
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
        suite: str | None = None,
        no_runner_ensure: bool = False,
        debug: bool = False,
        debugger_url: str | None = None,
        breakpoints: list[str] | None = None,
        timeout: float = DEFAULT_TEST_RUN_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        result = run_one_test(
            name,
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
            suite_id=suite,
            timeout=timeout,
            skip_runner_ensure=no_runner_ensure,
            debug=debug,
            debugger_url=debugger_url,
            breakpoints=breakpoints,
        )
        return result.to_payload()

    @server.tool(
        name="test.wait",
        description=(
            "After test.run/test.runOne with debug=true: wait for 1cv8 exit, "
            "parse jUnit, write last-result.json, clear run.meta.json, then "
            "teardown debug (detach / our dbgs) like runtime.stop. "
            "Timeout while 1cv8 is still alive does not teardown. "
            "Use after debug.wait / continue when the test client should finish."
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_wait_tool(
        path: str | None = None,
        timeout: float = DEFAULT_TEST_WAIT_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        result = wait_tests(resolve_path(path), timeout=timeout)
        return result.to_payload()

    @server.tool(
        name="test.report",
        description=(
            "Return the last saved structured test result "
            "(.1c-dev/test/last-result.json) from a prior test.run / test.runOne "
            "/ test.wait."
            + _CONFIG_RUNTIME
            + _PATH_SCOPE
            + _NO_SHELL
        ),
    )
    def test_report_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = report_tests(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    # --- debug.* (ADR-031 / #141) ---

    @server.tool(
        name="debug.server.start",
        description=(
            "Start the 1C HTTP Debug Server (dbgs) for the project. "
            "host/port override manifest debug.*; optional password "
            "(else ONEC_DEBUG_PASSWORD)."
            + _DEBUG_COMMON
        ),
    )
    def debug_server_start_tool(
        path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        password: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_server_start(
            resolve_path(path),
            host=host,
            port=port,
            password=password,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.server.stop",
        description=(
            "Stop dbgs if this project started it; also stops background ping."
            + _DEBUG_COMMON
        ),
    )
    def debug_server_stop_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_server_stop(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.server.status",
        description=(
            "Report dbgs pid/url/liveness for the project debug state."
            + _DEBUG_COMMON
        ),
    )
    def debug_server_status_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_server_status(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.attach",
        description=(
            "Attach debug UI to dbgs (attachDebugUI). After runtime.start"
            "(debug=true) dbgs is already live (ensure+attach done); use this "
            "for stepwise flows or re-attach. Optional url/password override; "
            "password else ONEC_DEBUG_PASSWORD."
            + _DEBUG_COMMON
        ),
    )
    def debug_attach_tool(
        path: str | None = None,
        url: str | None = None,
        password: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_attach(
            resolve_path(path),
            url=url,
            password=password,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.detach",
        description=("Detach debug UI from dbgs and clear session state." + _DEBUG_COMMON),
    )
    def debug_detach_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_detach(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.forceDetach",
        description=(
            "Force detach + reset session.json (recovery when detach sticks)."
            + _DEBUG_COMMON
        ),
    )
    def debug_force_detach_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_force_detach(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.targets",
        description=(
            "List attached debug targets and whether metadata index is ready."
            + _DEBUG_COMMON
        ),
    )
    def debug_targets_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_targets(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.breakpoint",
        description=(
            "Set breakpoints. Pass exactly one of: module (+ optional module_type), "
            "file (path to .bsl), or object_id+property_id. "
            "lines: comma-separated string or list of ints."
            + _DEBUG_COMMON
        ),
    )
    def debug_breakpoint_tool(
        lines: str | list[int],
        path: str | None = None,
        module: str | None = None,
        module_type: str = "CommonModule",
        file: str | None = None,
        object_id: str | None = None,
        property_id: str | None = None,
        extension: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        parsed = _parse_breakpoint_lines(lines)
        if isinstance(parsed, DebugResult):
            return parsed.to_payload()
        result = run_breakpoint_set(
            resolve_path(path),
            module=module,
            module_type=module_type,
            lines=parsed,
            extension=extension,
            file=file,
            object_id=object_id,
            property_id=property_id,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.clearBreakpoints",
        description=("Clear all breakpoints in the current debug session." + _DEBUG_COMMON),
    )
    def debug_clear_breakpoints_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_breakpoint_clear(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.wait",
        description=(
            "Wait for a stop (breakpoint/step). Returns immediately if lastStop "
            "is already recorded. Default timeout 30s (override via timeout); "
            "does not hang forever. fresh=true clears lastStop and waits for the "
            "next stop — use only after continue/step when the previous stop was "
            "already handled. Right after test.run*/test.runOne(debug=true) keep "
            "fresh=false (default): the BP stop is often already on disk. "
            "Do not treat 1CD016 as final without checking pid / session.json.lastStop "
            "/ run.meta.json."
            + _DEBUG_COMMON
        ),
    )
    def debug_wait_tool(
        path: str | None = None,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        fresh: bool = False,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_wait(
            resolve_path(path),
            timeout=timeout,
            fresh=fresh,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.continue",
        description=(
            "Continue from the current stop. By default waits for the next stop "
            "(timeout default 30s); set wait=false for fire-and-forget."
            + _DEBUG_COMMON
        ),
    )
    def debug_continue_tool(
        path: str | None = None,
        target_id: str | None = None,
        wait: bool = True,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_continue(
            resolve_path(path),
            target_id=target_id,
            wait=wait,
            timeout=timeout,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.stepIn",
        description=(
            "Step into the called method; waits for the next stop by default "
            "(timeout 30s). wait=false skips waiting."
            + _DEBUG_COMMON
        ),
    )
    def debug_step_in_tool(
        path: str | None = None,
        target_id: str | None = None,
        wait: bool = True,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_step_in(
            resolve_path(path),
            target_id=target_id,
            wait=wait,
            timeout=timeout,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.stepOver",
        description=(
            "Step over to the next line in the current frame; waits for the next "
            "stop by default (timeout 30s)."
            + _DEBUG_COMMON
        ),
    )
    def debug_step_over_tool(
        path: str | None = None,
        target_id: str | None = None,
        wait: bool = True,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_step_over(
            resolve_path(path),
            target_id=target_id,
            wait=wait,
            timeout=timeout,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.stepOut",
        description=(
            "Step out of the current frame; waits for the next stop by default "
            "(timeout 30s). From the outermost frame the program may run to end."
            + _DEBUG_COMMON
        ),
    )
    def debug_step_out_tool(
        path: str | None = None,
        target_id: str | None = None,
        wait: bool = True,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_step_out(
            resolve_path(path),
            target_id=target_id,
            wait=wait,
            timeout=timeout,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.pause",
        description=(
            "[EXPERIMENTAL] Pause via breakOnNextLine — not covered by live "
            "acceptance. Default waits for stop (timeout 30s)."
            + _DEBUG_COMMON
        ),
    )
    def debug_pause_tool(
        path: str | None = None,
        wait: bool = True,
        timeout: float = DEFAULT_WAIT_TIMEOUT_SEC,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_pause(
            resolve_path(path),
            wait=wait,
            timeout=timeout,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.stack",
        description=(
            "Call stack from the last stop (or target_id override)." + _DEBUG_COMMON
        ),
    )
    def debug_stack_tool(
        path: str | None = None,
        target_id: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_stack(
            resolve_path(path),
            target_id=target_id,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.variables",
        description=(
            "Local variables (evalLocalVariables) from the last stop."
            + _DEBUG_COMMON
        ),
    )
    def debug_variables_tool(
        path: str | None = None,
        target_id: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_variables(
            resolve_path(path),
            target_id=target_id,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.evaluate",
        description=(
            "Evaluate a BSL expression (evalExpr) at the last stop." + _DEBUG_COMMON
        ),
    )
    def debug_evaluate_tool(
        expression: str,
        path: str | None = None,
        target_id: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_evaluate(
            resolve_path(path),
            expression=expression,
            target_id=target_id,
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.status",
        description=(
            "Debug summary: server + session + client.meta debug.enabled."
            + _DEBUG_COMMON
        ),
    )
    def debug_status_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_debug_status(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()

    @server.tool(
        name="debug.reloadMetadata",
        description=(
            "Rebuild UUID↔module cache from XML source (+ extensions)."
            + _DEBUG_COMMON
        ),
    )
    def debug_reload_metadata_tool(
        path: str | None = None,
        config_id: str | None = None,
        runtime_id: str | None = None,
    ) -> dict[str, Any]:
        result = run_reload_metadata(
            resolve_path(path),
            config_id=config_id,
            runtime_id=runtime_id,
        )
        return result.to_payload()
