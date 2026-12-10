"""Read-only signal exploration routes: what can be explored, and two-period profiles."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from itertools import pairwise
from typing import Any
from urllib.parse import parse_qs

from industrial_phm.application.acquisition_snapshot import (
    AcquisitionSnapshotError,
    SqliteAcquisitionSnapshotRepository,
)
from industrial_phm.application.asset_display import resolve_channel_labels
from industrial_phm.application.exploratory_anomaly import (
    BASELINES,
    copied_spans,
    declared_running_total,
    find_departures,
    interval_comparison,
    latest_departure,
    record_changes,
)
from industrial_phm.application.measurement_history import HistoryAssetSummary
from industrial_phm.application.operation_change import operation_changes
from industrial_phm.application.phm_analysis import PhmAnalysisError, SqlitePhmAnalysisStore
from industrial_phm.application.phm_signal_comparison import feature_unit, stream_amplitude_unit
from industrial_phm.application.signal_exploration import (
    MAX_SERIES,
    acquisition_binding,
    acquisition_relation,
    acquisition_series,
    acquisition_source,
    acquisition_spectrum,
    acquisition_waterfall,
    display_unit,
    history_relation,
    history_series,
    interpretation_property,
    interpretation_scope,
    is_current_in_amperes,
    property_rank,
    signal_rank,
)
from industrial_phm.application.source_registry import JsonSourceRepository
from industrial_phm.history import DuckLakeAssetHistory
from industrial_phm.history.ducklake import (
    DuckLakeAssetHistoryConfig,
    MeasurementAggregationLimitError,
)
from industrial_phm.models.package import SUPPORTED_TASKS
from industrial_phm.runtime.operations_live import OperationsReadError
from industrial_phm.runtime.operations_web_operation import (
    OPERATION_ZONE,
    LevelSeries,
    StreamOperation,
    comparison_operation,
    level_series,
    operation_body,
    source_levels,
    stream_operation,
)
from industrial_phm.runtime.operations_workspace import OperationsWorkspace
from industrial_phm.runtime.public_datasets import asset_nameplate

EXPLORE_READ_ROUTES = frozenset(
    {
        "/api/v1/explore/sources",
        "/api/v1/explore/profile",
        "/api/v1/explore/relation",
        "/api/v1/explore/spectrum",
        "/api/v1/explore/anomaly",
        "/api/v1/explore/attention",
        "/api/v1/explore/findings",
        "/api/v1/explore/vibration",
        "/api/v1/explore/waterfall",
        "/api/v1/explore/overview",
    }
)
# The buckets a stored record is read in for baseline departures. 관측 현황's check and the
# 기준 구간 이탈 screen use the same, so both name the same distance and the same start.
_DEPARTURE_BUCKETS = 1000
# Assets checked for a record that ends away from its baseline. A result is reused while the
# asset's record is unchanged, and for a short while when it keeps growing (a live source),
# so screens that ask often do not recompute it on every read.
MAX_ATTENTION_ASSETS = 50
_ATTENTION_CHANNELS = 6
_ATTENTION_REUSE_SECONDS = 30.0
# What a record held: all stored signals, read in the same buckets as the departure screen.
# Show distinct sustained, end-of-record and large changes, with simultaneous comparisons.
# 변화 시기마다 보이는 변화 수. 시기는 모두 보이고, 한 시기 안에서는 대표 신호만 고른다.
_CHANGES_PER_PERIOD = 3
# 운전 방식은 화면의 날짜(한국 시간)로 하루씩 견준다.
_OPERATION_DAYS = OPERATION_ZONE
_findings_cache: dict[
    tuple[str, str, datetime | None, tuple[str, ...] | None],
    tuple[HistoryAssetSummary, dict[str, Any]],
] = {}
_findings_locks: dict[tuple[str, str], threading.Lock] = {}
_findings_guard = threading.Lock()
# (root, asset) → (record end, record count, computed at, result)
# (record end judged, measurement count, monotonic time, result) per workspace and asset.
_attention_cache: dict[tuple[str, str], tuple[datetime, int, float, dict[str, Any] | None]] = {}
_MAX_ID_LENGTH = 512


def _query(raw: str) -> dict[str, list[str]]:
    parsed = parse_qs(raw, keep_blank_values=True, strict_parsing=False)
    if any(
        len(values) != 1 for name, values in parsed.items() if name not in {"series", "channel_id"}
    ):
        raise ValueError("repeated query parameter")
    return parsed


def _one(query: dict[str, list[str]], name: str) -> str:
    value = (query.get(name) or [""])[0]
    if not value or len(value) > _MAX_ID_LENGTH or any(ord(c) < 32 for c in value):
        raise ValueError(f"invalid {name}")
    return value


def _channels(query: dict[str, list[str]]) -> tuple[str, ...]:
    values = query.get("channel_id") or []
    if (
        not values
        or len(values) > 64
        or any(
            not value or len(value) > _MAX_ID_LENGTH or any(ord(c) < 32 for c in value)
            for value in values
        )
    ):
        raise ValueError("invalid channel_id")
    return tuple(sorted(set(values)))


def _snapshot(query: dict[str, list[str]], history: DuckLakeAssetHistory) -> int:
    value = (query.get("snapshot") or ["latest"])[0]
    if value == "latest":
        return history.current_snapshot_id()
    if not value.isascii() or not value.isdigit():
        raise ValueError("invalid snapshot")
    return int(value)


def _instant(query: dict[str, list[str]], name: str) -> datetime:
    value = datetime.fromisoformat(_one(query, name).replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError(f"{name} must carry a time zone")
    return value


def _history(workspace: OperationsWorkspace) -> DuckLakeAssetHistory | None:
    if not workspace.history_catalog_path.is_file():
        return None
    return DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )


def handle_explore_read(
    workspace: OperationsWorkspace, path: str, raw_query: str
) -> tuple[HTTPStatus, dict[str, Any]]:
    try:
        query = _query(raw_query)
        if "record_until" in query:
            limit = _instant(query, "record_until")
            if any(_instant(query, name) > limit for name in ("a_to", "b_to") if name in query):
                raise ValueError("comparison extends beyond the replay position")
        if "acquisition_until" in query:
            limit_position = int(_one(query, "acquisition_until"))
            if limit_position < 1 or any(
                int(_one(query, name)) > limit_position
                for name in ("a_to", "b_to")
                if name in query
            ):
                raise ValueError("comparison extends beyond the replay position")
        if path == "/api/v1/explore/attention":
            only = _one(query, "asset_id") if "asset_id" in query else None
            return HTTPStatus.OK, departure_attention(workspace, only)
        asset_id = _one(query, "asset_id")
        store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
        if path == "/api/v1/explore/sources":
            return HTTPStatus.OK, explore_sources(workspace, store, asset_id)
        if path in {"/api/v1/explore/relation", "/api/v1/explore/spectrum"}:
            return HTTPStatus.OK, _relation_or_spectrum(workspace, store, asset_id, path, query)
        if path == "/api/v1/explore/anomaly":
            return HTTPStatus.OK, _departures(workspace, asset_id, query)
        if path == "/api/v1/explore/findings":
            return HTTPStatus.OK, record_findings(
                workspace,
                asset_id,
                until=_instant(query, "record_until") if "record_until" in query else None,
                channels=_channels(query) if "channel_id" in query else None,
            )
        if path == "/api/v1/explore/overview":
            # Imported here: the overview row is built from this module's findings.
            from industrial_phm.runtime.operations_web_overview import asset_overview

            return HTTPStatus.OK, asset_overview(
                workspace, asset_id, like=_one(query, "like") if "like" in query else None
            )
        if path == "/api/v1/explore/waterfall":
            binding = acquisition_binding(store, asset_id) if store.path.exists() else None
            if binding is None:
                raise LookupError("no stored acquisitions")
            return HTTPStatus.OK, {
                "schema_version": 1,
                "asset_id": asset_id,
                **acquisition_waterfall(
                    SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path),
                    binding,
                    until=int(_one(query, "acquisition_until"))
                    if "acquisition_until" in query
                    else None,
                ),
                "meaning": "stored-waveform-spectra-not-fault-frequencies",
            }
        if path == "/api/v1/explore/vibration":
            # Imported here: the vibration findings reuse this module's acquisition helpers.
            from industrial_phm.runtime.operations_web_vibration import acquisition_findings

            return HTTPStatus.OK, acquisition_findings(
                workspace,
                asset_id,
                until=int(_one(query, "acquisition_until"))
                if "acquisition_until" in query
                else None,
            )
        series = [value for value in query.get("series", []) if value]
        if not 1 <= len(series) <= MAX_SERIES or len(set(series)) != len(series):
            raise ValueError(f"choose 1 to {MAX_SERIES} distinct series")
        kind = _one(query, "kind")
        if kind == "history":
            history = _history(workspace)
            if history is None:
                raise LookupError("no stored measurement history")
            periods = [
                (name, _instant(query, f"{name}_from"), _instant(query, f"{name}_to"))
                for name in ("a", "b")
            ]
            snapshot_id = _snapshot(query, history)
            # How the source ran in each period, and, when asked, only one level compared.
            focus = query.get("level_source")
            operation = comparison_operation(
                history,
                asset_id,
                periods,
                source_id=focus[0] if focus else None,
                point_id=(query.get("level_point") or [""])[0] or None if focus else None,
                snapshot_id=snapshot_id,
                until=_instant(query, "record_until") if "record_until" in query else None,
            )
            band = int(_one(query, "level")) if "level" in query else None
            if band is not None and operation is None:
                raise ValueError("no operating levels to compare within")
            profiles = history.query_measurement_profiles(
                asset_id,
                channel_ids=series,
                periods=periods,
                level=operation[1].bounds(band) if operation and band is not None else None,
                snapshot_id=snapshot_id,
            )
            body = history_series(profiles, periods)
            ranges: dict[str, dict[str, Any]] = {
                name: {"from": start.isoformat(), "to": end.isoformat()}
                for name, start, end in periods
            }
            extra: dict[str, Any] = {
                "snapshot_id": snapshot_id,
                "operation": operation[0] if operation else None,
                "level": band,
            }
        elif kind == "acquisition":
            binding = acquisition_binding(store, asset_id) if store.path.exists() else None
            if binding is None:
                raise LookupError("no stored acquisition features")
            spans = [
                (name, int(_one(query, f"{name}_from")), int(_one(query, f"{name}_to")))
                for name in ("a", "b")
            ]
            body = acquisition_series(
                store,
                SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path),
                binding,
                series,
                spans,
            )
            ranges = {name: {"from": first, "to": last} for name, first, last in spans}
            extra = {}
        else:
            raise ValueError("unknown exploration kind")
        return HTTPStatus.OK, {
            "schema_version": 1,
            "asset_id": asset_id,
            "kind": kind,
            "periods": ranges,
            "series": body,
            "meaning": "stored-measurements-compared-not-asset-health",
            **extra,
        }
    except LookupError as error:
        return HTTPStatus.NOT_FOUND, {"error": "nothing_to_explore", "detail": str(error)}
    except ValueError:
        return HTTPStatus.BAD_REQUEST, {"error": "invalid_explore_query"}
    except AcquisitionSnapshotError:
        return HTTPStatus.CONFLICT, {"error": "original_waveform_unavailable"}
    except OperationsReadError, PhmAnalysisError, OSError, sqlite3.Error:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "explore_store_unavailable"}


def _time_periods(query: dict[str, list[str]]) -> list[tuple[str, datetime, datetime]]:
    return [
        (name, _instant(query, f"{name}_from"), _instant(query, f"{name}_to"))
        for name in ("a", "b")
    ]


def _acquisition_periods(query: dict[str, list[str]]) -> list[tuple[str, int, int]]:
    return [
        (name, int(_one(query, f"{name}_from")), int(_one(query, f"{name}_to")))
        for name in ("a", "b")
    ]


def _relation_or_spectrum(
    workspace: OperationsWorkspace,
    store: SqlitePhmAnalysisStore,
    asset_id: str,
    path: str,
    query: dict[str, list[str]],
) -> dict[str, Any]:
    kind = _one(query, "kind") if path.endswith("relation") else "acquisition"
    body: dict[str, Any] = {"schema_version": 1, "asset_id": asset_id, "kind": kind}
    if kind == "history":
        history = _history(workspace)
        if history is None:
            raise LookupError("no stored measurement history")
        x, y = _one(query, "x"), _one(query, "y")
        snapshot_id = _snapshot(query, history)
        groups = history.query_measurement_pairs(
            asset_id,
            x_channel=x,
            y_channel=y,
            periods=_time_periods(query),
            snapshot_id=snapshot_id,
        )
        return body | {
            "x": x,
            "y": y,
            "groups": history_relation(groups, x, y),
            "snapshot_id": snapshot_id,
            "pairing": "same-source-point-and-timestamp",
        }
    if kind != "acquisition":
        raise ValueError("unknown exploration kind")
    binding = acquisition_binding(store, asset_id) if store.path.exists() else None
    if binding is None:
        raise LookupError("no stored acquisition features")
    periods = _acquisition_periods(query)
    if path.endswith("spectrum"):
        snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
        from industrial_phm.runtime.bearing_cause import with_causes

        return body | with_causes(
            acquisition_spectrum(snapshots, binding, periods), binding.source_id
        )
    x, y = _one(query, "x"), _one(query, "y")
    amplitude_unit = stream_amplitude_unit(
        SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path),
        binding.source_id,
        binding.asset_id,
    )
    return body | {
        "x": x,
        "y": y,
        "x_unit": feature_unit(x, amplitude_unit),
        "y_unit": feature_unit(y, amplitude_unit),
        "groups": acquisition_relation(store, binding, x, y, periods),
        "pairing": "same-acquisition",
    }


def explore_sources(
    workspace: OperationsWorkspace, store: SqlitePhmAnalysisStore, asset_id: str
) -> dict[str, Any]:
    """What this asset offers for exploration: stored history, acquisition features, or both."""
    history = None
    reader = _history(workspace)
    if reader is not None:
        summary = next((a for a in reader.list_history_assets() if a.asset_id == asset_id), None)
        if summary is not None:
            history = {
                "channels": list(reader.list_history_channels(asset_id))[:200],
                "preferred_channel": next(iter(_ranked_channels(reader, asset_id)), None),
                # Each source and measurement point with what it actually holds, so a model is
                # built from one stream's own signals and period.
                "streams": [
                    {
                        "source_id": stream.source_id,
                        "measurement_point_id": stream.measurement_point_id,
                        "channels": list(stream.channels),
                        "start_at": stream.start_at.isoformat(),
                        "end_at": stream.end_at.isoformat(),
                        "valued_since": {
                            channel: None if at is None else at.isoformat()
                            for channel, at in stream.valued_since
                        },
                    }
                    for stream in reader.list_history_streams(asset_id)[:20]
                ],
                "start_at": summary.start_at.isoformat(),
                "end_at": summary.end_at.isoformat(),
                "measurement_count": summary.measurement_count,
            }
    binding = acquisition_binding(store, asset_id) if store.path.exists() else None
    acquisition = None
    if binding is not None:
        acquisition = acquisition_source(store, binding)
        acquisition["period_seconds"] = acquisition_period(workspace, asset_id, binding.source_id)
        # Which model results an acquisition range can open, per binding.
        acquisition["models"] = [
            {"binding_id": item.binding_id, "task": task}
            for item in store.list_bindings()
            if item.asset_id == asset_id
            and item.source_id == binding.source_id
            and (task := package_task(workspace, item.package_id)) in SUPPORTED_TASKS
        ]
    return {
        "schema_version": 1,
        "asset_id": asset_id,
        "history": history,
        "acquisition": acquisition,
    }


def acquisition_period(
    workspace: OperationsWorkspace, asset_id: str, source_id: str
) -> float | None:
    """The recorded acquisition interval, if declared by the stored stream."""
    if not workspace.acquisition_snapshot_path.is_file():
        return None
    for stream in SqliteAcquisitionSnapshotRepository(
        workspace.acquisition_snapshot_path
    ).list_streams():
        if stream.asset_id == asset_id and stream.source_id == source_id:
            return stream.acquisition_period_seconds
    return None


def package_task(workspace: OperationsWorkspace, package_id: str) -> str | None:
    """The task of a package this code can run; None for one it cannot read or restore.

    Results of a retired estimator stay stored, but they are not evidence for outlooks,
    capabilities or AI context (ADR-0026, ADR-0033).
    """
    from industrial_phm.models.package import EstimatorKind

    try:
        manifest = json.loads((workspace.models_path / package_id / "package.json").read_text())
    except OSError, ValueError:
        return None
    if not isinstance(manifest, dict) or manifest.get("estimator_kind") not in {
        kind.value for kind in EstimatorKind
    }:
        return None
    output = manifest.get("output")
    task = output.get("task") if isinstance(output, dict) else None
    return task if isinstance(task, str) else None


def _departures(
    workspace: OperationsWorkspace, asset_id: str, query: dict[str, list[str]]
) -> dict[str, Any]:
    """One selected source/point/meaning record, from at most 1,000 buckets."""
    history = _history(workspace)
    if history is None:
        raise LookupError("no stored measurement history")
    summary = next((a for a in history.list_history_assets() if a.asset_id == asset_id), None)
    if summary is None:
        raise LookupError("no stored measurement history")
    channels = list(history.list_history_channels(asset_id))
    series = [value for value in query.get("series", []) if value] or channels[:1]
    if len(series) != 1:
        raise ValueError("choose one signal and its source record")
    baseline = (query.get("baseline") or ["first-30"])[0]
    # 고른 신호 하나만 읽는다(부하를 나눌 전류는 stream_records가 함께 읽는다). 설비의 모든
    # 신호를 읽고 하나를 고르던 때는 기록 변화 찾기가 매번 약 9초 걸렸다.
    all_records, operations, levels = stream_records(
        history,
        asset_id,
        series,
        until=_instant(query, "record_until") if "record_until" in query else None,
    )
    records = [item for item in all_records if item["channel"] in series]
    record = select_signal_record(records, {key: values[0] for key, values in query.items()})
    channel = record["channel"]
    operation = operations.get((record["source_id"], record["point_id"]))
    own_levels = [item for item in levels.values() if item.key == record["key"]]
    requested = query["level"][0] if query.get("level") else None
    band = None
    values = record["points"]
    if own_levels and requested != "all":
        if requested is not None:
            if not requested.isdecimal() or int(requested) not in {
                item.band for item in own_levels
            }:
                raise ValueError("unknown operating level")
            band = int(requested)
        else:
            changes = record_findings(workspace, asset_id)
            preferred = next(
                (item["band"] for item in changes["intervals"] if item["key"] == record["key"]),
                None,
            )
            band = (
                preferred
                if preferred is not None
                else max(own_levels, key=lambda item: len(item.points)).band
            )
        values = next(item.points for item in own_levels if item.band == band)
    elif requested not in (None, "all"):
        raise ValueError("operating level unavailable for selected record")
    found = find_departures({channel: values}, baseline=baseline)
    operation_view = None
    if operation is not None:
        operation_view = operation_body(operation, _first_part(record["points"])) | {
            "label": next(
                (
                    item["label"]
                    for item in record_findings(workspace, asset_id)["operation"]
                    if item["key"] == operation.key
                ),
                "전류",
            ),
            "unit": "A",
        }

    def span(value: dict[str, Any]) -> dict[str, Any]:
        return {**value, "from": iso(value["from"]), "to": iso(value["to"])}

    return {
        "schema_version": 1,
        "asset_id": asset_id,
        "available": channels[:200],
        "series": [channel],
        "units": {channel: record["unit"]},
        "record": record_context(record),
        "records": [record_context(r) for r in records],
        "bucket_seconds": record["bucket_seconds"],
        "threshold": found["threshold"],
        "operation": operation_view,
        "operating_level": band,
        "baseline": span(found["baseline"]),
        "channels": [{**row, "baseline": span(row["baseline"])} for row in found["channels"]],
        "score": [[iso(at), value, name] for at, value, name in found["score"]],
        "intervals": [
            {
                **item,
                "start": iso(item["start"]),
                "end": iso(item["end"]),
                "baseline": span(item["baseline"]),
            }
            for item in found["intervals"][:50]
        ],
        "interval_count": len(found["intervals"]),
        "meaning": "departures-from-a-chosen-baseline-not-fault-diagnosis",
    }


def departure_attention(
    workspace: OperationsWorkspace, asset_id: str | None = None
) -> dict[str, Any]:
    """Assets whose stored signals end far from the first 30% of their own record.

    A light check for assets no model watches: the same median ± MAD comparison as the
    baseline departure screen, kept while the record is unchanged. ``asset_id`` checks one
    asset, for a screen that only needs that asset's flagged signal.
    """
    body: dict[str, Any] = {
        "schema_version": 1,
        "baseline": "first-30",
        "items": [],
        "truncated": False,
        "meaning": "stored-signal-ends-outside-own-baseline-not-a-fault-verdict",
    }
    history = _history(workspace)
    if history is None:
        return body
    assets = [item for item in history.list_history_assets() if asset_id in {None, item.asset_id}]
    body["truncated"] = len(assets) > MAX_ATTENTION_ASSETS
    registry = workspace.source_registry_path
    sources = JsonSourceRepository(registry).list_sources() if registry.is_file() else ()
    if len(_attention_cache) > 4 * MAX_ATTENTION_ASSETS:
        _attention_cache.clear()
    for summary in assets[:MAX_ATTENTION_ASSETS]:
        key = (str(workspace.root), summary.asset_id)
        end, count, now = summary.end_at, summary.measurement_count, time.monotonic()
        held = _attention_cache.get(key)
        if held is None or (
            (held[0], held[1]) != (end, count) and now - held[2] >= _ATTENTION_REUSE_SECONDS
        ):
            held = (end, count, now, _ends_departed(history, summary))
            _attention_cache[key] = held
        found = held[3]
        if found is None:
            continue
        label, unit = resolve_channel_labels(
            tuple(s for s in sources if s.source_id == found["source_id"]), summary.asset_id
        ).get(found["channel"], (None, found["unit"]))
        body["items"].append(
            {
                "asset_id": summary.asset_id,
                **{
                    k: found[k]
                    for k in (
                        "key",
                        "channel",
                        "source_id",
                        "measurement_point_id",
                        "interpretation_id",
                        "record",
                    )
                },
                "kind": found.get("kind", "departure"),
                "label": label,
                "unit": found["unit"] or unit,
                "distance": found["distance"],
                "direction": found["direction"],
                "usual": found.get("usual"),
                "since": found["since"].astimezone(UTC).isoformat(),
                # The record end this check judged; a reused check never borrows a newer time.
                "last_at": iso(
                    (
                        datetime.fromisoformat(found["record"]["to"]) - timedelta(seconds=1)
                    ).astimezone(UTC)
                ),
            }
        )
    return body


def signal_records(
    history: DuckLakeAssetHistory,
    asset_id: str,
    channels: list[str],
    *,
    until: datetime | None = None,
) -> list[dict[str, Any]]:
    """Each source/point/meaning keeps its own time grid and observation bounds."""
    records = []
    for stream in history.list_history_streams(asset_id):
        if until is not None:
            if until <= stream.start_at:
                continue
            stream = replace(stream, end_at=min(stream.end_at, until - timedelta(microseconds=1)))
        selected = [channel for channel in channels if channel in stream.channels]
        for offset in range(0, len(selected), 4):
            discovery_buckets = _DEPARTURE_BUCKETS
            while True:
                try:
                    aggregation = history.query_multi_signal_measurement_aggregation(
                        asset_id,
                        channel_ids=selected[offset : offset + 4],
                        start_at=stream.start_at,
                        end_at=until if until is not None else stream.end_at + timedelta(seconds=1),
                        bucket_count=discovery_buckets,
                        source_id=stream.source_id,
                        measurement_point_id=stream.measurement_point_id,
                    )
                    break
                except MeasurementAggregationLimitError:
                    if discovery_buckets == 1:
                        raise
                    discovery_buckets = max(1, discovery_buckets // 2)
            groups: dict[tuple[str, str], list[Any]] = {}
            for bucket in aggregation.buckets:
                groups.setdefault((bucket.channel_id, bucket.interpretation_json), []).append(
                    bucket
                )
            for (channel, meaning), buckets in groups.items():
                first = min(bucket.first_event_at for bucket in buckets)
                last = max(bucket.last_event_at for bucket in buckets) + timedelta(seconds=1)
                if until is not None:
                    last = min(last, until)
                width = aggregation.bucket_seconds
                if (
                    discovery_buckets != _DEPARTURE_BUCKETS
                    or first != aggregation.start_at
                    or last != aggregation.end_at
                ):
                    narrowed = history.query_multi_signal_measurement_aggregation(
                        asset_id,
                        channel_ids=[channel],
                        start_at=first,
                        end_at=last,
                        bucket_count=_DEPARTURE_BUCKETS,
                        source_id=stream.source_id,
                        measurement_point_id=stream.measurement_point_id,
                        interpretation_json=meaning,
                    )
                    buckets = list(narrowed.buckets)
                    width = narrowed.bucket_seconds
                identity = [channel, stream.source_id, stream.measurement_point_id, meaning]
                records.append(
                    {
                        "key": hashlib.sha256(
                            json.dumps(identity, ensure_ascii=False).encode()
                        ).hexdigest(),
                        "channel": channel,
                        "source_id": stream.source_id,
                        "point_id": stream.measurement_point_id,
                        "interpretation": meaning,
                        "interpretation_id": hashlib.sha256(meaning.encode()).hexdigest(),
                        "unit": display_unit(channel, meaning),
                        "usable_count": sum(bucket.usable_count for bucket in buckets),
                        "observations": [
                            (bucket.last_event_at, float(bucket.mean))
                            for bucket in buckets
                            if bucket.mean is not None
                        ],
                        "bucket_seconds": width,
                        "record": {"from": iso(first), "to": iso(last)},
                        "points": [
                            (bucket.bucket_start, bucket.bucket_end, float(bucket.mean))
                            for bucket in buckets
                            if bucket.mean is not None
                        ],
                    }
                )
    return records


def record_selection(params: dict[str, str]) -> dict[str, str]:
    selectors: dict[str, str] = {
        key: params[key]
        for key in (
            "record_key",
            "monitor_source",
            "monitor_point",
            "monitor_interpretation",
            "record_until",
            "acquisition_until",
        )
        if key in params
    }
    if "record_until" in selectors:
        at = datetime.fromisoformat(selectors["record_until"])
        if at.utcoffset() is None:
            raise ValueError("record_until needs a timezone")
    if "acquisition_until" in selectors and not 1 <= int(selectors["acquisition_until"]) < 2**62:
        raise ValueError("acquisition_until must be positive")
    if any(len(value) > 512 for value in selectors.values()):
        raise ValueError("invalid record selector")
    return selectors


def select_signal_record(
    records: list[dict[str, Any]], params: dict[str, str], *, largest: bool = False
) -> dict[str, Any]:
    selected = records if record_selection(params) else [row for row in records if row["points"]]
    for selector, field in (
        ("record_key", "key"),
        ("monitor_source", "source_id"),
        ("monitor_point", "point_id"),
        ("monitor_interpretation", "interpretation_id"),
    ):
        if selector in params:
            value = params[selector] or None
            selected = [row for row in selected if row[field] == value]
    if not selected:
        raise LookupError("no matching source/point/meaning record")
    return max(selected, key=lambda row: row["usable_count"]) if largest else selected[0]


def record_context(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": record["key"],
        "channel": record["channel"],
        "source_id": record["source_id"],
        "measurement_point_id": record["point_id"],
        "interpretation_id": record["interpretation_id"],
        "unit": record["unit"],
        "observed_property": interpretation_property(record["interpretation"]),
        "record": record["record"],
    }


def change_trace(
    points: list[tuple[datetime, datetime, float]],
    bucket_seconds: float,
    start: datetime,
    end: datetime,
) -> list[list[Any]]:
    """Bounded display samples retain gaps from the full aggregation, before decimation."""
    if not points:
        return []
    # Give the main chart enough measured context around the selected change instead of
    # compressing a short event into a month-wide miniature.
    context = max(end - start, timedelta(seconds=6 * bucket_seconds))
    inside = [i for i, point in enumerate(points) if start - context <= point[0] <= end + context]
    if not inside:
        return []
    # Preserve measured context on either side even when it lies across a long gap.
    # The contiguous slice retains that missing-bucket boundary in the join flags below.
    points = points[max(0, inside[0] - 6) : inside[-1] + 7]
    indices = {round(i * (len(points) - 1) / 159) for i in range(160)}
    for boundary in (start, end):
        near = min(range(len(points)), key=lambda i: abs((points[i][0] - boundary).total_seconds()))
        indices.update(i for i in (near - 1, near, near + 1) if 0 <= i < len(points))
    # Match the original signal chart's continuity rule. A skipped display sample is
    # different from a missing source bucket: only the latter starts a new path.
    breaks = [0]
    for left, right in pairwise(points):
        gap = bucket_seconds <= 0 or (right[0] - left[0]).total_seconds() > bucket_seconds * 1.5
        breaks.append(breaks[-1] + int(gap))
    selected = sorted(indices)
    return [
        [
            iso(points[i][0]),
            points[i][2],
            position > 0 and breaks[i] == breaks[selected[position - 1]],
        ]
        for position, i in enumerate(selected)
    ]


def record_overview(
    points: list[tuple[datetime, datetime, float]],
    judged: list[tuple[datetime, datetime, float]],
    bucket_seconds: float,
    slots: int = 240,
) -> list[list[Any]]:
    """기록 전체를 정해진 수의 표시 칸에 나눠, 변화가 기록 어디에 있었는지 보이게 한다.

    Args:
        points: 기록의 집계 구간 ``(시작, 끝, 평균)``. 모든 운전 상태를 포함한다.
        judged: 변화를 판단한 집계 구간. 한 부하의 값이거나 정지를 뺀 기록이다.
        bucket_seconds: 집계 구간 길이(초). 이보다 1.5배 넘게 벌어지면 빈 구간으로 본다.
        slots: 표시 칸 수.

    Returns:
        칸마다 ``[시각, 평균, 최저, 최고, 판단한 값의 평균, 앞 칸과 이어짐]``. 값은 칸 안
        집계 평균들의 통계이고, 판단한 값이 없는 칸은 그 평균이 None이다.
    """
    if not points:
        return []
    start, end = points[0][0], points[-1][1]
    width = max((end - start).total_seconds(), 1.0) / slots

    def slot(at: datetime) -> int:
        return min(slots - 1, max(0, int((at - start).total_seconds() / width)))

    filled: dict[int, list[int]] = {}
    for index, point in enumerate(points):
        filled.setdefault(slot(point[0]), []).append(index)
    chosen: dict[int, list[float]] = {}
    for point in judged:
        chosen.setdefault(slot(point[0]), []).append(point[2])
    rows: list[list[Any]] = []
    last: int | None = None
    for number in sorted(filled):
        members = filled[number]
        values = [points[i][2] for i in members]
        first = members[0]
        # 신호 그래프와 같은 규칙: 원본 집계 구간이 빠졌을 때만 선을 끊는다.
        joins = last is not None and (
            bucket_seconds > 0
            and (points[first][0] - points[last][0]).total_seconds() <= bucket_seconds * 1.5
        )
        middle = points[first][0] + (points[members[-1]][1] - points[first][0]) / 2
        picked = chosen.get(number)
        rows.append(
            [
                iso(middle),
                sum(values) / len(values),
                min(values),
                max(values),
                sum(picked) / len(picked) if picked else None,
                joins,
            ]
        )
        last = members[-1]
    return rows


def stream_records(
    history: DuckLakeAssetHistory,
    asset_id: str,
    channels: list[str],
    *,
    until: datetime | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[tuple[str, str | None], StreamOperation],
    dict[str, LevelSeries],
]:
    """Signal records of every source and point, how each source ran, and its level series.

    Each source is read once. Its records match ``signal_records``: each channel and meaning
    keeps its own grid. A source with a current in A also gets its operating levels, and each
    of its records split by the level the current read at every timestamp.
    """
    records: list[dict[str, Any]] = []
    operations: dict[tuple[str, str | None], StreamOperation] = {}
    levels: dict[str, LevelSeries] = {}
    for stored in history.list_history_streams(asset_id):
        stream = stored
        if until is not None:
            if until <= stream.start_at:
                continue
            stream = replace(stream, end_at=min(stream.end_at, until - timedelta(microseconds=1)))
        selected = [channel for channel in channels if channel in stream.channels]
        if not selected:
            continue
        source, point = stream.source_id, stream.measurement_point_id
        start, end = stream.start_at, stream.end_at + timedelta(seconds=1)
        if until is not None:
            end = until

        def identity(channel: str, meaning: str, source: str = source, point: Any = point) -> str:
            text = json.dumps([channel, source, point, meaning], ensure_ascii=False)
            return hashlib.sha256(text.encode()).hexdigest()

        # 저장된 기록 전체로 넘긴다: 어느 신호가 전류인지는 재생 위치마다 다시 읽지 않는다.
        read = source_levels(history, asset_id, stored, until=until)
        chosen, operating = read if read else (None, None)
        if chosen is not None and chosen[0] not in selected:
            # 부하는 그 출처의 전류로 나눈다. 고른 신호만 읽을 때도 전류를 함께 읽어, 모든
            # 신호를 읽을 때와 같은 수준별 기록을 낸다.
            selected = [*selected, chosen[0]]
        main = identity(*chosen) if chosen else None
        aggregation = history.query_stream_aggregation(
            asset_id,
            source_id=source,
            measurement_point_id=point,
            channel_ids=selected,
            start_at=start,
            end_at=end,
            bucket_count=_DEPARTURE_BUCKETS,
            level=(*chosen, operating.edges)
            if chosen is not None and operating is not None
            else None,
        )
        groups: dict[tuple[str, str], list[Any]] = {}
        for bucket in aggregation.buckets:
            groups.setdefault((bucket.channel_id, bucket.interpretation_json), []).append(bucket)
        own = []
        for (channel, meaning), buckets in groups.items():
            first = min(bucket.first_event_at for bucket in buckets)
            last = max(bucket.last_event_at for bucket in buckets) + timedelta(seconds=1)
            if until is not None:
                last = min(last, until)
            own.append(
                {
                    "key": identity(channel, meaning),
                    "channel": channel,
                    "source_id": source,
                    "point_id": point,
                    "interpretation": meaning,
                    "interpretation_id": hashlib.sha256(meaning.encode()).hexdigest(),
                    "unit": display_unit(channel, meaning),
                    "usable_count": sum(bucket.usable_count for bucket in buckets),
                    "observations": [
                        (bucket.last_event_at, float(bucket.mean))
                        for bucket in buckets
                        if bucket.mean is not None
                    ],
                    "bucket_seconds": (last - first).total_seconds() / _DEPARTURE_BUCKETS,
                    "record": {"from": iso(first), "to": iso(last)},
                    "points": [
                        (bucket.bucket_start, bucket.bucket_end, float(bucket.mean))
                        for bucket in buckets
                        if bucket.mean is not None
                    ],
                }
            )
        records += own
        record = next((r for r in own if r["key"] == main), None)
        if operating is not None and record is not None and record["points"]:
            operations[source, point] = stream_operation(
                history, asset_id, record, operating, until=until
            )
            keys = {(r["channel"], r["interpretation"]): r["key"] for r in own}
            levels |= level_series(aggregation.level_buckets, keys)
    return records, operations, levels


def record_findings(
    workspace: OperationsWorkspace,
    asset_id: str,
    *,
    until: datetime | None = None,
    channels: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Representative changes from each source/point/meaning record's own first 30%.

    ``channels`` judges only those stored signals (and the current their source's operating
    levels are read from). A replayed monitor card asks for the signals it draws: reading every
    signal of a month of 1-minute records at each new playback position took about 12 seconds.

    A change that came back still counts. Each record owns its aggregation grid, baseline,
    units and links; adding another source cannot alter the facts already found in it. A source
    whose operating levels are known is judged level by level: each record's values while it
    ran at one level are compared with the first 30% of that level only.
    """
    key = (str(workspace.root), asset_id)
    with _findings_guard:
        lock = _findings_locks.setdefault(key, threading.Lock())
    # The summary, the overview row and each screen's default ask for the same asset together:
    # one computes it, the others wait and read the cached result.
    with lock:
        return _record_findings(workspace, asset_id, until=until, channels=channels)


def _record_findings(
    workspace: OperationsWorkspace,
    asset_id: str,
    *,
    until: datetime | None = None,
    channels: Sequence[str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "asset_id": asset_id,
        "baseline": None,
        "record": None,
        "signals": [],
        "judged": 0,
        "unchecked": 0,
        "intervals": [],
        "interval_count": 0,
        "operation": [],
        "bucket_seconds": None,
        "meaning": "departures-from-the-first-30-percent-not-fault-diagnosis",
        # 설비 명판(제조사·연식·정격 용량·전압): 지금 값을 정격과 견주어 얼마나 무거운지 읽게 한다.
        "nameplate": asset_nameplate(asset_id),
    }
    history = _history(workspace)
    if history is None:
        return body
    summary = next((a for a in history.list_history_assets() if a.asset_id == asset_id), None)
    if summary is None:
        return body
    wanted = None if channels is None else tuple(sorted(set(channels)))
    key = (str(workspace.root), asset_id, until, wanted)
    # 이 설비의 기록(처음·마지막 측정, 측정 수)이 같으면 다시 계산하지 않는다. 저장소 전체의
    # 스냅숏은 다른 설비의 쓰기나 파일 정리에도 바뀌어, 그때마다 한 달 기록을 다시 읽었다.
    held = _findings_cache.get(key)
    if held is not None and held[0] == summary:
        return held[1]
    stored = list(history.list_history_channels(asset_id))
    checked = stored if wanted is None else [channel for channel in stored if channel in wanted]
    records, operations, levels = stream_records(history, asset_id, checked, until=until)
    points = {record["key"]: record["points"] for record in records}
    by_key = {record["key"]: record for record in records}
    registry = workspace.source_registry_path
    sources = JsonSourceRepository(registry).list_sources() if registry.is_file() else ()
    labels = {source.source_id: resolve_channel_labels((source,), asset_id) for source in sources}

    def named(key: str) -> tuple[str, str | None]:
        record = by_key[key]
        label, unit = labels.get(record["source_id"], {}).get(record["channel"], (None, None))
        return label or record["channel"], record["unit"] or unit

    def running_total(channel: str) -> bool:
        label, unit = named(channel)
        record = by_key[channel]
        return declared_running_total(
            name=f"{record['channel']} {label}",
            unit=unit,
            meaning=interpretation_property(record["interpretation"]),
        )

    def part(name: str) -> tuple[str, int | None]:
        """The record and operating level a judged series belongs to."""
        series = levels.get(name)
        return (series.key, series.band) if series else (name, None)

    def rank(name: str) -> int:
        record_key, band = part(name)
        interpretation = by_key[record_key]["interpretation"]
        order = signal_rank(interpretation)
        # Within one operating level the current already fixes the load, so the supply and the
        # other measurements tell more about the equipment than the current's smaller swings.
        order = {0: 1, 1: 0}.get(order, order) if band is not None else order
        # 같은 의미라면 한 상의 측정이 세 상을 묶은 평균보다 먼저다. 관제 그래프는 R·S·T상을 그린다.
        phase = (interpretation_scope(interpretation) or "").startswith("phase ")
        return order * 2 + (0 if phase else 1)

    # A declared running total always leaves its early range; it is stated, not judged.
    cumulative = {channel: values for channel, values in points.items() if running_total(channel)}
    copies = _copies(records)
    # Records of a source with known levels are judged level by level, so a change of load is
    # how the equipment ran, not a change in what it measured; stops are left out. A record
    # never measured together with the current keeps its whole series, without the stops.
    split = {series.key for series in levels.values()}
    judged: dict[str, list[tuple[datetime, datetime, float]]] = {
        name: series.points for name, series in levels.items()
    }
    for record in records:
        if record["key"] in split:
            continue
        operation = operations.get((record["source_id"], record["point_id"]))
        judged[record["key"]] = [
            point
            for point in record["points"]
            if operation is None or not operation.stopped(point[0], point[1])
        ]
    try:
        found = record_changes(
            {
                name: values
                for name, values in judged.items()
                if part(name)[0] not in cumulative and part(name)[0] not in copies
            },
            per_period=_CHANGES_PER_PERIOD,
            streams={
                name: (
                    by_key[part(name)[0]]["source_id"],
                    by_key[part(name)[0]]["point_id"],
                    by_key[part(name)[0]]["channel"],
                    by_key[part(name)[0]]["interpretation"],
                )
                for name in judged
            },
            priority={name: rank(name) for name in judged},
        )
    except LookupError, ValueError:
        found = None
    # Every signal says whether it was judged, and if not why: a signal that could not be judged
    # is never counted as one that showed no change. A record judged level by level takes the
    # most telling state any of its levels had.
    order = ("scored", "level-change", "constant", "short-baseline")
    states: dict[str, dict[str, Any]] = {}
    for item in found["channels"] if found else []:
        record_key = part(item["key"])[0]
        best = states.get(record_key)
        if best is None or order.index(item["state"]) < order.index(best["state"]):
            states[record_key] = item
    signals = []
    for record in records:
        channel = record["key"]
        label, unit = named(channel)
        state = states.get(channel)
        row: dict[str, Any] = {
            **record_context(record),
            "label": label,
            "unit": unit,
            "state": (
                "cumulative"
                if channel in cumulative
                else "copied"
                if channel in copies
                else state["state"]
                if state
                else "no-values"
            ),
        }
        if channel in copies:
            copy = copies[channel]
            row["copied"] = {
                "origin": named(copy["origin"])[0],
                "from": iso(copy["from"]),
                "to": iso(copy["to"]),
            }
        preview = record["points"]
        indices = (
            sorted({round(i * (len(preview) - 1) / 119) for i in range(min(120, len(preview)))})
            if len(preview) > 120
            else list(range(len(preview)))
        )
        row["preview"] = [
            [
                iso(preview[index][0]),
                preview[index][2],
                kept > 0
                and all(
                    preview[j][0] <= preview[j - 1][1] + timedelta(milliseconds=1)
                    for j in range(indices[kept - 1] + 1, index + 1)
                ),
            ]
            for kept, index in enumerate(indices)
        ]
        if record["observations"]:
            last_at, last_value = record["observations"][-1]
            row["latest"] = {"at": iso(last_at), "value": last_value}
            values = [value for _, value in record["observations"]]
            row["range"] = {"low": min(values), "high": max(values)}
        if channel in cumulative:
            row["first"] = cumulative[channel][0][2]
            row["last"] = cumulative[channel][-1][2]
        if state and state["state"] in {"constant", "level-change"}:
            # Held one value through the baseline: no spread to judge a distance by, but what
            # the record did afterwards is still a fact worth stating.
            later = [
                value
                for start, _, value in judged[state["key"]]
                if start >= state["baseline"]["to"]
            ]
            row["held"] = state["median"]
            row["later"] = {"low": min(later), "high": max(later)} if later else None
        signals.append(row)
    body["signals"] = signals
    if records:
        body["record"] = {
            "from": min(r["record"]["from"] for r in records),
            "to": max(r["record"]["to"] for r in records),
        }
    body["operation"] = [
        operation_body(operation, _first_part(points[operation.key]))
        | {
            "label": named(operation.key)[0],
            "unit": named(operation.key)[1],
            "context": record_context(by_key[operation.key]),
        }
        for operation in operations.values()
    ]
    body["judged"] = sum(row["state"] in {"scored", "level-change", "constant"} for row in signals)
    body["signal_count"] = len(checked)
    body["record_count"] = len(records)
    if found is None:
        return body
    usual = {
        item["key"]: (item["median"], item["spread"])
        for item in found["channels"]
        if item["state"] in {"scored", "level-change"}
    }

    shown = []
    for item in found["intervals"]:
        name = item["channel"]
        record_key, band = part(name)
        median, spread = usual[name]
        label, unit = named(record_key)
        record = by_key[record_key]
        reference = (item["baseline"]["from"], item["baseline"]["to"])
        period = (item["start"], item["end"])
        comparisons = []
        for other, values in judged.items():
            # Compare simultaneous signals from the same source and measurement point, at the
            # same operating level.
            other_key, other_band = part(other)
            # 누적값과 다른 항목의 값이 복사된 기록은 변화 판단에서 뺐으므로,
            # 함께 달라진 신호로도 들지 않는다.
            if other_key in cumulative or other_key in copies:
                continue
            other_record = by_key[other_key]
            if (other_record["source_id"], other_record["point_id"]) != (
                record["source_id"],
                record["point_id"],
            ) or other_band != band:
                continue
            if other_record["channel"] == record["channel"] and other != name:
                continue
            comparison = interval_comparison(values, reference, period)
            if comparison is not None:
                other_label, other_unit = named(other_key)
                comparisons.append(
                    {
                        **comparison,
                        "channel": other,
                        "label": other_label,
                        "unit": other_unit,
                        "current_signal": is_current_in_amperes(other_record["interpretation"]),
                    }
                )
        own = next((row for row in comparisons if row["channel"] == name), None)
        changed = sorted(
            [row for row in comparisons if row["channel"] != name and row["state"] != "within"],
            key=lambda row: (-row["distance"], row["channel"]),
        )
        similar = sorted(
            [row for row in comparisons if row["channel"] != name and row["state"] == "within"],
            key=lambda row: (not row["current_signal"], row["distance"], row["channel"]),
        )
        companion_rows = related(changed, similar)
        if unit in {"A", "V"}:
            # A changed phase is investigated beside its other phases and current,
            # rather than whichever derived quantity had the largest standardized shift.
            candidates = [row for row in comparisons if row["channel"] != name]

            def companion_rank(row: dict[str, Any], unit: str = unit) -> tuple[int, str]:
                other_record = by_key[part(row["channel"])[0]]
                phase = other_record["channel"].startswith(("R상", "S상", "T상"))
                return (
                    0 if phase and row["unit"] == unit else 1 if row["current_signal"] else 2,
                    other_record["channel"],
                )

            companion_rows = sorted(candidates, key=companion_rank)[:3]
            if unit == "A":
                companion_rows = _current_companions(
                    candidates, record["channel"], lambda row: by_key[part(row["channel"])[0]]
                )
        trace = change_trace(judged[name], record["bucket_seconds"], item["start"], item["end"])
        operation = operations.get((record["source_id"], record["point_id"]))
        # 같은 때의 부하(부하를 정하는 전류): 모든 부하의 측정을 그대로 평균한다.
        # 두 수준을 오가는 설비는 중앙값이 한쪽 수준만 가리켜 부하가 줄어든 것을 숨긴다.
        load = None
        if operation is not None and operation.key != record_key and operation.key in by_key:
            spans = {"reference": reference, "current": period}
            means = {
                side: [
                    value
                    for start, end, value in by_key[operation.key]["points"]
                    if start <= window[1] and end >= window[0]
                ]
                for side, window in spans.items()
            }
            if all(means.values()):
                load_label, load_unit = named(operation.key)
                load = {
                    "label": load_label,
                    "unit": load_unit,
                    **{side: sum(values) / len(values) for side, values in means.items()},
                }
        shown.append(
            {
                "start": iso(item["start"]),
                "end": iso(item["end"]),
                **record_context(record),
                "label": label,
                "unit": unit,
                "band": band,
                "direction": item["direction"],
                "value": item["value"],
                "reason": item["reason"],
                "kind": item["kind"],
                "bucket_seconds": record["bucket_seconds"],
                "baseline": {"from": iso(reference[0]), "to": iso(reference[1])},
                # 하루 안에 이어진 변화의 묶음: 관제·조사 화면이 이 시기로 변화를 묶는다.
                "period": {key: iso(value) for key, value in item["period"].items()}
                if item.get("period")
                else None,
                "reference_value": own["reference"] if own else None,
                "typical_value": own["current"] if own else None,
                "reference_spread": spread,
                "change_distance": abs(own["current"] - own["reference"]) / spread
                if own is not None and spread > 0
                else None,
                "trace": [row[:2] for row in trace],
                "trace_join": [row[2] for row in trace],
                # 변화 주변 확대만으로는 같은 일이 기록에 몇 번 있었는지 알 수 없다.
                "overview": record_overview(
                    record["points"], judged[name], record["bucket_seconds"]
                ),
                "overview_kind": "level"
                if band is not None
                else "running"
                if len(judged[name]) != len(record["points"])
                else "all",
                "related": [
                    {
                        **{
                            key: value
                            for key, value in row.items()
                            if key not in {"distance", "current_signal", "channel"}
                        },
                        **record_context(by_key[part(row["channel"])[0]]),
                        # CSV 신호의 단위는 기록이 아니라 등록한 이름표에 있다.
                        # 위에서 찾은 단위를 지킨다.
                        "unit": row["unit"],
                    }
                    for row in companion_rows
                ],
                # The usual range is the one the departure was judged by.
                "usual": {
                    "low": median - found["threshold"] * spread,
                    "high": median + found["threshold"] * spread,
                },
                # Other signals whose representative value shifted in this interval.
                "within": [row["label"] for row in changed],
                # The load (operating-level current) at the same time, averaged over all levels.
                "load": load,
                # How the equipment ran in the change and in its reference period.
                "operation": {
                    "key": operation.key,
                    "interval": operation.shares(*period),
                    "baseline": operation.shares(*reference),
                }
                if operation
                else None,
            }
        )
    shown = _operation_first(shown, _operation_intervals(operations, by_key, named))
    for item in shown:
        owned = {
            key: item[key]
            for key in (
                "key",
                "start",
                "end",
                "baseline",
                "record",
                "usual",
                "value",
                "reference_value",
                "typical_value",
                "kind",
            )
        }
        # A change judged at one operating level is a different finding from one at another.
        if item["band"] is not None:
            owned["band"] = item["band"]
        item["review_key"] = hashlib.sha256(json.dumps(owned, sort_keys=True).encode()).hexdigest()
    body.update(
        {
            "baseline": {
                "from": iso(found["baseline"]["from"]),
                "to": iso(found["baseline"]["to"]),
            }
            if found["baseline"] is not None
            else None,
            "record": body["record"],
            # Each value is a bucket mean over this many seconds, not a single measurement.
            "bucket_seconds": records[0]["bucket_seconds"]
            if records and len({r["bucket_seconds"] for r in records}) == 1
            else None,
            "intervals": shown,
            "interval_count": found["interval_count"]
            + sum(item["kind"] == "operation" for item in shown),
        }
    )
    if len(_findings_cache) > 4 * MAX_ATTENTION_ASSETS:
        _findings_cache.clear()
    # Keep only the latest replay position per asset, alongside the whole-record result.
    # Opening/polling an AI question must not recalculate the same bounded record each time.
    if until is not None:
        for previous in tuple(_findings_cache):
            if previous[:2] == key[:2] and previous[2] is not None and previous != key:
                _findings_cache.pop(previous, None)
    _findings_cache[key] = (summary, body)
    return body


def _operation_first(
    signals: list[dict[str, Any]], operations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The findings in the order every screen reads them, the first standing for the record.

    When the first signal change lies inside days the equipment ran differently, those days
    come first: values compared at one level are part of that change. 공기압축기 1337 ran at
    about 150 A for 64% of its reference days and 15% from 25 November; the change the record
    led with was the phase current at the 76 A level inside those days (93 → 74 A).
    """
    lead = signals[0] if signals else None
    covering = next(
        (
            item
            for item in operations
            if lead is not None
            and datetime.fromisoformat(item["start"]) <= datetime.fromisoformat(lead["start"])
            and datetime.fromisoformat(lead["end"]) <= datetime.fromisoformat(item["end"])
        ),
        None,
    )
    if covering is None:
        return [*signals, *operations]
    return [covering, *signals, *(item for item in operations if item is not covering)]


def _operation_intervals(
    operations: dict[tuple[str, str | None], StreamOperation],
    by_key: dict[str, dict[str, Any]],
    named: Callable[[str], tuple[str, str | None]],
) -> list[dict[str, Any]]:
    """Each run of days a source ran unlike its first days, as a finding of its current.

    The values are the current's mean over all levels (a load that moved between levels shows
    in the mean, not in any one level's median), and ``operation`` holds the level shares.
    """
    found = []
    for operation in operations.values():
        record = by_key.get(operation.key)
        reference = _first_part(record["points"]) if record else None
        if record is None or reference is None:
            continue
        occupancy = operation.occupancy
        for change in operation_changes(
            operation.counts,
            occupancy.start_at,
            occupancy.end_at,
            reference[1],
            _OPERATION_DAYS,
        ):

            def mean(since: datetime, until: datetime, points: Any = record["points"]) -> float:
                values = [value for start, end, value in points if start < until and end > since]
                return sum(values) / len(values) if values else float("nan")

            before, after = mean(*reference), mean(change.start, change.end)
            usual = sorted(value for start, _, value in record["points"] if start < reference[1])
            if not usual or not math.isfinite(before) or not math.isfinite(after):
                continue
            label, unit = named(operation.key)
            trace = change_trace(
                record["points"], record["bucket_seconds"], change.start, change.end
            )
            found.append(
                {
                    "start": iso(change.start),
                    "end": iso(change.end),
                    **record_context(record),
                    "label": label,
                    "unit": unit,
                    "band": None,
                    "direction": "down" if after < before else "up",
                    "value": after,
                    "reason": "sustained",
                    "kind": "operation",
                    "days": change.days,
                    "bucket_seconds": record["bucket_seconds"],
                    "baseline": {"from": iso(reference[0]), "to": iso(reference[1])},
                    "period": {"from": iso(change.start), "to": iso(change.end)},
                    "reference_value": before,
                    "typical_value": after,
                    "reference_spread": None,
                    "change_distance": None,
                    "trace": [row[:2] for row in trace],
                    "trace_join": [row[2] for row in trace],
                    "overview": record_overview(
                        record["points"], record["points"], record["bucket_seconds"]
                    ),
                    "overview_kind": "all",
                    "related": [],
                    "usual": {
                        "low": usual[round(0.05 * (len(usual) - 1))],
                        "high": usual[round(0.95 * (len(usual) - 1))],
                    },
                    "within": [],
                    "load": None,
                    "operation": {
                        "key": operation.key,
                        "interval": operation.shares(change.start, change.end),
                        "baseline": operation.shares(*reference),
                    },
                }
            )
    return found


def _current_companions(
    candidates: list[dict[str, Any]],
    channel: str,
    record_of: Callable[[dict[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """The signals that narrow down why a current changed, read at the same time and level.

    The other phases say whether all three moved; the voltage whether the supply moved; the
    active power whether the equipment did more work; the power factor whether the added
    current was working current. 공기압축기 5650's current rose 1.9 times with only its other
    phases beside it, and the answer to "why" could only say the load had risen.
    """
    phase = channel[:2] if channel.startswith(("R상", "S상", "T상")) else None

    def pick(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        # 같은 상의 값이 있으면 그것을, 없으면 세 상의 평균을 쓴다.
        own = [row for row in rows if phase and record_of(row)["channel"].startswith(phase)]
        mean = [row for row in rows if "평균" in record_of(row)["channel"]]
        return next(iter(own or mean or rows), None)

    phases = sorted(
        (
            row
            for row in candidates
            if row["unit"] == "A" and record_of(row)["channel"].startswith(("R상", "S상", "T상"))
        ),
        key=lambda row: record_of(row)["channel"],
    )[:2]
    voltage = pick([row for row in candidates if row["unit"] == "V" and "선간" not in row["label"]])
    power = pick([row for row in candidates if row["unit"] == "W"])
    factor = pick([row for row in candidates if "역률" in row["label"]])
    return [row for row in (*phases, voltage, power, factor) if row is not None]


def related(changed: list[dict[str, Any]], similar: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The other signals shown with one change: the two that moved most and one that held.

    A current in amperes says whether the equipment ran, so one is always included: a stop
    first reads as a power factor falling to 0 and needs its current beside it.
    """
    rows = [*changed[:2], *similar[:1]]
    if not any(row["current_signal"] for row in rows):
        current = next((row for row in [*changed, *similar] if row["current_signal"]), None)
        if current is not None:
            rows.append(current)
    return rows


def _ends_departed(history: DuckLakeAssetHistory, summary: Any) -> dict[str, Any] | None:
    """The signal whose record ends outside its own baseline, judged one signal at a time
    exactly as the 기준 구간 이탈 screen judges the signal it shows.

    Current comes before voltage and other items, then the farthest departure; a signal
    recorded with another item's values for a while is not considered.
    """
    farthest: dict[str, Any] | None = None
    best: tuple[int, float] | None = None
    records = signal_records(
        history, summary.asset_id, _ranked_channels(history, summary.asset_id)[:_ATTENTION_CHANNELS]
    )
    copies = _copies(records)
    for record in records:
        channel = record["channel"]
        if record["key"] in copies:
            continue
        if declared_running_total(
            name=channel,
            unit=record["unit"],
            meaning=interpretation_property(record["interpretation"]),
        ):
            continue
        try:
            judged = find_departures({channel: record["points"]}, baseline="first-30")
            found = latest_departure(judged)
        except LookupError, ValueError:
            continue
        if found is None:
            continue
        candidate = (signal_rank(record["interpretation"]), -(found["distance"] or 0))
        if best is None or candidate < best:
            best = candidate
            scored = next(
                (row for row in judged["channels"] if row["state"] in {"scored", "level-change"}),
                None,
            )
            usual = (
                {
                    "low": scored["median"] - judged["threshold"] * scored["spread"],
                    "high": scored["median"] + judged["threshold"] * scored["spread"],
                }
                if scored
                else None
            )
            farthest = {**found, **record_context(record), "unit": record["unit"], "usual": usual}
    return farthest


def _ranked_channels(history: DuckLakeAssetHistory, asset_id: str) -> list[str]:
    """The asset's channels with current first, then voltage and other declared meanings.

    The attention check reads a capped number of channels; reading them in name order let
    derived items crowd out the current and voltage that show what the equipment did.
    """
    channels = list(history.list_history_channels(asset_id))
    ranks: dict[str, int] = {}
    try:
        snapshot = history.current_snapshot_id()
        for stream in history.list_history_streams(asset_id):
            for candidate in history.list_channel_semantics(
                asset_id,
                source_id=stream.source_id,
                start_at=stream.start_at,
                end_at=stream.end_at + timedelta(seconds=1),
                snapshot_id=snapshot,
            ):
                rank = property_rank(candidate.observed_property)
                ranks[candidate.channel_id] = min(rank, ranks.get(candidate.channel_id, rank))
    except LookupError, ValueError, RuntimeError:
        return channels
    order = {channel: index for index, channel in enumerate(channels)}
    return sorted(channels, key=lambda channel: (ranks.get(channel, 3), order[channel]))


def _first_part(
    points: list[tuple[datetime, datetime, float]],
) -> tuple[datetime, datetime] | None:
    """The first 30% of a record's time, which its changes are judged against."""
    if not points:
        return None
    start, end = points[0][0], max(point[1] for point in points)
    return start, start + (end - start) * BASELINES["first-30"]


def _copies(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Signals recorded with another item's values for a while, per source and point.

    Their departures follow the recording rather than the equipment, so they are named as a
    data issue and kept out of the changes and the attention list.
    """
    found: dict[str, dict[str, Any]] = {}
    for stream in {(record["source_id"], record["point_id"]) for record in records}:
        members = [r for r in records if (r["source_id"], r["point_id"]) == stream]
        found |= copied_spans(
            {r["key"]: r["points"] for r in members},
            declared={r["key"] for r in members if interpretation_property(r["interpretation"])},
        )
    return found


def iso(value: datetime) -> str:
    return value.isoformat()
