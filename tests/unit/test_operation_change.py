from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from industrial_phm.application.operation_change import operation_changes

KST = ZoneInfo("Asia/Seoul")
# 공기압축기 1306의 하루 측정 비율(정지, 약 11 A, 31 A, 62 A, %): 9/16부터 10/22까지.
DAYS = [
    *[(0, 0, 0, 100)] * 5,
    (0, 4, 56, 40),
    (0, 8, 47, 45),
    (0, 6, 41, 53),
    (0, 2, 41, 57),
    (0, 2, 38, 60),
    (0, 11, 42, 47),
    (0, 24, 51, 25),
    (0, 19, 39, 42),
    (0, 11, 63, 26),
    (0, 47, 29, 24),
    (0, 60, 40, 0),
    (0, 41, 59, 0),
    (0, 5, 68, 27),
    (0, 30, 70, 0),
    (0, 14, 86, 0),
    (0, 0, 100, 0),
    (0, 0, 59, 41),
    (0, 0, 6, 94),
    *[(0, 0, 0, 100)] * 3,
    (0, 3, 17, 80),
    (0, 7, 48, 45),
    (0, 1, 20, 79),
    (0, 0, 15, 85),
    (0, 0, 22, 78),
    *[(0, 0, 0, 100)] * 5,
    (0, 4, 32, 64),
]
START = datetime(2020, 9, 16, tzinfo=KST)


def counter(days: list[tuple[int, ...]]):
    def counts(since: datetime, until: datetime) -> list[float]:
        totals = [0.0] * 4
        day = since
        while day < until:
            index = (day.astimezone(KST).date() - START.date()).days
            following = min(
                until,
                datetime.combine(
                    day.astimezone(KST).date() + timedelta(days=1), datetime.min.time(), tzinfo=KST
                ),
            )
            if 0 <= index < len(days):
                covered = (following - day).total_seconds() / 86400
                for band, share in enumerate(days[index]):
                    totals[band] += share * 14.4 * covered
            day = following
        return totals

    return counts


def test_a_week_without_loaded_running_is_one_change_after_the_reference_days() -> None:
    end = START + timedelta(days=len(DAYS))
    reference_end = datetime(2020, 9, 26, 17, 23, tzinfo=UTC)  # 9/27 02:23 KST, 기록 처음 30%의 끝
    changes = operation_changes(counter(DAYS), START, end, reference_end, KST)
    # 9/27부터 11 A 비율이 기준 날들(최대 11%)보다 높고, 10/6까지 62 A 비율이 낮거나 31 A가 높다.
    # 10/7(31 A 59%)과 10/12~16에 다시 31 A와 62 A를 오가는 날은 기준 날들(9/21~26)과 같은 범위다.
    assert [
        (change.start, change.end.astimezone(KST).date(), change.days) for change in changes
    ] == [(reference_end, datetime(2020, 10, 7).date(), 10)]


def test_too_few_reference_days_or_a_single_unlike_day_is_no_change() -> None:
    short = START + timedelta(days=8)
    assert operation_changes(counter(DAYS), START, short, START + timedelta(days=3), KST) == []
    one_off = [*[(0, 0, 0, 100)] * 10, (0, 0, 100, 0), *[(0, 0, 0, 100)] * 5]
    end = START + timedelta(days=len(one_off))
    assert operation_changes(counter(one_off), START, end, START + timedelta(days=8), KST) == []
