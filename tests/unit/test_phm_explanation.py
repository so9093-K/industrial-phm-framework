from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError

import pytest

from industrial_phm.application.phm_explanation import PhmExplanationStore
from industrial_phm.genai import local_explanation
from industrial_phm.genai.local_explanation import (
    AnalysisExplanationError,
    ExplanationProvider,
    complete_chat,
)
from industrial_phm.runtime.operations_web_phm_explanation import (
    configured_provider,
    request_phm_review,
)
from tests.support.phm import analyze, deliver, phm_workspace


def test_the_model_server_gets_time_to_wake_before_the_computed_summary_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A local model idle long enough to be swapped out took 64 s to answer its first request.
    monkeypatch.delenv("INDUSTRIAL_PHM_GENAI_TIMEOUT_SECONDS", raising=False)
    assert configured_provider().timeout_seconds == 120
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_TIMEOUT_SECONDS", "90")
    assert configured_provider().timeout_seconds == 90
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_TIMEOUT_SECONDS", "600")
    with pytest.raises(AnalysisExplanationError):
        configured_provider()


def test_job_records_immutable_context_and_interrupted_generation_is_not_success(
    tmp_path: Path,
) -> None:
    store = PhmExplanationStore(tmp_path / "explanations.sqlite")
    context = {
        "binding_id": "b",
        "position": 3,
        "analysis_run_id": "run",
        "package_id": "p",
        "output": {"score": 0.5},
    }
    identifier = store.request(context, model="local-main", owner="old")
    context["output"]["score"] = 99
    assert store.get(identifier)["context"]["output"]["score"] == 0.5
    store.recover("new")
    assert store.get(identifier)["status"] == "failed"
    store.finish(identifier, owner="old", text="stale completion")
    assert store.get(identifier)["text"] == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "https://example.com/v1",
        "http://user:secret@127.0.0.1/v1",
        "http://127.0.0.1:9400/v1?key=secret",
    ],
)
def test_provider_rejects_unconfigured_remote_or_credentials_in_url(url: str) -> None:
    with pytest.raises(AnalysisExplanationError):
        ExplanationProvider(base_url=url)


def test_chat_retries_without_tools_if_the_provider_rejects_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, object]] = []

    def post(path: str, payload: dict[str, object]) -> object:
        requests.append(payload)
        if "tools" in payload:
            raise HTTPError(path, 422, "unsupported tools", {}, None)
        return {"choices": [{"message": {"content": "진동이 높아졌습니다."}}]}

    monkeypatch.setattr(local_explanation, "_poster", lambda _provider: post)
    result = complete_chat(
        ExplanationProvider(),
        [{"role": "user", "content": "어떤 변화가 있었나요?"}],
        max_tokens=300,
        tools={"open_spectrum": "주파수 분석"},
    )
    assert result == ("summary", "진동이 높아졌습니다.")
    assert [request.get("tool_choice") for request in requests] == ["auto", None]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [("open_other", "{}"), ("open_spectrum", '{"asset": "other"}')],
)
def test_chat_only_accepts_the_available_analyses_with_bound_arguments(
    monkeypatch: pytest.MonkeyPatch, name: str, arguments: str
) -> None:
    def post(_path: str, _payload: dict[str, object]) -> object:
        return {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            },
                        ]
                    }
                }
            ]
        }

    monkeypatch.setattr(local_explanation, "_poster", lambda _provider: post)
    with pytest.raises(AnalysisExplanationError, match="invalid chat analysis request"):
        complete_chat(
            ExplanationProvider(), [], max_tokens=300, tools={"open_spectrum": "주파수 분석"}
        )


def test_ai_unavailable_still_allows_direct_review_of_exact_stored_result(tmp_path: Path) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    for i in range(1, 4):
        deliver(workspace, tmp_path / "waves", i, 0.5)
    analyze(workspace)
    result = request_phm_review(
        workspace.root, {"binding_id": "anomaly-a", "position": 3, "explanation_id": None}
    )
    assert result["status"] == "open" and result["analysis_run_id"]
    assert not workspace.phm_explanation_path.exists()


def test_facts_state_meanings_the_model_must_not_reinterpret() -> None:
    from industrial_phm.application.phm_explanation import explanation_facts

    replayed = "\n".join(
        explanation_facts(
            {"task": "anomaly-score", "score": 0.5, "threshold": 1.0, "applicability": "inside"},
            {},
            asset_id="b1",
            recorded_replay=True,
        )
    )
    assert "운영 합격 판정이 기록되어 있지 않습니다" in replayed
    assert "저장 기록으로 계산한 결과" in replayed

    anomaly = "\n".join(
        explanation_facts(
            {
                "task": "anomaly-score",
                "score": 2.5,
                "threshold": 1.0,
                "exceeds_threshold": True,
                "feature_contributions": {"a": 0.1, "b": 2.0, "c": 0.4},
                "applicability": "unknown",
            },
            {"acceptance": "FAIL (protocol v1 §3)"},
            asset_id="x",
            recorded_replay=False,
        )
    )
    assert "모델 기준선 1.00 를 초과" in anomaly
    assert "모델 점수를 올린 신호(올린 몫): b 80% · c 16% · a 4%" in anomaly
    assert "FAIL (protocol v1 §3)" in anomaly and "RUL" not in anomaly


def _model_server(answer: str, status: int = 200) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_a_server_error_uses_the_fallback_but_a_working_server_does_not() -> None:
    failing, working, spare = _model_server("", 503), _model_server("A"), _model_server("B")
    try:
        messages = [{"role": "user", "content": "?"}]
        url = "http://127.0.0.1:{}/v1".format
        spare_provider = ExplanationProvider(base_url=url(spare.server_port))
        assert complete_chat(
            ExplanationProvider(base_url=url(failing.server_port), fallback=spare_provider),
            messages,
            max_tokens=10,
        ) == ("summary", "B")
        assert complete_chat(
            ExplanationProvider(base_url=url(working.server_port), fallback=spare_provider),
            messages,
            max_tokens=10,
        ) == ("summary", "A")
        with pytest.raises(AnalysisExplanationError):
            complete_chat(
                ExplanationProvider(base_url=url(failing.server_port)), messages, max_tokens=10
            )
    finally:
        for server in (failing, working, spare):
            server.shutdown()


def test_the_fallback_server_comes_from_its_own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BASE_URL", "API_KEY", "ALLOW_REMOTE", "TIMEOUT_SECONDS", "FALLBACK_BASE_URL"):
        monkeypatch.delenv("INDUSTRIAL_PHM_GENAI_" + name, raising=False)
    assert configured_provider().fallback is None
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_BASE_URL", "https://model.example.net:8443/v1")
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_API_KEY", "key")
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_ALLOW_REMOTE", "1")
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_FALLBACK_BASE_URL", "http://127.0.0.1:9400/v1")
    provider = configured_provider()
    assert (provider.base_url, provider.api_key, provider.timeout_seconds) == (
        "https://model.example.net:8443/v1",
        "key",
        30,
    )
    assert provider.fallback is not None
    assert (provider.fallback.base_url, provider.fallback.api_key) == (
        "http://127.0.0.1:9400/v1",
        None,
    )
    # compose는 설정하지 않은 값을 빈 문자열로 넘긴다.
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_FALLBACK_BASE_URL", "")
    monkeypatch.setenv("INDUSTRIAL_PHM_GENAI_TIMEOUT_SECONDS", "")
    assert configured_provider().fallback is None
    assert configured_provider().timeout_seconds == 120
