"""A selected bearing change carries one period through interpretation and human review."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import pytest

from industrial_phm.application.phm_explanation import PhmExplanationStore
from industrial_phm.genai import change_answer, local_explanation
from industrial_phm.genai.local_explanation import ExplanationProvider
from industrial_phm.runtime import operations_web_phm_explanation as runtime
from industrial_phm.runtime.operations_web_change_context import (
    _compact_trace,
    _current_consequence,
    _vibration_consequence,
    asset_label,
    measurement_time,
    screen_view,
    selected_change,
)
from industrial_phm.runtime.operations_web_change_review import (
    capture_change,
    handle_change_reviews_read,
    review_change,
)
from industrial_phm.runtime.operations_web_phm import handle_phm_read
from industrial_phm.runtime.operations_web_review_index import handle_review_asset_index
from industrial_phm.runtime.operations_web_vibration import acquisition_findings
from tests.support.phm import analyze, deliver, phm_workspace


class Replies:
    """Capture each model request and return a plain answer or an analysis request."""

    def __init__(self, *answers: str | dict[str, Any]) -> None:
        self.answers = list(answers)
        self.requests: list[list[dict[str, str]]] = []
        self.tool_names: list[set[str]] = []

    def __call__(self, _provider: object):
        def post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
            assert path == "/chat/completions"
            self.requests.append(payload["messages"])
            self.tool_names.append({item["function"]["name"] for item in payload.get("tools", [])})
            assert payload.get("tool_choice") == ("auto" if self.tool_names[-1] else None)
            answer = self.answers.pop(0)
            message = {"content": answer} if isinstance(answer, str) else answer
            return {"choices": [{"message": message}]}

        return post


def test_one_vibration_change_is_explained_reviewed_and_reopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = phm_workspace((tmp_path / "ws").resolve())
    for ordinal in range(1, 31):
        deliver(
            workspace,
            tmp_path / "waves",
            ordinal,
            0.5 if ordinal < 16 else 2.0,
            amplitude_unit="g",
            vertical_scale=1.0 if ordinal < 21 else 5.0,
        )
    analyze(workspace)
    changes = acquisition_findings(workspace, "bearing-a")["intervals"]
    chosen = changes[0]
    # Vertical starts later and overlaps the longer horizontal change. Keep both review targets,
    # and select the larger same-measurement change rather than the longer period.
    assert ".Vertical_" in chosen["feature"] and chosen["from"] == 21
    horizontal = next(row for row in changes if ".Horizontal_" in row["feature"])
    assert horizontal["from"] == 16 and horizontal["review_key"] != chosen["review_key"]
    earlier = acquisition_findings(workspace, "bearing-a", until=20)
    assert earlier["intervals"][0]["feature"] == horizontal["feature"]
    # 함께 달라진 특징은 기록 끝의 값도 준다: 이어지는 변화의 '지금'과 같은 때에 견준다.
    assert chosen["related"] and all(isinstance(row["latest"], float) for row in chosen["related"])
    assert acquisition_findings(workspace, "bearing-a")["intervals"] == changes
    # 진동 크기(RMS)가 커진 변화는 교체 검토 기준(비교 기간 최대의 10배, 예시)을 함께 준다.
    rising = [
        row for row in changes if row["feature"].endswith(".rms") and row["direction"] == "up"
    ]
    assert rising
    for row in changes:
        limit = row["review_limit"]
        if row in rising:
            # 화면·AI·전망이 같은 값을 말하도록 서버가 세 자리로 한 번 어림한다(8.94 g).
            assert limit["multiple"] == 10 and limit["value"] == float(
                f"{10 * limit['highest']:.3g}"
            )
            assert limit["highest"] > 0
        else:
            assert limit is None
    context = selected_change(workspace, "bearing-a", chosen["review_key"])
    screen = screen_view(workspace, context)
    if chosen in rising:
        assert screen["교체 검토 기준"].endswith("의 10배)")
        assert screen["기준과 견준 마지막 값"].endswith("%")
    rms_screen = screen_view(
        workspace, selected_change(workspace, "bearing-a", rising[0]["review_key"])
    )
    assert "예시 기준" in rms_screen["교체 검토 기준"]
    # 모델은 관제 화면에 보이는 그대로를 받는다: 설비 이름, 카드, 지금 값, 그래프.
    assert screen["설비"] == "bearing-a"
    assert asset_label(workspace, "Bearing1_1") == "베어링 1-1"
    card = screen["특이사항"]
    assert list(card)[:2] == ["신호", "기록에서 이어진 범위"]
    assert card["신호"] == chosen["label"]
    assert card["기록에서 이어진 범위"] == "기록 끝까지 이어짐"
    count = chosen["to"] - chosen["from"] + 1
    # 화면처럼 기록 시작 후 지난 시간으로 말한다('20분부터'), 몇 번째 측정이라고 하지 않는다.
    start = measurement_time(chosen["from"], context["vibration_period"])
    assert "번째" not in start and card["언제"] == f"{start}부터 {count}회 측정"
    assert card["기록 끝의 값"].endswith("배)")
    # 지금 값마다 그 축의 비교 기간 값 대비 배수를 붙인다:
    # 모델이 그래프 첫 점으로 배수를 계산하지 않게.
    now = screen["기록의 마지막 측정값"]
    period = context["vibration_period"]
    assert now[chosen["label"]].split(" · ")[0].endswith(f"g ({measurement_time(30, period)})")
    assert all(line.endswith("배") for line in now.values())
    if len(now) > 1:
        order = screen["마지막 측정의 비교 기간 대비 변화 폭 순서"]
        times = [float(part.rsplit("약 ", 1)[1].rstrip("배")) for part in order.split(", ")]
        assert times == sorted(times, reverse=True)
        assert order.startswith(chosen["label"])
        assert times == [5.0, 4.0]
    chart = screen["그래프(측정 번호, 값)"]
    assert next(iter(chart)) == chosen["label"] and chart[chosen["label"]][-1][0] == 30
    # 지금도 오르는지는 최근 10회 측정의 움직임으로 읽는다. 배수는 지금 값에만 붙인다: 같은 기간의
    # 대표값에도 붙였더니 한 축이 '3.4배'와 '4.3배'로 두 번 불렸다.
    assert not any(
        "배" in line for line in screen.get("함께 달라진 신호 (비교 기간 → 변화 구간)", [])
    )
    recent = screen["최근 10회 측정 동안"]
    assert set(recent) == set(chart)
    own = recent[chosen["label"]]
    assert own.startswith(measurement_time(20, period) + " ")
    assert f"→ {measurement_time(30, period)} " in own
    # 출처나 '판정이 없다'는 말은 모델에 주지 않는다: 그 말을 답으로 옮겼다.
    assert "기록" not in screen and "화면의 특이사항" not in screen
    question = "문제 있어?"
    summary = "기준보다 높은 진동이 구간 안에서 이어집니다."
    model = Replies(
        summary,
        {
            "tool_calls": [
                {"type": "function", "function": {"name": "open_spectrum", "arguments": "{}"}}
            ]
        },
        "주파수 대역별 에너지 비중이 달라졌습니다.",
        summary,
    )
    monkeypatch.setattr(local_explanation, "_poster", model)
    monkeypatch.setattr(runtime, "_MANAGERS", {})
    address = {"asset_id": "bearing-a", "change_id": chosen["review_key"]}
    conversation = uuid4().hex
    request = {**address, "conversation_id": conversation}
    path = "/api/v1/phm/change-explanations"
    status, body = handle_phm_read(workspace, path, urlencode(request))
    assert status == 200 and body["explanations"] == [] and not model.requests
    assert handle_phm_read(workspace, path, urlencode(address))[0] == 400
    prepared = runtime.prepare_web_explanation(workspace, request | {"question": question})
    with pytest.raises(ValueError, match="unexpected explanation fields"):
        runtime.prepare_web_explanation(workspace, prepared)
    job = runtime.request_phm_explanation(workspace.root, prepared)
    store = PhmExplanationStore(workspace.phm_explanation_path)

    def finished(identifier: object) -> dict[str, Any]:
        for _ in range(300):
            record = store.get(str(identifier))
            if record and record["status"] != "pending":
                return record
            time.sleep(0.01)
        raise AssertionError("the answer did not finish")

    record = finished(job["explanation_id"])
    assert record["status"] == "complete"
    assert record["answer"] == {"summary": summary}
    assert "screen" not in record["context"]
    assert record["context"]["answer_view"] == "변화 조사"
    # 답 머리의 범위도 대화창 머리처럼 지난 시간으로('20분 ~ 29분').
    assert record["context"]["analysis_scope"] == (
        f"{measurement_time(chosen['from'], period)} ~ {measurement_time(chosen['to'], period)}"
    )
    assert len(model.requests) == 1
    system, *turns = model.requests[0]
    assert json.loads(system["content"].rsplit("\n\n", 1)[1]) == {"screen": screen}
    assert turns == [{"role": "user", "content": question}]
    follow = runtime.request_phm_explanation(
        workspace.root,
        request | {"question": "왜 그래?", "parent_id": record["id"]},
    )
    next_record = finished(follow["explanation_id"])
    assert next_record["status"] == "complete"
    assert "history" not in next_record["context"]
    # 진동 변화에서 고를 수 있는 분석은 이미 있는 화면들이다. 고른 화면은 답에 실리고,
    # 답은 그 화면을 소개하라는 데이터를 받는다.
    offered = {"open_compare", "open_spectrum", "open_signals", "open_outlook"}
    assert model.tool_names == [offered, offered, set()]
    assert next_record["answer"]["analysis"] == "open_spectrum"
    system, *turns = model.requests[2]
    data = json.loads(system["content"].rsplit("\n\n", 1)[1])
    # 고른 화면은 답 아래 링크로 열리고, 답은 그 화면의 수치(축마다 에너지와 비중이 바뀐 대역)를
    # 화면 데이터보다 먼저 읽는다. 그 화면을 소개하라고 시키지는 않는다.
    assert list(data) == ["주파수 화면", "screen"] and data["screen"] == screen
    assert all("Hz 비중" in line for line in data["주파수 화면"].values())
    assert turns == [
        {"role": "user", "content": question},
        {"role": "assistant", "content": summary},
        {"role": "user", "content": "왜 그래?"},
    ]
    assert store.list_for(context["binding_id"], context["position"]) == []
    assert [
        row["id"] for row in handle_phm_read(workspace, path, urlencode(request))[1]["explanations"]
    ] == [next_record["id"], record["id"]]
    another = request | {"conversation_id": uuid4().hex}
    assert handle_phm_read(workspace, path, urlencode(another))[1]["explanations"] == []
    with pytest.raises(ValueError, match="same comparison"):
        runtime.request_phm_explanation(
            workspace.root, another | {"question": "왜 그래?", "parent_id": record["id"]}
        )
    # 그래프에서 짚고 물으면 그 측정의 값과 특이사항 구간 안인지가 화면 데이터 맨 앞에 온다.
    pointed = another | {"question": "여기는 어때?", "at": str(chosen["from"])}
    fresh = runtime.request_phm_explanation(workspace.root, pointed)
    done = finished(fresh["explanation_id"])
    assert done["status"] == "complete"
    assert done["context"]["pointed"] == measurement_time(chosen["from"], period)
    sent = json.loads(model.requests[3][0]["content"].rsplit("\n\n", 1)[1])["screen"]
    assert next(iter(sent)) == "설비" and list(sent)[1] == "그래프에서 짚은 곳"
    assert sent["그래프에서 짚은 곳"]["변화 구간"] == "안"
    assert model.requests[3][1:] == [{"role": "user", "content": "여기는 어때?"}]
    with pytest.raises(ValueError, match="pointed"):
        runtime.prepare_web_explanation(workspace, another | {"question": "?", "at": "어제"})
    # 화면에서 고른 다른 기간과 방향을 읽고, 모니터링 대표 변화는 다시 계산하지 않는다.
    views = (
        (
            "spectrum",
            "주파수",
            {
                "수평 진동 전체 에너지(모든 주파수 합)": "B가 A의 27.3배",
                "800~1,594 Hz가 차지하는 비중": "A 18% → B 63%",
            },
        ),
        (
            "compare",
            "기간 비교",
            {"기간 A": "7~12번째 측정", "기간 B": "14~20번째 측정", "중앙값": "1.1 → 2.3 g"},
        ),
    )
    for view, name, values in views:
        values = {"조회 범위": "7~20번째 측정", **values}
        asked = runtime.prepare_web_explanation(
            workspace,
            another
            | {
                "question": "이 화면에서 뭐가 달라졌어?",
                "view": view,
                "view_snapshot": json.dumps(values, ensure_ascii=False),
            },
        )
        # 분석 탭에서 물어도 요약과 같은 특이사항 맥락을 받는다. 지금 보고 있는 화면의 결과와
        # 요약에서 본 것은 나눠 둔다.
        assert list(asked["screen"]) == [
            "설비",
            f"지금 보고 있는 {name} 화면",
            "같은 특이사항의 요약",
        ]
        assert asked["screen"][f"지금 보고 있는 {name} 화면"] == values
        assert next(iter(asked["screen"]["같은 특이사항의 요약"])) == "특이사항"
        assert asked["_change"]["answer_view"] == name
        assert asked["_change"]["analysis_scope"] == "7~20번째 측정"
        assert f"open_{view}" not in asked["_change"]["analyses"]
    with pytest.raises(ValueError, match="analysis view"):
        runtime.prepare_web_explanation(workspace, another | {"question": "?", "view": "signals"})
    with pytest.raises(ValueError, match="screen values"):
        runtime.prepare_web_explanation(
            workspace, another | {"question": "?", "view": "signals", "view_snapshot": "[]"}
        )
    # 요약·모니터링에서 물으면 화면이 보여 준 판단(기준·남은 여유·닿는 때)이
    # 특이사항 바로 뒤에 온다.
    judgement = {"판단": "교체 권장", "견준 기준": "교체 검토 기준 8.15 g", "남은 여유": "0.88 g"}
    asked = runtime.prepare_web_explanation(
        workspace,
        another
        | {"question": "교체해야 해?", "judgement": json.dumps(judgement, ensure_ascii=False)},
    )
    assert list(asked["screen"])[:3] == ["설비", "특이사항", "화면의 판단"]
    assert asked["screen"]["화면의 판단"] == judgement
    # 분석 탭에서 물어도 요약이 보여 준 판단을 같은 자리에 받는다: 탭마다 할 일이 달라지지 않게.
    asked = runtime.prepare_web_explanation(
        workspace,
        another
        | {
            "question": "?",
            "view": "compare",
            "view_snapshot": json.dumps(values, ensure_ascii=False),
            "judgement": json.dumps(judgement, ensure_ascii=False),
        },
    )
    summary = asked["screen"]["같은 특이사항의 요약"]
    assert list(summary)[:2] == ["특이사항", "화면의 판단"]
    assert summary["화면의 판단"] == judgement
    with pytest.raises(ValueError, match="screen values"):
        runtime.prepare_web_explanation(
            workspace, another | {"question": "?", "judgement": json.dumps({"판단": ""})}
        )

    selection = {"asset_id": "bearing-a", "finding_id": chosen["review_key"]}
    capture = capture_change(workspace.root, selection)
    write = {
        "asset_id": "bearing-a",
        "capture_id": capture["capture_id"],
        "action": "acknowledge",
        "note": record["answer"]["summary"],
        "decision": "observe",
        "event_id": str(uuid4()),
    }
    review_change(workspace.root, write)
    review_change(
        workspace.root,
        {
            **write,
            "action": "note",
            "note": "주파수 비교 확인",
            "decision": None,
            "event_id": str(uuid4()),
        },
    )
    status, restored = handle_change_reviews_read(workspace, urlencode(selection))
    saved = restored["captures"][0]
    assert status == 200 and saved["snapshot"]["change"]["kind"] == "vibration"
    assert saved["snapshot"]["change"]["finding"] == chosen
    assert saved["review"]["status"] == "acknowledged"
    assert len(saved["review"]["events"]) == 2
    assert handle_review_asset_index(workspace, "")[1]["asset_ids"] == ["bearing-a"]


def test_change_chat_uses_one_completion_with_the_actual_question_and_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Replies("**기록상 변화는 있었습니다.** 그때 전류도 낮아졌습니다.")
    monkeypatch.setattr(local_explanation, "_poster", model)
    context = {
        "question": "왜 그래?",
        "history": [
            {"question": "뭐가 달라졌어?", "answer": "전압이 올랐어요."},
            {"question": "문제 있어?", "answer": "기록에 변화는 있었어요."},
        ],
        "screen": {"선택한 변화": {"비교 기간 값": 222, "변화 구간 중앙값": 226}},
    }
    assert change_answer.generate_change_answer(context, ExplanationProvider()) == {
        "summary": "**기록상 변화는 있었습니다.** 그때 전류도 낮아졌습니다."
    }
    assert len(model.requests) == 1
    assert model.requests[0][1:] == [
        {"role": "user", "content": "뭐가 달라졌어?"},
        {"role": "assistant", "content": "전압이 올랐어요."},
        {"role": "user", "content": "문제 있어?"},
        {"role": "assistant", "content": "기록에 변화는 있었어요."},
        {"role": "user", "content": "왜 그래?"},
    ]


def test_change_consequence_requires_a_matching_signal_and_continuing_rise() -> None:
    change = {
        "key": "phase-t",
        "label": "T상전류",
        "observed_property": "phase current",
        "direction": "up",
        "typical_value": 185,
    }
    record = {
        "nameplate": {"rated_current_a": 300},
        "signals": [{"key": "phase-t", "latest": {"value": 259}}],
    }
    action = _current_consequence(record, change)
    assert "실제 정격을 넘는 상태가 지속되면 과부하" in action["조건부 영향"]
    # 화면이 이미 정격과 견준 값과 닿는 때를 보이므로, 정격을 다시 확인하라고 넘기지 않는다.
    assert "사용자 확인" not in action
    # 할 일은 화면에 있는 것으로만: 늘어난 까닭부터 확인하고, 넘어 이어지면 운전 절차대로.
    assert "보호 경보" not in action["조치 검토"] and "운전 절차" in action["조치 검토"]
    assert "300" not in action["조치 검토"]
    assert not _current_consequence(record, change | {"key": "different-source"})
    assert not _current_consequence(record, change | {"typical_value": 255})

    change = {
        "feature": "feature.Horizontal_vibration_signals.rms",
        "direction": "up",
        "unit": "g",
        "typical_value": 3.3,
    }
    consequence = _vibration_consequence(change, {122: 4.34, 123: 7.27}, 123, 60)
    assert "4.34 g에서 7.27 g" in consequence["관측"]
    assert "손상 위험" in consequence["조건부 영향"]
    assert not _vibration_consequence(change, {122: 7.27, 123: 4.34}, 123, 60)
    assert not _vibration_consequence(change, {121: 4.34, 123: 7.27}, 123, 60)


def test_conclusion_instruction_uses_the_equipment_consequence_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Replies("진동이 계속 커지면 부품 손상 위험이 높아질 수 있습니다.")
    monkeypatch.setattr(local_explanation, "_poster", model)
    change_answer.generate_change_answer(
        {
            "question": "결론이 뭐야?",
            "screen": {"변화가 이어질 경우": {"조건부 영향": "손상 위험"}},
        },
        ExplanationProvider(),
    )
    assert len(model.requests) == 1
    prompt = model.requests[0][0]["content"]
    assert "그 조건부터 답한다" in prompt and "손상 위험" in prompt
    assert model.requests[0][-1]["content"] == "결론이 뭐야?"


def test_decision_questions_are_answered_from_the_judgement_on_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Replies("아직 정격의 86%이고, 이대로 오르면 약 1.8일 뒤 정격에 닿습니다.")
    monkeypatch.setattr(local_explanation, "_poster", model)
    change_answer.generate_change_answer(
        {
            "question": "지금 세워야 해?",
            "screen": {
                "화면의 판단": {
                    "견준 기준": "정격 전류 약 300 A",
                    "마지막 값": "259 A · 기준의 86%",
                    "남은 여유": "41 A",
                    "기준 도달": "이대로 오르면 약 1.8일 뒤 (2월 5일(금) 18시쯤)",
                },
                "변화가 이어질 경우": {
                    "관측": "T상전류의 마지막 실측 259 A · 추정 정격 약 300 A",
                    "조치 검토": "실제 정격 초과가 지속되거나 보호 경보가 발생하면 정지 여부 검토",
                },
                "설비 정보": "잉가솔랜드 · 2017년 · 정격 152 kW · 380 V",
            },
        },
        ExplanationProvider(),
    )
    prompt = model.requests[0][0]["content"]
    assert "첫 문장에서 이 판단으로 답한다" in prompt and "약 1.8일 뒤" in prompt
    assert "'조치 검토'를 할 일로 쓴다" in prompt
    # 답은 첫 줄에 답, '- ' 근거, 마지막 줄에 할 일로 쓴다(화면이 목록으로 그린다).
    assert "'- '로 시작하는 줄" in prompt
    # 화면이 보인 정격·닿는 때를 두고 제품 정보표를 다시 확인하라고 넘기지 않는다.
    assert "제품 정보표" not in prompt and "도달 예상 시점으로 정지 여부를 판단하지" not in prompt


def test_ai_chart_sample_keeps_brief_peaks_dips_and_ends_in_order() -> None:
    trace = [[i, 1.0] for i in range(50)]
    trace[7][1] = 9.0
    trace[22][1] = -4.0
    trace[-1][1] = 3.0

    sampled = _compact_trace(trace)

    assert len(sampled) <= 12
    assert sampled == sorted(sampled)
    assert sampled[0] == trace[0] and sampled[-1] == trace[-1]
    assert trace[7] in sampled and trace[22] in sampled
