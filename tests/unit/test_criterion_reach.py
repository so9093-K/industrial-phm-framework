"""One reach of a criterion, said the same on every screen and to the AI."""

from __future__ import annotations

from typing import Any

import pytest

from industrial_phm.application.criterion_reach import (
    criterion_applies,
    elapsed_text,
    judgement,
    measure,
    reach_sentence,
    reading,
    rounded,
    significant,
)


def _reach(state: str, expected: float | None = None, earliest: float | None = None) -> dict:
    return {"state": state, "expected": expected, "earliest": earliest, "latest": None}


def _bearing(**changes: Any) -> dict[str, Any]:
    """Bearing1_1 at its 123rd measurement: the forecast misses the recent record."""
    outlook = {
        "kind": "acquisition",
        "series": "feature.Horizontal_vibration_signals.rms",
        "axis": "acquisition",
        "unit": "g",
        "time_basis": "recorded",
        "period_seconds": 60.0,
        "record": {"first": 1, "last": 123, "points": 123},
        "degradation": {"latest": 7.268278, "rate": 0.381, "rate_points": 10, "recent": {}},
        "conditions": {"direction": "upper", "management": 8.15, "end": None},
        "check": {"mean_absolute_error": 1.366, "naive_mean_absolute_error": 0.712},
        "scenarios": [
            {"id": "current", "limits": {"management": _reach("expected", 60, 52)}},
            {"id": "recent", "limits": {"management": _reach("beyond")}},
            {"id": "responsive", "limits": {"management": _reach("expected", 41, 31)}},
            {"id": "linear", "limits": {"management": _reach("expected", 3)}},
        ],
        "nameplate": None,
    }
    return {**outlook, **changes}


def _compressor(**changes: Any) -> dict[str, Any]:
    """공기압축기 5650's T-phase current against its rated 300 A: the forecast holds."""
    outlook = {
        "kind": "history",
        "series": "T상전류",
        "axis": "time",
        "unit": "A",
        "record": {
            "first": "2021-01-12T15:31:56+00:00",
            "last": "2021-02-03T14:59:56+00:00",
            "points": 1000,
        },
        "rate_unit": "day",
        "degradation": {
            "latest": 258.71875,
            "rate": 25.291,
            "rate_points": 200,
            "recent": {"from": "2021-01-30T00:00:00+00:00", "to": "2021-02-03T14:59:56+00:00"},
        },
        "conditions": {"direction": "upper", "management": 300, "end": None},
        "check": {"mean_absolute_error": 50.8, "naive_mean_absolute_error": 61.77},
        "scenarios": [
            {"id": "current", "limits": {"management": _reach("expected", 151910.4, 130548)}},
            {"id": "recent", "limits": {"management": _reach("expected", 159031.2, 71208)}},
            {"id": "responsive", "limits": {"management": _reach("expected", 237360)}},
            {"id": "linear", "limits": {"management": _reach("expected", 141027.8)}},
        ],
        "nameplate": {
            "rated_current_a": 300,
            "rated_current_basis": "정격 152 kW·380 V에서 역률 0.85·효율 0.9로 어림",
        },
    }
    return {**outlook, **changes}


def _judged(
    outlook: dict[str, Any], kind: str, basis: dict[str, float] | None = None
) -> dict[str, Any] | None:
    outlook["reading"] = {name: reading(outlook, name) for name in ("management", "end")}
    return judgement(outlook, kind, basis)  # type: ignore[arg-type]


def test_a_forecast_that_misses_the_record_is_read_at_the_measured_pace() -> None:
    told = reading(_bearing(), "management")
    assert told == {
        "scenario": "linear",
        "state": "expected",
        "offset": 3.0,
        "at": 126,
        "when": "약 3분 뒤",
        "place": "2시간 5분쯤",
        "lead": "최근 10분 속도가 이어지면 ",
        "spread": "약 3분~1.0시간",
    }
    # 예측이 단순 지속보다 낫다면 기본 설정 예측으로 읽는다.
    steady = _bearing(check={"mean_absolute_error": 0.5, "naive_mean_absolute_error": 0.7})
    assert reading(steady, "management")["scenario"] == "current"  # type: ignore[index]
    assert reading(_bearing(), "end") is None


def test_the_bearing_judgement_recommends_replacement_within_ten_measurements() -> None:
    judged = _judged(_bearing(), "review", {"highest": 0.815, "multiple": 10})
    assert judged is not None
    assert judged["sentence"] == (
        "최근 10분 속도가 이어지면 약 3분 뒤인 2시간 5분쯤 교체 검토 기준 8.15 g를 넘어 "
        "설비 손상으로 이어질 수 있습니다. 지금 기준까지 0.88 g 남았습니다."
    )
    assert judged["verdict"] == "교체 권장"
    assert (judged["status"], judged["brief"]) == (
        "교체 검토 기준의 89% · 약 3분 뒤 도달",
        "기준의 89% · 약 3분 뒤 도달",
    )
    assert judged["values"] == {
        # 판단에 그 까닭을 붙인다: 판단만 주면 모델이 '기준에 도달하여'라고 지어냈다.
        "판단": "교체 권장 (지금 속도면 약 3분 뒤 기준을 넘음)",
        "권하는 일": "기준을 넘기 전에 교체 준비",
        "견준 기준": "교체 검토 기준 8.15 g",
        # 근거와 속도가 있어야 '0.88 g 남음'이 얼마나인지 읽힌다.
        "기준의 근거": "비교 기간 최대 0.815 g의 10배로 정한 예시 기준",
        "마지막 값": "7.27 g · 기준의 89%",
        "남은 여유": "0.88 g",
        "변화 속도": "최근 10분 동안 1분에 +0.381 g",
        "기준을 넘는 때": "최근 10분 속도가 이어지면 약 3분 뒤 (2시간 5분쯤)",
    }
    assert judged["question"] == "지금 교체해야 하나요?"
    # 열한 번째 측정에서 닿으면 아직 교체를 권하지 않고, 언제 검토할지를 묻는다.
    later = _bearing(
        scenarios=[{"id": "current", "limits": {"management": _reach("expected", 11)}}]
    )
    calmer = _judged(later, "review")
    assert calmer is not None
    assert (calmer["verdict"], calmer["question"]) == (None, "언제 교체를 검토해야 하나요?")


def test_the_compressor_judgement_reads_the_rated_current_on_the_clock() -> None:
    judged = _judged(_compressor(), "rated")
    assert judged is not None
    assert judged["sentence"] == (
        "이대로 오르면 약 1.8일 뒤인 2월 5일(금) 18시쯤 정격 전류 약 300 A를 넘어 "
        "과부하가 될 수 있습니다. 지금 정격까지 41 A 남았습니다."
    )
    assert judged["reading"]["spread"] == "약 1.6~2.7일"
    assert judged["status"] == "정격의 86% · 약 1.8일 뒤 도달"
    assert judged["values"]["기준을 넘는 때"] == "이대로 오르면 약 1.8일 뒤 (2월 5일(금) 18시쯤)"
    assert judged["values"]["기준의 근거"].startswith("정격 152 kW·380 V에서")
    assert judged["values"]["변화 속도"].endswith("동안 하루에 +25.3 A")
    # 일주일 안에 정격을 넘는다고 읽히면 부하를 점검하라는 판단과 할 일을 함께 준다.
    assert (judged["verdict"], judged["question"]) == ("부하 점검 권장", "계속 운전해도 되나요?")
    assert judged["values"]["판단"] == "부하 점검 권장 (지금 속도면 약 1.8일 뒤 정격을 넘음)"
    assert judged["values"]["권하는 일"] == "정격을 넘기 전에 전류가 늘어난 까닭(부하 증가) 확인"
    # 일주일 뒤에 닿는다고 읽히면 판단 없이 언제 닿는지만 말한다.
    later = _compressor(
        scenarios=[{"id": "current", "limits": {"management": _reach("expected", 8 * 86_400)}}]
    )
    calmer = _judged(later, "rated")
    assert calmer is not None and calmer["verdict"] is None and "판단" not in calmer["values"]


def test_a_passed_criterion_says_so_and_an_unreached_one_gives_no_judgement() -> None:
    passed = _compressor(
        scenarios=[{"id": "current", "limits": {"management": _reach("already")}}],
        degradation={"latest": 310.0, "rate_points": 200, "recent": {}},
    )
    judged = _judged(passed, "rated")
    assert judged is not None
    assert judged["sentence"] == "이미 정격 전류 약 300 A를 넘었습니다. 과부하가 될 수 있습니다."
    assert judged["values"] == {
        "판단": "부하 점검 권장 (이미 정격을 넘음)",
        "권하는 일": "전류가 늘어난 까닭(부하 증가)을 확인하고 운전 절차에 따라 정지 여부 검토",
        "견준 기준": "정격 전류 약 300 A",
        "기준의 근거": "정격 152 kW·380 V에서 역률 0.85·효율 0.9로 어림",
        "마지막 값": "310 A · 기준의 103%",
        "기준을 넘는 때": "이미 넘음",
    }
    assert judged["status"] == "정격을 넘음"
    beyond = _compressor(scenarios=[{"id": "current", "limits": {"management": _reach("beyond")}}])
    assert _judged(beyond, "rated") is None
    told = beyond["reading"]["management"]
    assert (
        reach_sentence("관리 상한 300", told) == "예측 범위 안에서는 관리 상한 300에 닿지 않습니다."
    )


def test_a_criterion_applies_only_to_its_own_kind_of_signal() -> None:
    assert criterion_applies(_compressor(), "rated")
    assert not criterion_applies(
        _compressor(conditions={"direction": "upper", "management": 280, "end": None}), "rated"
    )
    assert not criterion_applies(_compressor(unit="V"), "rated")
    assert not criterion_applies(_compressor(nameplate=None), "rated")
    assert criterion_applies(_bearing(), "review")
    assert not criterion_applies(
        _bearing(series="feature.Horizontal_vibration_signals.kurtosis"), "review"
    )
    assert not criterion_applies(
        _bearing(conditions={"direction": "lower", "management": 8.15, "end": None}), "review"
    )


@pytest.mark.parametrize(
    ("value", "digits", "text"),
    [
        (8.153259, 3, "8.15"),
        (0.88, 3, "0.880"),
        (41.28, 2, "41"),
        (1.25, 2, "1.3"),
        (99.96, 3, "100"),
        (999.6, 3, "1,000"),
        (1234.5, 3, "1,235"),
        (-2.5, 3, "-2.50"),
        (0.00001234, 3, "1.23e-5"),
    ],
)
def test_numbers_are_written_as_the_screen_writes_them(
    value: float, digits: int, text: str
) -> None:
    assert significant(value, digits) == text


def test_units_durations_and_rounding_follow_the_screen() -> None:
    assert measure(7962.0, "W") == "7.96 kW"
    assert measure(17.5, "%") == "17.5%"
    assert [elapsed_text(s) for s in (45, 600, 7500, 3599.6, 90_000)] == [
        "45초",
        "10분",
        "2시간 5분",
        "1시간",
        "1일 1시간",
    ]
    assert rounded(8.153259501513919) == 8.15
    assert rounded(0.0) == 0.0
