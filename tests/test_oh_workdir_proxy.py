"""Tests for docker/agent/scripts/oh-workdir-proxy.py."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "docker"
    / "agent"
    / "scripts"
    / "oh-workdir-proxy.py"
)


def _load_proxy():
    spec = importlib.util.spec_from_file_location("oh_workdir_proxy", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


class _HoldServer:
    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = int(self.sock.getsockname()[1])
        self.connections: list[socket.socket] = []
        self.received = bytearray()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _addr = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            self.connections.append(conn)
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()

    def _read(self, conn: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                data = conn.recv(65536)
            except TimeoutError:
                continue
            except OSError:
                break
            if not data:
                break
            self.received.extend(data)

    def send(self, payload: bytes) -> None:
        assert self.connections
        self.connections[-1].sendall(payload)

    def close(self) -> None:
        self._stop.set()
        for conn in self.connections:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    module = _load_proxy()
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("AGENT_WORKSPACE", str(project))
    listen_port = _free_port()
    upstream = _HoldServer()
    thread = threading.Thread(
        target=module.serve,
        args=("127.0.0.1", listen_port, "127.0.0.1", upstream.port),
        daemon=True,
    )
    thread.start()
    deadline = time.time() + 2
    while time.time() < deadline:
        try:
            probe = socket.create_connection(("127.0.0.1", listen_port), timeout=0.1)
        except OSError:
            time.sleep(0.05)
            continue
        probe.close()
        break
    else:
        upstream.close()
        raise RuntimeError("oh-workdir-proxy did not start")
    yield module, listen_port, upstream, project
    upstream.close()


def _ws_request() -> bytes:
    return (
        b"GET /sockets HTTP/1.1\r\n"
        b"Host: 127.0.0.1\r\n"
        b"Upgrade: websocket\r\n"
        b"Connection: Upgrade\r\n"
        b"\r\n"
    )


def test_pipe_select_waits_without_idle_timeout(proxy, monkeypatch) -> None:
    module, listen_port, upstream, _project = proxy
    timeouts: list[float | None] = []
    real_select = module.select.select

    def spy(readers, writers, errors, timeout=None):
        timeouts.append(timeout)
        return real_select(readers, writers, errors, timeout)

    monkeypatch.setattr(module.select, "select", spy)
    client = socket.create_connection(("127.0.0.1", listen_port), timeout=2)
    client.sendall(_ws_request())
    deadline = time.time() + 2
    while time.time() < deadline and not upstream.received:
        time.sleep(0.05)
    time.sleep(0.3)
    client.close()
    assert timeouts
    assert all(timeout is None for timeout in timeouts)


def test_idle_connection_still_forwards_later_bytes(proxy) -> None:
    _module, listen_port, upstream, _project = proxy
    client = socket.create_connection(("127.0.0.1", listen_port), timeout=2)
    client.sendall(_ws_request())
    deadline = time.time() + 2
    while time.time() < deadline and b"Upgrade: websocket" not in upstream.received:
        time.sleep(0.05)
    time.sleep(1.0)
    client.settimeout(0.2)
    with pytest.raises(TimeoutError):
        client.recv(16)
    payload = b"later-frame"
    upstream.send(payload)
    client.settimeout(2)
    assert client.recv(64) == payload
    client.close()


def test_peer_close_ends_proxy_pipe(proxy) -> None:
    _module, listen_port, upstream, _project = proxy
    client = socket.create_connection(("127.0.0.1", listen_port), timeout=2)
    client.sendall(_ws_request())
    deadline = time.time() + 2
    while time.time() < deadline and not upstream.connections:
        time.sleep(0.05)
    upstream.connections[-1].close()
    client.settimeout(2)
    assert client.recv(16) == b""
    client.close()


def test_create_conversation_rewrites_working_dir(proxy) -> None:
    _module, listen_port, upstream, project = proxy
    body = json.dumps({"workspace": {"working_dir": "/workspace"}}).encode("utf-8")
    request = (
        b"POST /api/conversations HTTP/1.1\r\n"
        b"Host: 127.0.0.1\r\n"
        b"Content-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n".encode("ascii")
        + b"\r\n"
        + body
    )
    client = socket.create_connection(("127.0.0.1", listen_port), timeout=2)
    client.sendall(request)
    deadline = time.time() + 2
    while time.time() < deadline and b"working_dir" not in upstream.received:
        time.sleep(0.05)
    received = bytes(upstream.received)
    assert f'"working_dir":"{project}"'.encode() in received
    client.close()
