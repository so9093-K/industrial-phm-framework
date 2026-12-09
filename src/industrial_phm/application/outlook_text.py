"""Korean sentences of a condition outlook, kept with a saved outlook.

Every number is written here as the screen shows it, so a saved record reads like the screen
it was saved from.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from industrial_phm.application.criterion_reach import reach_sentence

KST = timezone(timedelta(hours=9))


def num(value: float, digits: int = 3) -> str:
    """A number as the Web's ko-KR formatting shows it: grouped, at most ``digits`` decimals."""
    text = f"{value:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def one(value: float) -> str:
    return num(value, 1)


def share(part: int, whole: int) -> str:
    """A count's share as the Web's ``countShare`` writes it: never 0% or 100% unless exact.

    One of 250 hidden values inside the band rounded to "0%", which read as none at all.
    """
    if whole <= 0 or part <= 0:
        return "0%"
    if part >= whole:
        return "100%"
    percent = 100 * part / whole
    if percent < 0.1:
        return "0.1% 미만"
    if percent > 99.9:
        return "99.9% 초과"
    # Halves round up, as JavaScript's Math.round does on the screen.
    if 1 <= percent <= 99:
        return f"{math.floor(percent + 0.5)}%"
    return f"{math.floor(percent * 10 + 0.5) / 10:.1f}%"


def signed(value: float) -> str:
    return ("+" if value > 0 else "") + num(value)


def span(seconds: float) -> str:
    # Positive duration ties round the same way as Intl.NumberFormat in the Web.
    def rounded(value: float) -> str:
        return num(math.floor(value * 10 + 0.5) / 10, 1)

    if seconds >= 86_400:
        return rounded(seconds / 86_400) + "일"
    if seconds >= 3_600:
        return rounded(seconds / 3_600) + "시간"
    if seconds >= 60:
        return rounded(seconds / 60) + "분"
    return rounded(seconds) + "초"


def measurement_period(outlook: dict[str, Any]) -> float | None:
    """A declared measurement cadence; an ordinal's internal one-second step is not time."""
    period = outlook.get("period_seconds")
    if (
        outlook.get("time_basis") in {"recorded", "assumed"}
        and isinstance(period, (int, float))
        and math.isfinite(period)
        and period > 0
    ):
        return float(period)
    return None


def _clock(value: str, *, zone: bool = True) -> str:
    text = datetime.fromisoformat(value).astimezone(KST).strftime("%Y-%m-%d %H:%M")
    return text + " KST" if zone else text


def place(outlook: dict[str, Any], value: Any) -> str:
    return "#" + str(value) if outlook["axis"] == "acquisition" else _clock(value)


def after(outlook: dict[str, Any], offset: float) -> str:
    if outlook["offset_unit"] != "acquisition":
        return span(offset)
    period = measurement_period(outlook)
    return span(offset * period) if period is not None else "추가 측정 " + num(offset) + "회"


def rate_text(outlook: dict[str, Any], rate: float) -> str:
    return {"acquisition": "측정 1회당 ", "hour": "시간당 ", "day": "하루 "}[
        outlook["rate_unit"]
    ] + signed(rate)


def condition_name(outlook: dict[str, Any], name: str) -> str:
    conditions = outlook["conditions"]
    kind = "하한 " if conditions["direction"] == "lower" else "상한 "
    return ("종료 기준 " if name == "end" else "관리 " + kind) + num(conditions[name])


def search_text(outlook: dict[str, Any]) -> str:
    if outlook["offset_unit"] == "acquisition":
        return after(outlook, outlook["search"]["acquisitions"])
    return span(outlook["search"]["seconds"])


def outlook_sentences(outlook: dict[str, Any]) -> list[str]:
    """The move of the record, then how far each condition is under the four readings."""
    indicator, departure = outlook["degradation"], outlook["degradation"]["departure"]
    motion = "최근 " + rate_text(outlook, indicator["rate"]) + "씩 변하고 있습니다."
    if departure and departure["since"] is not None:
        lead = (
            place(outlook, departure["since"])
            + " 이후 값의 "
            + one(departure["since_share"] * 100)
            + "%가 비교 범위 밖이며, "
        )
    elif departure and departure["outside"]:
        lead = f"비교 범위를 벗어난 값이 {num(departure['outside'])}개이고, "
    else:
        lead = "비교 범위 밖인 값은 없고, "
    sentences = [lead + motion]
    for name in ("management", "end"):
        if outlook["conditions"][name] is None or not outlook["scenarios"]:
            continue
        label = condition_name(outlook, name)
        every = [scenario["limits"][name] for scenario in outlook["scenarios"]]
        # 화면이 읽는 도달을 먼저 말한다. 저장 기록이 화면과 다른 때를 말하지 않게 한다.
        told = (outlook.get("reading") or {}).get(name)
        spread = (
            f" 계산 방식에 따라 {told['spread']}."
            if told and told["spread"] and told["state"] != "already"
            else ""
        )
        judged = outlook.get("judgement") if name == "management" else None
        if judged:
            sentences.append(judged["sentence"] + spread)
            continue
        if every[0]["state"] == "already":
            sentences.append("마지막 측정이 이미 " + label + "에 도달했습니다.")
            continue
        if told and told["state"] in {"expected", "possible"} and told["at"] is not None:
            sentences.append(reach_sentence(label, told) + spread)
            continue
        reached = [item["expected"] for item in every if item["state"] == "expected"]
        if not reached:
            possible = [item for item in every if item["state"] == "possible"]
            if possible:
                edge = "하단" if outlook["conditions"]["direction"] == "lower" else "상단"
                sentences.append(
                    label
                    + ": 중심 예측은 "
                    + search_text(outlook)
                    + " 내 미도달 · 일부 예측 범위 "
                    + edge
                    + "에서만 도달 가능."
                )
            else:
                sentences.append(label + "에는 " + search_text(outlook) + " 안에 닿지 않습니다.")
            continue
        low, high = min(reached), max(reached)
        if low == high:
            spread = after(outlook, low)
        elif outlook["offset_unit"] == "acquisition" and measurement_period(outlook) is None:
            spread = f"추가 측정 {num(low)}–{num(high)}회"
        else:
            spread = after(outlook, low) + "–" + after(outlook, high)
        now = every[0]["expected"] if every[0]["state"] == "expected" else None
        possible_count = sum(item["state"] == "possible" for item in every)
        partly = (
            f" ({len(every)}가지 중 {len(reached)}가지에서 도달)"
            if len(reached) < len(every)
            else ""
        )
        sentences.append(
            (label + "까지의 잔여수명은 " if name == "end" else label + "까지 ")
            + ("현재 설정으로 " + after(outlook, now) + ", " if now is not None else "")
            + "읽는 방법에 따라 "
            + spread
            + partly
            + ("입니다." if name == "end" else " 남았습니다.")
        )
        if possible_count:
            sentences[-1] += f" 그 밖의 {possible_count}가지는 예측 범위에서만 도달 가능합니다."
    return sentences
