from __future__ import annotations

import json
import time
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
    _answer_object,
    complete_chat,
    complete_json,
)
from industrial_phm.runtime.operations_web_phm_explanation import (
    ExplanationManager,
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


@pytest.mark.parametrize("chat_status", [200, 422])
def test_schema_constrained_chat_and_responses_fallback_keep_model_and_messages(
    chat_status: int,
) -> None:
    seen = []
    answer = {"summary": "stored comparison answer"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            if chat_status != 200 and self.path.endswith("/chat/completions"):
                self.send_response(chat_status)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            text = json.dumps(answer)
            payload = (
                {"choices": [{"message": {"content": text}}]}
                if self.path.endswith("/chat/completions")
                else {
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": text}]}
                    ]
                }
            )
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "{}"},
        {"role": "assistant", "content": "draft"},
        {"role": "user", "content": "fix"},
    ]
    try:
        result = complete_json(
            ExplanationProvider(base_url=f"http://127.0.0.1:{server.server_port}/v1"),
            messages,
            schema,
        )
        assert result == answer
        assert len(seen) == (1 if chat_status == 200 else 2)
        chat = seen[0][1]
        assert chat["model"] == "local-main" and "store" not in chat
        assert chat["messages"] == messages
        assert chat["response_format"]["json_schema"]["schema"] == schema
        if chat_status != 200:
            responses = seen[1][1]
            assert responses["instructions"] == "rules" and responses["store"] is False
            assert [m["role"] for m in responses["input"]] == ["user", "assistant", "user"]
            assert responses["text"]["format"]["schema"] == schema
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_plain_chat_answers_when_the_model_has_no_structured_output() -> None:
    """A local gateway profile can refuse every schema field yet answer plain Chat."""
    seen = []
    answer = {"summary": "stored comparison answer"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            if "response_format" in body or "text" in body:
                self.send_response(422)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            fenced = "```json\n" + json.dumps(answer) + "\n```"
            self.wfile.write(json.dumps({"choices": [{"message": {"content": fenced}}]}).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "{}"}]
    try:
        result = complete_json(
            ExplanationProvider(base_url=f"http://127.0.0.1:{server.server_port}/v1"),
            messages,
            schema,
        )
        assert result == answer
        assert [path for path, _ in seen] == [
            "/v1/chat/completions",
            "/v1/responses",
            "/v1/chat/completions",
        ]
        plain = seen[2][1]
        assert "response_format" not in plain and plain["model"] == "local-main"
        assert plain["messages"][0]["content"].startswith("rules\n\n")
        assert json.dumps(schema, ensure_ascii=False) in plain["messages"][0]["content"]
        assert plain["messages"][1:] == messages[1:]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_an_answer_written_after_an_echoed_schema_in_a_code_fence_is_read() -> None:
    """Seen from the local model: '```json', the schema, then the answer, fence left open."""
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    answer = {"summary": "순서대로 답합니다."}
    for text in (
        "```json\n" + json.dumps(schema) + "\n" + json.dumps(answer, ensure_ascii=False),
        "```json\n" + json.dumps(schema) + "\n```\n```json\n" + json.dumps(answer) + "\n```",
    ):
        assert _answer_object(text, schema) == answer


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


def test_explanation_manager_never_changes_score_and_review_cannot_link_other_result(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    for i in range(1, 4):
        deliver(workspace, tmp_path / "waves", i, 0.5)
    analyze(workspace)
    from industrial_phm.runtime import operations_web_phm_explanation as runtime

    answer = {
        "summary": "source-bound answer",
        "observations": [],
        "next_signals": [],
        "next_step": "next",
        "checks": {"summary_source": "model"},
    }
    monkeypatch.setattr(runtime, "generate_grounded_answer", lambda context, provider: answer)
    manager = ExplanationManager(workspace.root)
    job = manager.request("anomaly-a", 3)
    for _ in range(100):
        record = manager.store.get(job["explanation_id"])
        if record["status"] != "pending":
            break
        time.sleep(0.01)
    assert record["status"] == "complete" and record["context"]["position"] == 3
    assert record["answer"] == answer and record["text"] == "source-bound answer next"
    linked = request_phm_review(
        workspace.root, {"binding_id": "anomaly-a", "position": 3, "explanation_id": record["id"]}
    )
    assert linked["explanation_id"] == record["id"]
    with pytest.raises(ValueError, match="does not match"):
        request_phm_review(
            workspace.root,
            {"binding_id": "anomaly-a", "position": 2, "explanation_id": record["id"]},
        )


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


def test_status_verdicts_are_flagged_but_negations_are_not() -> None:
    from industrial_phm.genai.local_explanation import verdict_phrases

    observed = "이 데이터는 정상 범위 내에 있음을 시사합니다. 이상 없음으로 보이며 고장입니다."
    assert verdict_phrases(observed) == ["고장입니다", "이상 없음", "정상 범위"]
    assert verdict_phrases("모델 기준선 이하는 '정상' 판정이 아닙니다. 고장 판정이 아닙니다.") == []
    assert verdict_phrases("현재 이상 징후가 심각하지 않으며 위험이 낮습니다.") == [
        "위험이 낮",
        "이상 징후가 심각하지 않",
    ]


def test_follow_up_carries_the_turn_it_continues_of_the_same_comparison_only(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    for i in range(1, 5):
        deliver(workspace, tmp_path / "waves", i, 0.5 * i)
    analyze(workspace)
    from industrial_phm.runtime import operations_web_phm_explanation as runtime

    seen: list[dict] = []

    def answer(context, provider):
        seen.append(context)
        return {
            "summary": f"답 {len(seen)}",
            "observations": [],
            "next_signals": [],
            "next_step": "",
            "checks": {"summary_source": "model"},
        }

    monkeypatch.setattr(runtime, "generate_grounded_answer", answer)
    manager = ExplanationManager(workspace.root)

    def finished(job: dict) -> dict:
        for _ in range(200):
            record = manager.store.get(job["explanation_id"])
            if record["status"] != "pending":
                return record
            time.sleep(0.01)
        raise AssertionError("explanation did not finish")

    first = finished(manager.request("anomaly-a", 4, compare_position=1, question="처음 질문"))
    second = finished(
        manager.request(
            "anomaly-a", 4, compare_position=1, question="이어서", parent_id=first["id"]
        )
    )
    assert seen[1]["history"] == [{"question": "처음 질문", "answer": "답 1"}]
    finished(
        manager.request(
            "anomaly-a", 4, compare_position=1, question="세 번째", parent_id=second["id"]
        )
    )
    # Only the turn being continued goes back to the model, not the whole thread.
    assert [turn["question"] for turn in seen[2]["history"]] == ["이어서"]
    with pytest.raises(ValueError, match="same comparison"):
        manager.request(
            "anomaly-a", 4, compare_position=2, question="다른 비교", parent_id=first["id"]
        )


def test_an_echoed_schema_or_text_after_the_answer_does_not_discard_the_answer() -> None:
    """A local model may repeat the schema first and keep writing after its answer."""
    answer = {"summary": "stored comparison answer"}
    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            content = json.dumps(schema) + json.dumps(answer) + '\n{"summary": "second"} 끝.'
            self.wfile.write(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = complete_json(
            ExplanationProvider(base_url=f"http://127.0.0.1:{server.server_port}/v1"),
            [{"role": "user", "content": "{}"}],
            schema,
        )
        assert result == answer
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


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


def test_a_switched_off_model_server_hands_the_question_to_the_fallback() -> None:
    # 원격 서버는 밤에 꺼 둔다. 닿지 않으면 같은 질문을 이 컴퓨터의 모델 서버가 받는다.
    local = _model_server("전압이 높아졌습니다.")
    off = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = off.server_port
    off.server_close()
    try:
        provider = ExplanationProvider(
            base_url=f"http://127.0.0.1:{port}/v1",
            timeout_seconds=5,
            fallback=ExplanationProvider(base_url=f"http://127.0.0.1:{local.server_port}/v1"),
        )
        messages = [{"role": "user", "content": "무엇이 달라졌나요?"}]
        assert complete_chat(provider, messages, max_tokens=50) == (
            "summary",
            "전압이 높아졌습니다.",
        )
        local_json = _model_server('{"answer": "전압"}')
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        }
        json_provider = ExplanationProvider(
            base_url=f"http://127.0.0.1:{port}/v1",
            timeout_seconds=5,
            fallback=ExplanationProvider(base_url=f"http://127.0.0.1:{local_json.server_port}/v1"),
        )
        assert complete_json(json_provider, messages, schema) == {"answer": "전압"}
        local_json.shutdown()
    finally:
        local.shutdown()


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
