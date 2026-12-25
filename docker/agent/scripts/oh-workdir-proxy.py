#!/usr/bin/env python3
"""Rewrite Canvas conversation working_dir to the nested project checkout.

Agent Canvas docker runtime always starts conversations with:
  workspace.working_dir = /workspace
while docker-wrapper nests the host git checkout at /workspace/<slug>
(so uploads can still land in the empty OH /workspace root).

Commits / Files / tools use conversation working_dir. Without this rewrite
the Commits panel talks to the empty /workspace (.git or no repo) instead of
/workspace/<slug>.

Listens on 0.0.0.0:listen_port, proxies to 127.0.0.1:upstream_port.
Rewrites POST /api/conversations JSON bodies; WebSocket and other traffic
pass through.
"""
from __future__ import annotations

import json
import os
import select
import socket
import sys
import threading
from typing import Any


def log(msg: str) -> None:
    print(f"[oh-workdir-proxy] {msg}", flush=True)


def resolve_project_workdir() -> str | None:
    """Return absolute project path inside the conversation container."""
    for key in ("AGENT_WORKSPACE", "OH_AGENT_WORKSPACE"):
        raw = (os.environ.get(key) or "").strip()
        if raw and os.path.isdir(raw):
            return raw.rstrip("/")
    slug = (os.environ.get("OH_PROJECT_SLUG") or "").strip()
    if slug:
        path = f"/workspace/{slug}"
        if os.path.isdir(path):
            return path
    # Fallback: first /workspace/* that looks like a project.
    try:
        names = sorted(os.listdir("/workspace"))
    except OSError:
        return None
    for name in names:
        if name.startswith("."):
            continue
        path = f"/workspace/{name}"
        if not os.path.isdir(path):
            continue
        if os.path.isdir(os.path.join(path, ".git")) or os.path.isfile(
            os.path.join(path, ".1c-dev", "project.yaml")
        ):
            return path
    return None


def rewrite_workspace_body(body: bytes, project: str) -> bytes | None:
    """If JSON has workspace.working_dir == /workspace, point it at project."""
    try:
        text = body.decode("utf-8")
        data: Any = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    ws = data.get("workspace")
    if not isinstance(ws, dict):
        return None
    cur = ws.get("working_dir")
    if not isinstance(cur, str):
        return None
    norm = cur.rstrip("/") or "/"
    # Only rewrite the Canvas default Files root — never override an explicit path.
    if norm != "/workspace":
        return None
    ws["working_dir"] = project
    data["workspace"] = ws
    # Keep shared host checkout: do not let OH create an ephemeral worktree.
    if data.get("worktree") is True:
        data["worktree"] = False
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return out


def _recv_headers(conn: socket.socket) -> tuple[bytes, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 1024 * 1024:
            break
    if b"\r\n\r\n" not in buf:
        return buf, b""
    header, rest = buf.split(b"\r\n\r\n", 1)
    return header + b"\r\n\r\n", rest


def _header_dict(header_blob: bytes) -> dict[str, str]:
    lines = header_blob.split(b"\r\n")
    out: dict[str, str] = {}
    for line in lines[1:]:
        if not line or b":" not in line:
            continue
        k, v = line.split(b":", 1)
        out[k.decode("latin1").lower()] = v.decode("latin1").strip()
    return out


def _request_line(header_blob: bytes) -> tuple[str, str, str]:
    first = header_blob.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
    parts = first.split(" ")
    if len(parts) < 3:
        return "", "", ""
    return parts[0].upper(), parts[1], parts[2]


def _replace_content_length(header_blob: bytes, length: int) -> bytes:
    lines = header_blob.split(b"\r\n")
    out_lines = [lines[0]]
    seen = False
    for line in lines[1:]:
        if not line:
            continue
        if line.lower().startswith(b"content-length:"):
            out_lines.append(f"Content-Length: {length}".encode("ascii"))
            seen = True
        elif line.lower().startswith(b"transfer-encoding:"):
            # We always send a concrete Content-Length after rewrite.
            continue
        else:
            out_lines.append(line)
    if not seen:
        out_lines.append(f"Content-Length: {length}".encode("ascii"))
    return b"\r\n".join(out_lines) + b"\r\n\r\n"


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            # Idle WebSocket/HTTP is not EOF. Agent-server pings, but this
            # proxy must keep waiting even when a stream stays silent.
            r, _, _ = select.select([a, b], [], [])
            if not r:
                continue
            for src in r:
                dst = b if src is a else a
                try:
                    data = src.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                try:
                    dst.sendall(data)
                except OSError:
                    return
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass


def _read_body(conn: socket.socket, already: bytes, headers: dict[str, str]) -> bytes:
    if headers.get("transfer-encoding", "").lower() == "chunked":
        # Rare for create-conversation; fall back to already-buffered only.
        return already
    try:
        length = int(headers.get("content-length") or "0")
    except ValueError:
        length = 0
    body = already
    while len(body) < length:
        chunk = conn.recv(min(65536, length - len(body)))
        if not chunk:
            break
        body += chunk
    return body[:length] if length else body


def handle_client(
    client: socket.socket,
    upstream_host: str,
    upstream_port: int,
    project: str,
) -> None:
    upstream: socket.socket | None = None
    try:
        header_blob, rest = _recv_headers(client)
        if not header_blob:
            client.close()
            return
        method, path, _proto = _request_line(header_blob)
        headers = _header_dict(header_blob)
        upstream = socket.create_connection((upstream_host, upstream_port), timeout=30)
        upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        is_ws = headers.get("upgrade", "").lower() == "websocket"
        is_create = method == "POST" and (
            path == "/api/conversations"
            or path.startswith("/api/conversations?")
        )

        if is_ws or not is_create:
            upstream.sendall(header_blob + rest)
            _pipe(client, upstream)
            return

        body = _read_body(client, rest, headers)
        rewritten = rewrite_workspace_body(body, project)
        if rewritten is None:
            upstream.sendall(header_blob + body)
        else:
            log(f"rewrite working_dir /workspace → {project}")
            new_header = _replace_content_length(header_blob, len(rewritten))
            upstream.sendall(new_header + rewritten)
        _pipe(client, upstream)
    except OSError as exc:
        log(f"connection error: {exc}")
        for s in (client, upstream):
            if s is None:
                continue
            try:
                s.close()
            except OSError:
                pass


def serve(listen_host: str, listen_port: int, upstream_host: str, upstream_port: int) -> None:
    project = resolve_project_workdir()
    if not project:
        log("ERROR: cannot resolve project workdir (AGENT_WORKSPACE / OH_PROJECT_SLUG)")
        sys.exit(1)
    log(
        f"listen {listen_host}:{listen_port} → {upstream_host}:{upstream_port} "
        f"(project={project})"
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((listen_host, listen_port))
    sock.listen(128)
    while True:
        client, _addr = sock.accept()
        t = threading.Thread(
            target=handle_client,
            args=(client, upstream_host, upstream_port, project),
            daemon=True,
        )
        t.start()


def main(argv: list[str]) -> int:
    # Args: [listen_port] [upstream_port]
    listen_port = int(argv[1]) if len(argv) > 1 else int(os.environ.get("OH_PORT", "8000"))
    upstream_port = int(argv[2]) if len(argv) > 2 else int(
        os.environ.get("OH_UPSTREAM_PORT", str(listen_port + 1))
    )
    listen_host = os.environ.get("OH_WORKDIR_PROXY_HOST", "0.0.0.0")
    upstream_host = os.environ.get("OH_UPSTREAM_HOST", "127.0.0.1")
    serve(listen_host, listen_port, upstream_host, upstream_port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
