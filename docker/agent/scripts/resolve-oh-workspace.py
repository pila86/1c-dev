#!/usr/bin/env python3
"""Resolve agent profile → host checkout under OH_WORKSPACES_ROOT.

Used by docker-wrapper.sh at `docker run` time (inside Agent Canvas).

Preferred input: agent_profile_id from env OH_RUNTIME_LAUNCHED_PROFILE
(Canvas already injects it into `docker run -e …`).

Fallback: conversation UUID → GET /api/conversations/<id>.

Env:
  OH_INJECT_WORKSPACES_ROOT / OH_WORKSPACES_ROOT
  OH_DEFAULT_PROJECT
  LOCAL_BACKEND_API_KEY
  PORT / OPENHANDS_PORT / OH_API_BASE

Usage:
  resolve-oh-workspace.py --profile-id <uuid>
  resolve-oh-workspace.py --conversation-id <uuid>
  resolve-oh-workspace.py <conversation-id>   # legacy

Stdout: absolute host path to mount at /workspace/<slug> (and /workspaces/<slug>)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request


def log(msg: str) -> None:
    print(f"[resolve-oh-workspace] {msg}", file=sys.stderr, flush=True)


def api(base: str, key: str, path: str) -> tuple[int, object]:
    headers = {"Accept": "application/json"}
    if key:
        headers["X-Session-API-Key"] = key
    req = urllib.request.Request(f"{base}{path}", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw[:300]
        return e.code, payload
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)


def profile_name_by_id(base: str, key: str, profile_id: str) -> str | None:
    code, listing = api(base, key, "/api/agent-profiles")
    if code != 200 or not isinstance(listing, dict):
        log(f"WARN: list agent-profiles HTTP {code}: {listing}")
        return None
    for p in listing.get("profiles") or []:
        if isinstance(p, dict) and p.get("id") == profile_id:
            name = p.get("name")
            return name if isinstance(name, str) else None
    return None


def conversation_profile_id(base: str, key: str, conv_id: str) -> str | None:
    code, body = api(base, key, f"/api/conversations/{conv_id}")
    if code != 200 or not isinstance(body, dict):
        return None
    launched = body.get("launched_agent_profile")
    if isinstance(launched, dict):
        pid = launched.get("agent_profile_id")
        if isinstance(pid, str) and pid:
            return pid
    return None


def is_safe_slug(slug: str) -> bool:
    """Profile/project slug must be a single path segment."""
    if not slug or slug in {".", ".."}:
        return False
    if "/" in slug or "\\" in slug or "\x00" in slug:
        return False
    return os.path.basename(slug) == slug


def contained_project_path(root: str, slug: str) -> str | None:
    """Return real path of root/slug if it stays inside root."""
    if not is_safe_slug(slug):
        return None
    root_real = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(root_real, slug))
    try:
        common = os.path.commonpath([root_real, candidate])
    except ValueError:
        return None
    if common != root_real:
        return None
    return candidate


def hyphenate_compact_uuid(value: str) -> str:
    """runtime-data dirs use UUID without dashes."""
    hex_only = value.replace("-", "")
    if len(hex_only) == 32 and all(c in "0123456789abcdefABCDEF" for c in hex_only):
        return (
            f"{hex_only[0:8]}-{hex_only[8:12]}-{hex_only[12:16]}-"
            f"{hex_only[16:20]}-{hex_only[20:32]}"
        )
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("conversation_id", nargs="?", default="")
    parser.add_argument("--profile-id", default="")
    parser.add_argument("--conversation-id", dest="conversation_id_opt", default="")
    args = parser.parse_args()

    profile_id = (args.profile_id or "").strip()
    conv_id = (args.conversation_id_opt or args.conversation_id or "").strip()
    if conv_id:
        conv_id = hyphenate_compact_uuid(conv_id)

    root = (
        os.environ.get("OH_INJECT_WORKSPACES_ROOT")
        or os.environ.get("OH_WORKSPACES_ROOT")
        or ""
    ).rstrip("/")
    default_slug = (os.environ.get("OH_DEFAULT_PROJECT") or "").strip()
    key = os.environ.get("LOCAL_BACKEND_API_KEY", "")
    port = os.environ.get("PORT") or os.environ.get("OPENHANDS_PORT") or "3000"
    base = (os.environ.get("OH_API_BASE") or f"http://127.0.0.1:{port}").rstrip("/")

    if not root:
        log("ERROR: OH_WORKSPACES_ROOT / OH_INJECT_WORKSPACES_ROOT is empty")
        return 1
    if not default_slug:
        log("ERROR: OH_DEFAULT_PROJECT is empty")
        return 1
    if not is_safe_slug(default_slug):
        log(f"ERROR: unsafe OH_DEFAULT_PROJECT slug: {default_slug!r}")
        return 1

    if not profile_id and conv_id:
        for _ in range(8):
            profile_id = conversation_profile_id(base, key, conv_id) or ""
            if profile_id:
                break
            time.sleep(0.1)

    if not profile_id:
        log(
            "ERROR: no agent profile id "
            f"(conv={conv_id or '-'}); refuse OH_DEFAULT_PROJECT fallback"
        )
        return 1

    name: str | None = None
    for _ in range(8):
        name = profile_name_by_id(base, key, profile_id)
        if name:
            break
        time.sleep(0.1)
    if not name:
        log(
            f"ERROR: cannot resolve agent profile name for id={profile_id} "
            f"(conv={conv_id or '-'}); refuse OH_DEFAULT_PROJECT fallback"
        )
        return 1

    slug = default_slug if name == "default" else name
    log(f"profile_id={profile_id} name={name!r} conv={conv_id or '-'} → slug={slug}")

    path = contained_project_path(root, slug)
    if path is None:
        log(f"ERROR: project slug escapes OH_WORKSPACES_ROOT: {slug!r}")
        return 1
    if not os.path.isdir(path):
        log(f"ERROR: project path is not a directory: {path}")
        return 1

    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
