"""Where stored measurements leave their usual range, without a trained model.

Each signal is compared with a baseline part of its own record: the distance from the baseline
median in units of the baseline spread (median absolute deviation, scaled to a standard
deviation for normal data). Values at least ``THRESHOLD`` away are marked, and neighbouring
marks become one interval named by the signal that went furthest. A constant baseline instead
records level changes in measured units, with no standardized distance. This is an exploration aid,
not a fault diagnosis: the baseline is only the part of the record the user chose to compare
against.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import combinations, pairwise
from typing import Any

import numpy as np

THRESHOLD = 3.5
BASELINES = {"first-30": 0.3, "first-50": 0.5, "all": 1.0}
_MAD_TO_SIGMA = 1.4826


def robust_spread(values: np.ndarray) -> float:
    """Baseline spread: MAD, then mean absolute deviation, then standard deviation."""
    median = float(np.median(values))
    # Rounding noise of a constant record is no spread.
    floor = 1e-9 * max(1.0, abs(median))
    for spread in (
        _MAD_TO_SIGMA * float(np.median(np.abs(values - median))),
        1.2533 * float(np.mean(np.abs(values - median))),
        float(np.std(values)),
    ):
        if spread > floor:
            return spread
    return 0.0


def find_departures(
    series: Mapping[str, Sequence[tuple[datetime, datetime, float]]],
    *,
    baseline: str = "first-30",
    gap: timedelta | None = None,
    reference_period: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Score each signal against its baseline and merge marked points into intervals.

    ``series`` maps a signal to ``(start, end, value)`` points (a time bucket or one
    observation). Points of different signals are combined by their start time; marks no more
    than ``gap`` apart join one interval; by default, 1.5 times the usual spacing of values.
    """
    if baseline not in BASELINES:
        raise ValueError("unknown baseline")
    if reference_period is not None and (
        any(edge.utcoffset() is None for edge in reference_period)
        or reference_period[0] >= reference_period[1]
    ):
        raise ValueError("reference period must be an ordered timezone-aware interval")
    starts = [point[0] for points in series.values() for point in points]
    if not starts:
        raise LookupError("no stored values")
    first, last = min(starts), max(point[1] for points in series.values() for point in points)
    if gap is None:
        ordered = sorted(set(starts))
        steps = [(b - a).total_seconds() for a, b in pairwise(ordered)]
        gap = timedelta(seconds=1.5 * float(np.median(steps))) if steps else timedelta(0)
    cut = reference_period[1] if reference_period else first + (last - first) * BASELINES[baseline]
    channels = []
    marks: dict[datetime, dict[str, Any]] = {}
    involved: dict[datetime, set[str]] = {}
    score: dict[datetime, tuple[float, str, datetime]] = {}
    for name, points in series.items():
        own_first = min((point[0] for point in points), default=first)
        own_last = max((point[1] for point in points), default=own_first)
        own_cut = (
            reference_period[1]
            if reference_period
            else own_first + (own_last - own_first) * BASELINES[baseline]
        )
        own_baseline = {
            "name": "selected-period" if reference_period else baseline,
            "from": reference_period[0] if reference_period else own_first,
            "to": own_last if baseline == "all" and not reference_period else own_cut,
        }
        values = np.asarray([value for _, _, value in points], dtype=float)
        reference = np.asarray(
            [
                value
                for start, _, value in points
                if (
                    reference_period[0] <= start < reference_period[1]
                    if reference_period
                    else baseline == "all" or start < own_cut
                )
            ],
            dtype=float,
        )
        if reference.size < 5:
            channels.append(
                {"key": name, "state": "short-baseline", "marked": 0, "baseline": own_baseline}
            )
            continue
        median, spread = float(np.median(reference)), robust_spread(reference)
        constant = spread == 0
        tolerance = 1e-9 * max(1.0, abs(median))
        distance = (values - median) / spread if not constant else values - median
        marked = 0
        for (start, end, value), z in zip(points, distance, strict=True):
            size = abs(float(z))
            if not constant and size > score.get(start, (-1.0, "", end))[0]:
                score[start] = (size, name, end)
            beyond_reference = (
                start >= own_cut if reference_period else baseline == "all" or start >= own_cut
            )
            changed = beyond_reference and (size > tolerance if constant else size >= THRESHOLD)
            if changed:
                marked += 1
                current = marks.get(start)
                if current is None or (not constant and size > (current["distance"] or 0)):
                    marks[start] = {
                        "start": start,
                        "end": end,
                        "channel": name,
                        "value": float(value),
                        "median": median,
                        "distance": None if constant else size,
                        "kind": "level-change" if constant else "departure",
                        "baseline": own_baseline,
                        "direction": "up" if z > 0 else "down",
                    }
                involved.setdefault(start, set()).add(name)
        channels.append(
            {
                "key": name,
                "state": "level-change"
                if constant and marked
                else "constant"
                if constant
                else "scored",
                "median": median,
                "spread": spread,
                "marked": marked,
                "baseline": own_baseline,
                "ended_changed": constant and abs(float(values[-1]) - median) > tolerance,
            }
        )
    intervals: list[dict[str, Any]] = []
    for start in sorted(marks):
        mark = marks[start]
        previous = intervals[-1] if intervals else None
        if (
            previous is not None
            and start - previous["end"] <= gap
            and mark["direction"] == previous["peak"]["direction"]
        ):
            previous["end"] = max(previous["end"], mark["end"])
            previous["points"] += 1
            previous["channels"] |= involved[start]
            if (mark["distance"] or 0) > (previous["peak"]["distance"] or 0) or (
                mark["kind"] == previous["peak"]["kind"] == "level-change"
                and abs(mark["value"] - mark["median"])
                > abs(previous["peak"]["value"] - previous["peak"]["median"])
            ):
                previous["peak"] = mark
            continue
        intervals.append(
            {
                "start": start,
                "end": mark["end"],
                "points": 1,
                "channels": set(involved[start]),
                "peak": mark,
            }
        )
    intervals.sort(key=lambda item: -(item["peak"]["distance"] or 0))
    return {
        "threshold": THRESHOLD,
        "baseline": {
            "name": "selected-period" if reference_period else baseline,
            "from": reference_period[0] if reference_period else first,
            "to": last if baseline == "all" and not reference_period else cut,
        },
        "channels": channels,
        "score": [(start, value, name) for start, (value, name, _) in sorted(score.items())],
        "intervals": [
            {
                "start": item["start"],
                "end": item["end"],
                "points": item["points"],
                "channels": sorted(item["channels"]),
                "channel": item["peak"]["channel"],
                "value": item["peak"]["value"],
                "median": item["peak"]["median"],
                "distance": item["peak"]["distance"],
                "direction": item["peak"]["direction"],
                "kind": item["peak"]["kind"],
                "baseline": item["peak"]["baseline"],
            }
            for item in intervals
        ],
    }


# Units of an energy register, which counts up for as long as the equipment draws power.
_REGISTER_UNITS = frozenset({"Wh", "kWh", "MWh", "varh", "kvarh", "Mvarh", "VAh", "kVAh"})
_RUNNING_TOTAL_WORDS = ("누적", "적산", "cumulative", "accumulated")


def declared_running_total(*, name: str, unit: str | None, meaning: str | None) -> bool:
    """Whether the source declares a signal as a running total, like a cumulative energy register.

    A running total leaves its early range for as long as the equipment runs, so that departure
    says nothing about a change. Only what the source states decides it, never the values: a
    measured quantity that keeps rising, such as a temperature or a vibration RMS, is exactly
    the change the summary has to find.

    Args:
        name: The signal's names as the source and any registration give them.
        unit: Declared unit, if any.
        meaning: Declared observed property, if any.

    Returns:
        True when the unit is an energy register's or a name or the meaning says running total.
    """
    words = " ".join(text for text in (name, meaning) if text).lower()
    return unit in _REGISTER_UNITS or any(word in words for word in _RUNNING_TOTAL_WORDS)


def copied_spans(
    series: Mapping[str, Sequence[tuple[datetime, datetime, float]]],
    *,
    declared: Collection[str] = (),
    min_share: float = 0.1,
) -> dict[str, dict[str, Any]]:
    """Signals that hold another signal's exact values for part of the record.

    A source that wrote one item into another item's column for a while leaves the copy equal
    to its origin there and different elsewhere. The copy's departures then describe how it
    was recorded, not the equipment.

    Args:
        series: ``(start, end, value)`` points per signal; only equal start times are compared.
        declared: Signals with a declared measurement meaning. When one of an equal pair has
            one and the other does not, the other is the copy.
        min_share: The equal stretch must cover at least this share of the comparable points.

    Returns:
        Per copied signal, ``origin`` (the signal it equals), ``from``/``to`` (the equal
        stretch) and ``points``.
    """
    names = sorted(series)
    starts = sorted({point[0] for points in series.values() for point in points})
    column = {start: position for position, start in enumerate(starts)}
    values = np.full((len(names), len(starts)), np.nan)
    ends: dict[str, dict[datetime, datetime]] = {}
    for row, name in enumerate(names):
        ends[name] = {}
        for start, end, value in series[name]:
            values[row, column[start]] = value
            ends[name][start] = end
    found: dict[str, dict[str, Any]] = {}
    for first, second in combinations(range(len(names)), 2):
        left, right = values[first], values[second]
        # Both at zero (a stopped machine) says nothing about which item was recorded.
        usable = np.flatnonzero(
            ~np.isnan(left) & ~np.isnan(right) & ((np.abs(left) > 1e-12) | (np.abs(right) > 1e-12))
        )
        if len(usable) < 10:
            continue
        a, b = left[usable], right[usable]
        equal = np.abs(a - b) <= 1e-6 * np.maximum(np.abs(a), np.abs(b))
        need = max(3.0, min_share * len(usable))
        if equal.sum() < need:
            continue
        inside = _longest_run(equal)
        outside = np.ones(len(equal), dtype=bool)
        outside[inside.start : inside.stop] = False
        # Equal throughout, or often equal by coincidence, is no change of recording.
        if len(inside) < need or outside.sum() < 3 or equal[outside].mean() > 0.1:
            continue
        copy = _copied_one((names[first], a), (names[second], b), inside, outside, declared)
        if copy is None:
            continue
        origin = names[second] if copy == names[first] else names[first]
        span = {
            "origin": origin,
            "from": starts[usable[inside.start]],
            "to": ends[copy][starts[usable[inside.stop - 1]]],
            "points": len(inside),
        }
        # Equal to several items at once, the copy names the one with a declared meaning.
        held = found.get(copy)
        if (
            held is None
            or held["points"] < span["points"]
            or (
                held["points"] == span["points"]
                and origin in declared
                and held["origin"] not in declared
            )
        ):
            found[copy] = span
    return found


def _longest_run(flags: np.ndarray) -> range:
    """Positions of the longest stretch of true flags."""
    edges = np.diff(np.concatenate(([0], flags.astype(np.int8), [0])))
    begins, stops = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    longest = int(np.argmax(stops - begins))
    return range(int(begins[longest]), int(stops[longest]))


def _copied_one(
    first: tuple[str, np.ndarray],
    second: tuple[str, np.ndarray],
    inside: range,
    outside: np.ndarray,
    declared: Collection[str],
) -> str | None:
    (first_name, first_values), (second_name, second_values) = first, second
    if (first_name in declared) != (second_name in declared):
        return second_name if first_name in declared else first_name

    def shift(values: np.ndarray) -> float:
        within = float(np.median(np.abs(values[inside.start : inside.stop])))
        beyond = float(np.median(np.abs(values[outside])))
        if within <= 0 or beyond <= 0:
            return float("inf") if within != beyond else 0.0
        return abs(float(np.log(beyond / within)))

    # The copy is the one whose own level differs once it is recorded correctly.
    moved = {first_name: shift(first_values), second_name: shift(second_values)}
    copy = max(moved, key=lambda name: moved[name])
    other = second_name if copy == first_name else first_name
    if moved[copy] < np.log(1.05) or moved[copy] - moved[other] < np.log(1.05):
        return None
    return copy


def record_changes(
    series: Mapping[str, Sequence[tuple[datetime, datetime, float]]],
    *,
    limit: int = 3,
    streams: Mapping[str, tuple[str, str | None] | tuple[str, str | None, str, str]] | None = None,
    priority: Mapping[str, int] | None = None,
    min_ratio: float | None = None,
    latest_at: datetime | None = None,
    per_period: int | None = None,
) -> dict[str, Any]:
    """Select distinct sustained, end-of-record and large changes across every signal.

    Each signal keeps its own runs: a succession of unrelated deviations across channels
    must not glue the entire record into one apparent event. Selection reasons describe
    observed changes, not equipment criticality or fault severity.

    Args:
        series: ``(start, end, value)`` points per signal.
        limit: Most changes to select.
        streams: Source and point (and channel and meaning) per signal, so that only changes
            of one stream can stand for each other.
        priority: Rank per signal, lower first. Each kind of change is taken from the
            best-ranked signals that have one, so a measured load change outranks a longer
            change in a derived item. Unranked signals come last.
        min_ratio: For levels read as multiples of their reference (vibration amplitude),
            keep only changes whose typical value is at least this multiple of the reference
            or at most its inverse.
        latest_at: Compare amplitude channels at the same observation and promote the strongest
            ongoing relative change. Previously selected intervals stay available for review.
        per_period: Instead of ``limit`` changes over the whole record, every period of change:
            changes that overlap in time form one period, and each period keeps at most this
            many, best-ranked and largest first. A signal changes again in a later period.

    Returns:
        Per-signal baseline states, the threshold, the selected intervals and their count.
    """
    worst = max(priority.values(), default=0) + 1 if priority else 0

    def rank(item: dict[str, Any]) -> int:
        return priority.get(item["channel"], worst) if priority else 0

    analyses = {name: find_departures({name: points}) for name, points in series.items() if points}
    if not analyses:
        raise LookupError("no stored values")
    candidates = [
        {**interval, "baseline": interval["baseline"]}
        for read in analyses.values()
        for interval in read["intervals"]
    ]
    # An isolated crossing remains available in the detailed explorer. A summary interval
    # with enough values must also have a representative shift outside its reference range.
    candidates = [
        item
        for item in candidates
        if (
            compared := interval_comparison(
                series[item["channel"]],
                (item["baseline"]["from"], item["baseline"]["to"]),
                (item["start"], item["end"]),
            )
        )
        is not None
        and compared["state"] != "within"
        and (
            min_ratio is None
            or (
                compared["reference"] > 0
                and not 1 / min_ratio < compared["current"] / compared["reference"] < min_ratio
            )
        )
    ]
    selected: list[dict[str, Any]] = []

    def distinct(item: dict[str, Any]) -> bool:
        for chosen in selected:
            if item["channel"] == chosen["channel"]:
                return False
            if streams is not None:
                own, other = streams[item["channel"]], streams[chosen["channel"]]
                if len(own) == len(other) == 4 and own == other:
                    return False  # One source/point/channel/meaning, including its other levels.
                if own[:2] != other[:2]:
                    continue
                # Related channels can describe the same event, even though their measured
                # meanings differ. Versions of the *same* channel remain separate records.
                if len(own) == len(other) == 4 and own[2] == other[2] and own[3] != other[3]:
                    continue
            intersection = max(
                0.0,
                (
                    min(item["end"], chosen["end"]) - max(item["start"], chosen["start"])
                ).total_seconds(),
            )
            union = (
                max(item["end"], chosen["end"]) - min(item["start"], chosen["start"])
            ).total_seconds()
            if union and intersection / union >= 0.6:
                return False
        return True

    if per_period is not None:
        return {
            "channels": [row for read in analyses.values() for row in read["channels"]],
            "current_axes": [],
            "threshold": THRESHOLD,
            "intervals": _periods(candidates, series, streams, rank, per_period),
            "interval_count": len(candidates),
            "baselines": {name: read["baseline"] for name, read in analyses.items()},
            "baseline": next(iter(analyses.values()))["baseline"]
            if all(
                read["baseline"] == next(iter(analyses.values()))["baseline"]
                for read in analyses.values()
            )
            else None,
        }

    def take(items: list[dict[str, Any]], reason: str) -> None:
        item = next((item for item in items if distinct(item)), None)
        if item is not None and len(selected) < limit:
            selected.append({**item, "reason": reason})

    sustained = sorted(
        candidates,
        key=lambda item: (
            rank(item),
            -(item["end"] - item["start"]).total_seconds(),
            -item["points"],
            -(item["distance"] or 0),
            item["channel"],
            item["start"],
        ),
    )
    take(sustained, "sustained")
    ends = {name: max(point[1] for point in points) for name, points in series.items() if points}
    spacing = {
        name: max(point[1] - point[0] for point in points)
        for name, points in series.items()
        if points
    }
    recent = sorted(
        [
            item
            for item in candidates
            if ends[item["channel"]] - item["end"] <= spacing[item["channel"]] * 1.5
        ],
        key=lambda item: (
            rank(item),
            -(item["end"] - item["start"]).total_seconds(),
            item["channel"],
        ),
    )
    take(recent, "record-end")
    take(
        sorted(
            [item for item in candidates if item["distance"] is not None],
            key=lambda item: (
                rank(item),
                -item["distance"],
                -item["points"],
                item["channel"],
                item["start"],
            ),
        ),
        "largest",
    )
    if len(selected) < limit:
        for item in sustained:
            take([item], "sustained")

    channels = [row for read in analyses.values() for row in read["channels"]]
    current_axes = []
    if latest_at is not None and min_ratio is not None:
        for row in channels:
            name, baseline = row["key"], row.get("median")
            at, _, latest = series[name][-1]
            if at != latest_at or baseline is None or baseline <= 0 or latest < 0:
                continue
            ratio = latest / baseline
            if math.isfinite(ratio):
                current_axes.append(
                    {"channel": name, "value": latest, "reference": baseline, "ratio": ratio}
                )
        # A doubling and a halving have the same distance from their reference on this scale.
        current_axes.sort(
            key=lambda row: (
                -abs(math.log(row["ratio"])) if row["ratio"] else -math.inf,
                row["channel"],
            )
        )
        for axis in current_axes:
            name, ratio = axis["channel"], axis["ratio"]
            direction = "up" if ratio >= min_ratio else "down" if ratio <= 1 / min_ratio else None
            if direction is None:
                continue
            choice = next(
                (
                    item
                    for item in candidates
                    if item["channel"] == name
                    and item["end"] == ends[name]
                    and item["direction"] == direction
                ),
                None,
            )
            if choice is None:
                continue
            prior = next(
                (
                    i
                    for i, item in enumerate(selected)
                    if (item["channel"], item["start"], item["end"])
                    == (name, choice["start"], choice["end"])
                ),
                None,
            )
            selected.insert(
                0, selected.pop(prior) if prior is not None else {**choice, "reason": "record-end"}
            )
            break
    return {
        "channels": channels,
        "current_axes": current_axes,
        "threshold": THRESHOLD,
        "intervals": selected,
        "interval_count": len(candidates),
        "baselines": {name: read["baseline"] for name, read in analyses.items()},
        "baseline": next(iter(analyses.values()))["baseline"]
        if all(
            read["baseline"] == next(iter(analyses.values()))["baseline"]
            for read in analyses.values()
        )
        else None,
    }


# 이보다 가까이 이어진 변화는 한 시기로 본다: 하루 안에 다시 나타난 변화는 같은 일의 이어짐이다.
_PERIOD_GAP = timedelta(days=1)


def _periods(
    candidates: list[dict[str, Any]],
    series: Mapping[str, Sequence[tuple[datetime, datetime, float]]],
    streams: Mapping[str, tuple[str, str | None] | tuple[str, str | None, str, str]] | None,
    rank: Callable[[dict[str, Any]], int],
    per_period: int,
) -> list[dict[str, Any]]:
    """Every period of change, each with its best-ranked and largest changes of different records.

    Changes less than ``_PERIOD_GAP`` apart form one period; each kept change carries its period.
    A record (its operating levels are one record) keeps one change per period. The result runs
    from the most telling change down, so the first one stands for the record on every screen:
    among signals of one rank, a change still going at the end of the record comes first.
    """

    def same(item: dict[str, Any], other: dict[str, Any]) -> bool:
        if item["channel"] == other["channel"]:
            return True
        if streams is None:
            return False
        own, theirs = streams[item["channel"]], streams[other["channel"]]
        return len(own) == len(theirs) == 4 and own == theirs

    ends = {name: max(point[1] for point in points) for name, points in series.items() if points}
    spacing = {
        name: max(point[1] - point[0] for point in points)
        for name, points in series.items()
        if points
    }

    def at_end(item: dict[str, Any]) -> bool:
        return bool(ends[item["channel"]] - item["end"] <= spacing[item["channel"]] * 1.5)

    # 고르는 순서: 신호 순위, 기록 끝까지 이어지는 변화, 오래 이어진 변화, 벗어난 정도.
    # 지금도 이어지는 변화가 같은 순위의 지난 변화보다 앞서야
    # 관제 카드와 설비 화면이 같은 변화로 시작한다.
    order = sorted(
        candidates,
        key=lambda item: (
            rank(item),
            not at_end(item),
            -(item["end"] - item["start"]).total_seconds(),
            -item["points"],
            -(item["distance"] or 0),
            item["channel"],
            item["start"],
        ),
    )
    position = {id(item): index for index, item in enumerate(order)}
    periods: list[list[dict[str, Any]]] = []
    end: datetime | None = None
    for item in sorted(candidates, key=lambda item: (item["start"], item["end"])):
        if periods and end is not None and item["start"] - end < _PERIOD_GAP:
            periods[-1].append(item)
            end = max(end, item["end"])
        else:
            periods.append([item])
            end = item["end"]
    selected: list[tuple[int, dict[str, Any]]] = []
    for period in periods:
        span = {
            "from": min(item["start"] for item in period),
            "to": max(item["end"] for item in period),
        }
        kept: list[dict[str, Any]] = []
        for item in sorted(period, key=lambda item: position[id(item)]):
            if len(kept) < per_period and not any(same(item, other) for other in kept):
                kept.append(item)
        for item in kept:
            reason = "record-end" if at_end(item) else "sustained"
            selected.append((position[id(item)], {**item, "reason": reason, "period": span}))
    return [item for _, item in sorted(selected, key=lambda pair: pair[0])]


def interval_comparison(
    points: Sequence[tuple[datetime, datetime, float]],
    reference: tuple[datetime, datetime],
    interval: tuple[datetime, datetime],
) -> dict[str, Any] | None:
    """Compare the typical bucket mean in a change's period with its reference period."""
    before = np.asarray(
        [value for start, _, value in points if reference[0] <= start < reference[1]], dtype=float
    )
    after = np.asarray(
        [value for start, _, value in points if interval[0] <= start < interval[1]], dtype=float
    )
    if len(before) < 5 or len(after) < 3:
        return None
    median, current = float(np.median(before)), float(np.median(after))
    spread = robust_spread(before)
    if spread <= 0:
        delta = current - median
        return {
            "reference": median,
            "current": current,
            "state": "higher"
            if delta > 1e-9 * max(1, abs(median))
            else "lower"
            if delta < -1e-9 * max(1, abs(median))
            else "within",
            "distance": abs(delta),
            "kind": "level-change",
        }
    distance = (current - median) / spread
    return {
        "reference": median,
        "current": current,
        "state": "higher"
        if distance >= THRESHOLD
        else "lower"
        if distance <= -THRESHOLD
        else "within",
        "distance": abs(distance),
    }


def latest_departure(found: Mapping[str, Any]) -> dict[str, Any] | None:
    """The departure the record ends in, if its last values are still outside the baseline.

    A record that left its baseline and came back needs no look now; one whose latest value is
    still far away does. Returns the signal furthest away at the end, how far, and since when.
    """
    score = found["score"]
    changed = next((row for row in found["channels"] if row.get("ended_changed")), None)
    level_change = None
    if changed is not None:
        last = max(
            (item for item in found["intervals"] if item["channel"] == changed["key"]),
            key=lambda item: item["end"],
        )
        level_change = {
            "channel": changed["key"],
            "distance": None,
            "since": last["start"],
            "direction": last["direction"],
            "kind": "level-change",
        }
    if not score:
        return level_change
    at, distance, channel = score[-1]
    if distance < found["threshold"]:
        return level_change
    holding = next(
        (item for item in found["intervals"] if item["start"] <= at <= item["end"]), None
    )
    return {
        "channel": channel,
        "distance": float(distance),
        "since": holding["start"] if holding else at,
        "direction": holding["direction"] if holding else None,
    }
