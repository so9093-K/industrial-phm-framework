"""Days on which equipment ran differently from its first days.

A change of load is not a change of condition, so signals are judged level by level. How long
the equipment spent at each level is a fact of its own, though: a compressor that stopped
running loaded for a week ran differently even when every value at every level stayed usual.
Each day's share of observations per level is set against the range those shares took over the
days of the reference period; days outside it that follow one another form one change.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo

# 평일과 주말이 다른 설비는 한 주가 들어 있어야 기준 날들이 그 차이를 품는다.
MINIMUM_REFERENCE_DAYS = 7
# 하루만 다른 날(정지나 짧은 정비)은 그래프로 보이면 충분하다. 이어진 날만 특이사항으로 든다.
MINIMUM_CHANGED_DAYS = 2
# 측정이 기준 날들의 하루 측정 수 중앙값의 이 몫에 못 미치는 날은 판단하지 않는다.
_MINIMUM_DAY_COVERAGE = 0.5
# 기준 날들의 범위에서 이만큼(하루 1시간 남짓)은 같은 범위로 본다. 날의 경계에 걸친 시간 칸이 이웃한
# 날의 운전을 조금 섞는다.
_MARGIN = 0.05


@dataclass(frozen=True, slots=True)
class OperationChange:
    """A run of days whose level shares left the range of the reference days."""

    start: datetime
    end: datetime
    days: int


def operation_changes(
    counts: Callable[[datetime, datetime], Sequence[float]],
    start: datetime,
    end: datetime,
    reference_end: datetime,
    zone: tzinfo,
) -> list[OperationChange]:
    """Runs of days that spent their time across levels unlike any reference day.

    Args:
        counts: Observations per band (stopped first) between two times.
        start: Start of the record.
        end: End of the record, exclusive.
        reference_end: End of the reference period, which starts with the record.
        zone: The time zone whose calendar days are compared.

    Returns:
        The changes in time order, each starting no earlier than ``reference_end``.
    """
    days: list[tuple[datetime, datetime, list[float], float]] = []
    day = datetime.combine(start.astimezone(zone).date(), time(), tzinfo=zone)
    while day < end:
        following = datetime.combine((day + timedelta(days=1)).date(), time(), tzinfo=zone)
        totals = list(counts(max(day, start), min(following, end)))
        whole = sum(totals)
        shares = [count / whole for count in totals] if whole else []
        days.append((day, following, shares, whole))
        day = following
    reference = [row for row in days if row[1] <= reference_end and row[3] > 0]
    if len(reference) < MINIMUM_REFERENCE_DAYS:
        return []
    usual = sorted(row[3] for row in reference)[len(reference) // 2]
    bands = len(reference[0][2])
    low = [min(row[2][band] for row in reference) for band in range(bands)]
    high = [max(row[2][band] for row in reference) for band in range(bands)]

    def unlike(shares: list[float]) -> bool:
        return any(
            share < low[band] - _MARGIN or share > high[band] + _MARGIN
            for band, share in enumerate(shares)
        )

    changes: list[OperationChange] = []
    run: list[tuple[datetime, datetime]] = []
    for since, until, shares, whole in days:
        if until <= reference_end:
            continue
        judged = whole >= usual * _MINIMUM_DAY_COVERAGE and len(shares) == bands
        if judged and unlike(shares):
            run.append((since, until))
            continue
        changes += _closed(run, reference_end, end)
        run = []
    changes += _closed(run, reference_end, end)
    return changes


def _closed(
    run: list[tuple[datetime, datetime]], reference_end: datetime, end: datetime
) -> list[OperationChange]:
    if len(run) < MINIMUM_CHANGED_DAYS:
        return []
    # 하루의 경계는 지역 시각으로 나누었지만, 기록의 다른 시각처럼 UTC로 돌려준다.
    since, until = max(run[0][0], reference_end), min(run[-1][1], end)
    return [OperationChange(since.astimezone(UTC), until.astimezone(UTC), len(run))]
