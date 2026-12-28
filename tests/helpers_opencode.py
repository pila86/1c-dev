"""Helpers for OpenCode + local LLM integration tests (single-stream safe)."""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
# Run artifacts live outside the tool repo so init/MCP cannot walk up into it.
DATA_ROOT = Path(
    os.environ.get("ONEC_OPENCODE_IT_DIR")
    or (Path(tempfile.gettempdir()) / "1c-dev-opencode-it")
)
ENV_INTEGRATION = REPO_ROOT / "tests" / ".env.integration"
LLM_LOCK = DATA_ROOT / "llm.lock"
_REPO_MANIFEST = REPO_ROOT / ".1c-dev" / "project.yaml"
_LLM_PROBE: tuple[bool, str] | None = None
_LLM_PROBE_TIMEOUT_SEC = 15.0
_AUTH_SKIP_MARKERS = (
    "unauthorized",
    "invalid api key",
    "invalid token",
    "token expired",
    "срок действия токена",
    "недействительный или отозванный токен",
    "недействительный токен",
)
_UNAVAILABLE_SKIP_MARKERS = (
    "model not found",
    "model_not_found",
    "does not exist",
    "unavailable",
    "connection refused",
    "name or service not known",
    "timed out",
    "nodename nor servname",
    "temporary failure in name resolution",
    "network is unreachable",
)

# Keys merged from file + process env (process wins).
_LLM_ENV_KEYS: frozenset[str] = frozenset(
    {
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "LLM_PROVIDER",
        "LLM_STEPS",
        "LLM_VERIFY_SSL",
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "NODE_USE_ENV_PROXY",
        "NODE_TLS_REJECT_UNAUTHORIZED",
    }
)

# Default OpenCode provider id for openai-compatible custom endpoints.
_DEFAULT_COMPAT_PROVIDER = "llm"


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE / export KEY=VALUE from a dotenv-like file."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if (val.startswith("'") and val.endswith("'")) or (
            val.startswith('"') and val.endswith('"')
        ):
            val = val[1:-1]
        for k, v in {**os.environ, **out}.items():
            val = val.replace(f"${{{k}}}", v).replace(f"${k}", v)
        out[key] = val
    return out


def load_llm_env(env_file: Path | None = None) -> dict[str, str]:
    """Load LLM settings: optional file, then process env overrides.

    File default: ``tests/.env.integration``. Process env wins for known keys.
    Falls back to OPENAI_* when LLM_BASE_URL / LLM_API_KEY are empty.
    """
    path = env_file if env_file is not None else ENV_INTEGRATION
    out = _parse_env_file(path)
    for key in _LLM_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None and val != "":
            out[key] = val
    if not out.get("LLM_BASE_URL") and out.get("OPENAI_BASE_URL"):
        out["LLM_BASE_URL"] = out["OPENAI_BASE_URL"]
    if not out.get("LLM_API_KEY") and out.get("OPENAI_API_KEY"):
        out["LLM_API_KEY"] = out["OPENAI_API_KEY"]
    if out.get("LLM_BASE_URL") and not out.get("OPENAI_BASE_URL"):
        out["OPENAI_BASE_URL"] = out["LLM_BASE_URL"]
    if out.get("LLM_API_KEY") and not out.get("OPENAI_API_KEY"):
        out["OPENAI_API_KEY"] = out["LLM_API_KEY"]
    return out


def _compat_provider_id(env: dict[str, str]) -> str:
    raw = (env.get("LLM_PROVIDER") or "").strip()
    return raw or _DEFAULT_COMPAT_PROVIDER


def resolve_llm_model_id(env: dict[str, str]) -> str:
    """Runner model id: full ``provider/model`` or ``{LLM_PROVIDER}/{LLM_MODEL}``.

    Default provider id for bare model names: ``llm`` (openai-compatible overlay).
    """
    model = (env.get("LLM_MODEL") or "").strip()
    if not model:
        return ""
    if "/" in model:
        return model
    return f"{_compat_provider_id(env)}/{model}"


def is_builtin_opencode_model(model_id: str) -> bool:
    """True for built-in OpenCode models (``opencode/...``, ``opencode-go/...``)."""
    prefix = (model_id or "").strip().split("/", 1)[0].lower()
    return prefix in {"opencode", "opencode-go"}


def llm_ready() -> tuple[bool, str]:
    """Return (ok, reason). Requires opencode + LLM_MODEL (env or tests/.env.integration).

    Built-in ``opencode/*`` / ``opencode-go/*`` need no URL/key.
    Custom openai-compatible still needs LLM_BASE_URL + LLM_API_KEY.
    """
    if shutil.which("opencode") is None:
        return False, "opencode не найден в PATH"
    env = load_llm_env()
    if not env.get("LLM_MODEL"):
        return (
            False,
            f"нет LLM_MODEL (process env или {ENV_INTEGRATION})",
        )
    model_id = resolve_llm_model_id(env)
    if is_builtin_opencode_model(model_id):
        return True, "ok"
    if not env.get("LLM_BASE_URL") or not env.get("LLM_API_KEY"):
        return (
            False,
            "нет LLM_BASE_URL/LLM_API_KEY "
            f"(process env или {ENV_INTEGRATION})",
        )
    return probe_llm(env)


def reset_llm_probe_cache() -> None:
    """Drop cached LLM probe result (unit tests)."""
    global _LLM_PROBE
    _LLM_PROBE = None


def probe_llm(env: dict[str, str] | None = None) -> tuple[bool, str]:
    """Check custom LLM endpoint auth/availability. Cached for the pytest session."""
    global _LLM_PROBE
    if _LLM_PROBE is not None:
        return _LLM_PROBE
    settings = env if env is not None else load_llm_env()
    _LLM_PROBE = _probe_llm_uncached(settings)
    return _LLM_PROBE


def infra_skip_reason_from_run(run_dir: Path) -> str | None:
    """Skip reason if OpenCode failed because the model/token is unusable."""
    chunks: list[str] = []
    for name in ("agent.jsonl", "agent.stderr.log", "agent.transcript.md"):
        path = run_dir / name
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return classify_llm_infra_failure("\n".join(chunks))


def classify_llm_infra_failure(text: str) -> str | None:
    """Return skip reason for auth/availability failures, else None."""
    if not text.strip():
        return None
    lowered = text.lower()
    status = _extract_http_status(text)
    if status in {401, 403} or any(marker in lowered for marker in _AUTH_SKIP_MARKERS):
        return "LLM токен недействителен или истёк — opencode skip"
    if status in {404, 408, 429, 500, 502, 503, 504}:
        return f"LLM модель недоступна (HTTP {status}) — opencode skip"
    if any(marker in lowered for marker in _UNAVAILABLE_SKIP_MARKERS):
        return "LLM модель недоступна — opencode skip"
    if '"type":"error"' in lowered.replace(" ", "") and (
        "apierror" in lowered or "provider" in lowered
    ):
        if status is not None and status >= 400:
            return f"LLM API ошибка HTTP {status} — opencode skip"
    return None


def _extract_http_status(text: str) -> int | None:
    """Best-effort HTTP status from OpenCode JSONL / error text."""
    for line in text.splitlines():
        raw = line.strip()
        if not raw.startswith("{"):
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue
        err = ev.get("error") if isinstance(ev, dict) else None
        data = err.get("data") if isinstance(err, dict) else None
        if isinstance(data, dict):
            code = data.get("statusCode") or data.get("status")
            if isinstance(code, int):
                return code
    lowered = text.lower()
    for code in (401, 403, 404, 408, 429, 500, 502, 503, 504):
        if f"http {code}" in lowered or f"statuscode\":{code}" in lowered.replace(" ", ""):
            return code
        if f'"statuscode": {code}' in lowered:
            return code
    return None


def _llm_ssl_verify(env: dict[str, str]) -> bool:
    raw = (env.get("LLM_VERIFY_SSL") or "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _llm_opener(env: dict[str, str]) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = []
    http_proxy = env.get("HTTP_PROXY") or env.get("http_proxy")
    https_proxy = env.get("HTTPS_PROXY") or env.get("https_proxy") or http_proxy
    if http_proxy or https_proxy:
        handlers.append(
            urllib.request.ProxyHandler(
                {
                    "http": http_proxy or https_proxy or "",
                    "https": https_proxy or http_proxy or "",
                }
            )
        )
    if not _llm_ssl_verify(env):
        handlers.append(
            urllib.request.HTTPSHandler(context=ssl._create_unverified_context())
        )
    return urllib.request.build_opener(*handlers)


def _llm_request(
    env: dict[str, str],
    url: str,
    *,
    payload: dict[str, Any] | None = None,
) -> tuple[int, str]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {env['LLM_API_KEY']}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="GET" if data is None else "POST",
    )
    opener = _llm_opener(env)
    try:
        with opener.open(req, timeout=_LLM_PROBE_TIMEOUT_SEC) as resp:
            body = resp.read().decode("utf-8", "replace")
            return int(resp.status), body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return int(exc.code), body


def _probe_llm_uncached(env: dict[str, str]) -> tuple[bool, str]:
    base = (env.get("LLM_BASE_URL") or "").rstrip("/")
    model = (env.get("LLM_MODEL") or "").strip()
    if "/" in model:
        model = model.split("/", 1)[-1]
    try:
        status, body = _llm_request(env, f"{base}/models")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"LLM endpoint недоступен ({exc.__class__.__name__}) — opencode skip"
    if status in {401, 403}:
        return False, "LLM токен недействителен или истёк — opencode skip"
    if status == 200:
        if model and model not in body:
            # Some gateways omit ids or wrap them; fall through to a cheap completion.
            pass
        else:
            return True, "ok"
    elif status not in {404, 405}:
        if status >= 500 or status in {408, 429}:
            return False, f"LLM модель недоступна (HTTP {status}) — opencode skip"
        # Unexpected /models response: verify with a 1-token completion.
    try:
        status, body = _llm_request(
            env,
            f"{base}/chat/completions",
            payload={
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            },
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"LLM endpoint недоступен ({exc.__class__.__name__}) — opencode skip"
    if status in {401, 403}:
        return False, "LLM токен недействителен или истёк — opencode skip"
    if status == 200:
        return True, "ok"
    reason = classify_llm_infra_failure(f"HTTP {status} {body}")
    if reason:
        return False, reason
    if status == 404 or "model" in body.lower():
        return False, "LLM модель недоступна — opencode skip"
    return False, f"LLM probe failed (HTTP {status}) — opencode skip"


@contextmanager
def llm_stream_lock(timeout_sec: float = 3600.0) -> Iterator[None]:
    """Exclusive lock: local LLM accepts only one concurrent stream."""
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = LLM_LOCK
    deadline = time.time() + timeout_sec
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, f"{os.getpid()} {time.time()}\n".encode())
            os.close(fd)
            break
        except FileExistsError:
            if time.time() >= deadline:
                raise TimeoutError(f"LLM lock busy: {lock_path}") from None
            # Stale lock from dead pid?
            try:
                text = lock_path.read_text(encoding="utf-8").strip().split()
                if text:
                    pid = int(text[0])
                    os.kill(pid, 0)
            except (ValueError, ProcessLookupError, PermissionError, OSError):
                try:
                    lock_path.unlink(missing_ok=True)
                    continue
                except OSError:
                    pass
            time.sleep(2.0)
    try:
        yield
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _openai_compatible_provider(env: dict[str, str]) -> dict[str, Any] | None:
    """OpenCode provider block for a custom openai-compatible endpoint."""
    base = env.get("LLM_BASE_URL") or env.get("OPENAI_BASE_URL")
    model_raw = (env.get("LLM_MODEL") or "").strip()
    if not base or not model_raw:
        return None
    # Provider models map key is bare model name (after provider/).
    bare = model_raw.split("/", 1)[-1]
    provider_id = _compat_provider_id(env)
    return {
        "npm": "@ai-sdk/openai-compatible",
        "name": provider_id,
        "env": ["LLM_API_KEY", "OPENAI_API_KEY"],
        "options": {
            "baseURL": base.rstrip("/"),
            "apiKey": "{env:LLM_API_KEY}",
        },
        "models": {
            bare: {
                "name": bare,
                "tools": True,
                "limit": {"context": 262144, "output": 16384},
            }
        },
    }


def onec_dev_bin() -> str:
    """Absolute ``1c-dev`` next to the current interpreter (Poetry venv).

    ``poetry -C <repo> run`` switches cwd to the tool repository, so init/MCP
    would operate on the wrong tree. The venv script keeps the caller cwd.
    """
    bindir = Path(sys.executable).resolve().parent
    names = ("1c-dev.exe", "1c-dev") if sys.platform == "win32" else ("1c-dev",)
    for name in names:
        candidate = bindir / name
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("1c-dev")
    if found:
        return found
    raise FileNotFoundError(
        "1c-dev не найден рядом с интерпретатором pytest; запускайте через poetry run"
    )


def write_opencode_config(workspace: Path, *, steps: int | None = None) -> str:
    """Write opencode.json with 1c-dev MCP (+ custom provider if needed). Return model id."""
    env = load_llm_env()
    steps_n = steps
    if steps_n is None:
        raw = env.get("LLM_STEPS") or "40"
        try:
            steps_n = max(1, int(raw))
        except ValueError:
            steps_n = 40
    cfg: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            "1c-dev": {
                "type": "local",
                "command": [onec_dev_bin(), "mcp"],
                "enabled": True,
            }
        },
        "agent": {"build": {"steps": steps_n}},
    }
    model_id = resolve_llm_model_id(env)
    if not model_id:
        raise ValueError("LLM_MODEL не задан (process env или tests/.env.integration)")
    cfg["model"] = model_id
    # Built-in OpenCode models must not get a custom openai-compatible overlay.
    if not is_builtin_opencode_model(model_id):
        provider = _openai_compatible_provider(env)
        if provider:
            cfg["provider"] = {_compat_provider_id(env): provider}
    (workspace / "opencode.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return model_id


def prepare_workspace(
    run_dir: Path,
    *,
    name: str = "MetaIt",
    config: str = "MetaIt",
    prompt: str,
    steps: int | None = None,
) -> Path:
    """Init empty 1c-dev project under run_dir/workspace and write prompt + opencode.json."""
    run_dir.mkdir(parents=True, exist_ok=True)
    workspace = run_dir / "workspace"
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    repo_had_manifest = _REPO_MANIFEST.is_file()
    cmd = [
        onec_dev_bin(),
        "init",
        "--type",
        "configuration",
        "--name",
        name,
        "--config",
        config,
        "--ide-target",
        "none",
    ]
    subprocess.run(cmd, cwd=workspace, check=True)
    manifest = workspace / ".1c-dev" / "project.yaml"
    if not manifest.is_file():
        raise RuntimeError(f"init не создал манифест в workspace: {manifest}")
    if not repo_had_manifest and _REPO_MANIFEST.is_file():
        raise RuntimeError("init засорил корень репозитория: .1c-dev/project.yaml")
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    model_id = write_opencode_config(workspace, steps=steps)
    (run_dir / "model.txt").write_text(model_id + "\n", encoding="utf-8")
    return workspace


def _tee_jsonl(stdout: Any, jsonl_path: Path, transcript_path: Path) -> None:
    """Minimal JSONL tee + rough transcript (tool names)."""
    transcript_path.write_text(
        f"# Agent transcript\n\nSource: `{jsonl_path}`\n\n",
        encoding="utf-8",
    )
    with jsonl_path.open("w", encoding="utf-8") as jf, transcript_path.open(
        "a", encoding="utf-8"
    ) as tf:
        for line in stdout:
            jf.write(line)
            jf.flush()
            s = line.strip()
            if not s:
                continue
            try:
                ev = json.loads(s)
            except json.JSONDecodeError:
                continue
            part = ev.get("part") or {}
            t = ev.get("type")
            if t == "text" or part.get("type") == "text":
                text = (part.get("text") or "").strip()
                if text:
                    tf.write(f"\n### model\n\n{text}\n")
                    tf.flush()
            elif t == "tool_use" or part.get("type") == "tool":
                name = part.get("tool") or "?"
                st = part.get("state") or {}
                status = st.get("status") or "?"
                inp = st.get("input") or {}
                qn = inp.get("qualified_name") or inp.get("query") or ""
                tf.write(f"\n- **tool** `{name}` [{status}] {qn}\n")
                err = st.get("error")
                if err:
                    tf.write(f"  ERROR: {err!s}\n")
                tf.flush()


def _build_opencode_env(env_file: dict[str, str]) -> dict[str, str]:
    """Minimal env for OpenCode (polluted poetry/nvm env breaks LLM providers)."""
    # Prefer system+nvm node path; avoid poetry venv shadowing node tooling.
    path_parts = [
        str(Path.home() / ".nvm/versions/node/v22.21.0/bin"),
        str(Path.home() / ".local/bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    # Keep existing PATH entries that look like node/opencode homes.
    for part in (os.environ.get("PATH") or "").split(":"):
        if not part or part in path_parts:
            continue
        if "node" in part or "nvm" in part or part.endswith("/bin"):
            if ".cache/pypoetry" in part or "virtualenvs" in part:
                continue
            path_parts.append(part)
    proc_env: dict[str, str] = {
        "HOME": str(Path.home()),
        "USER": os.environ.get("USER") or "user",
        "LANG": os.environ.get("LANG") or "C.UTF-8",
        "PATH": ":".join(path_parts),
        "TERM": os.environ.get("TERM") or "xterm-256color",
    }
    model_id = resolve_llm_model_id(env_file)
    builtin = is_builtin_opencode_model(model_id)
    # For built-in models drop openai-compat URL/key overrides that would hijack the provider.
    skip_keys = set()
    if builtin:
        skip_keys = {
            "LLM_BASE_URL",
            "LLM_API_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_API_KEY",
            "LLM_VERIFY_SSL",
        }
    for key, val in env_file.items():
        if key in skip_keys:
            continue
        proc_env[key] = val
    if not builtin:
        if env_file.get("LLM_API_KEY"):
            proc_env["OPENAI_API_KEY"] = env_file["LLM_API_KEY"]
            proc_env["LLM_API_KEY"] = env_file["LLM_API_KEY"]
        if env_file.get("LLM_BASE_URL"):
            proc_env["OPENAI_BASE_URL"] = env_file["LLM_BASE_URL"]
            proc_env["LLM_BASE_URL"] = env_file["LLM_BASE_URL"]
        proc_env["NODE_USE_ENV_PROXY"] = env_file.get("NODE_USE_ENV_PROXY") or "1"
        proc_env["NODE_TLS_REJECT_UNAUTHORIZED"] = (
            env_file.get("NODE_TLS_REJECT_UNAUTHORIZED") or "0"
        )
    elif "LLM_MODEL" in env_file:
        proc_env["LLM_MODEL"] = env_file["LLM_MODEL"]
    return proc_env


def _jsonl_has_unexpected_server_error(jsonl_path: Path) -> bool:
    if not jsonl_path.is_file():
        return False
    text = jsonl_path.read_text(encoding="utf-8", errors="replace")
    return "Unexpected server error" in text


def run_opencode(
    run_dir: Path,
    *,
    model: str | None = None,
    title: str | None = None,
    timeout_sec: float | None = 1800.0,
    retries: int = 2,
) -> int:
    """Run `opencode run` under LLM lock. Return process exit code."""
    workspace = run_dir / "workspace"
    prompt_path = run_dir / "prompt.md"
    if not workspace.is_dir() or not prompt_path.is_file():
        raise FileNotFoundError(f"need workspace/ and prompt.md in {run_dir}")

    env_file = load_llm_env()
    model_id = (
        model
        or resolve_llm_model_id(env_file)
        or (run_dir / "model.txt").read_text(encoding="utf-8").strip()
    )
    prompt_text = prompt_path.read_text(encoding="utf-8")
    jsonl = run_dir / "agent.jsonl"
    transcript = run_dir / "agent.transcript.md"
    stderr_path = run_dir / "agent.stderr.log"
    meta = run_dir / "run-meta.txt"
    proc_env = _build_opencode_env(env_file)

    code = 1
    attempt = 0
    while attempt <= max(0, retries):
        attempt += 1
        title_s = title or f"opencode-it-{run_dir.name}-{int(time.time())}-{attempt}"
        meta.write_text(
            f"started {datetime.now(UTC).astimezone().isoformat()}\n"
            f"model {model_id}\n"
            f"title {title_s}\n"
            f"attempt {attempt}\n",
            encoding="utf-8",
        )
        cmd = [
            "opencode",
            "run",
            "--auto",
            "-m",
            model_id,
            "--format",
            "json",
            "--title",
            title_s,
            prompt_text,
        ]
        with llm_stream_lock():
            with stderr_path.open("w", encoding="utf-8") as errf:
                proc = subprocess.Popen(
                    cmd,
                    cwd=workspace,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errf,
                    text=True,
                    bufsize=1,
                    env=proc_env,
                )
                assert proc.stdout is not None
                try:
                    _tee_jsonl(proc.stdout, jsonl, transcript)
                    code = proc.wait(timeout=timeout_sec)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    code = 124
                    with meta.open("a", encoding="utf-8") as mf:
                        mf.write("timeout\n")
        with meta.open("a", encoding="utf-8") as mf:
            mf.write(
                f"exit={code} finished "
                f"{datetime.now(UTC).astimezone().isoformat()}\n"
            )
        if code == 0 or not _jsonl_has_unexpected_server_error(jsonl):
            break
        # Transient provider error: wait before single-stream retry
        time.sleep(3.0 * attempt)

    (run_dir / "finished.txt").write_text(f"exit={code}\n", encoding="utf-8")
    return int(code)


def new_run_dir(scenario: str) -> Path:
    """Create timestamped run directory under the temp OpenCode data root."""
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in scenario)
    path = DATA_ROOT / "runs" / f"{safe}-{ts}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def find_metadata_file(workspace: Path, *parts: str) -> Path | None:
    """Find a metadata file under workspace/src (XML or EDT layout)."""
    src = workspace / "src"
    if not src.is_dir():
        return None
    matches = list(src.rglob(parts[-1])) if parts else []
    # Prefer exact relative suffix match
    suffix = Path(*parts)
    for p in src.rglob("*"):
        try:
            if p.relative_to(src).as_posix().endswith(suffix.as_posix()):
                return p
        except ValueError:
            continue
    return matches[0] if matches else None


def assert_object_exists(workspace: Path, kind_folder: str, name: str) -> Path:
    """Assert Catalogs/Name.xml or EDT Name/Name.mdo exists; return path."""
    # Designer XML
    for p in (workspace / "src").rglob(f"{kind_folder}/{name}.xml"):
        return p
    # EDT
    for p in (workspace / "src").rglob(f"{kind_folder}/{name}/{name}.mdo"):
        return p
    raise AssertionError(
        f"не найден объект {kind_folder}/{name} под {workspace / 'src'}"
    )


def file_contains(path: Path, *needles: str) -> bool:
    text = path.read_text(encoding="utf-8")
    return all(n in text for n in needles)
