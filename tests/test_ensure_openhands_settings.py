"""Tests for docker/agent/scripts/ensure-openhands-settings.py bootstrap seed."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "docker"
    / "agent"
    / "scripts"
    / "ensure-openhands-settings.py"
)
_SECRET = "rotated-llm-key-must-not-leak"
_BASE = "https://llm.example/api/v1"
_NAME = "local-openai"


class _CanvasStub:
    def __init__(self) -> None:
        self.connections: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self.patch_status = 200
        self._httpd = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A003
                return

            def _read_json(self) -> dict[str, Any] | None:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return None
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                return payload if isinstance(payload, dict) else None

            def _send(self, code: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                stub.calls.append(("GET", self.path, None))
                if self.path == "/api/llm/provider-connections":
                    listed = [
                        {k: v for k, v in item.items() if k != "api_key"}
                        for item in stub.connections
                    ]
                    self._send(200, listed)
                    return
                self._send(404, {"error": self.path})

            def do_POST(self) -> None:  # noqa: N802
                body = self._read_json()
                stub.calls.append(("POST", self.path, body))
                if self.path != "/api/llm/provider-connections" or body is None:
                    self._send(404, {"error": self.path})
                    return
                created = {
                    "id": "created-id",
                    "display_name": body.get("display_name"),
                    "provider": body.get("provider"),
                    "base_url": body.get("base_url"),
                    "api_key_set": True,
                    "api_key": body.get("api_key"),
                }
                stub.connections.append(created)
                public = {k: v for k, v in created.items() if k != "api_key"}
                self._send(201, public)

            def do_PATCH(self) -> None:  # noqa: N802
                body = self._read_json()
                stub.calls.append(("PATCH", self.path, body))
                prefix = "/api/llm/provider-connections/"
                if not self.path.startswith(prefix) or body is None:
                    self._send(404, {"error": self.path})
                    return
                if stub.patch_status != 200:
                    self._send(stub.patch_status, {"error": "patch failed"})
                    return
                cid = self.path[len(prefix) :]
                for item in stub.connections:
                    if item.get("id") != cid:
                        continue
                    item.update(body)
                    public = {k: v for k, v in item.items() if k != "api_key"}
                    self._send(200, public)
                    return
                self._send(404, {"error": cid})

        return Handler


@pytest.fixture
def canvas() -> Iterator[_CanvasStub]:
    stub = _CanvasStub()
    try:
        yield stub
    finally:
        stub.close()


def _load_bootstrap(monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub, **env: str):
    defaults = {
        "OH_API_BASE": f"http://127.0.0.1:{canvas.port}",
        "LLM_PROVIDER_NAME": _NAME,
        "LLM_PROVIDER": "openai",
        "LLM_BASE_URL": _BASE,
        "LLM_API_KEY": _SECRET,
        "LOCAL_BACKEND_API_KEY": "",
    }
    defaults.update(env)
    for key, value in defaults.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("ensure_openhands_settings", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_creates_connection_when_missing(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load_bootstrap(monkeypatch, canvas)
    cid = module.ensure_provider_connection()
    assert cid == "created-id"
    assert [call[0] for call in canvas.calls] == ["GET", "POST"]
    posted = canvas.calls[1][2]
    assert posted is not None
    assert posted["api_key"] == _SECRET
    assert posted["base_url"] == _BASE
    assert _SECRET not in capsys.readouterr().out


def test_existing_connection_patches_rotated_api_key(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub, capsys: pytest.CaptureFixture[str]
) -> None:
    canvas.connections.append(
        {
            "id": "conn-1",
            "display_name": _NAME,
            "provider": "openai",
            "base_url": _BASE,
            "api_key": "old-key",
            "api_key_set": True,
        }
    )
    module = _load_bootstrap(monkeypatch, canvas)
    cid = module.ensure_provider_connection()
    assert cid == "conn-1"
    assert [call[0] for call in canvas.calls] == ["GET", "PATCH"]
    assert canvas.calls[1][1] == "/api/llm/provider-connections/conn-1"
    patched = canvas.calls[1][2]
    assert patched is not None
    assert patched["api_key"] == _SECRET
    assert patched["base_url"] == _BASE
    assert patched["provider"] == "openai"
    assert canvas.connections[0]["api_key"] == _SECRET
    assert _SECRET not in capsys.readouterr().out


def test_existing_name_updates_changed_base_url(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub
) -> None:
    canvas.connections.append(
        {
            "id": "conn-1",
            "display_name": _NAME,
            "provider": "openai",
            "base_url": "https://old.example/api/v1",
            "api_key": "old-key",
            "api_key_set": True,
        }
    )
    module = _load_bootstrap(monkeypatch, canvas)
    cid = module.ensure_provider_connection()
    assert cid == "conn-1"
    assert [call[0] for call in canvas.calls] == ["GET", "PATCH"]
    assert canvas.connections[0]["base_url"] == _BASE
    assert canvas.connections[0]["api_key"] == _SECRET
    assert all(call[0] != "POST" for call in canvas.calls)


def test_prefers_connection_with_current_base_url(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub
) -> None:
    canvas.connections.extend(
        [
            {
                "id": "stale",
                "display_name": _NAME,
                "provider": "openai",
                "base_url": "https://old.example/api/v1",
                "api_key": "old-key",
                "api_key_set": True,
            },
            {
                "id": "current",
                "display_name": _NAME,
                "provider": "openai",
                "base_url": _BASE,
                "api_key": "old-key",
                "api_key_set": True,
            },
        ]
    )
    module = _load_bootstrap(monkeypatch, canvas)
    cid = module.ensure_provider_connection()
    assert cid == "current"
    assert canvas.calls[1][1] == "/api/llm/provider-connections/current"


def test_patch_failure_is_fail_closed(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub, capsys: pytest.CaptureFixture[str]
) -> None:
    canvas.patch_status = 500
    canvas.connections.append(
        {
            "id": "conn-1",
            "display_name": _NAME,
            "provider": "openai",
            "base_url": _BASE,
            "api_key": "old-key",
            "api_key_set": True,
        }
    )
    module = _load_bootstrap(monkeypatch, canvas)
    assert module.ensure_provider_connection() is None
    assert canvas.connections[0]["api_key"] == "old-key"
    out = capsys.readouterr().out
    assert "ERROR: update provider-connection" in out
    assert _SECRET not in out


def test_empty_api_key_skips_provider_seed(
    monkeypatch: pytest.MonkeyPatch, canvas: _CanvasStub
) -> None:
    module = _load_bootstrap(monkeypatch, canvas, LLM_API_KEY="")
    assert module.ensure_provider_connection() is None
    assert canvas.calls == []


_WANTED_1C_DEV = {
    "transport": "stdio",
    "command": "/opt/1c-agent/scripts/1c-dev-mcp.sh",
    "args": [],
    "env": {
        "DISPLAY": ":99",
        "HOME": "/tmp/oh-home",
        "XDG_CACHE_HOME": "/var/1c-agent/cache",
        "XDG_DATA_HOME": "/var/1c-agent/share",
        "XDG_STATE_HOME": "/tmp/oh-home/.local/state",
    },
    "description": "1c-dev toolchain MCP (stdio; cwd /workspace/<slug> = git checkout)",
    "enabled": True,
}


class _McpCanvasStub:
    def __init__(self) -> None:
        self.mcp: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self._httpd = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def settings_payload(self) -> dict[str, Any]:
        public: dict[str, Any] = {}
        for key, entry in self.mcp.items():
            item = dict(entry)
            env = item.get("env")
            if isinstance(env, dict):
                item["env"] = {env_key: "**********" for env_key in env}
            public[key] = item
        return {"agent_settings": {"mcp_config": public}}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A003
                return

            def _read_json(self) -> dict[str, Any] | None:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return None
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                return payload if isinstance(payload, dict) else None

            def _send(self, code: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                stub.calls.append(("GET", self.path, None))
                if self.path == "/api/settings":
                    self._send(200, stub.settings_payload())
                    return
                self._send(404, {"error": self.path})

            def do_DELETE(self) -> None:  # noqa: N802
                stub.calls.append(("DELETE", self.path, None))
                prefix = "/api/settings/mcp/"
                if self.path.startswith(prefix):
                    stub.mcp.pop(self.path[len(prefix) :], None)
                    self._send(200, {})
                    return
                self._send(404, {"error": self.path})

            def do_POST(self) -> None:  # noqa: N802
                body = self._read_json()
                stub.calls.append(("POST", self.path, body))
                prefix = "/api/settings/mcp/"
                if self.path.startswith(prefix) and body is not None:
                    stub.mcp[self.path[len(prefix) :]] = dict(body)
                    self._send(201, body)
                    return
                self._send(404, {"error": self.path})

        return Handler


@pytest.fixture
def mcp_canvas() -> Iterator[_McpCanvasStub]:
    stub = _McpCanvasStub()
    try:
        yield stub
    finally:
        stub.close()


def _load_mcp_bootstrap(monkeypatch: pytest.MonkeyPatch, canvas: _McpCanvasStub):
    return _load_bootstrap(
        monkeypatch,
        canvas,  # type: ignore[arg-type]
        DISPLAY=":99",
        HOME="/tmp/oh-home",
        XDG_CACHE_HOME="/var/1c-agent/cache",
        XDG_DATA_HOME="/var/1c-agent/share",
        XDG_STATE_HOME="/tmp/oh-home/.local/state",
        MCP_HTTP_SERVERS="",
    )


def test_mcp_matches_rejects_cwd_marker_without_home_xdg(
    monkeypatch: pytest.MonkeyPatch, mcp_canvas: _McpCanvasStub
) -> None:
    module = _load_mcp_bootstrap(monkeypatch, mcp_canvas)
    stale = dict(_WANTED_1C_DEV)
    stale["env"] = {"DISPLAY": ":99"}
    assert module.mcp_matches(stale, _WANTED_1C_DEV) is False


def test_mcp_matches_accepts_redacted_env_when_keys_present(
    monkeypatch: pytest.MonkeyPatch, mcp_canvas: _McpCanvasStub
) -> None:
    module = _load_mcp_bootstrap(monkeypatch, mcp_canvas)
    current = dict(_WANTED_1C_DEV)
    current["env"] = {key: "**********" for key in _WANTED_1C_DEV["env"]}
    assert module.mcp_matches(current, _WANTED_1C_DEV) is True


def test_upsert_replaces_1c_dev_seed_missing_cache_env(
    monkeypatch: pytest.MonkeyPatch, mcp_canvas: _McpCanvasStub
) -> None:
    mcp_canvas.mcp["1c-dev"] = {
        "transport": "stdio",
        "command": "/opt/1c-agent/scripts/1c-dev-mcp.sh",
        "args": [],
        "env": {"DISPLAY": ":99"},
        "description": "1c-dev toolchain MCP (stdio; cwd /workspace/<slug> = git checkout)",
        "enabled": True,
    }
    module = _load_mcp_bootstrap(monkeypatch, mcp_canvas)
    module.upsert_mcp("1c-dev", _WANTED_1C_DEV)
    assert [call[0] for call in mcp_canvas.calls] == ["GET", "DELETE", "POST"]
    assert mcp_canvas.mcp["1c-dev"]["env"] == _WANTED_1C_DEV["env"]


def test_upsert_skips_1c_dev_when_redacted_env_keys_match(
    monkeypatch: pytest.MonkeyPatch, mcp_canvas: _McpCanvasStub
) -> None:
    mcp_canvas.mcp["1c-dev"] = dict(_WANTED_1C_DEV)
    module = _load_mcp_bootstrap(monkeypatch, mcp_canvas)
    module.upsert_mcp("1c-dev", _WANTED_1C_DEV)
    assert [call[0] for call in mcp_canvas.calls] == ["GET"]
    assert mcp_canvas.mcp["1c-dev"]["env"] == _WANTED_1C_DEV["env"]
