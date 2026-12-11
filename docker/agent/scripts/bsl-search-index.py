#!/usr/bin/env python3
"""One-shot: ensure bsl-methods index in Elasticsearch (OH compose profile mcp-search).

Order:
1. If index already has docs and BSL_SEARCH_REINDEX is off — exit 0 (skip).
2. Prefer pre-normalized JSONL at CORPUS_JSONL / CORPUS_DIR (host share = B).
3. Else download HF units_curated.jsonl, normalize, persist under CORPUS_DIR (A).
4. Bulk-load into ES.

Deps: pip install huggingface_hub (only needed when downloading).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HF_REPO = os.environ.get("BSL_SEARCH_HF_REPO", "pupkaZALUPKA/1c-bsl-dataset")
HF_FILE = os.environ.get("BSL_SEARCH_HF_FILE", "units_curated.jsonl")
ES_URL = os.environ.get("ES_URL", "http://elasticsearch:9200").rstrip("/")
INDEX = os.environ.get("ELASTICSEARCH_INDEX", "bsl-methods")
CORPUS_DIR = Path(os.environ.get("CORPUS_DIR", "/data/bsl-search"))
CORPUS_JSONL = Path(
    os.environ.get(
        "CORPUS_JSONL",
        str(CORPUS_DIR / "units_curated.normalized.jsonl"),
    )
)
MAX_BODY_LEN = int(os.environ.get("BSL_SEARCH_MAX_BODY_LEN", "30000"))
BATCH_SIZE = int(os.environ.get("BSL_SEARCH_BULK_BATCH", "500"))
WAIT_SECS = int(os.environ.get("BSL_SEARCH_ES_WAIT_SECS", "180"))
REINDEX = os.environ.get("BSL_SEARCH_REINDEX", "").strip().lower() in (
    "1",
    "true",
    "yes",
)


def log(msg: str) -> None:
    print(f"[bsl-search-index] {msg}", flush=True)


def normalize_body(body: str) -> str:
    return body.replace("\r\n", "\n").replace("\r", "\n").strip()


def build_search_text(row: dict[str, Any], body: str) -> str:
    fields = (
        ("Имя", row.get("name")),
        ("Параметры", row.get("params")),
        ("Тип модуля", row.get("module_type")),
        ("Директива", row.get("directive")),
        ("Вид", row.get("kind")),
        ("Документация", row.get("doc")),
        ("Код", body),
    )
    return "\n".join(f"{label}: {value}" for label, value in fields if value)


def normalize_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row.get("body"), str) or not isinstance(row.get("name"), str):
        return None
    body = normalize_body(row["body"])
    if not body or len(body) > MAX_BODY_LEN:
        return None
    result = dict(row)
    result["body"] = body
    result["body_len"] = len(body)
    result["exact_hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    result["id"] = hashlib.sha256(
        f"{row.get('repo', '')}\n{row.get('file', '')}\n{row['name']}\n{body}".encode()
    ).hexdigest()
    result["search_text"] = build_search_text(row, body)
    result.setdefault("source_type", "code")
    result.setdefault("authority", "implementation")
    return result


def es_mapping() -> dict[str, Any]:
    return {
        "mappings": {
            "properties": {
                "id": {"type": "keyword"},
                "repo": {"type": "keyword"},
                "file": {"type": "keyword"},
                "module_type": {"type": "keyword"},
                "directive": {"type": "keyword"},
                "kind": {"type": "keyword"},
                "name": {
                    "type": "text",
                    "fields": {"keyword": {"type": "keyword"}},
                    "analyzer": "russian",
                },
                "params": {"type": "text", "analyzer": "russian"},
                "export": {"type": "boolean"},
                "doc": {"type": "text", "analyzer": "russian"},
                "body": {"type": "text"},
                "search_text": {"type": "text", "analyzer": "russian"},
                "body_len": {"type": "integer"},
                "exact_hash": {"type": "keyword"},
                "source_type": {"type": "keyword"},
                "authority": {"type": "keyword"},
                "is_bsp": {"type": "boolean"},
                "embedding": {
                    "type": "dense_vector",
                    "dims": 1536,
                    "index": True,
                    "similarity": "cosine",
                },
            }
        }
    }


def es_request(
    path: str,
    *,
    method: str = "GET",
    payload: Any = None,
    timeout: int = 60,
    content_type: str = "application/json",
    raw: bytes | None = None,
) -> Any:
    data = raw
    if data is None and payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = content_type
    api_key = os.environ.get("ELASTICSEARCH_API_KEY")
    if api_key:
        headers["Authorization"] = f"ApiKey {api_key}"
    req = urllib.request.Request(
        ES_URL + path,
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        body = response.read()
        return json.loads(body) if body else None


def wait_es() -> None:
    deadline = time.time() + WAIT_SECS
    last = ""
    while time.time() < deadline:
        try:
            es_request("/", timeout=5)
            log(f"ES ready at {ES_URL}")
            return
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last = str(exc)
            time.sleep(2)
    raise SystemExit(f"ES not ready after {WAIT_SECS}s: {last}")


def doc_count() -> int | None:
    try:
        result = es_request(f"/{INDEX}/_count")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None
    if not isinstance(result, dict):
        return None
    count = result.get("count")
    return int(count) if isinstance(count, int) else None


def index_exists() -> bool:
    try:
        es_request(f"/{INDEX}")
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def batches(rows: Iterable[dict[str, Any]], size: int) -> Iterable[list[dict[str, Any]]]:
    batch: list[dict[str, Any]] = []
    for row in rows:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def ensure_corpus() -> Path:
    if CORPUS_JSONL.is_file() and CORPUS_JSONL.stat().st_size > 0:
        log(f"using existing corpus: {CORPUS_JSONL}")
        return CORPUS_JSONL

    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise SystemExit(
            "huggingface_hub missing and no CORPUS_JSONL — "
            "pip install huggingface_hub or mount normalized JSONL"
        ) from exc

    token = os.environ.get("HF_TOKEN") or None
    cache_dir = CORPUS_DIR / "hf-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    log(f"downloading {HF_REPO}/{HF_FILE}…")
    raw_path = Path(
        hf_hub_download(
            repo_id=HF_REPO,
            filename=HF_FILE,
            repo_type="dataset",
            token=token,
            local_dir=str(cache_dir),
        )
    )

    out = CORPUS_JSONL
    tmp = out.with_suffix(".tmp")
    written = 0
    seen: set[str] = set()
    log(f"normalizing → {out}")
    with raw_path.open(encoding="utf-8") as source, tmp.open("w", encoding="utf-8") as target:
        for line in source:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            normalized = normalize_row(row)
            if normalized is None:
                continue
            digest = str(normalized["exact_hash"])
            if digest in seen:
                continue
            seen.add(digest)
            target.write(json.dumps(normalized, ensure_ascii=False) + "\n")
            written += 1
            if written % 50_000 == 0:
                log(f"normalized {written} methods…")
    os.replace(tmp, out)
    log(f"corpus ready: {written} methods")
    return out


def bulk_load(jsonl_path: Path) -> int:
    existing = doc_count()
    if existing is not None and existing > 0 and not REINDEX:
        log(f"index {INDEX} already has {existing} docs — skip")
        return existing

    exists = index_exists()
    if REINDEX and exists:
        log(f"deleting index {INDEX} (reindex)")
        es_request(f"/{INDEX}", method="DELETE")
        exists = False

    if not exists:
        log(f"creating index {INDEX}")
        es_request(f"/{INDEX}", method="PUT", payload=es_mapping())

    log(f"bulk-load {jsonl_path.name} → {INDEX}")
    total = 0
    with jsonl_path.open(encoding="utf-8") as source:
        rows = (json.loads(line) for line in source if line.strip())
        for batch in batches(rows, BATCH_SIZE):
            bulk_lines: list[str] = []
            for row in batch:
                doc_id = str(row.get("id") or "")
                if not doc_id:
                    continue
                bulk_lines.append(
                    json.dumps(
                        {"index": {"_index": INDEX, "_id": doc_id}},
                        ensure_ascii=False,
                    )
                )
                bulk_lines.append(json.dumps(row, ensure_ascii=False))
            if not bulk_lines:
                continue
            payload = ("\n".join(bulk_lines) + "\n").encode("utf-8")
            result = es_request(
                "/_bulk",
                method="POST",
                raw=payload,
                content_type="application/x-ndjson",
                timeout=180,
            )
            if isinstance(result, dict) and result.get("errors"):
                errors = [
                    item
                    for item in result.get("items", [])
                    if item.get("index", {}).get("status", 500) >= 300
                ]
                raise SystemExit(f"bulk indexing failed ({len(errors)} docs)")
            total += len(batch)
            if total % 25_000 == 0:
                log(f"loaded {total} docs…")
    es_request(f"/{INDEX}/_refresh", method="POST")
    log(f"done: loaded {total} docs into {INDEX}")
    return total


def main() -> int:
    wait_es()
    existing = doc_count()
    if existing is not None and existing > 0 and not REINDEX:
        log(f"index {INDEX} already has {existing} docs — skip")
        return 0
    jsonl = ensure_corpus()
    bulk_load(jsonl)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
