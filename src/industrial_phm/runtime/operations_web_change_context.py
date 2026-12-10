"""A selected measured change and what the person sees of it on screen, for the AI to read."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from industrial_phm.application.condition_outlook import RECENT_MEASUREMENTS
from industrial_phm.application.criterion_reach import KILO, elapsed_text, measure, significant
from industrial_phm.application.phm_analysis import SqlitePhmAnalysisStore, StepState
from industrial_phm.runtime.operations_web_vibration import acquisition_findings
from industrial_phm.runtime.operations_workspace import OperationsWorkspace

# 화면의 시각 표기(asset-timeline의 clockText)와 같은 한국 시간이다.
_KST = ZoneInfo("Asia/Seoul")
_TRACE_SEGMENTS = 5
_PHASES = ("R상", "S상", "T상")
_WEEKDAYS = "월화수목금토일"
# 공개 XJTU-SY 베어링 기록의 출처(화면의 publicSourceInfo와 같은 규칙).
_XJTU_SOURCE = re.compile(r"xjtu-sy-replay(?:-[0-9a-f]{64})?")
# 베어링의 높은 주파수 대역이 진동과 함께 커질 때 그 까닭: 이 기록에서 나온 사실이
# 아니라 읽는 데 필요한 일반적인 베어링 특성이다. 주파수 화면의 자막과 같은 글이어야
# AI와 화면이 같은 말을 한다.
_BEARING_CAUSE = (
    "베어링 표면에 손상이 생기면 회전할 때마다 충격이 생기고, 그 충격이 {band} Hz 같은 "
    "높은 주파수 대역을 울립니다. 손상이 넓어질수록 충격이 커져 이 대역도 커집니다. "
    "(일반적인 베어링 특성)"
)


def _hz(value: float) -> str:
    """A frequency as the screen writes it: four significant digits with a thousands comma."""
    shown = float(f"{value:.4g}")
    return f"{shown:,.0f}" if shown.is_integer() else f"{shown:,}"


def selected_change(
    workspace: OperationsWorkspace, asset: str, key: str, scope: dict[str, str] | None = None
) -> dict[str, Any]:
    """The change a conversation is about, read as the screen read it (to a replay position).

    Args:
        workspace: The operations workspace.
        asset: The asset.
        key: The change's review key.
        scope: The replay position (``record_until`` or ``acquisition_until``), if any.

    Returns:
        The change and the stored analysis it belongs to; ``until`` is the replay position.

    Raises:
        ValueError: The change is no longer among the record's changes.
    """
    from industrial_phm.runtime.operations_web_explore import record_findings, record_selection

    scope = record_selection(scope or {})
    if "record_until" not in scope:
        record = acquisition_findings(
            workspace,
            asset,
            until=int(scope["acquisition_until"]) if "acquisition_until" in scope else None,
        )
    else:
        record = {"intervals": []}
    change = next((row for row in record["intervals"] if row["review_key"] == key), None)
    if change is None:
        if "acquisition_until" in scope:
            raise ValueError("선택한 변화가 달라졌습니다. 기록을 다시 불러오세요.")
        until = datetime.fromisoformat(scope["record_until"]) if "record_until" in scope else None
        record = record_findings(workspace, asset, until=until)
        change = next((row for row in record["intervals"] if row["review_key"] == key), None)
        if change is None:
            raise ValueError("선택한 변화가 달라졌습니다. 기록을 다시 불러오세요.")
        return {
            "binding_id": "history:" + change["key"],
            "package_id": None,
            "analysis_run_id": None,
            "position": int(datetime.fromisoformat(change["end"]).timestamp() * 1000),
            "asset_id": asset,
            "source_id": change["source_id"],
            "change_id": key,
            "history_change": change,
            "until": scope.get("record_until"),
            "signal_comparison": {"previous_position": change["baseline"]["to"]},
        }
    store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
    binding = next(row for row in store.list_bindings() if row.binding_id == record["binding_id"])
    result = store.latest_result(
        binding.binding_id, state=StepState.ANALYZED, before_position=change["to"] + 1
    )
    if result is None:
        raise ValueError("이 변화의 분석 결과를 찾지 못했습니다.")
    return {
        "binding_id": binding.binding_id,
        "package_id": binding.package_id,
        "position": result.position,
        "analysis_run_id": result.analysis_run_id,
        "asset_id": asset,
        "source_id": binding.source_id,
        "change_id": key,
        "vibration_change": change,
        "vibration_current_axes": record["current_axes"],
        "vibration_last": record["last"],
        "vibration_period": record.get("period_seconds"),
        "until": int(scope["acquisition_until"]) if "acquisition_until" in scope else None,
        "signal_comparison": {"previous_position": change["baseline"]["to"]},
    }


# AI가 대화에서 고를 수 있는 분석. 'compare_same_load'는 대화 안에서 실행해 차트로 보이고,
# 나머지는 이미 있는 분석 화면으로 잇는다(화면이 그 링크를 만든다). 설명은 모델이 고를 때 읽는다.
_HISTORY_ANALYSES = {
    "compare_same_load": "'같은 전류 범위 비교': 같은 전류 범위의 측정끼리 전압을 견주어 부하 "
    "차이 때문인지 가려 본다. 대화 안에 차트로 보인다.",
    "open_compare": "'기간 비교' 화면: 비교 기간과 변화 구간의 값과 분포를 자세히 견준다.",
    "open_relation": "'신호 관계' 화면: 이 신호와 함께 달라진 다른 신호를 같은 시각끼리 견준다.",
    "open_phase_balance": "'3상 전력' 화면: R·S·T 세 상의 전압·전류와 불평형을 함께 본다.",
    "open_signals": "'실측 신호' 화면: 같은 시각의 실측 신호들을 그래프로 펼쳐 본다.",
}
_VIBRATION_ANALYSES = {
    "open_compare": "'기간 비교' 화면: 비교 기간과 변화 구간의 진동 특징을 자세히 견준다.",
    "open_spectrum": "'주파수' 화면: 어느 주파수 대역의 진동 에너지가 커졌는지 본다. 어디를 "
    "점검할지 가릴 때 본다.",
    "open_signals": "'실측 신호' 화면: 측정마다 진동 값과 원본 파형을 본다.",
    "open_outlook": "'전망' 화면: 지금 속도라면 사람이 정한 기준에 언제 닿을지 본다.",
}


def change_analyses(context: dict[str, Any], *, same_load: bool) -> list[str]:
    """The analyses the AI may pick for this change: only those this change can open.

    Args:
        context: The selected change from ``selected_change``.
        same_load: Whether the same-current comparison can run for this change.

    Returns:
        Analysis names; ``analysis_descriptions`` says what each shows.
    """
    if "vibration_change" in context:
        return list(_VIBRATION_ANALYSES)
    change = context["history_change"]
    available = list(_HISTORY_ANALYSES)
    if not same_load:
        available.remove("compare_same_load")
    if not change.get("related"):
        available.remove("open_relation")
    if not change["channel"].startswith(_PHASES):
        available.remove("open_phase_balance")
    return available


def analysis_descriptions(names: list[str], *, vibration: bool) -> dict[str, str]:
    """What each named analysis shows, as the model reads it when choosing one.

    The names travel with a question; the descriptions are added here, so the message from
    the Web process to the supervisor stays under its size limit.
    """
    known = _VIBRATION_ANALYSES if vibration else _HISTORY_ANALYSES
    return {name: known[name] for name in names if name in known}


def mentioned_analysis(answer: str, offered: dict[str, str]) -> str | None:
    """The one offered analysis screen an answer names, when it names exactly one.

    The model often points to a screen in words instead of opening it. The link under the
    answer is then that screen, not a fixed follow-up that says something else. A screen is
    named by the quoted name its description starts with ('주파수' 화면); the same-current
    comparison runs a chart in the conversation and is never only pointed to.
    """
    found = {
        name
        for name, description in offered.items()
        if name in OPENS
        and (quoted := re.match(r"'([^']+)'", description))
        and quoted.group(1) in answer
    }
    return found.pop() if len(found) == 1 else None


# 분석 화면(대화를 연 곳)의 이름. 그 화면에서 물으면 화면이 보여 주는 수치를 함께 읽는다.
VIEWS = {
    "compare": "기간 비교",
    "relation": "신호 관계",
    "spectrum": "주파수",
    "electrical": "3상 전력",
    "signals": "실측 신호",
    "anomaly": "이상 점수",
    "outlook": "전망",
}
# 대화에서 AI가 함께 여는 분석과 그 분석 화면.
OPENS = {
    "open_compare": "compare",
    "open_relation": "relation",
    "open_spectrum": "spectrum",
    "open_phase_balance": "electrical",
    "open_signals": "signals",
    "open_outlook": "outlook",
}


def _value(number: float) -> float:
    return float(f"{number:.4g}")


def _text(number: float, unit: str | None, digits: int = 3) -> str:
    """A value as the screen writes it ('5.78 g', '3.30 g', '7.96 kW').

    The model repeats the digits it is given: its own formatting gave '3.3 g' and '7,960 W' for
    the screen's '3.30 g' and '7.96 kW'.
    """
    return measure(number, unit, digits)


def _scale(unit: str | None, *values: float) -> tuple[float, str | None]:
    """The divisor and unit a pair is written in: both in kW once either passes 1,000 W."""
    if unit in KILO and max(abs(value) for value in values) >= 1000:
        return 1000.0, "k" + unit
    return 1.0, unit


def _pair(before: float, after: float, unit: str | None) -> str:
    """'7.96 → 14.2 kW': the unit once, after the second value, both in the same scale."""
    factor, shown = _scale(unit, before, after)
    return f"{significant(before / factor)} → {measure(after / factor, shown)}"


def _reading(number: float, unit: str | None) -> str:
    """A current reading as the card's value list writes it: voltages keep a decimal (214.8 V)."""
    return _text(number, unit, 4 if unit == "V" else 3)


def _about(number: float) -> str:
    """'약 11 A 운전'의 11: 화면(record-findings의 bandName)처럼 두 자리로 어림한다."""
    value = float(f"{number:.2g}")
    return f"{value:,.0f}" if abs(value) >= 10 else f"{value:g}"


def _level_shares(operation: dict[str, Any], start: datetime, end: datetime) -> list[float] | None:
    """Share of observations per operating band (stopped first) between two times.

    Read from the record's operation timeline, a partly covered bucket counting in part, as
    ``StreamOperation.counts`` does for the summary's shares.
    """
    width = timedelta(seconds=float(operation.get("bucket_seconds") or 0))
    totals: list[float] = []
    for at, counts in operation.get("timeline") or []:
        since = datetime.fromisoformat(at)
        covered = (min(end, since + width) - max(start, since)).total_seconds()
        if width.total_seconds() <= 0 or covered <= 0:
            continue
        totals = totals or [0.0] * len(counts)
        for band, count in enumerate(counts):
            totals[band] += count * covered / width.total_seconds()
    whole = sum(totals)
    return [count / whole for count in totals] if whole else None


def _level_story(operation: dict[str, Any], start: str, end: str) -> dict[str, str] | None:
    """Each operating level's share of observations, at first and in the change.

    The summary's level-share table for this change: a change that came with a different way
    of running (a day spent at the light load the first part hardly held) reads from this.
    """
    before = (operation.get("shares") or {}).get("baseline")
    during = _level_shares(operation, datetime.fromisoformat(start), datetime.fromisoformat(end))
    levels = operation.get("levels") or []
    if not before or not during or len(before) != len(during) or len(during) != len(levels) + 1:
        return None
    unit = f" {operation['unit']}" if operation.get("unit") else ""
    names = ["정지", *(f"약 {_about(level['typical'])}{unit} 운전" for level in levels)]
    return {
        name: f"{a * 100:.0f}% → {b * 100:.0f}%"
        for name, a, b in zip(names, before, during, strict=True)
        if a >= 0.005 or b >= 0.005
    }


def asset_label(workspace: OperationsWorkspace, asset_id: str) -> str:
    """The equipment's name as the monitor shows it: a declared name, '베어링 1-1', or its ID."""
    from industrial_phm.application import JsonSourceRepository
    from industrial_phm.application.asset_display import resolve_asset_display_names

    if workspace.source_registry_path.is_file():
        sources = JsonSourceRepository(workspace.source_registry_path).list_sources()
        if declared := resolve_asset_display_names(sources).name(asset_id):
            return declared
    if bearing := re.fullmatch(r"Bearing(\d+)_(\d+)", asset_id):
        return f"베어링 {bearing[1]}-{bearing[2]}"
    return asset_id


def _compact_trace(points: list[list[Any]]) -> list[list[Any]]:
    """Keep both endpoints and each segment's extremes in measurement order."""
    if len(points) <= 2 + 2 * _TRACE_SEGMENTS:
        return [point[:2] for point in points]
    interior = len(points) - 2
    sampled = [points[0][:2]]
    for index in range(_TRACE_SEGMENTS):
        start = 1 + index * interior // _TRACE_SEGMENTS
        end = 1 + (index + 1) * interior // _TRACE_SEGMENTS
        positions = range(start, end)
        low = min(positions, key=lambda at: points[at][1])
        high = max(positions, key=lambda at: points[at][1])
        sampled.extend(points[at][:2] for at in sorted({low, high}))
    sampled.append(points[-1][:2])
    return sampled


def _span(seconds: float) -> str:
    """'22시간 12분', '2일 3시간': how long a change lasted, as the monitor card says it."""
    minutes = round(seconds / 60)
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    parts = [f"{days}일"] * bool(days) + [f"{hours}시간"] * bool(hours)
    parts += [f"{rest}분"] * bool(rest and not days)
    return " ".join(parts) or "1분 미만"


def _history_chart(record: dict[str, Any], change: dict[str, Any]) -> list[dict[str, Any]]:
    """The signals the monitor draws for a power change: its phases, then the load current."""
    phased = change["channel"].startswith(_PHASES) and change.get("observed_property")

    def member(row: dict[str, Any]) -> bool:
        same = (row["source_id"], row["measurement_point_id"], row["unit"]) == (
            change["source_id"],
            change["measurement_point_id"],
            change["unit"],
        )
        return same and (
            row["key"] == change["key"]
            or (
                bool(phased)
                and row["channel"].startswith(_PHASES)
                and row.get("observed_property") == change.get("observed_property")
            )
        )

    rows = sorted(filter(member, record["signals"]), key=lambda row: row["channel"])
    load = (change.get("operation") or {}).get("key")
    rows += [row for row in record["signals"] if load and row["key"] == load]
    return [
        {"label": row["label"], "unit": row["unit"], "trace": row.get("preview", [])}
        for row in rows
    ]


def _vibration_chart(
    workspace: OperationsWorkspace, context: dict[str, Any], change: dict[str, Any]
) -> list[dict[str, Any]]:
    """The axes the monitor draws for a vibration change, to the replay position."""
    from industrial_phm.runtime.operations_web_overview import _vibration_group

    group = _vibration_group(
        workspace,
        SqlitePhmAnalysisStore(workspace.phm_analysis_path),
        context["asset_id"],
        context["binding_id"],
        context["source_id"],
        change["feature"],
        until=context["vibration_last"],
    )
    return [
        {"key": row["key"], "label": row["label"], "unit": group["unit"], "trace": row["trace"]}
        for row in sorted(group["series"], key=lambda row: row["key"] != change["feature"])
    ]


def _current_consequence(record: dict[str, Any], change: dict[str, Any]) -> dict[str, str]:
    """An increasing current can become a sustained overload if it passes the rating."""
    rated = (record.get("nameplate") or {}).get("rated_current_a")
    typical = change.get("typical_value")
    if (
        change.get("observed_property") not in {"phase current", "mean current"}
        or change.get("direction") != "up"
        or not rated
        or typical is None
    ):
        return {}
    signal = next((row for row in record["signals"] if row.get("key") == change["key"]), None)
    last = ((signal or {}).get("latest") or {}).get("value")
    if last is None or not (max(rated / 2, typical * 1.1) < last < rated):
        return {}
    return {
        "관측": f"{change['label']}의 마지막 실측 {_text(last, 'A')} · 추정 정격 약 {rated:g} A",
        "조건부 영향": "전류가 계속 올라 실제 정격을 넘는 상태가 지속되면 과부하로 이어질 수 있음",
        # 화면에 없는 '보호 경보'를 할 일로 주었더니 답이 그것을 그대로 옮겼다.
        "조치 검토": (
            "정격에 닿기 전에 전류가 늘어난 까닭(부하 증가)을 확인하고, "
            "정격을 넘어 이어지면 운전 절차에 따라 정지 여부를 검토"
        ),
    }


def _vibration_consequence(
    change: dict[str, Any], readings: dict[int, float], last: int, period: float | None
) -> dict[str, str]:
    if not change["feature"].endswith(".rms") or change.get("direction") != "up":
        return {}
    previous, value = readings.get(last - 1), readings.get(last)
    if previous is None or value is None or value <= previous or value <= change["typical_value"]:
        return {}
    unit = change.get("unit")
    observation = f"기록 끝부분의 진동이 {_text(previous, unit)}에서 {_text(value, unit)}까지 커짐"
    if period is not None and period >= 60:
        observation += f" (약 {_span(period)} 간격)"
    return {
        "관측": observation,
        "조건부 영향": "진동이 이대로 계속 커지면 베어링과 주변 부품의 손상 위험이 높아질 수 있음",
    }


def measurement_time(position: int, period: float | None) -> str:
    """A measurement of a vibration record as the screen says it: time since the record began.

    The screen reads '1시간 15분부터'; the AI said '76번째 측정' for the same moment.
    """
    if not period:
        return f"{position}번째 측정"
    seconds = (position - 1) * period
    return "기록 시작" if seconds <= 0 else elapsed_text(seconds)


def screen_view(workspace: OperationsWorkspace, context: dict[str, Any]) -> dict[str, Any]:
    """What the person sees on the monitor for the selected change, in the screen's words.

    The card (the change, how long, whether it still goes on, the values it compared and the
    load at the same time), the values at the last measurement and the chart's signals. The
    AI answers from this; it is given no sentences about what the data lacks.

    Args:
        workspace: The operations workspace.
        context: The selected change from ``selected_change``.

    Returns:
        A small JSON view of the screen, read to the replay position when there is one.
    """
    history = "history_change" in context
    change = context["history_change"] if history else context["vibration_change"]
    until = context["until"]
    unit = change.get("unit")

    def when(value: str | int) -> str:
        # 화면의 말: 전력은 한국 시각, 진동은 기록 시작 후 지난 시간(간격을 모르면 몇 번째 측정).
        if not history:
            return measurement_time(int(value), context.get("vibration_period"))
        moment = datetime.fromisoformat(str(value)).astimezone(_KST)
        # 화면처럼 요일을 붙인다('10월 4일(일) 09:19'): 날짜만으로는 쉬는 날의 운전인지 모른다.
        return f"{moment.month}월 {moment.day}일({_WEEKDAYS[moment.weekday()]}) {moment:%H:%M}"

    def tick(value: str | int) -> str | int:
        # 그래프의 가로축은 짧게 적고, 카드의 변화 시점과 짚은 점은 원래 시각으로 읽는다.
        if not history:
            return value
        return datetime.fromisoformat(str(value)).astimezone(_KST).strftime("%m-%d %H:%M")

    operation = None
    current_axes = {row["channel"]: row for row in context.get("vibration_current_axes", [])}
    if history:
        from industrial_phm.runtime.operations_web_explore import record_findings

        record = record_findings(
            workspace,
            context["asset_id"],
            until=datetime.fromisoformat(until) if until is not None else None,
        )
        chart = _history_chart(record, change)
        operation_key = (change.get("operation") or {}).get("key")
        operation = next((row for row in record["operation"] if row["key"] == operation_key), None)
    else:
        chart = _vibration_chart(workspace, context, change)
    chart = [
        row | {"trace": [point for point in row["trace"] if math.isfinite(point[1])]}
        for row in chart
    ]
    start, end = (change["start"], change["end"]) if history else (change["from"], change["to"])
    card: dict[str, Any] = {"신호": change["label"]}
    own = next((row["trace"] for row in chart if row["label"] == change["label"]), None)
    last = own[-1] if own else None
    ongoing = False
    if last is not None:
        if history:
            width = timedelta(seconds=float(change.get("bucket_seconds") or 0))
            ongoing = datetime.fromisoformat(end) + width >= datetime.fromisoformat(last[0])
        else:
            ongoing = end == last[0] == context["vibration_last"]
        # '문제 있어?'는 지금을 묻는다: 이어지는지 끝났는지를 말로, 신호 바로 다음에 둔다.
        card["기록에서 이어진 범위"] = "기록 끝까지 이어짐" if ongoing else f"{when(end)}에 끝남"
    lasted = (
        _span((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())
        if history
        else f"{end - start + 1}회 측정"
    )
    card["언제"] = f"{when(start)}부터 {lasted}"
    if change.get("kind") == "operation":
        # 운전 방식은 하루씩 견주었다. 화면처럼 날짜와 날 수로 준다.
        first_day = datetime.fromisoformat(start).astimezone(_KST)
        last_day = (datetime.fromisoformat(end) - timedelta(microseconds=1)).astimezone(_KST)
        card["언제"] = (
            f"{first_day.month}월 {first_day.day}일({_WEEKDAYS[first_day.weekday()]})부터 "
            f"{last_day.month}월 {last_day.day}일({_WEEKDAYS[last_day.weekday()]})까지 "
            f"{change.get('days')}일"
        )
        # 값이 아니라 운전 방식이 달라진 날들이다. 비율은 '부하별 측정 비율'로 함께 준다.
        card["무엇이 달라졌나"] = (
            "하루의 부하별 측정 비율이 비교 기간 날들의 범위를 벗어난 날이 이어짐"
        )
    before, after = change["reference_value"], change["typical_value"]
    compared = (
        "비교 기간 → 변화 구간 (모든 부하의 평균)"
        if change.get("kind") == "operation"
        else "비교 기간 → 변화 구간"
    )
    if before is not None and after is not None:
        band = change.get("band")
        if operation and band is not None and 0 < band <= len(operation["levels"]):
            # 한 부하의 측정끼리 견준 값이다. 화면('약 11 A 운전 중')처럼 값 옆에
            # 붙인다. 따로 두었더니 모델이 다른 부하로 돈 마지막 값과 견주었다.
            # 운전 수준이 하나면 화면처럼 '운전 중'이다. 대표 전류로 부르면 변화 구간 값과 어긋난다.
            level = operation["levels"][band - 1]
            unit_name = f" {operation['unit']}" if operation.get("unit") else ""
            compared += (
                " (운전 중인 측정끼리)"
                if len(operation["levels"]) == 1
                else f" (약 {_about(level['typical'])}{unit_name} 운전 중인 측정끼리)"
            )
        card[compared] = _pair(before, after, unit)
        if not history and ongoing and (axis := current_axes.get(change["feature"])):
            card["기록 끝의 값"] = (
                f"{_text(axis['value'], unit)} (비교 기간 값의 약 {axis['ratio_label']})"
            )
    # 교체를 검토할 크기(예시 기준)와 마지막 값.
    # '얼마나 심각해?'·'교체해야 해?'를 이 기준과 견주어 답한다.
    review: dict[str, str] = {}
    if not history and (limit := change.get("review_limit")):
        review["교체 검토 기준"] = (
            f"{_text(limit['value'], unit)} (예시 기준: 비교 기간 최대 "
            f"{_text(limit['highest'], unit)}의 {limit['multiple']:g}배)"
        )
        if ongoing and (axis := current_axes.get(change["feature"])):
            share = round(100 * axis["value"] / limit["value"])
            review["기준과 견준 마지막 값"] = f"{_text(axis['value'], unit)} · 기준의 {share}%"
    if load := change.get("load"):
        card[f"같은 기간 {load['label']}"] = _pair(load["reference"], load["current"], load["unit"])
    if halves := change.get("halves"):
        first, second = (f"{half['change']:+.3g}" for half in halves)
        card["변화 구간 앞 절반 → 뒤 절반에 움직인 양"] = f"{first} → {second} {unit or ''}".strip()
    # 원인을 좁히는 근거: 함께 달라진 신호와 그대로인 신호(전압은 그대로, 전력은 늘었다 등)를
    # 나눠 준다. 나누지 않았더니 그대로인 신호를 찾지 못한 모델이 '다른 신호는 그대로'라고 지어냈다.
    related = [
        f"{row['label']} {_pair(row['reference'], row['current'], row['unit'])}"
        for row in change.get("related", [])
        if row.get("state") != "within"
    ]
    steady = [
        f"{row['label']} {_pair(row['reference'], row['current'], row['unit'])}"
        for row in change.get("related", [])
        if row.get("state") == "within"
    ]
    phases: dict[str, tuple[Any, Any]] = {}
    if (
        history
        and change["channel"].startswith(_PHASES)
        and change.get("observed_property") == "phase voltage"
    ):
        phases[change["channel"][:2]] = (before, after)
        for row in change.get("related", []):
            if (
                row["channel"].startswith(_PHASES)
                and row.get("observed_property") == change["observed_property"]
                and row.get("source_id") == change["source_id"]
                and row.get("measurement_point_id") == change["measurement_point_id"]
            ):
                phases[row["channel"][:2]] = (row["reference"], row["current"])
    common_shift = None
    if len(phases) == 3 and all(a is not None and b is not None for a, b in phases.values()):
        if all(b > a for a, b in phases.values()):
            common_shift = "세 상 전압의 대표값이 모두 높아짐"
        elif all(b < a for a, b in phases.values()):
            common_shift = "세 상 전압의 대표값이 모두 낮아짐"
    levels = _level_story(operation, start, end) if history and operation else None
    usual = (operation.get("usual_stops") if history and operation else None) or None
    consequence = _current_consequence(record, change) if history and ongoing else {}
    spectrum = {} if history else _vibration_spectrum(workspace, context)
    recent: dict[str, str] = {}
    if not history:
        from industrial_phm.runtime.operations_web_forecast import recent_feature_values

        last_at = context["vibration_last"]
        earlier_at = last_at - RECENT_MEASUREMENTS
        readings = recent_feature_values(
            SqlitePhmAnalysisStore(workspace.phm_analysis_path), context["binding_id"], last_at
        )
        if ongoing and change.get("typical_value") is not None:
            consequence = _vibration_consequence(
                change,
                readings.get(change["feature"], {}),
                last_at,
                context.get("vibration_period"),
            )
        for row in chart:
            series = readings.get(row["key"], {})
            earlier, latest_value = series.get(earlier_at), series.get(last_at)
            if earlier is not None and latest_value is not None:
                factor, shown = _scale(row["unit"], earlier, latest_value)
                recent[row["label"]] = (
                    f"{when(earlier_at)} {significant(earlier / factor)} → {when(last_at)} "
                    f"{measure(latest_value / factor, shown)}"
                    + _times(earlier, latest_value, history)
                )
    now: dict[str, str] = {}
    if history:
        # '지금은 괜찮아?'는 지금을 묻는다. 지금까지 이어지는 특이사항이 어느 신호인지와
        # 살펴본 신호 수를 준다. 이 수가 없을 때 모델은 '정상 범위 안에서 운전 중'이라고 지어냈다.
        record_end = datetime.fromisoformat(record["record"]["to"])
        width = timedelta(seconds=float(record.get("bucket_seconds") or 0))
        still = sorted(
            {
                row["label"]
                for row in record["intervals"]
                if datetime.fromisoformat(row["end"]) + width >= record_end
            }
        )
        now["비교 범위를 벗어나 기록 끝까지 이어진 신호"] = (
            f"{len(still)}개"
            + (f"({', '.join(still[:5])})" if still else "")
            + f", 살펴본 신호 {record['judged']}개 중"
        )

    def latest(row: dict[str, Any]) -> str:
        at, value = row["trace"][-1][0], row["trace"][-1][1]
        text = f"{_reading(value, row['unit'])} ({when(at)})"
        axis = current_axes.get(row.get("key"))
        return text + (f" · 비교 기간 값의 약 {axis['ratio_label']}" if axis else "")

    order = ", ".join(f"{row['label']} 약 {row['ratio_label']}" for row in current_axes.values())
    pointed: dict[str, Any] = {}
    if (at := context.get("at")) is not None:
        # 사람이 그래프에서 짚고 물은 곳: 그때 각 신호의 값과, 특이사항 구간 안인지 밖인지.
        if history:
            moment = datetime.fromisoformat(at)

            def distance(x: Any) -> float:
                return abs((datetime.fromisoformat(x) - moment).total_seconds())

            inside = datetime.fromisoformat(start) <= moment <= datetime.fromisoformat(end)
        else:
            position = int(at)

            def distance(x: Any) -> float:
                return abs(int(x) - position)

            inside = start <= position <= end
        pointed = {
            "그래프에서 짚은 곳": {
                "때": when(at),
                "변화 구간": "안" if inside else "밖",
                "값": {
                    row["label"]: _reading(
                        min(row["trace"], key=lambda point: distance(point[0]))[1], row["unit"]
                    )
                    for row in chart
                    if row["trace"]
                },
            }
        }
    return {
        # 출처('저장 기록')나 '판정이 없다' 같은 말은 넣지 않는다: 모델이 그 말을 답으로 옮겼다.
        "설비": asset_label(workspace, context["asset_id"]),
        # 짚고 물은 곳이 이 질문의 대상이다: 카드보다 앞에 둔다.
        **pointed,
        "특이사항": card,
        **({"변화가 이어질 경우": consequence} if consequence else {}),
        **({"함께 관찰한 변화": f"{compared}: {common_shift}"} if common_shift else {}),
        **({"부하별 측정 비율 (비교 기간 → 변화 구간)": levels} if levels else {}),
        # 정지가 늘 있던 때인지: '0 A'를 물으면 평소 멈추는 시간으로 답한다.
        **({"평소 멈추는 시간": usual["text"]} if usual else {}),
        **({"함께 달라진 신호 (비교 기간 → 변화 구간)": related} if related else {}),
        **({"그대로인 신호 (비교 기간 → 변화 구간)": steady} if steady else {}),
        # 진동이 어느 주파수에서 커졌는지와 그 뜻: 요약 화면도 보이는 주파수 결과다.
        **({"주파수 (비교 기간 → 변화 구간)": spectrum} if spectrum else {}),
        **(_against_nameplate(record) if history else {}),
        **review,
        "기록의 마지막 측정값": {row["label"]: latest(row) for row in chart if row["trace"]},
        **({"마지막 측정의 비교 기간 대비 변화 폭 순서": order} if len(current_axes) > 1 else {}),
        **now,
        **({f"최근 {RECENT_MEASUREMENTS}회 측정 동안": recent} if recent else {}),
        "그래프(시각, 값)" if history else "그래프(측정 번호, 값)": {
            row["label"]: [[tick(x), _value(value)] for x, value in _compact_trace(row["trace"])]
            for row in chart
            if row["trace"]
        },
    }


def _against_nameplate(record: dict[str, Any]) -> dict[str, Any]:
    """The equipment's nameplate and its last current and active power set against it.

    Whether a current is high is read against the rated current, not against the record's own
    first days: 258 A is 2.6 times 공기압축기 5650's first days and still under its rating.
    """
    plate = record.get("nameplate")
    if not plate:
        return {}
    parts = [
        plate.get("vendor"),
        f"{plate['year']}년" if plate.get("year") else None,
        f"정격 {plate['capacity_kw']:g} kW" if plate.get("capacity_kw") else None,
        f"{plate['voltage_v']:g} V" if plate.get("voltage_v") else None,
    ]
    facts: dict[str, Any] = {"설비 정보": " · ".join(part for part in parts if part)}

    def whole(unit: str) -> dict[str, Any] | None:
        # 상별 값이 아니라 설비 전체의 값(전류평균, 세 상을 합한 유효전력).
        return next(
            (
                row
                for row in record.get("signals", [])
                if row.get("unit") == unit
                and not str(row.get("label", "")).startswith(("R상", "S상", "T상"))
                and row.get("latest")
            ),
            None,
        )

    now = {}
    current, power = whole("A"), whole("W")
    if current and plate.get("rated_current_a"):
        value, rated = float(current["latest"]["value"]), float(plate["rated_current_a"])
        now[current["label"]] = (
            f"{_reading(value, 'A')}, 정격 전류 약 {rated:g} A의 {round(100 * value / rated)}% "
            f"({plate['rated_current_basis']})"
        )
    if power and plate.get("capacity_kw"):
        value, capacity = float(power["latest"]["value"]), float(plate["capacity_kw"])
        share = round(value / 10 / capacity)
        now[power["label"]] = f"{_text(value / 1000, 'kW')}, 정격 용량 {capacity:g} kW의 {share}%"
    if now:
        facts["정격과 견준 마지막 값"] = now
    return facts


def _times(before: float, after: float, history: bool) -> str:
    """A vibration value's multiple of an earlier one (' (약 4.4배)'); power values give none.

    진동은 몇 배로 커졌는지가 축과 특징을 견주는 말이다. 모델이 두 축을 '둘 다 약 3.5배'로
    뭉뚱그리지 않게 배수를 계산해 준다. 전압처럼 1배 근처를 오가는 값에는 붙이지 않는다.
    """
    if history or not before > 0 or not after > 0:
        return ""
    return f" (약 {after / before:.1f}배)"


def _spans(change: dict[str, Any]) -> list[tuple[str, int, int]]:
    baseline = change["baseline"]
    return [("a", baseline["from"], baseline["to"]), ("b", change["from"], change["to"])]


def _median_comparison(row: dict[str, Any]) -> str | None:
    a, b = row["periods"]["a"], row["periods"]["b"]
    if not a["quantiles"] or not b["quantiles"]:
        return None
    factor, shown = _scale(row["unit"], a["quantiles"][2], b["quantiles"][2])
    before = significant(a["quantiles"][2] / factor)
    after = measure(b["quantiles"][2] / factor, shown)
    text = f"비교 기간 {before} → 변화 구간 {after}"
    if (outside := row["comparison"].get("b_outside_a_band")) is not None:
        text += f", 변화 구간 {b['usable_count']:,}회 중 {outside:,}회가 비교 범위 밖"
    return text


def _vibration_compare(workspace: OperationsWorkspace, context: dict[str, Any]) -> dict[str, str]:
    """Read the selected vibration feature's median in the two periods."""
    from industrial_phm.application.acquisition_snapshot import (
        SqliteAcquisitionSnapshotRepository,
    )
    from industrial_phm.application.signal_exploration import acquisition_series

    change = context["vibration_change"]
    store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
    binding = next(
        (row for row in store.list_bindings() if row.binding_id == context["binding_id"]), None
    )
    if binding is None:
        return {}
    snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
    rows = acquisition_series(store, snapshots, binding, [change["feature"]], _spans(change))
    return {row["label"]: compared for row in rows if (compared := _median_comparison(row))}


def _history_compare(workspace: OperationsWorkspace, context: dict[str, Any]) -> dict[str, str]:
    """What '기간 비교' shows for a power change: the medians at the change's operating level."""
    from http import HTTPStatus
    from urllib.parse import urlencode

    from industrial_phm.runtime.operations_web_explore import handle_explore_read

    change = context["history_change"]
    baseline, until = change["baseline"], context["until"]
    start, end = (datetime.fromisoformat(change[name]) for name in ("start", "end"))
    end = max(end, start + timedelta(seconds=max(change.get("bucket_seconds") or 0, 1)))
    if until is not None:
        end = min(end, datetime.fromisoformat(until))
    query = {
        "asset_id": context["asset_id"],
        "kind": "history",
        "series": change["channel"],
        "a_from": baseline["from"],
        "a_to": baseline["to"],
        "b_from": start.isoformat(),
        "b_to": end.isoformat(),
        **({"record_until": until} if until is not None else {}),
    }
    if change.get("band") is not None:
        query |= {
            "level": str(change["band"]),
            "level_source": change["source_id"],
            "level_point": change["measurement_point_id"] or "",
        }
    status, body = handle_explore_read(workspace, "/api/v1/explore/profile", urlencode(query))
    if status != HTTPStatus.OK:
        return {}
    out: dict[str, str] = {}
    for row in body["series"]:
        if (row["source_id"], row["measurement_point_id"], row["interpretation_id"]) != (
            change["source_id"],
            change["measurement_point_id"],
            change["interpretation_id"],
        ):
            continue
        if compared := _median_comparison(row):
            out[row["label"]] = compared
    return out


def _vibration_spectrum(workspace: OperationsWorkspace, context: dict[str, Any]) -> dict[str, str]:
    """What '주파수' shows: each axis's whole energy and the band whose share moved most."""
    from industrial_phm.application.acquisition_snapshot import (
        SqliteAcquisitionSnapshotRepository,
    )
    from industrial_phm.application.signal_exploration import acquisition_spectrum

    store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
    binding = next(
        (row for row in store.list_bindings() if row.binding_id == context["binding_id"]), None
    )
    if binding is None:
        return {}
    snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
    try:
        spectrum = acquisition_spectrum(snapshots, binding, _spans(context["vibration_change"]))
    except ValueError, LookupError, OSError:
        return {}
    out: dict[str, str] = {}
    own = context["vibration_change"]["feature"].split(".")[1]
    bearing = _XJTU_SOURCE.fullmatch(binding.source_id) is not None
    cause = ""
    for channel in spectrum["channels"]:
        bands = channel["band_shares"]
        if not bands:
            continue
        band = max(bands, key=lambda item: abs(item["b"] - item["a"]))
        named = f"{_hz(band['from_hz'])}\N{EN DASH}{_hz(band['to_hz'])}"
        # 크기는 RMS의 '초기의 약 N배' 하나로 말한다. 전체 에너지 배율(RMS의 제곱)을 더하면
        # 같은 변화에 배수가 둘이 되어, 주파수 화면처럼 어디서 커졌는지만 넘긴다.
        out[channel["label"]] = f"{named} Hz 비중 {band['a'] * 100:.3g}% → {band['b'] * 100:.3g}%"
        ratio = channel.get("power_ratio")
        if (
            bearing
            and channel["channel"] == own
            and band["b"] > band["a"]
            and band["from_hz"] >= 500
            and ratio is not None
            and math.sqrt(ratio) >= 1.5
        ):
            # 주파수 화면의 자막과 같은 조건·같은 글이다(AcquisitionSpectrum.svelte의 causeText).
            cause = _BEARING_CAUSE.format(band=named)
    return out | ({"이 대역이 커지는 까닭": cause} if cause else {})


def view_facts(
    workspace: OperationsWorkspace, context: dict[str, Any], view: str
) -> dict[str, str]:
    """Read the initial chart for period or spectrum links suggested from monitoring."""
    history = "history_change" in context
    if view == "compare":
        return (
            _history_compare(workspace, context)
            if history
            else _vibration_compare(workspace, context)
        )
    if view == "spectrum" and not history:
        return _vibration_spectrum(workspace, context)
    return {}
