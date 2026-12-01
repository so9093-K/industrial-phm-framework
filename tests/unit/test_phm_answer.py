from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from industrial_phm.application.acquisition_snapshot import SqliteAcquisitionSnapshotRepository
from industrial_phm.application.phm_analysis import SqlitePhmAnalysisStore
from industrial_phm.application.phm_explanation import explanation_context
from industrial_phm.genai import phm_answer
from industrial_phm.genai.local_explanation import AnalysisExplanationError, ExplanationProvider
from industrial_phm.genai.phm_answer import (
    answer_input,
    check_answer,
    generate_grounded_answer,
    soften,
    text_issues,
)
from tests.support.phm import analyze, deliver, phm_workspace

RMS = "feature.Horizontal_vibration_signals.rms"
PEAK = "feature.Horizontal_vibration_signals.peak_to_peak"
VERTICAL = "feature.Vertical_vibration_signals.rms"


@pytest.fixture(scope="module")
def contexts(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("answer")
    workspace = phm_workspace(root / "ws")
    for ordinal, scale in enumerate((0.5, 0.6, 3.0, 3.2), start=1):
        deliver(workspace, root / "waves", ordinal, scale)
    analyze(workspace)
    store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
    snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
    return {
        binding: explanation_context(
            store, workspace.models_path, snapshots, binding, 4, compare_position=1
        )
        for binding in ("anomaly-a", "anomaly-b")
    }


def test_model_reads_directions_and_names_not_values(contexts: dict[str, Any]) -> None:
    payload = answer_input(contexts["anomaly-a"])
    assert payload["primary"] == {
        "name": "이상 점수",
        "model": "진동 변화 탐지 모델",
        "change": "증가",
        "reference": "이상 판정 기준 초과",
        "threshold_ratio": 1.79,
    }
    rows = {item["id"]: item for item in payload["candidates"]}
    # A vibration's standard deviation is its RMS when the mean is about zero: one fact, not two.
    assert rows[RMS] == {
        "id": RMS,
        "label": "수평 진동 크기 (RMS)",
        "change": "증가",
        "size": "뚜렷함",
        "same_as": ["수평 진동 표준편차"],
    }
    assert "feature.Horizontal_vibration_signals.standard_deviation" not in rows
    assert rows[VERTICAL]["change"] == "거의 같음"
    assert rows["feature.Horizontal_vibration_signals.skewness"]["size"] is None
    # The other model on the same input carries its direction and its own threshold verdict,
    # so "why do the two models differ" has stored facts to answer with.
    (related,) = payload["related_models"]
    assert {k: related[k] for k in ("name", "change")} == {
        "name": "진동 변화 탐지 모델",
        "change": "거의 같음",
    }
    assert related["reference"] in {"이상 판정 기준 초과", "이상 판정 기준 이하"}
    assert isinstance(related["threshold_ratio"], float)


def test_references_keep_their_stored_direction_and_unknown_ones_are_dropped(
    contexts: dict[str, Any],
) -> None:
    payload = answer_input(contexts["anomaly-a"])
    answer, issues = check_answer(
        {
            "summary": "이상 점수가 증가했고 수평 진동의 진폭이 함께 증가했습니다.",
            "observations": [
                {"feature": RMS, "change": "감소"},
                {"feature": "feature.invented.rms", "change": "증가"},
                {"feature": RMS, "change": "증가"},
            ],
            "next_signals": [PEAK, "feature.invented.rms", PEAK],
            "next_step": "두 시점의 원본 파형을 비교해 보세요.",
        },
        payload,
    )
    assert answer["observations"] == [{"feature": RMS, "relation": "increased"}]
    assert answer["next_signals"] == [PEAK]
    assert issues == [
        "수평 진동 크기 (RMS): 두 시점 사이에 증가입니다. candidates의 change를 그대로 쓰세요."
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 증가했습니다.", []),
        ("이상 점수가 증가했습니다. 수평 진동 크기 (RMS)가 42.9% 늘었습니다.", ["숫자"]),
        ("이상 점수가 증가했습니다. 3상 평균 전류 변동은 비교 대상이 아닙니다.", []),
        ("이상 점수가 증가한 것은 수평 진동이 커졌기 때문입니다.", ["때문"]),
        ("이상 점수가 증가했고 진폭 변화가 점수 상승을 유발했습니다.", ["유발"]),
        ("이상 점수가 증가했지만 원인을 확정할 수 없기 때문에 함께 달라진 신호만 봅니다.", []),
        ("이상 점수가 증가하는 추세입니다.", ["추세"]),
        ("이상 점수가 증가했고 수평 진동이 가장 크게 변했습니다.", ["가장 크"]),
        ("이상 점수가 감소했습니다.", ["저장된 방향"]),
        ("수평 진동 크기 (RMS)가 증가했습니다.", ["먼저 말하세요"]),
        ("이상 점수가 증가했지만 이상 판정 기준 이하입니다.", ["이상 판정 기준 비교 방향"]),
        ("이상 점수가 증가해 기준 아래에 머물렀습니다.", ["이상 판정 기준 비교 방향"]),
        # A threshold comparison may be worded freely when it says the stored direction.
        ("이상 점수가 증가해 이상 판정 기준보다 높아졌습니다.", []),
        ("이상 점수가 증가해 기준을 넘었습니다.", []),
        ("이상 점수가 증가해 이상 판정 기준 초과입니다.", []),
        ("#4를 기준으로 보면 이상 점수가 증가했습니다.", []),
        ("이상 점수가 증가했고 설비는 정상 상태입니다.", ["판정"]),
        ("이상 점수가 증가했고 수평 진동 크기 (RMS)가 점수에 크게 반영됐습니다.", ["반영 정도"]),
        ("이상 점수가 **증가**했습니다.", ["마크다운"]),
    ],
)
def test_sentences_that_overstate_two_results_are_named(
    contexts: dict[str, Any], text: str, expected: list[str]
) -> None:
    issues = text_issues(text, answer_input(contexts["anomaly-a"]), field="summary")
    assert len(issues) == len(expected), issues
    for issue, fragment in zip(issues, expected, strict=True):
        assert fragment in issue


def test_contribution_claims_name_only_the_model_top_features(contexts: dict[str, Any]) -> None:
    payload = {
        **answer_input(contexts["anomaly-a"]),
        "contribution_order": [
            {"signal": "수평 진동", "share": "100%", "largest": "수평 진동 크기 (RMS)"},
        ],
    }
    text = (
        "이상 점수가 증가했고 수직 진동 크기 (RMS)도 커졌으며, "
        "모델 점수에는 수평 진동 크기 (RMS)가 크게 반영됐습니다."
    )
    assert text_issues(text, payload, field="summary") == []
    wrong = "이상 점수가 증가했고 수직 진동 크기 (RMS)가 점수에 크게 반영됐습니다."
    assert "수평 진동" in text_issues(wrong, payload, field="summary")[0]


def test_the_model_reads_the_signals_that_raised_the_score_as_the_screen_shows_them(
    contexts: dict[str, Any],
) -> None:
    context = {
        **contexts["anomaly-a"],
        "output": {
            **contexts["anomaly-a"]["output"],
            "feature_contributions": {RMS: 0.6, PEAK: 0.2, VERTICAL: 0.2},
        },
    }
    assert answer_input(context)["contribution_order"] == [
        {"signal": "수평 진동", "share": "80%", "largest": "수평 진동 크기 (RMS)"},
        {"signal": "수직 진동", "share": "20%", "largest": "수직 진동 크기 (RMS)"},
    ]


def test_common_two_point_phrasing_is_rewritten_not_rejected() -> None:
    assert soften("RMS가 증가하는 경향을 보였습니다.") == "RMS가 증가했습니다."
    assert soften("전압이 감소하는 추세를 보이며 전류는") == "전압이 감소하며 전류는"


CLEAN_REVIEW = {
    "causal": False,
    "trend": False,
    "contradiction": False,
    "verdict": False,
    "answers_question": True,
    "quote": "",
}


def _fake_model(
    monkeypatch: pytest.MonkeyPatch,
    drafts: list[Any],
    reviews: list[dict[str, Any]] | None = None,
):
    """Drafts in order (an exception instance is raised); reviews in order, then clean."""
    calls: list[list[dict[str, str]]] = []
    pending = list(reviews or [])

    def complete(provider, messages, schema, *, max_tokens=1200):
        calls.append(messages)
        if "causal" in schema["properties"]:
            return pending.pop(0) if pending else CLEAN_REVIEW
        draft = drafts.pop(0)
        if isinstance(draft, Exception):
            raise draft
        return draft

    monkeypatch.setattr(phm_answer, "complete_json", complete)
    return calls


def _draft(summary: str, next_step: str = "두 시점의 원본 파형을 비교해 보세요.") -> dict[str, Any]:
    return {
        "summary": summary,
        "observations": [{"feature": RMS, "change": "증가"}],
        "next_signals": [PEAK],
        "next_step": next_step,
    }


def test_answer_that_passes_is_kept_after_one_review(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_model(
        monkeypatch, [_draft("이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 커졌습니다.")]
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["summary"] == "이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 커졌습니다."
    assert answer["checks"]["summary_source"] == "model" and not answer["checks"]["rewritten"]
    assert len(calls) == 2
    sent = json.loads(calls[0][1]["content"])
    assert sent["question"] == contexts["anomaly-a"]["question"]
    assert "0.5" not in json.dumps(sent["candidates"])


def test_failed_draft_is_rewritten_once_with_the_reasons(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_model(
        monkeypatch,
        [
            _draft("이상 점수가 오른 것은 수평 진동 크기 (RMS)가 커졌기 때문입니다."),
            _draft("이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 커졌습니다."),
        ],
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["checks"]["rewritten"] and answer["checks"]["summary_source"] == "model"
    assert "'때문'" in calls[1][-1]["content"]
    assert answer["checks"]["first_summary"].endswith("때문입니다.")


def _causal(quote: str) -> dict[str, Any]:
    return {**CLEAN_REVIEW, "causal": True, "quote": quote}


def test_a_rewrite_the_reviewer_accepts_is_shown(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_model(
        monkeypatch,
        [
            _draft("이상 점수가 증가했고 진폭이 점수를 끌어올렸습니다."),
            _draft("이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 커졌습니다."),
        ],
        [_causal("끌어올렸습니다")],
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["summary"] == "이상 점수가 증가했고 수평 진동 크기 (RMS)가 함께 커졌습니다."
    assert answer["checks"]["summary_source"] == "model" and answer["checks"]["rewritten"]
    assert len(calls) == 4  # draft, review, rewrite, review of the rewrite


def test_a_problem_the_reviewer_finds_again_is_not_shown(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    rewrite = "이상 점수가 증가했습니다. 진폭이 점수를 밀어 올렸습니다."
    _fake_model(
        monkeypatch,
        [_draft("이상 점수가 증가했고 진폭이 점수를 끌어올렸습니다."), _draft(rewrite)],
        [_causal("끌어올렸습니다"), _causal("밀어 올렸습니다")],
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["summary"] == "이상 점수가 증가했습니다."
    assert answer["checks"]["summary_source"] == "model-trimmed"


def test_a_problem_that_cannot_be_located_leaves_the_stored_comparison(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_model(
        monkeypatch,
        [_draft("이상 점수가 증가했고 진폭이 점수를 끌어올렸습니다.")] * 2,
        [_causal("끌어올렸습니다"), _causal("")],
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["checks"]["summary_source"] == "verified-comparison"
    assert answer["summary"].startswith("두 시점 사이에 이상 점수가 높아졌습니다.")


def test_a_failed_rewrite_call_still_answers_from_the_verified_draft(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_model(
        monkeypatch,
        [
            _draft("이상 점수가 증가했습니다. 진폭이 커졌기 때문입니다."),
            AnalysisExplanationError("provider unavailable"),
        ],
    )
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["summary"] == "이상 점수가 증가했습니다."
    assert answer["checks"]["rewrite_failed"] and not answer["checks"]["rewritten"]
    assert answer["checks"]["summary_source"] == "model-trimmed"


def test_without_any_model_answer_the_stored_comparison_answers(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_model(monkeypatch, [AnalysisExplanationError("provider unavailable")])
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["checks"] == {"summary_source": "verified-comparison", "model_unavailable": True}
    assert answer["summary"].startswith("두 시점 사이에 이상 점수가 높아졌습니다.")


def test_sentences_that_still_fail_are_dropped_and_stored_facts_fill_the_gap(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stubborn = _draft(
        "이상 점수가 오른 것은 진폭이 커졌기 때문입니다. 수평 진동 크기 (RMS)가 함께 증가했습니다.",
        "추세를 3개 더 보세요.",
    )
    _fake_model(monkeypatch, [stubborn, dict(stubborn)])
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["checks"]["summary_source"] == "model-trimmed"
    assert answer["summary"] == (
        "두 시점 사이에 이상 점수가 높아졌습니다. 수평 진동 크기 (RMS)가 함께 증가했습니다."
    )
    assert answer["next_step"].startswith("두 시점의 원본 신호에서")


def test_when_nothing_can_be_verified_the_comparison_answers(
    contexts: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = _draft("이상 점수가 감소했기 때문에 설비는 정상 상태입니다.")
    _fake_model(monkeypatch, [wrong, dict(wrong)])
    answer = generate_grounded_answer(contexts["anomaly-a"], ExplanationProvider())
    assert answer["checks"]["summary_source"] == "verified-comparison"
    assert answer["summary"].startswith(
        "두 시점 사이에 이상 점수가 높아졌습니다. 같은 두 시점에서 "
    )
    assert "수평 진동 크기 (RMS) 증가" in answer["summary"]
    assert answer["observations"] == [{"feature": RMS, "relation": "increased"}]


def test_store_keeps_the_structured_answer(tmp_path: Path) -> None:
    from industrial_phm.application.phm_explanation import PhmExplanationStore

    store = PhmExplanationStore(tmp_path / "explanations.sqlite")
    context = {"binding_id": "b", "position": 3, "analysis_run_id": "r", "package_id": "p"}
    identifier = store.request(context, model="local-main", owner="me")
    answer = {"summary": "s", "observations": [], "next_signals": [], "next_step": "n"}
    store.finish(identifier, owner="me", text="s n", answer=answer)
    assert store.get(identifier)["answer"] == answer


def test_a_clause_about_another_model_is_checked_against_that_model(
    contexts: dict[str, Any],
) -> None:
    payload = answer_input(contexts["anomaly-a"])
    payload["primary"]["model"] = "PCA 잔차"
    payload["related_models"] = [
        {
            **payload["related_models"][0],
            "name": "Isolation Forest",
            "reference": "이상 판정 기준 이하",
        }
    ]
    agree = "이상 점수가 증가해 PCA 잔차는 기준을 넘었지만 Isolation Forest는 기준 아래입니다."
    assert text_issues(agree, payload, field="summary") == []
    wrong = "이상 점수가 증가했고 Isolation Forest도 기준을 넘었습니다."
    assert (
        "Isolation Forest의 선택 시점 결과는 '이상 판정 기준 이하'"
        in text_issues(wrong, payload, field="summary")[0]
    )


@pytest.mark.parametrize(
    ("text", "valid"),
    [
        ("Isolation Forest는 기준을 넘지 않았습니다.", True),
        ("PCA 잔차는 기준 아래가 아닙니다.", True),
        ("PCA 잔차와 달리 Isolation Forest는 기준 아래입니다.", True),
        ("Isolation Forest는 기준보다 낮습니다.", True),
        ("Isolation Forest는 기준 아래가 아닙니다.", False),
        ("PCA 잔차는 기준을 초과하지 않았습니다.", False),
        ("Isolation Forest는 기준보다 높습니다.", False),
    ],
)
def test_natural_threshold_negation_and_named_subjects(
    contexts: dict[str, Any], text: str, valid: bool
) -> None:
    payload = answer_input(contexts["anomaly-a"])
    payload["primary"]["model"] = "PCA 잔차"
    payload["related_models"] = [{"name": "Isolation Forest", "reference": "이상 판정 기준 이하"}]
    assert (not phm_answer._threshold_issues(text, payload)) is valid


def test_candidates_say_where_the_value_sits_against_the_assets_earlier_results(
    contexts: dict[str, Any],
) -> None:
    context = deepcopy(contexts["anomaly-a"])
    for row in context["signal_comparison"]["features"]:
        row["usual"] = {"low": row["current"] - 1, "high": row["current"] + 1, "results": 40}
        if row["feature"] == RMS:
            row["usual"] = {"low": 0.0, "high": row["current"] / 2, "results": 40}
    rows = {item["id"]: item for item in answer_input(context)["candidates"]}
    assert rows[RMS]["usual"] == "평소보다 높음"
    assert rows[VERTICAL]["usual"] == "평소 범위 안"
    context["signal_comparison"]["features"][0]["learned"] = {"low": -1e9, "high": -1e8}
    first = context["signal_comparison"]["features"][0]["feature"]
    learned = {item["id"]: item for item in answer_input(context)["candidates"]}[first]
    assert learned["learned"] == "학습값 주된 범위보다 높음"


def test_the_range_reading_tells_an_unusual_value_from_one_the_model_never_learned() -> None:
    from industrial_phm.genai.phm_answer import range_reading

    def row(name: str, current: float, usual: tuple[float, float], learned: tuple[float, float]):
        return {
            "feature": name,
            "label": name,
            "current": current,
            "previous": current,
            "usual": {"low": usual[0], "high": usual[1], "results": 900},
            "learned": {"low": learned[0], "high": learned[1]},
        }

    stopped = [
        row("전류 평균", 0.0, (0.0, 69.0), (44.2, 69.1)),
        row("전압", 225.0, (218, 226), (218, 226)),
    ]
    text = range_reading(stopped, {})
    assert text is not None and text.startswith(
        "고른 측정의 특징값은 모두 이 설비의 평소 범위 안이지만"
    )
    assert "전류 평균(학습값 주된 범위보다 낮음)" in text and "전압(" not in text
    assert "배운 적" not in text and "운전 조건을 먼저 확인" in text
    first = [row("전류 평균", 0.0, (43.5, 68.8), (44.2, 69.1))]
    assert range_reading(first, {}) == "이 설비의 평소 범위를 벗어난 값: 전류 평균(평소보다 낮음)"
    assert range_reading([{**stopped[0], "usual": None}], {}) is None
