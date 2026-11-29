"""Days a source ran unlike its first days are a finding of their own."""

from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from industrial_phm.application.backfill import FileBackfillEvent
from industrial_phm.history import DuckLakeAssetHistory, DuckLakeAssetHistoryConfig
from industrial_phm.runtime.operations_web_change_context import screen_view, selected_change
from industrial_phm.runtime.operations_web_explore import record_findings
from tests.support.phm import phm_workspace

KST = ZoneInfo("Asia/Seoul")
START = datetime(2026, 9, 1, tzinfo=KST)


def test_a_week_without_the_loaded_level_is_one_finding_of_the_current(tmp_path: Path) -> None:
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    events = []
    for hour in range(30 * 24):
        day = hour // 24
        if 12 <= day < 18:
            # 부하를 싣지 않은 엿새: 60 A 운전 없이 30 A와 10 A만 오간다.
            value = 10.0 if hour % 2 else 30.0
        else:
            # 처음 날들과 그 뒤: 사흘에 하루는 종일 60 A, 나머지 날은 14시간 60 A·10시간 30 A.
            value = 60.0 if hour % 24 < (24 if day % 3 == 0 else 14) else 30.0
        events.append(
            FileBackfillEvent(
                raw_evidence_id=f"file:meter:{'a' * 64}:current-{hour}",
                source_id="meter",
                asset_id="compressor",
                channel_id="current",
                source_file="meter.csv",
                source_sha256="a" * 64,
                source_size_bytes=10,
                sample_index=hour,
                event_at=START + timedelta(hours=hour),
                value=value + hour % 5 * 0.1,
                source_metadata_json='{"binding":{"definition":{"unit":"A"}}}',
            )
        )
    history.append_file_batch(tuple(events), batch_id="month")

    found = record_findings(workspace, "compressor")
    changes = [row for row in found["intervals"] if row["kind"] == "operation"]
    assert len(changes) == 1
    change = changes[0]
    first = datetime.fromisoformat(change["start"]).astimezone(KST).date()
    last = (datetime.fromisoformat(change["end"]) - timedelta(seconds=1)).astimezone(KST).date()
    # 처음 30%(9일)의 날들과 같은 범위의 날은 들지 않고, 엿새만 한 변화가 된다.
    assert (first, last, change["days"]) == (date(2026, 9, 13), date(2026, 9, 18), 6)
    shares = change["operation"]
    # 날의 경계에 걸친 시간 칸만큼(1% 미만) 섞일 뿐 60 A 운전은 없다.
    assert shares["interval"][-1] < 0.01 and shares["baseline"][-1] > 0.5
    assert change["direction"] == "down" and change["typical_value"] < change["reference_value"]
    assert change["review_key"]

    # AI에는 값이 아니라 운전 방식이 달라졌다는 것과 수준별 비율을, 화면처럼 날짜로 준다.
    context = selected_change(workspace, "compressor", change["review_key"], {})
    screen = screen_view(workspace, context)
    card = screen["특이사항"]
    assert card["언제"] == "9월 13일(일)부터 9월 18일(금)까지 6일"
    assert "운전 수준별 측정 비율" in card["무엇이 달라졌나"]
    levels = screen["운전 수준별 측정 비율 (초기 → 특이사항 구간)"]
    # 가장 높은 수준(60 A 무렵)이 72%에서 1%로: 날의 경계에 걸친 칸만 남는다.
    assert list(levels.values())[-1] == "72% → 1%"
