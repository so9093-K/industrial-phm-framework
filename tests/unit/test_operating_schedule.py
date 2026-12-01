from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from industrial_phm.application.operating_schedule import usual_stops

SEOUL = ZoneInfo("Asia/Seoul")
# 2020년 11월 2일은 월요일이다.
MONDAY = datetime(2020, 11, 2, tzinfo=SEOUL)


def record(stopped: Callable[[datetime], bool]) -> Callable[[datetime, datetime], float | None]:
    return lambda since, _until: 1.0 if stopped(since) else 0.0


def test_a_weekend_stop_seen_every_week_reads_as_the_hours_it_spans() -> None:
    # 공기압축기 1337처럼 토요일 새벽에 잠시, 토요일 16시부터 일요일 17시까지 멈춘다.
    def stopped(at: datetime) -> bool:
        hour = at.weekday() * 24 + at.hour
        return 5 * 24 + 1 <= hour < 5 * 24 + 6 or 5 * 24 + 16 <= hour < 6 * 24 + 17

    found = usual_stops(record(stopped), MONDAY, MONDAY + timedelta(weeks=5), SEOUL)
    assert found is not None
    assert found.text() == "매주 토요일 1시~6시, 토요일 16시 ~ 일요일 17시"
    assert found.short() == "매주 토 1시~6시, 토 16시~일 17시"
    assert found.weeks == 5


def test_a_stop_seen_in_one_week_out_of_four_is_not_usual() -> None:
    def stopped(at: datetime) -> bool:
        return at < MONDAY + timedelta(weeks=1) and at.weekday() == 2

    assert usual_stops(record(stopped), MONDAY, MONDAY + timedelta(weeks=4), SEOUL) is None


def test_two_weeks_are_too_few_to_say_every_week() -> None:
    def stopped(at: datetime) -> bool:
        return at.weekday() == 6

    assert usual_stops(record(stopped), MONDAY, MONDAY + timedelta(weeks=2), SEOUL) is None
    found = usual_stops(record(stopped), MONDAY, MONDAY + timedelta(weeks=3), SEOUL)
    assert found is not None and found.text() == "매주 일요일 하루"


def test_the_same_night_stop_every_day_reads_as_daily() -> None:
    # 밤 22시부터 아침 6시까지 날마다 멈춘다. 일요일 밤은 월요일 아침으로 이어진다.
    def stopped(at: datetime) -> bool:
        return at.hour >= 22 or at.hour < 6

    found = usual_stops(record(stopped), MONDAY, MONDAY + timedelta(weeks=4), SEOUL)
    assert found is not None and found.text() == "매일 22시~6시"


def test_equipment_stopped_all_along_says_so_and_unobserved_hours_count_for_nothing() -> None:
    found = usual_stops(lambda *_: 1.0, MONDAY, MONDAY + timedelta(weeks=3), SEOUL)
    assert found is not None and found.always and found.text() == "기록 내내 멈춰 있음"
    assert usual_stops(lambda *_: None, MONDAY, MONDAY + timedelta(weeks=3), SEOUL) is None
