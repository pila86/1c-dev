"""OpenCode LLM readiness: skip on expired token or unavailable model."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers_opencode import (
    classify_llm_infra_failure,
    infra_skip_reason_from_run,
    probe_llm,
    reset_llm_probe_cache,
)


@pytest.fixture(autouse=True)
def _clear_probe_cache() -> None:
    reset_llm_probe_cache()
    yield
    reset_llm_probe_cache()


def test_classify_expired_or_invalid_token() -> None:
    expired = (
        '{"type":"error","error":{"name":"APIError","data":'
        '{"message":"Unauthorized: срок действия токена истек","statusCode":401}}}'
    )
    revoked = (
        '{"type":"error","error":{"name":"APIError","data":'
        '{"message":"Unauthorized: Недействительный или отозванный токен",'
        '"statusCode":401}}}'
    )
    assert classify_llm_infra_failure(expired) is not None
    assert "токен" in (classify_llm_infra_failure(expired) or "")
    assert classify_llm_infra_failure(revoked) is not None


def test_classify_model_unavailable() -> None:
    text = "HTTP 503 upstream unavailable"
    reason = classify_llm_infra_failure(text)
    assert reason is not None
    assert "недоступна" in reason


def test_classify_agent_failure_is_not_infra() -> None:
    text = '{"type":"text","part":{"type":"text","text":"не удалось создать справочник"}}'
    assert classify_llm_infra_failure(text) is None


def test_infra_skip_reason_from_jsonl(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "agent.jsonl").write_text(
        '{"type":"error","error":{"name":"APIError","data":{"statusCode":401}}}\n',
        encoding="utf-8",
    )
    reason = infra_skip_reason_from_run(run_dir)
    assert reason is not None
    assert "токен" in reason


def test_probe_llm_skips_on_unauthorized(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_request(
        env: dict[str, str],
        url: str,
        *,
        payload: dict[str, object] | None = None,
    ) -> tuple[int, str]:
        return 401, '{"detail":"Недействительный или отозванный токен"}'

    monkeypatch.setattr("tests.helpers_opencode._llm_request", fake_request)
    ok, reason = probe_llm(
        {
            "LLM_BASE_URL": "https://llm.example/v1",
            "LLM_API_KEY": "dummy",
            "LLM_MODEL": "qwen",
        }
    )
    assert ok is False
    assert "токен" in reason


def test_probe_llm_ok_on_models(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_request(
        env: dict[str, str],
        url: str,
        *,
        payload: dict[str, object] | None = None,
    ) -> tuple[int, str]:
        assert url.endswith("/models")
        return 200, '{"data":[{"id":"qwen"}]}'

    monkeypatch.setattr("tests.helpers_opencode._llm_request", fake_request)
    ok, reason = probe_llm(
        {
            "LLM_BASE_URL": "https://llm.example/v1",
            "LLM_API_KEY": "dummy",
            "LLM_MODEL": "qwen",
        }
    )
    assert ok is True
    assert reason == "ok"
