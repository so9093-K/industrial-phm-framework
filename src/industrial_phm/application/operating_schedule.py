"""The hours of the week equipment usually stands still.

A stop is read against the equipment's own week: a compressor that stops every Saturday
afternoon until Sunday afternoon stopped as usual on those days, and a reader who knows that
reads its 0 A at once (공기압축기 1337). An hour of the week counts as a usual stop when the
equipment was stopped in it on most of the weeks the record holds.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

# 같은 요일·시각이 이만큼 나와야 '매주'라고 말한다. 두 주는 우연히 겹칠 수 있다.
MINIMUM_WEEKS = 3
# 나온 주 가운데 이 몫 이상 멈춰 있었으면 평소 멈추는 시각이다.
USUAL_SHARE = 0.75
# 한 시간 가운데 이 몫 이상 멈춰 있었으면 그 시간은 멈춘 시간이다.
STOPPED_MAJORITY = 0.5

_WEEK = 7 * 24
_DAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
_SHORT = ("월", "화", "수", "목", "금", "토", "일")
# 한 줄에 다 적지 못하면 긴 것부터 이만큼만 적는다.
_MOST_SPANS = 3


@dataclass(frozen=True, slots=True)
class UsualStops:
    """Spans of the week, as hours from Monday 0:00, in which the equipment usually stopped."""

    spans: tuple[tuple[int, int], ...]
    weeks: int

    @property
    def always(self) -> bool:
        """Whether every hour of the week is a usual stop."""
        return self.spans == ((0, _WEEK),)

    def text(self) -> str:
        """The spans in words, e.g. "매주 토요일 16시 ~ 일요일 17시"."""
        return _words(self, _DAYS, " ~ ")

    def short(self) -> str:
        """The spans in few words for a chart legend, e.g. "매주 토 16시~일 17시"."""
        return _words(self, _SHORT, "~")


def usual_stops(
    stopped_share: Callable[[datetime, datetime], float | None],
    start: datetime,
    end: datetime,
    zone: tzinfo,
) -> UsualStops | None:
    """The hours of the week the equipment was stopped on most weeks of its record.

    Args:
        stopped_share: Share of the observations taken while stopped between two times, or
            None when nothing was observed.
        start: Start of the record.
        end: End of the record, exclusive.
        zone: The time zone whose clock the hours are read on.

    Returns:
        The usual stops, or None when no hour of the week was a usual stop.
    """
    local = start.astimezone(zone)
    hour = datetime.combine(local.date(), time(local.hour), tzinfo=zone)
    if hour < start:
        hour += timedelta(hours=1)
    seen = [0] * _WEEK
    stopped = [0] * _WEEK
    while hour + timedelta(hours=1) <= end:
        share = stopped_share(hour, hour + timedelta(hours=1))
        if share is not None:
            slot = hour.weekday() * 24 + hour.hour
            seen[slot] += 1
            stopped[slot] += share >= STOPPED_MAJORITY
        hour += timedelta(hours=1)
    usual = [
        seen[slot] >= MINIMUM_WEEKS and stopped[slot] >= USUAL_SHARE * seen[slot]
        for slot in range(_WEEK)
    ]
    if not any(usual):
        return None
    weeks = min(seen[slot] for slot in range(_WEEK) if usual[slot])
    if all(usual):
        return UsualStops(((0, _WEEK),), weeks)
    # 한 주는 고리다: 일요일 밤에서 월요일 아침으로 이어지는 정지는 한 구간이다.
    first = usual.index(False)
    spans: list[tuple[int, int]] = []
    begin: int | None = None
    for offset in range(1, _WEEK + 1):
        slot = (first + offset) % _WEEK
        if usual[slot] and begin is None:
            begin = first + offset
        elif not usual[slot] and begin is not None:
            spans.append((begin % _WEEK, begin % _WEEK + (first + offset - begin)))
            begin = None
    return UsualStops(tuple(sorted(spans)), weeks)


def _words(stops: UsualStops, days: tuple[str, ...], dash: str) -> str:
    if stops.always:
        return "기록 내내 멈춰 있음"
    daily = _daily(stops.spans)
    if daily is not None:
        return "매일 " + _hours(*daily)
    spans = sorted(stops.spans, key=lambda span: span[0] - span[1])[:_MOST_SPANS]
    parts = [_span(begin, end, days, dash) for begin, end in sorted(spans)]
    return "매주 " + ", ".join(parts) + (" 등" if len(stops.spans) > _MOST_SPANS else "")


def _daily(spans: tuple[tuple[int, int], ...]) -> tuple[int, int] | None:
    """The hours of the day when every day of the week stops at the same hours."""
    if len(spans) != 7:
        return None
    hours = {(begin % 24, end - begin) for begin, end in spans}
    if len(hours) != 1:
        return None
    begin, length = hours.pop()
    return begin, (begin + length) % 24


def _hours(begin: int, end: int) -> str:
    # 하루 안의 시각 범위는 붙여 쓴다. 날을 넘는 구간만 dash로 잇는다.
    return f"{begin}시~{end}시"


def _span(begin: int, end: int, days: tuple[str, ...], dash: str) -> str:
    first, last = divmod(begin, 24), divmod(end, 24)
    if first[1] == 0 and last[1] == 0:
        # 하루 단위로 멈춘 날들이다.
        if last[0] - first[0] == 1:
            return f"{days[first[0] % 7]} 하루"
        return f"{days[first[0] % 7]}{dash}{days[(last[0] - 1) % 7]}"
    if first[0] == last[0] or (last[1] == 0 and last[0] == first[0] + 1):
        # 같은 날 안이다(끝이 다음 날 0시면 그날 24시까지).
        return f"{days[first[0] % 7]} {_hours(first[1], last[1] or 24)}"
    return f"{days[first[0] % 7]} {first[1]}시{dash}{days[last[0] % 7]} {last[1]}시"
