#!/usr/bin/env python3
"""Seed Agent Canvas Settings at compose start (idempotent).

- Provider Connection + LLM profile (local openai-compatible)
- Condenser (max_tokens = input − output headroom; earlier event soft-cap)
- Agent profiles per project under OH_WORKSPACES_ROOT
- MCP: stdio 1c-dev + HTTP siblings (bsl-ls / v8std / mcp-atlassian)

Uses only stdlib (urllib). Runs in the openhands-bootstrap one-shot service.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

OH_API_BASE = os.environ.get("OH_API_BASE", "http://127.0.0.1:3000").rstrip("/")
WAIT_SECS = int(os.environ.get("WAIT_SECS", os.environ.get("MCP_BOOTSTRAP_WAIT_SECS", "180")))
SLEEP_SECS = float(os.environ.get("SLEEP_SECS", "2"))
API_KEY = os.environ.get("LOCAL_BACKEND_API_KEY", "")

LLM_PROVIDER_NAME = os.environ.get("LLM_PROVIDER_NAME", "local-openai")
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openai")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "openai/qwen3.8:27b")
LLM_PROFILE_NAME = os.environ.get("LLM_PROFILE_NAME", "local-qwen")
LLM_NATIVE = os.environ.get("LLM_NATIVE_TOOL_CALLING", "true").lower() in (
    "1",
    "true",
    "yes",
)
# Custom openai/* ids are unknown to LiteLLM → supports_vision=False unless overridden.
# Default true: corp multimodal endpoints (e.g. qwen3.8 VL) need capability_overrides.
LLM_SUPPORTS_VISION = os.environ.get("LLM_SUPPORTS_VISION", "true").lower() in (
    "1",
    "true",
    "yes",
)
LLM_REASONING = os.environ.get("LLM_REASONING_EFFORT", "none")
LLM_MAX_IN = int(os.environ.get("LLM_MAX_INPUT_TOKENS", "210000"))
LLM_MAX_OUT = int(os.environ.get("LLM_MAX_OUTPUT_TOKENS", "32000"))
# Align Canvas conversation_settings with compose OH_CONVERSATION_RUNTIME.
OH_CONVERSATION_RUNTIME = (
    os.environ.get("OH_CONVERSATION_RUNTIME") or "docker"
).strip().lower()

# Condenser: max_tokens = input − reserved (default reserved = output).
# Soft event backstop earlier than Canvas stock (240) — OH has no Kilocode prune.
OH_CONDENSER_MAX_SIZE = int(os.environ.get("OH_CONDENSER_MAX_SIZE", "120"))
OH_CONDENSER_KEEP_FIRST = int(os.environ.get("OH_CONDENSER_KEEP_FIRST", "4"))

MCP_HTTP_SERVERS = os.environ.get("MCP_HTTP_SERVERS", "bsl-ls,v8std,atlassian")
BSL_LS_URL = os.environ.get("MCP_BSL_LS_URL", "http://127.0.0.1:18767/mcp")
V8STD_URL = os.environ.get("MCP_V8STD_URL", "http://127.0.0.1:18766/mcp")
BSL_SEARCH_URL = os.environ.get("MCP_BSL_SEARCH_URL", "http://127.0.0.1:18769/mcp")
ATLASSIAN_URL = os.environ.get("MCP_ATLASSIAN_URL", "http://127.0.0.1:18768/mcp")

OH_WORKSPACES_ROOT = (os.environ.get("OH_WORKSPACES_ROOT") or "").rstrip("/")
OH_DEFAULT_PROJECT = (os.environ.get("OH_DEFAULT_PROJECT") or "").strip()
OH_PROJECT_SLUGS = (os.environ.get("OH_PROJECT_SLUGS") or "").strip()


def log(msg: str) -> None:
    print(f"[oh-bootstrap] {msg}", flush=True)


def _env_int(name: str) -> int | None:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        log(f"WARN: {name}={raw!r} is not an int — ignore")
        return None


def desired_condenser() -> dict[str, Any]:
    """LLM summarizing condenser with headroom under LLM_MAX_INPUT_TOKENS."""
    explicit = _env_int("OH_CONDENSER_MAX_TOKENS")
    if explicit is not None:
        max_tokens = explicit
    else:
        reserved = _env_int("OH_CONDENSER_RESERVED_TOKENS")
        if reserved is None:
            reserved = LLM_MAX_OUT if LLM_MAX_OUT > 0 else 32000
        max_tokens = max(LLM_MAX_IN - reserved, 1)
    # keep_first must be < max_size // 2 (SDK validator).
    keep_first = OH_CONDENSER_KEEP_FIRST
    max_size = OH_CONDENSER_MAX_SIZE
    if max_size < 4:
        max_size = 4
    if keep_first >= max_size // 2:
        keep_first = max(max_size // 2 - 1, 0)
        log(
            f"WARN: OH_CONDENSER_KEEP_FIRST too large for max_size={max_size}; "
            f"clamped to {keep_first}"
        )
    return {
        "condenser_kind": "llm_summarizing",
        "enabled": True,
        "max_size": max_size,
        "max_tokens": max_tokens,
        "keep_first": keep_first,
        "minimum_progress": 0.1,
        "hard_context_reset_max_retries": 5,
        "hard_context_reset_context_scaling": 0.8,
    }


def condenser_matches(cur: Any, wanted: dict[str, Any]) -> bool:
    if not isinstance(cur, dict):
        return False
    for key, val in wanted.items():
        if cur.get(key) != val:
            return False
    return True


def api(
    method: str,
    path: str,
    body: Any | None = None,
) -> tuple[int, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if API_KEY:
        headers["X-Session-API-Key"] = API_KEY
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{OH_API_BASE}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            payload: Any = json.loads(raw) if raw else None
            return resp.status, payload
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw[:500]
        return e.code, payload
    except Exception as e:  # noqa: BLE001 — bootstrap must not crash on net blips
        return 0, str(e)


def wait_ready() -> None:
    deadline = time.time() + WAIT_SECS
    last = 0
    while time.time() < deadline:
        code, _ = api("GET", "/api/settings")
        last = code
        if code == 200:
            log(f"Canvas API ready ({OH_API_BASE})")
            return
        time.sleep(SLEEP_SECS)
    log(f"ERROR: Canvas API not ready after {WAIT_SECS}s (last HTTP {last})")
    sys.exit(1)


def desired_provider_connection() -> dict[str, Any]:
    """Payload for create/update. GET never returns api_key, so bootstrap always writes it."""
    return {
        "display_name": LLM_PROVIDER_NAME,
        "provider": LLM_PROVIDER or "openai",
        "api_key": LLM_API_KEY,
        "base_url": LLM_BASE_URL,
    }


def find_provider_connection(conns: list[Any]) -> dict[str, Any] | None:
    """Pick the seeded connection by display_name; prefer the current base_url if duplicated."""
    named: dict[str, Any] | None = None
    for c in conns:
        if not isinstance(c, dict):
            continue
        name = (c.get("display_name") or "").strip()
        if name != LLM_PROVIDER_NAME:
            continue
        base = (c.get("base_url") or "").rstrip("/")
        if base == LLM_BASE_URL:
            return c
        if named is None:
            named = c
    return named


def ensure_provider_connection() -> str | None:
    if not LLM_BASE_URL:
        log("LLM_BASE_URL empty — skip provider/profile seed")
        return None
    if not LLM_API_KEY:
        log("WARN: LLM_API_KEY empty — skip provider/profile seed (MCP still applied)")
        return None

    code, conns = api("GET", "/api/llm/provider-connections")
    if code != 200:
        log(f"ERROR: list provider-connections HTTP {code}: {conns}")
        return None
    if not isinstance(conns, list):
        conns = []

    body = desired_provider_connection()
    existing = find_provider_connection(conns)
    if existing is not None:
        cid = existing.get("id")
        if not cid:
            log(f"ERROR: provider '{LLM_PROVIDER_NAME}' has no id")
            return None
        # List responses expose api_key_set only. PATCH keeps Canvas in sync with .env
        # after LLM_API_KEY / LLM_BASE_URL / LLM_PROVIDER rotation.
        code, updated = api("PATCH", f"/api/llm/provider-connections/{cid}", body)
        if code not in (200, 201) or not isinstance(updated, dict):
            log(f"ERROR: update provider-connection HTTP {code}: {updated}")
            return None
        log(f"Provider '{LLM_PROVIDER_NAME}' synced (id={cid})")
        return str(cid)

    code, created = api("POST", "/api/llm/provider-connections", body)
    if code not in (200, 201) or not isinstance(created, dict) or not created.get("id"):
        log(f"ERROR: create provider-connection HTTP {code}: {created}")
        return None
    log(f"Provider '{LLM_PROVIDER_NAME}' created (id={created['id']})")
    return str(created["id"])


def ensure_llm_profile(connection_id: str | None) -> None:
    if not connection_id and not LLM_API_KEY:
        return
    if not LLM_BASE_URL:
        return

    code, listing = api("GET", "/api/profiles")
    profiles = []
    if code == 200 and isinstance(listing, dict):
        profiles = listing.get("profiles") or []

    already = False
    for p in profiles:
        if not isinstance(p, dict):
            continue
        if p.get("name") != LLM_PROFILE_NAME:
            continue
        if p.get("model") == LLM_MODEL and (p.get("base_url") or "").rstrip("/") in (
            LLM_BASE_URL,
            "",
        ):
            # Linked connection hides base_url on profile list sometimes —
            # still OK if name+model match
            already = True
            break
        if p.get("model") == LLM_MODEL:
            already = True
            break

    llm: dict[str, Any] = {
        "model": LLM_MODEL,
        "auth_type": "api_key",
        "native_tool_calling": LLM_NATIVE,
        "reasoning_effort": LLM_REASONING,
        "max_input_tokens": LLM_MAX_IN,
        "max_output_tokens": LLM_MAX_OUT,
        "drop_params": True,
        # Force vision for custom openai-compatible multimodal models (LiteLLM
        # registry has no entry → otherwise Canvas refuses image understanding).
        "capability_overrides": {"supports_vision": LLM_SUPPORTS_VISION},
        "disable_vision": not LLM_SUPPORTS_VISION,
    }
    if connection_id:
        llm["provider_connection_id"] = connection_id
    else:
        llm["api_key"] = LLM_API_KEY
        llm["base_url"] = LLM_BASE_URL

    if already:
        log(f"LLM profile '{LLM_PROFILE_NAME}' already present — refresh + activate")
    else:
        log(f"Creating LLM profile '{LLM_PROFILE_NAME}'")

    code, resp = api("POST", f"/api/profiles/{LLM_PROFILE_NAME}", {"llm": llm})
    if code not in (200, 201):
        log(f"ERROR: save profile HTTP {code}: {resp}")
        return
    log(
        f"LLM profile '{LLM_PROFILE_NAME}' saved (HTTP {code}, "
        f"supports_vision={LLM_SUPPORTS_VISION})"
    )

    code, resp = api("POST", f"/api/profiles/{LLM_PROFILE_NAME}/activate", {})
    if code != 200:
        log(f"WARN: activate profile HTTP {code}: {resp}")
    else:
        log(f"LLM profile '{LLM_PROFILE_NAME}' activated")


def ensure_conversation_settings() -> None:
    """Keep conversation runtime / browser panel aligned with compose env."""
    code, settings = api("GET", "/api/settings")
    if code != 200 or not isinstance(settings, dict):
        log(f"WARN: GET settings for conversation HTTP {code}")
        return
    cur = settings.get("conversation_settings")
    if not isinstance(cur, dict):
        cur = {}
    wanted_runtime = OH_CONVERSATION_RUNTIME if OH_CONVERSATION_RUNTIME in (
        "docker",
        "local",
    ) else "docker"
    diff: dict[str, Any] = {}
    if cur.get("default_runtime") != wanted_runtime:
        diff["default_runtime"] = wanted_runtime
    if cur.get("container_browser") is not True:
        diff["container_browser"] = True
    if not diff:
        log(
            f"conversation_settings ok "
            f"(runtime={cur.get('default_runtime')}, browser=on)"
        )
        return
    code, resp = api(
        "PATCH",
        "/api/settings",
        {"conversation_settings_diff": diff},
    )
    if code != 200:
        log(f"WARN: conversation_settings PATCH HTTP {code}: {resp}")
        return
    log(f"conversation_settings updated: {diff}")


def ensure_condenser_settings() -> None:
    """Seed agent_settings.condenser (token headroom + earlier event soft-cap)."""
    wanted = desired_condenser()
    code, settings = api("GET", "/api/settings")
    if code != 200 or not isinstance(settings, dict):
        log(f"WARN: GET settings for condenser HTTP {code}")
        return
    agent = settings.get("agent_settings")
    cur = agent.get("condenser") if isinstance(agent, dict) else None
    if condenser_matches(cur, wanted):
        log(
            f"condenser ok (max_tokens={wanted['max_tokens']}, "
            f"max_size={wanted['max_size']}, keep_first={wanted['keep_first']})"
        )
        return
    code, resp = api(
        "PATCH",
        "/api/settings",
        {"agent_settings_diff": {"condenser": wanted}},
    )
    if code != 200:
        log(f"WARN: condenser PATCH HTTP {code}: {resp}")
        return
    log(
        f"condenser updated: max_tokens={wanted['max_tokens']}, "
        f"max_size={wanted['max_size']}, keep_first={wanted['keep_first']}"
    )


def mcp_entry(settings: dict[str, Any], key: str) -> dict[str, Any] | None:
    # Settings shapes vary; search mcp_config under agent_settings or top-level.
    candidates: list[Any] = [
        settings.get("mcp_config"),
        (settings.get("agent_settings") or {}).get("mcp_config")
        if isinstance(settings.get("agent_settings"), dict)
        else None,
    ]
    for cfg in candidates:
        if isinstance(cfg, dict) and key in cfg and isinstance(cfg[key], dict):
            return cfg[key]
    return None


# Canvas GET /api/settings hides MCP env values; keys stay visible.
_MCP_ENV_REDACTED = "**********"


def _mcp_env_hidden(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    return value == _MCP_ENV_REDACTED or value.startswith("gAAAA")


def mcp_matches(entry: dict[str, Any] | None, wanted: dict[str, Any]) -> bool:
    """True when the seeded MCP contract is already present.

    A description marker is not enough: stdio 1c-dev also needs HOME/XDG_*/DISPLAY.
    Hidden env values cannot be compared, so missing keys still force a replace.
    """
    if not isinstance(entry, dict):
        return False
    if "enabled" in wanted and bool(entry.get("enabled", True)) != bool(wanted["enabled"]):
        return False
    for field in ("transport", "command", "url", "description"):
        if field in wanted and entry.get(field) != wanted[field]:
            return False
    if "args" in wanted and list(entry.get("args") or []) != list(wanted.get("args") or []):
        return False
    wanted_env = wanted.get("env")
    if isinstance(wanted_env, dict):
        cur_env = entry.get("env")
        if not isinstance(cur_env, dict):
            return False
        for env_key, wanted_val in wanted_env.items():
            if env_key not in cur_env:
                return False
            cur_val = cur_env.get(env_key)
            if _mcp_env_hidden(cur_val):
                continue
            if cur_val != wanted_val:
                return False
    return True


def upsert_mcp(key: str, body: dict[str, Any]) -> None:
    code, settings = api("GET", "/api/settings")
    if code != 200 or not isinstance(settings, dict):
        log(f"ERROR: GET settings before MCP '{key}' HTTP {code}")
        return
    if mcp_matches(mcp_entry(settings, key), body):
        log(f"MCP '{key}' already ok — skip")
        return

    if mcp_entry(settings, key) is not None:
        log(f"Replacing MCP '{key}'")
        api("DELETE", f"/api/settings/mcp/{key}")

    log(f"Creating MCP '{key}'")
    code, resp = api("POST", f"/api/settings/mcp/{key}", body)
    if code in (200, 201):
        log(f"MCP '{key}' created (HTTP {code})")
        return

    log(f"Create HTTP {code}; trying PATCH merge")
    patch = {"agent_settings_diff": {"mcp_config": {key: body}}}
    code, resp = api("PATCH", "/api/settings", patch)
    if code != 200:
        log(f"ERROR: upsert '{key}' failed HTTP {code}: {resp}")
        return
    log(f"MCP '{key}' upserted via PATCH")



def ensure_agent_profile_llm_ref() -> None:
    """Point agent profile 'default' at LLM_PROFILE_NAME and seed condenser."""
    code, listing = api("GET", "/api/agent-profiles")
    if code != 200 or not isinstance(listing, dict):
        log(f"WARN: list agent-profiles HTTP {code}: {listing}")
        return
    profiles = listing.get("profiles") or []
    target = None
    for p in profiles:
        if isinstance(p, dict) and p.get("name") == "default":
            target = p
            break
    if not target and profiles:
        target = profiles[0]
    if not target:
        log("WARN: no agent profile to link LLM")
        return
    name = target.get("name") or "default"
    code, detail = api("GET", f"/api/agent-profiles/{name}")
    if code != 200 or not isinstance(detail, dict):
        log(f"WARN: get agent-profile '{name}' HTTP {code}")
        return
    prof = detail.get("profile") if isinstance(detail.get("profile"), dict) else detail
    if not isinstance(prof, dict):
        log("WARN: unexpected agent-profile shape")
        return
    wanted_condenser = desired_condenser()
    llm_ok = prof.get("llm_profile_ref") == LLM_PROFILE_NAME
    condenser_ok = condenser_matches(prof.get("condenser"), wanted_condenser)
    if llm_ok and condenser_ok:
        log(
            f"Agent profile '{name}' already → LLM '{LLM_PROFILE_NAME}' "
            f"+ condenser ok"
        )
        return
    prof = dict(prof)
    prof["llm_profile_ref"] = LLM_PROFILE_NAME
    prof["condenser"] = wanted_condenser
    code, resp = api("POST", f"/api/agent-profiles/{name}", prof)
    if code not in (200, 201):
        log(f"ERROR: save agent-profile HTTP {code}: {resp}")
        return
    log(
        f"Agent profile '{name}' → LLM '{LLM_PROFILE_NAME}', "
        f"condenser max_tokens={wanted_condenser['max_tokens']}"
    )


def list_project_slugs() -> list[str]:
    """Subdirs under OH_WORKSPACES_ROOT that become agent profiles."""
    if not OH_WORKSPACES_ROOT:
        log("WARN: OH_WORKSPACES_ROOT unset — skip project agent profiles")
        return []
    if not os.path.isdir(OH_WORKSPACES_ROOT):
        log(f"WARN: OH_WORKSPACES_ROOT not a directory: {OH_WORKSPACES_ROOT}")
        return []

    allow: set[str] | None = None
    if OH_PROJECT_SLUGS:
        allow = {s.strip() for s in OH_PROJECT_SLUGS.split(",") if s.strip()}

    slugs: list[str] = []
    try:
        names = sorted(os.listdir(OH_WORKSPACES_ROOT))
    except OSError as exc:
        log(f"WARN: cannot list {OH_WORKSPACES_ROOT}: {exc}")
        return []

    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(OH_WORKSPACES_ROOT, name)
        if not os.path.isdir(path):
            continue
        if allow is not None and name not in allow:
            continue
        # Prefer real checkouts / worktrees (.git dir or file); allowlist may omit .git.
        git_meta = os.path.join(path, ".git")
        if allow is None and not (os.path.isdir(git_meta) or os.path.isfile(git_meta)):
            continue
        if name == "default":
            log("WARN: skip project dir named 'default' (reserved agent profile)")
            continue
        slugs.append(name)
    return slugs


def project_system_suffix(slug: str) -> str:
    return (
        f"You are working on project '{slug}'. "
        f"Conversation working directory is /workspace/{slug} "
        f"(git checkout; same tree as /workspaces/{slug}). "
        f"Do all edits under /workspace/{slug}. "
        f"Parent /workspace is not the repository root. "
        f"For BSL LS MCP: list_workspace_folders first; if missing, "
        f'call register_workspace_folder("/workspaces/{slug}") before diagnostics.'
    )


def _profile_dict(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    prof = payload.get("profile") if isinstance(payload.get("profile"), dict) else payload
    return prof if isinstance(prof, dict) else None


def is_seeded_project_agent_profile(prof: dict[str, Any]) -> bool:
    """True for profiles created by ensure_project_agent_profiles (safe prune filter)."""
    suffix = prof.get("system_message_suffix")
    if not isinstance(suffix, str):
        return False
    return (
        "You are working on project '" in suffix
        and (
            "register_workspace_folder(\"/workspaces/" in suffix
            # Legacy marker from earlier nested-workspace wording.
            or "BSL LS path is /workspaces/" in suffix
        )
    )


def prune_stale_project_agent_profiles(keep: set[str]) -> None:
    """Delete seeded project profiles whose slug is no longer in keep (never default)."""
    keep = set(keep) | {"default"}
    code, listing = api("GET", "/api/agent-profiles")
    if code != 200 or not isinstance(listing, dict):
        log(f"WARN: list agent-profiles for prune HTTP {code}: {listing}")
        return
    profiles = listing.get("profiles") or []
    if not isinstance(profiles, list):
        log("WARN: unexpected agent-profiles list shape; skip prune")
        return

    removed: list[str] = []
    for entry in profiles:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name or name in keep:
            continue

        prof = _profile_dict(entry)
        if prof is None or not is_seeded_project_agent_profile(prof):
            # List entries are often summaries — fetch full profile for the marker.
            code_get, detail = api("GET", f"/api/agent-profiles/{name}")
            if code_get != 200:
                continue
            prof = _profile_dict(detail)
            if prof is None or not is_seeded_project_agent_profile(prof):
                continue

        code_del, resp = api("DELETE", f"/api/agent-profiles/{name}")
        if code_del in (200, 204):
            removed.append(name)
            log(f"Agent profile '{name}' removed (not in current project set)")
        else:
            log(f"WARN: delete agent-profile '{name}' HTTP {code_del}: {resp}")

    if removed:
        log(f"OK: pruned stale project agent profiles: {', '.join(removed)}")
    else:
        log("OK: no stale project agent profiles to prune")


def ensure_project_agent_profiles() -> None:
    """Create/update one agent profile per project slug; prune stale seeded ones."""
    slugs = list_project_slugs()
    keep = set(slugs)

    if not slugs:
        log("No project slugs to seed as agent profiles")
    else:
        code, detail = api("GET", "/api/agent-profiles/default")
        base: dict[str, Any] = {}
        if code == 200 and isinstance(detail, dict):
            prof = _profile_dict(detail)
            if prof is not None:
                base = dict(prof)

        wanted_condenser = desired_condenser()
        for slug in slugs:
            suffix = project_system_suffix(slug)
            body: dict[str, Any] = {
                "name": slug,
                "agent_kind": base.get("agent_kind") or "openhands",
                "llm_profile_ref": LLM_PROFILE_NAME,
                "system_message_suffix": suffix,
                "condenser": wanted_condenser,
            }
            for key in ("verification", "agent", "tools", "persona"):
                if key in base and base[key] is not None:
                    body[key] = base[key]

            # Idempotent: refresh suffix / llm ref / condenser if profile exists.
            code_get, existing = api("GET", f"/api/agent-profiles/{slug}")
            if code_get == 200 and isinstance(existing, dict):
                cur = _profile_dict(existing)
                if cur is not None:
                    merged = dict(cur)
                    merged["llm_profile_ref"] = LLM_PROFILE_NAME
                    merged["system_message_suffix"] = suffix
                    merged["name"] = slug
                    merged["condenser"] = wanted_condenser
                    body = merged

            code_save, resp = api("POST", f"/api/agent-profiles/{slug}", body)
            if code_save not in (200, 201):
                log(f"ERROR: save agent-profile '{slug}' HTTP {code_save}: {resp}")
                continue
            log(
                f"Agent profile '{slug}' ready "
                f"(working_dir /workspace/{slug}, BSL /workspaces/{slug})"
            )

        if OH_DEFAULT_PROJECT and OH_DEFAULT_PROJECT not in slugs:
            log(
                f"WARN: OH_DEFAULT_PROJECT={OH_DEFAULT_PROJECT!r} not in seeded slugs "
                f"{slugs}"
            )
        log(f"OK: project agent profiles: {', '.join(slugs)}")

    prune_stale_project_agent_profiles(keep)


def seed_mcp() -> None:
    # OpenHands may spawn stdio MCP with a stripped env (no DISPLAY / XDG inherited).
    # Designer /CheckModules needs DISPLAY even in batch (see ADR-030).
    # XDG_* must match docker-wrapper (/var/1c-agent/…) or test/tools miss user cache (1CT110).
    # upsert compares command/env keys, not a description substring.
    display = os.environ.get("DISPLAY", ":99")
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "/var/1c-agent/cache")
    xdg_data = os.environ.get("XDG_DATA_HOME", "/var/1c-agent/share")
    xdg_state = os.environ.get("XDG_STATE_HOME", "/tmp/oh-home/.local/state")
    home = os.environ.get("HOME", "/tmp/oh-home")
    mcp_env = {
        "DISPLAY": display,
        "HOME": home,
        "XDG_CACHE_HOME": xdg_cache,
        "XDG_DATA_HOME": xdg_data,
        "XDG_STATE_HOME": xdg_state,
    }
    upsert_mcp(
        "1c-dev",
        {
            "transport": "stdio",
            # Wrapper keeps cwd = conversation project (/workspace/<slug>).
            "command": "/opt/1c-agent/scripts/1c-dev-mcp.sh",
            "args": [],
            "env": mcp_env,
            "description": (
                "1c-dev toolchain MCP (stdio; cwd /workspace/<slug> = git checkout)"
            ),
            "enabled": True,
        },
    )

    mapping = {
        "bsl-ls": (
            "bsl-language-server",
            {
                "transport": "streamable-http",
                "url": BSL_LS_URL,
                "description": "BSL LS (sibling compose service bsl-ls)",
                "enabled": True,
            },
        ),
        "bsl-language-server": (
            "bsl-language-server",
            {
                "transport": "streamable-http",
                "url": BSL_LS_URL,
                "description": "BSL LS (sibling compose service bsl-ls)",
                "enabled": True,
            },
        ),
        "v8std": (
            "v8std",
            {
                "transport": "streamable-http",
                "url": V8STD_URL,
                "description": "v8std MCP (sibling compose)",
                "enabled": True,
            },
        ),
        "bsl-search": (
            "bsl-search",
            {
                "transport": "streamable-http",
                "url": BSL_SEARCH_URL,
                "description": "bsl-search MCP (sibling compose, profile mcp-search)",
                "enabled": True,
            },
        ),
        "atlassian": (
            "mcp-atlassian",
            {
                "transport": "streamable-http",
                "url": ATLASSIAN_URL,
                "description": "Jira/Confluence MCP (sibling compose mcp-atlassian)",
                "enabled": True,
            },
        ),
        "mcp-atlassian": (
            "mcp-atlassian",
            {
                "transport": "streamable-http",
                "url": ATLASSIAN_URL,
                "description": "Jira/Confluence MCP (sibling compose mcp-atlassian)",
                "enabled": True,
            },
        ),
    }

    for raw in MCP_HTTP_SERVERS.split(","):
        name = raw.strip()
        if not name:
            continue
        if name not in mapping:
            log(f"WARN: unknown MCP_HTTP_SERVERS entry '{name}' — skip")
            continue
        key, body = mapping[name]
        upsert_mcp(key, body)

    log(f"OK: seeded MCP (stdio 1c-dev + HTTP: {MCP_HTTP_SERVERS})")
    log("NOTE: conversation needs compose network (docker-wrapper); use a NEW chat")


def main() -> int:
    wait_ready()
    conn_id = ensure_provider_connection()
    ensure_llm_profile(conn_id)
    ensure_conversation_settings()
    ensure_condenser_settings()
    ensure_agent_profile_llm_ref()
    ensure_project_agent_profiles()
    seed_mcp()
    return 0


if __name__ == "__main__":
    sys.exit(main())
