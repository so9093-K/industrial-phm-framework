"""When a signal reaches its criterion, and what the screens and the AI say about it.

The summary, the monitor list, the outlook screens, a saved outlook and the AI all tell when a
value reaches a criterion. They read it here, from the outlook the server computed, so one
record is said to reach a limit at one moment in the same words everywhere.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

KST = timezone(timedelta(hours=9))
_WEEKDAYS = "월화수목금토일"
# 화면처럼 1,000을 넘으면 k를 붙여 적는 단위(7,960 W → 7.96 kW).
KILO = frozenset({"W", "var", "VA", "Wh"})

CriterionKind = Literal["rated", "review"]
# 교체 검토 기준을 이미 넘었거나 최근 속도로 다음 이만큼의 측정 안에 넘으면 교체를 권장한다.
REPLACE_WITHIN_MEASUREMENTS = 10
# 정격 전류를 이 시간 안에 넘을 것으로 읽히면 다음 정기 점검을 기다리지 않고
# 부하를 점검하도록 판단을 붙인다.
CHECK_LOAD_WITHIN_SECONDS = 7 * 86_400
# 기준마다 넘으면 무엇이 될 수 있는지, 남은 여유와 카드에서 부르는 짧은 이름.
_CRITERIA: dict[str, dict[str, str]] = {
    "rated": {
        "short": "정격",
        "card": "정격",
        "consequence": "과부하가 될 수 있습니다",
        "rising": "이대로 오르면 ",
        # 정격을 넘는 전류는 부하가 늘어난 결과다: 그 까닭을 확인하고,
        # 넘어 이어지면 정지를 검토한다.
        "before": "정격을 넘기 전에 전류가 늘어난 까닭(부하 증가) 확인",
        "already": "전류가 늘어난 까닭(부하 증가)을 확인하고 운전 절차에 따라 정지 여부 검토",
    },
    "review": {
        "short": "기준",
        "card": "교체 검토 기준",
        "consequence": "설비 손상으로 이어질 수 있습니다",
        "rising": "이대로 커지면 ",
        "before": "기준을 넘기 전에 교체 준비",
        "already": "교체 준비",
    },
}


def _half_up(value: float) -> int:
    """JavaScript's Math.round: halves go up, as the screen rounds."""
    return math.floor(value + 0.5)


def _fixed(value: float, decimals: int) -> str:
    # JavaScript의 toFixed처럼 이진값 그대로에서 반올림한다(1.25 → '1.3').
    return format(Decimal(value).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP), "f")


def rounded(value: float, digits: int = 3) -> float:
    """A number kept to ``digits`` significant digits, as JavaScript's toPrecision keeps it."""
    if value == 0 or not math.isfinite(value):
        return value
    exact = Decimal(value)
    return float(exact.quantize(Decimal(1).scaleb(exact.adjusted() - digits + 1), ROUND_HALF_UP))


def significant(value: float, digits: int = 3) -> str:
    """A number to ``digits`` significant digits, as the screen's ``significant`` writes it."""
    if value != 0 and abs(value) < 0.0001:
        mantissa, exponent = f"{value:.{digits - 1}e}".split("e")
        return f"{mantissa}e{int(exponent):+d}"
    if abs(value) >= 1000 or value == int(value):
        return f"{_half_up(value):,}"
    exact = Decimal(value)
    rounded = exact.quantize(Decimal(1).scaleb(exact.adjusted() - digits + 1), ROUND_HALF_UP)
    if rounded.adjusted() > exact.adjusted():
        # 9.996처럼 올림으로 자리가 하나 늘면 toPrecision도 소수 자리를 하나 덜 쓴다('10.0').
        rounded = exact.quantize(Decimal(1).scaleb(rounded.adjusted() - digits + 1), ROUND_HALF_UP)
    if rounded.adjusted() >= digits:
        # toPrecision이 지수 표기로 넘어가는 크기(999.6 → '1.00e+3')는 화면처럼 정수로 쓴다.
        return f"{_half_up(value):,}"
    return format(rounded, "f")


def measure(value: float, unit: str | None, digits: int = 3) -> str:
    """A measured value with its unit, as the screen's ``measure`` writes it ('7.27 g', '41 A')."""
    if unit in KILO and abs(value) >= 1000:
        value, unit = value / 1000, "k" + unit
    text = significant(value, digits)
    if not unit:
        return text
    return text + "%" if unit == "%" else text + " " + unit


def elapsed_text(seconds: float) -> str:
    """A duration as people say it: '45초', '30분', '1시간 15분', '2일 3시간'."""
    s = _half_up(max(0.0, seconds))
    if s < 60:
        return f"{s}초"
    if s < 3600:
        minutes, rest = divmod(s, 60)
        return f"{minutes}분" + (f" {rest}초" if rest and minutes < 10 else "")
    if s < 86_400:
        hours, minutes = s // 3600, _half_up((s % 3600) / 60)
        if minutes == 60:
            return f"{hours + 1}시간"
        return f"{hours}시간" + (f" {minutes}분" if minutes else "")
    days, hours = s // 86_400, _half_up((s % 86_400) / 3600)
    if hours == 24:
        return f"{days + 1}일"
    return f"{days}일" + (f" {hours}시간" if hours else "")


def _duration(seconds: float) -> str:
    # 하루가 넘으면 날로 센다('약 42.2시간'보다 '약 1.8일'이 바로 읽힌다).
    hours = seconds / 3600
    if hours < 1:
        return f"약 {max(1, _half_up(seconds / 60))}분"
    if hours < 24:
        return f"약 {_fixed(hours, 1)}시간"
    return f"약 {_fixed(hours / 24, 1)}일"


def _period(outlook: dict[str, Any]) -> float | None:
    """A declared measurement cadence; a record counted only by number has none."""
    period = outlook.get("period_seconds")
    if outlook.get("time_basis") in {"recorded", "assumed"} and isinstance(period, (int, float)):
        return float(period) if math.isfinite(period) and period > 0 else None
    return None


def _acquisition_at(position: int, period: float | None) -> str:
    if period is None:
        return f"{position}번째 측정"
    return "기록 시작" if position <= 1 else elapsed_text((position - 1) * period)


def _day(moment: datetime) -> str:
    local = moment.astimezone(KST)
    return f"{local.month}월 {local.day}일({_WEEKDAYS[local.weekday()]})"


def worse_than_persistence(check: dict[str, Any] | None) -> bool:
    """Whether the hidden stretch was missed by more than repeating the last value would miss it."""
    if not check:
        return False
    error, naive = check["mean_absolute_error"], check["naive_mean_absolute_error"]
    return bool(error - naive > 1e-9 * max(1.0, error, naive))


def _offset(reach: dict[str, Any] | None) -> float:
    if not reach:
        return math.inf
    if reach["state"] == "already":
        return 0.0
    value = {"expected": reach["expected"], "possible": reach["earliest"]}.get(reach["state"])
    return math.inf if value is None else float(value)


def _spread(outlook: dict[str, Any], name: str) -> str | None:
    """How far apart the readings that reach this condition put it: '약 1.6~2.7일'."""
    period = _period(outlook)
    scale = 1.0 if outlook["axis"] != "acquisition" else period
    if scale is None:
        return None
    offsets = [
        float(scenario["limits"][name]["expected"]) * scale
        for scenario in outlook["scenarios"]
        if scenario["limits"][name]["state"] == "expected"
        and scenario["limits"][name]["expected"] is not None
    ]
    if len(offsets) < 2:
        return None
    low, high = _duration(min(offsets)), _duration(max(offsets))
    if low == high:
        return None
    low_unit, high_unit = low.lstrip("약 0123456789."), high.lstrip("약 0123456789.")
    return (low.removesuffix(low_unit) if low_unit == high_unit else low) + "~" + high[2:]


def _window(outlook: dict[str, Any]) -> str:
    """The stretch the measured pace was read over: '10분', '4일 15시간'."""
    indicator = outlook["degradation"]
    if outlook["axis"] == "acquisition":
        count, period = indicator["rate_points"], _period(outlook)
        return elapsed_text(count * period) if period is not None else f"{count}회"
    recent = indicator["recent"]
    first, last = (datetime.fromisoformat(recent[key]) for key in ("from", "to"))
    # 전망 화면의 변화 속도 칸과 같은 말: 하루가 넘으면 '약 4.4일', 그보다 짧으면 '약 N시간'.
    days = (last - first).total_seconds() / 86_400
    if days >= 1:
        return f"약 {math.floor(days * 10 + 0.5) / 10:g}일"
    return f"약 {max(1, math.floor(days * 24 + 0.5))}시간"


def _pace(outlook: dict[str, Any]) -> str:
    """The pace a reach is read at, as its condition: '최근 10분 속도가 이어지면 '."""
    return "최근 " + _window(outlook) + " 속도가 이어지면 "


def pace_text(outlook: dict[str, Any]) -> str:
    """How fast the record moved lately, as the outlook's rate rows say it.

    '0.88 g 남음' means little alone; '1분에 +0.381 g' says how long it lasts.
    """
    rate = float(outlook["degradation"]["rate"])
    if outlook["axis"] == "acquisition":
        period = _period(outlook)
        per, label = (rate * 60 / period, "1분에") if period is not None else (rate, "측정 1회에")
    else:
        per, label = rate, {"day": "하루에", "hour": "1시간에"}[outlook["rate_unit"]]
    sign = "+" if per > 0 else ""
    return f"최근 {_window(outlook)} 동안 {label} {sign}{measure(per, outlook.get('unit'))}"


def reading(outlook: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The one reading every screen gives for one condition.

    The default forecast is read, unless it missed the recent record by more than repeating the
    last value would have and the measured pace reaches the condition sooner: then the pace is
    read, said as a condition ('최근 10분 속도가 이어지면').

    Args:
        outlook: A condition outlook as ``condition_outlook`` returns it.
        name: ``"management"`` or ``"end"``.

    Returns:
        ``scenario`` (the reading read), ``state``, ``offset`` (seconds, or acquisitions on an
        acquisition axis), ``at`` (where it reaches: an ISO time or an acquisition number),
        ``when`` ('약 1.8일 뒤'), ``place`` ('2월 5일(금) 18시쯤'), ``lead`` and ``spread`` (how
        far apart the readings put it); None when the condition is not set.
    """
    scenarios = outlook.get("scenarios") or []
    if outlook["conditions"].get(name) is None or not scenarios:
        return None
    current = next((item for item in scenarios if item["id"] == "current"), scenarios[0])
    linear = next((item for item in scenarios if item["id"] == "linear"), None)
    chosen = current
    if (
        linear is not None
        and worse_than_persistence(outlook.get("check"))
        and linear["limits"][name]["state"] == "expected"
        and _offset(linear["limits"][name]) < _offset(current["limits"][name])
    ):
        chosen = linear
    reach = chosen["limits"][name]
    told: dict[str, Any] = {
        "scenario": chosen["id"],
        "state": reach["state"],
        "offset": None,
        "at": None,
        "when": "계산한 범위 안에서 닿지 않음",
        "place": None,
        "lead": _pace(outlook) if chosen is linear else "",
        "spread": _spread(outlook, name),
    }
    if reach["state"] == "already":
        return {**told, "offset": 0, "at": outlook["record"]["last"], "when": "이미 넘음"}
    offset = _offset(reach)
    if not math.isfinite(offset):
        return told
    period = _period(outlook)
    if outlook["axis"] == "acquisition":
        at: Any = outlook["record"]["last"] + _half_up(offset)
        seconds = offset * period if period is not None else None
        spot = _acquisition_at(at, period) + "쯤"
    else:
        moment = datetime.fromisoformat(outlook["record"]["last"]) + timedelta(seconds=offset)
        at, seconds = moment.astimezone(UTC).isoformat(), offset
        spot = f"{_day(moment)} {moment.astimezone(KST).hour}시쯤"
    when = (
        _duration(seconds) + " 뒤" if seconds is not None else f"추가 측정 {_half_up(offset)}회 뒤"
    )
    return {
        **told,
        "offset": offset,
        "at": at,
        "when": when if reach["state"] == "expected" else "빠르면 " + when,
        "place": spot,
    }


def reach_sentence(target: str, told: dict[str, Any]) -> str:
    """One reading as the outlook's first sentence: when ``target`` is reached."""
    when, lead = str(told["when"]), str(told["lead"])
    if when == "이미 넘음":
        return "이미 " + target + "에 닿았습니다."
    if when.startswith("계산한 범위"):
        return lead + "예측 범위 안에서는 " + target + "에 닿지 않습니다."
    return lead + when + " " + target + "에 닿습니다."


def criterion_applies(outlook: dict[str, Any], kind: CriterionKind) -> bool:
    """Whether the outlook's management level is that criterion of this signal.

    The rated current applies to a current of an asset whose nameplate gives one; the
    replacement-review level to a rising vibration magnitude (RMS).
    """
    conditions = outlook["conditions"]
    if conditions["direction"] != "upper" or conditions["management"] is None:
        return False
    if kind == "rated":
        rated = (outlook.get("nameplate") or {}).get("rated_current_a")
        return (
            outlook["kind"] == "history"
            and outlook.get("unit") == "A"
            and isinstance(rated, int | float)
            and rated > 0
            and float(conditions["management"]) == float(rated)
        )
    return outlook["kind"] == "acquisition" and str(outlook["series"]).endswith(".rms")


def judgement(
    outlook: dict[str, Any], kind: CriterionKind, basis: dict[str, float] | None = None
) -> dict[str, Any] | None:
    """What reaching the criterion means, as the summary, the monitor and the AI say it.

    Args:
        outlook: A condition outlook with its ``reading`` already set.
        kind: ``"rated"`` (the rated current) or ``"review"`` (the replacement-review level).
        basis: Where a replacement-review level came from: its comparison period's ``highest``
            value and the ``multiple`` applied. The rated current's basis is on the nameplate.

    Returns:
        The criterion's ``name``, the ``last`` value and its ``share`` of the criterion, the
        ``margin`` left, the ``reading``, a ``verdict`` ('교체 권장', '부하 점검 권장' or None),
        the ``sentence``
        the summary leads with, the monitor card's ``status`` and ``brief``, the ``values``
        handed to the AI with the first ``question`` to ask; None when the criterion is not
        reached within the forecast.
    """
    told = (outlook.get("reading") or {}).get("management")
    if told is None or told["state"] not in {"expected", "possible", "already"}:
        return None
    if told["state"] != "already" and told["at"] is None:
        return None
    said = _CRITERIA[kind]
    value, unit = float(outlook["conditions"]["management"]), outlook.get("unit")
    last = float(outlook["degradation"]["latest"])
    name = (
        f"정격 전류 약 {value:g} A" if kind == "rated" else "교체 검토 기준 " + measure(value, unit)
    )
    share = _half_up(100 * last / value)
    already = told["state"] == "already"
    soon = REPLACE_WITHIN_MEASUREMENTS if kind == "review" else CHECK_LOAD_WITHIN_SECONDS
    verdict = (
        ("교체 권장" if kind == "review" else "부하 점검 권장")
        if already or told["offset"] <= soon
        else None
    )
    margin = None if already else measure(value - last, unit, 2)
    if already:
        sentence = "이미 " + name + "를 넘었습니다. " + said["consequence"] + "."
        status, brief = said["card"] + "을 넘음", "기준을 넘음"
    else:
        sentence = (
            (told["lead"] or said["rising"])
            + told["when"]
            + "인 "
            + told["place"]
            + " "
            + name
            + "를 넘어 "
            + said["consequence"]
            + ". 지금 "
            + said["short"]
            + "까지 "
            + str(margin)
            + " 남았습니다."
        )
        status = f"{said['card']}의 {share}% · {told['when']} 도달"
        brief = f"{said['short']}의 {share}% · {told['when']} 도달"
    values: dict[str, str] = {}
    if verdict:
        # 판단만 주면 모델이 까닭을 지어냈다('기준에 도달하여 교체를 권장합니다', 실제로는 89%).
        # '(아직 기준 아래지만 …)'로 주었더니 모델이 첫 줄을 '아직 교체할 시점은 아니지만'으로
        # 시작해 판단과 반대로 말했다(4번 중 4번). 판단의 까닭만 준다.
        values["판단"] = (
            f"{verdict} (이미 {said['short']}을 넘음)"
            if already
            else f"{verdict} (지금 속도면 {told['when']} {said['short']}을 넘음)"
        )
        # 판단이 권하는 일을 함께 준다. 없으면 분석 탭마다 할 일을 따로 지어내
        # '지속적으로 모니터링', '상태 점검'처럼 판단보다 약한 일로 끝났다.
        values["권하는 일"] = said["already" if already else "before"]
    values["견준 기준"] = name
    # 기준이 어디서 왔는지와 지금 속도가 있어야 '0.88 g 남음'이 얼마나인지 읽힌다.
    plate = outlook.get("nameplate") or {}
    if kind == "rated" and plate.get("rated_current_basis"):
        values["기준의 근거"] = str(plate["rated_current_basis"])
    elif kind == "review" and basis:
        highest = measure(basis["highest"], unit)
        values["기준의 근거"] = (
            f"비교 기간 최대 {highest}의 {basis['multiple']:g}배로 정한 예시 기준"
        )
    values["마지막 값"] = f"{measure(last, unit)} · 기준의 {share}%"
    if already:
        values["기준을 넘는 때"] = "이미 넘음"
    else:
        values["남은 여유"] = str(margin)
        values["변화 속도"] = pace_text(outlook)
        values["기준을 넘는 때"] = (
            f"{told['lead'] or said['rising']}{told['when']} ({told['place']})"
        )
    question = (
        "계속 운전해도 되나요?"
        if kind == "rated"
        else "지금 교체해야 하나요?"
        if verdict
        else "언제 교체를 검토해야 하나요?"
    )
    return {
        "kind": kind,
        "name": name,
        "value": value,
        "unit": unit,
        "last": last,
        "share": share,
        "margin": margin,
        "reading": told,
        "verdict": verdict,
        "sentence": sentence,
        "status": status,
        "brief": brief,
        "values": values,
        "question": question,
    }
