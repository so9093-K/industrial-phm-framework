"""Bounded concrete reads for Operations history and live-signal surfaces."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from industrial_phm.application.measurement_history import (
    HistoryAssetSummary,
    MeasurementHistoryPoint,
    MultiSignalMeasurementHistoryAggregation,
)
from industrial_phm.history import (
    DuckLakeAssetHistory,
    DuckLakeRuntimeUnavailableError,
)


class OperationsReadError(RuntimeError):
    """Expected operator-facing failure while reading local Operations evidence."""


def _history_read[T](factory: Callable[[], T]) -> T:
    try:
        return factory()
    except (DuckLakeRuntimeUnavailableError, OSError, TimeoutError, ValueError) as error:
        detail = str(error).strip() or type(error).__name__
        raise OperationsReadError(detail) from error


def list_operations_history_assets(
    history: DuckLakeAssetHistory,
) -> tuple[HistoryAssetSummary, ...]:
    return _history_read(history.list_history_assets)


def list_operations_history_channels(
    history: DuckLakeAssetHistory,
    asset_id: str,
) -> tuple[str, ...]:
    return _history_read(lambda: history.list_history_channels(asset_id))


def query_operations_history_extent(
    history: DuckLakeAssetHistory,
    asset_id: str,
    *,
    channel_ids: Sequence[str],
    snapshot_id: int | None = None,
) -> tuple[datetime, datetime] | None:
    return _history_read(
        lambda: history.history_channel_extent(asset_id, channel_ids, snapshot_id=snapshot_id)
    )


def query_operations_latest_measurements(
    history: DuckLakeAssetHistory,
    asset_id: str,
    *,
    channel_id: str,
    snapshot_id: int | None = None,
) -> tuple[MeasurementHistoryPoint, ...]:
    return _history_read(
        lambda: history.query_latest_measurements(
            asset_id, channel_id=channel_id, snapshot_id=snapshot_id
        )
    )


def query_operations_latest_asset_measurements(
    history: DuckLakeAssetHistory,
    asset_id: str,
    *,
    limit: int = 1000,
) -> tuple[MeasurementHistoryPoint, ...]:
    return _history_read(lambda: history.query_latest_asset_measurements(asset_id, limit=limit))


def query_operations_multi_signal_measurement_aggregation(
    history: DuckLakeAssetHistory,
    asset_id: str,
    *,
    channel_ids: Sequence[str],
    start_at: datetime,
    end_at: datetime,
    bucket_count: int,
    source_id: str | None = None,
    point_id: str | None = None,
    snapshot_id: int | None = None,
) -> MultiSignalMeasurementHistoryAggregation:
    return _history_read(
        lambda: history.query_multi_signal_measurement_aggregation(
            asset_id,
            channel_ids=channel_ids,
            start_at=start_at,
            end_at=end_at,
            bucket_count=bucket_count,
            source_id=source_id,
            measurement_point_id=point_id,
            snapshot_id=snapshot_id,
        )
    )
