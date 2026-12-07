import inspect
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from industrial_phm.application.asset_history import (
    HistoricalEventTimeBasis,
    HistoricalMeasurement,
    HistoryIngestionMode,
)
from industrial_phm.application.measurement_history import (
    MeasurementHistoryPoint,
    MultiSignalMeasurementHistoryAggregation,
)
from industrial_phm.application.source_registration import (
    SourceType,
)
from industrial_phm.history import DuckLakeAssetHistory
from industrial_phm.runtime import operations_live

NOW = datetime(2026, 10, 4, 9, 30, tzinfo=UTC)
REPLAY_EVENT = datetime(2021, 7, 1, 1, 2, 3, tzinfo=UTC)


def _point(
    *,
    source_id: str,
    source_type: SourceType,
    event_at: datetime,
    value: float,
    ingestion_mode: HistoryIngestionMode,
) -> MeasurementHistoryPoint:
    return MeasurementHistoryPoint(
        HistoricalMeasurement(
            raw_evidence_id=f"raw-{source_id}",
            source_id=source_id,
            source_type=source_type,
            asset_id="boiler-01",
            measurement_point_id="panel-main",
            channel_id="current-r",
            event_time_basis=HistoricalEventTimeBasis.SOURCE_TIMESTAMP,
            event_at=event_at,
            value=value,
            status_good=True,
            ingestion_mode=ingestion_mode,
        ),
        conflicting_duplicate=False,
    )


def _keywords(method: Callable[..., object]) -> set[str]:
    return {
        name
        for name, parameter in inspect.signature(method).parameters.items()
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY
    }


def _takes_what_history_takes(fake: type, *names: str) -> None:
    """A fake history takes the real method's keywords, so a new argument fails here first."""
    for name in names:
        assert _keywords(getattr(fake, name)) == _keywords(getattr(DuckLakeAssetHistory, name)), (
            name
        )


def test_history_read_boundary_wraps_expected_storage_failure_only() -> None:
    class _ExpectedFailureHistory:
        def list_history_channels(self, _asset_id):
            raise OSError("catalog unavailable")

    with pytest.raises(operations_live.OperationsReadError, match="catalog unavailable"):
        operations_live.list_operations_history_channels(
            _ExpectedFailureHistory(),
            "boiler-01",
        )

    class _ProgrammerFailureHistory:
        def list_history_channels(self, _asset_id):
            raise AssertionError("history invariant broken")

    with pytest.raises(AssertionError, match="history invariant broken"):
        operations_live.list_operations_history_channels(
            _ProgrammerFailureHistory(),
            "boiler-01",
        )


def test_multi_signal_latest_read_uses_one_bounded_asset_query() -> None:
    point = _point(
        source_id="live-opcua",
        source_type=SourceType.OPCUA,
        event_at=REPLAY_EVENT,
        value=18.2,
        ingestion_mode=HistoryIngestionMode.REPLAY,
    )
    calls: list[tuple[str, int]] = []

    class _History:
        def query_latest_asset_measurements(self, asset_id, *, limit):
            calls.append((asset_id, limit))
            return (point,)

    result = operations_live.query_operations_latest_asset_measurements(
        _History(),
        "boiler-01",
        limit=32,
    )

    assert result == (point,)
    assert calls == [("boiler-01", 32)]


def test_multi_signal_trend_wrapper_uses_one_aggregation_query() -> None:
    expected = MultiSignalMeasurementHistoryAggregation(
        start_at=NOW - timedelta(hours=1),
        end_at=NOW,
        bucket_seconds=30.0,
        snapshot_id=7,
        buckets=(),
    )
    calls: list[dict[str, object]] = []

    class _History:
        def query_multi_signal_measurement_aggregation(
            self,
            asset_id,
            *,
            channel_ids,
            start_at,
            end_at,
            bucket_count=120,
            source_id=None,
            measurement_point_id=None,
            interpretation_json=None,
            snapshot_id=None,
        ):
            calls.append(
                {
                    "asset_id": asset_id,
                    "channel_ids": tuple(channel_ids),
                    "start_at": start_at,
                    "end_at": end_at,
                    "bucket_count": bucket_count,
                    "source_id": source_id,
                    "measurement_point_id": measurement_point_id,
                    "interpretation_json": interpretation_json,
                    "snapshot_id": snapshot_id,
                }
            )
            return expected

    _takes_what_history_takes(_History, "query_multi_signal_measurement_aggregation")
    result = operations_live.query_operations_multi_signal_measurement_aggregation(
        _History(),
        "boiler-01",
        channel_ids=("current-r", "temperature"),
        start_at=NOW - timedelta(hours=1),
        end_at=NOW,
        bucket_count=120,
        source_id="live-opcua",
        point_id="panel-main",
        snapshot_id=7,
    )

    assert result == expected
    # 출처·측정 위치·저장 시점이 그대로 한 번의 조회로 넘어간다.
    assert calls == [
        {
            "asset_id": "boiler-01",
            "channel_ids": ("current-r", "temperature"),
            "start_at": NOW - timedelta(hours=1),
            "end_at": NOW,
            "bucket_count": 120,
            "source_id": "live-opcua",
            "measurement_point_id": "panel-main",
            "interpretation_json": None,
            "snapshot_id": 7,
        }
    ]
