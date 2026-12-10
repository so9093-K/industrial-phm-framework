"""DuckLake-backed historical Asset History adapter.

DuckLake is the long-term historical data plane. This adapter deliberately does not
implement callback buffering, retry queues, or ingress durability; those responsibilities
belong to the acquisition spool.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched, pairwise
from math import isfinite
from pathlib import Path
from typing import Any

from industrial_phm.application.analysis_input import ChannelObservation
from industrial_phm.application.asset_history import (
    HistoricalBatchAppendResult,
    HistoricalBatchCommit,
    HistoricalBatchConflictError,
    HistoricalEventTimeBasis,
    HistoricalMeasurement,
    HistoryIngestionMode,
    validate_asset_history_query,
)
from industrial_phm.application.backfill import FileBackfillEvent
from industrial_phm.application.history_retention import RetentionProtection
from industrial_phm.application.measurement_history import (
    PROFILE_QUANTILES,
    SMALL_VALUE_LIMIT,
    HistoryAssetSummary,
    HistoryStream,
    LevelAggregationBucket,
    MeasurementHistoryAggregation,
    MeasurementHistoryBucket,
    MeasurementHistoryPage,
    MeasurementHistoryPoint,
    MeasurementPairGroup,
    MeasurementProfile,
    MultiSignalMeasurementHistoryAggregation,
    MultiSignalMeasurementHistoryBucket,
    PairedXRange,
    ProfileLevel,
    StreamAggregation,
    ValueOccupancy,
    ValueOccupancyBucket,
)
from industrial_phm.application.measurement_semantics import (
    ChannelSemanticBinding,
    ChannelSemanticCandidate,
    parse_channel_semantic_binding,
    serialize_channel_semantic_binding,
)
from industrial_phm.application.opcua_persistent import (
    OpcUaEventTimeBasis,
    OpcUaEventTimeEvidence,
    OpcUaPersistentDataChangeEvent,
)
from industrial_phm.application.source_registration import SourceType
from industrial_phm.application.source_subscription import RegisteredOpcUaDataChangeEvent
from industrial_phm.application.window_coordinator import OpcUaHistoricalEventCursor
from industrial_phm.connectors import OpcUaNodeObservation, OpcUaSubscriptionNotification

_CATALOG_NAME = "phm_history"
_COMMIT_AUTHOR = "industrial-phm"
_COMMIT_EXTRA_SCHEMA = "industrial-phm-history-batch-v1"
# OPC UA commits fingerprint the semantic snapshot too and record this version; an OPC UA
# batch whose stored commit has no version conflicts instead of being recovered.
_OPCUA_FINGERPRINT_VERSION = "opcua-semantic-v2"
_BATCH_PROVENANCE_INDEX_SCHEMA = 1
# Measured expiry cost is about 55 microseconds per snapshot, so a chunk holds the
# catalog lease for roughly a tenth of a second.
_EXPIRE_SNAPSHOTS_PER_LEASE = 2_000
# Measured deletion cost is about 2.7 microseconds per row, so a slice of this many
# live rows holds the lease for roughly a third of a second.
_RETENTION_ROWS_PER_LEASE = 100_000
# A relation's shared x span is split into this many equal ranges; narrow enough that a range
# rarely spans two operating levels of a current.
_PAIR_X_RANGES = 10
# A wide stream can repeat kilobytes of source metadata for millions of observations.
# Keep each metadata join/window small; all channels still share one catalog lease.
_STREAM_CHANNEL_BATCH = 4

_HISTORY_DATA_TABLES = (
    ("raw", "opcua_data_change"),
    ("raw", "file_measurement"),
    ("history", "measurement"),
    ("history", "ingestion_batch"),
)
_SNAPSHOT_FINGERPRINT_TABLES = (
    ("raw", "opcua_data_change", "raw_evidence_id"),
    ("raw", "file_measurement", "raw_evidence_id"),
    ("history", "measurement", "raw_evidence_id"),
    ("history", "ingestion_batch", "batch_id, ingestion_mode"),
)


class MeasurementAggregationLimitError(ValueError):
    """Aggregation contains too many identity/bucket rows; retry a coarser discovery grid."""


class DuckLakeRuntimeUnavailableError(RuntimeError):
    """Raised when the optional DuckDB/DuckLake history runtime is unavailable."""


@dataclass(frozen=True, slots=True)
class DuckLakeInlinedDataFlush:
    """Result of moving catalog-inlined rows into managed Parquet files.

    Flush rewrites physical storage only. Earlier snapshots keep the same rows
    for time travel, and batch commit provenance keeps its original snapshot.
    """

    snapshot_id: int
    flushed_rows: tuple[tuple[str, int], ...]

    @property
    def flushed_row_count(self) -> int:
        return sum(count for _, count in self.flushed_rows)


@dataclass(frozen=True, slots=True)
class DuckLakeRuntimeFingerprint:
    """Runtime versions that affect DuckLake maintenance behavior."""

    duckdb_version: str
    ducklake_extension_version: str | None
    ducklake_installed_from: str | None
    ducklake_install_mode: str | None


@dataclass(frozen=True, slots=True)
class DuckLakeStorageInspection:
    """Physical and logical storage state observed under the catalog lease."""

    snapshot_count: int
    current_snapshot_id: int
    active_data_file_count: int
    active_data_file_bytes: int
    active_file_size_min_bytes: int | None
    active_file_size_median_bytes: int | None
    active_file_size_max_bytes: int | None
    scheduled_for_deletion_count: int
    physical_parquet_file_count: int
    physical_parquet_bytes: int
    catalog_bytes: int


@dataclass(frozen=True, slots=True)
class DuckLakeCompactedTable:
    """One table's output from a merge-adjacent-files operation."""

    schema_name: str
    table_name: str
    files_processed: int
    files_created: int


@dataclass(frozen=True, slots=True)
class DuckLakeCompactionResult:
    """Non-destructive compaction result.

    Compaction may create a new snapshot. It does not expire snapshots or clean
    physical files; earlier snapshot IDs must remain queryable.
    """

    snapshot_before: int
    snapshot_after: int
    duration_seconds: float
    target_file_size_bytes: int
    tables: tuple[DuckLakeCompactedTable, ...]
    storage_before: DuckLakeStorageInspection
    storage_after: DuckLakeStorageInspection

    @property
    def files_processed(self) -> int:
        return sum(table.files_processed for table in self.tables)

    @property
    def files_created(self) -> int:
        return sum(table.files_created for table in self.tables)


@dataclass(frozen=True, slots=True)
class DuckLakeRetentionResult:
    """Live retention outcome: deleted live rows, expired snapshots and removed files.

    FILE rows are never deleted. Snapshots at or after the cutoff, the current
    snapshot and protected snapshots stay queryable. In a dry run nothing changes
    and the counts describe what would be deleted.
    """

    cutoff: datetime
    dry_run: bool
    deleted_observation_count: int
    deleted_measurement_count: int
    deleted_batch_count: int
    protected_observation_count: int
    expired_snapshot_count: int
    kept_protected_snapshot_ids: tuple[int, ...]
    missing_protected_snapshot_ids: tuple[int, ...]
    removed_file_count: int
    storage_before: DuckLakeStorageInspection
    storage_after: DuckLakeStorageInspection


# 저장 시점(snapshot)에 고정한 신호 뜻은 같은 설비·출처·기간·시점이면 언제나 같다.
# 화면을 열 때마다 묻고 한 달치 1분 기록에서 약 1초 걸리므로,
# 같은 질문의 답을 프로세스 안에 최근 것부터 기억해 둔다.
_SEMANTICS_CACHE: OrderedDict[tuple[object, ...], tuple[ChannelSemanticCandidate, ...]] = (
    OrderedDict()
)
_SEMANTICS_CACHE_SIZE = 64
_SEMANTICS_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class DuckLakeAssetHistoryConfig:
    """Local-first DuckLake configuration for the v1 history boundary."""

    catalog_path: Path
    data_path: Path
    catalog_lock_timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.catalog_lock_timeout_seconds, bool)
            or not isinstance(self.catalog_lock_timeout_seconds, (int, float))
            or not isfinite(self.catalog_lock_timeout_seconds)
            or self.catalog_lock_timeout_seconds <= 0
        ):
            raise ValueError("catalog_lock_timeout_seconds must be positive and finite")
        if not isinstance(self.catalog_path, Path):
            raise ValueError("catalog_path must be pathlib.Path")
        if not isinstance(self.data_path, Path):
            raise ValueError("data_path must be pathlib.Path")
        catalog_path = self.catalog_path.expanduser().resolve(strict=False)
        data_path = self.data_path.expanduser().resolve(strict=False)
        if catalog_path == data_path:
            raise ValueError("DuckLake catalog_path and data_path must be distinct")


@contextmanager
def _cache_absent_pandas_import() -> Iterator[None]:
    """Make DuckDB's per-parameter pandas probe fail fast when pandas is absent.

    DuckDB attempts ``import pandas`` for each bound Python value. Without pandas,
    every attempt rescans sys.path; this was about 60% of measured AI-Hub import
    time. A None module entry raises the same ImportError without the scan. It is
    set only while pandas is not importable and removed afterwards.
    """
    if "pandas" in sys.modules or importlib.util.find_spec("pandas") is not None:
        yield
        return
    sys.modules["pandas"] = None  # type: ignore[assignment]
    try:
        yield
    finally:
        if "pandas" in sys.modules and sys.modules["pandas"] is None:
            del sys.modules["pandas"]


class _CatalogTurn:
    """First-come order for one catalog's lease among this process's threads.

    The file lock only polls. A thread that releases and at once reconnects (a long
    calculation's next batch) almost always wins again, so a short read from another screen
    waits out its whole timeout. Threads here take turns in arrival order before the file lock.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._waiting: deque[object] = deque()
        self._busy = False

    def acquire(self, timeout: float) -> bool:
        me = object()
        with self._condition:
            self._waiting.append(me)
            if self._condition.wait_for(lambda: not self._busy and self._waiting[0] is me, timeout):
                self._waiting.popleft()
                self._busy = True
                return True
            self._waiting.remove(me)
            self._condition.notify_all()
            return False

    def release(self) -> None:
        with self._condition:
            self._busy = False
            self._condition.notify_all()


_TURNS: dict[str, _CatalogTurn] = {}
_TURNS_LOCK = threading.Lock()


def _catalog_turn(catalog_path: Path) -> _CatalogTurn:
    with _TURNS_LOCK:
        return _TURNS.setdefault(str(catalog_path), _CatalogTurn())


class _LockedConnection:
    """Keep the local catalog lease until all DuckLake handles are closed."""

    def __init__(self, connection: Any, lock: Any, turn: _CatalogTurn) -> None:
        self._connection = connection
        self._lock = lock
        self._turn = turn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def close(self) -> None:
        try:
            self._connection.close()
        finally:
            try:
                self._lock.release()
            finally:
                self._turn.release()


class DuckLakeAssetHistory:
    """Single-writer DuckLake adapter for OPC UA history and normalized measurements."""

    def __init__(self, config: DuckLakeAssetHistoryConfig) -> None:
        if not isinstance(config, DuckLakeAssetHistoryConfig):
            raise ValueError("config must be DuckLakeAssetHistoryConfig")
        self._config = config

    @property
    def config(self) -> DuckLakeAssetHistoryConfig:
        return self._config

    def initialize(self) -> None:
        """Create the v1 schemas and tables idempotently."""
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
        finally:
            connection.close()

    def get_opcua_batch_commit(
        self,
        events: Sequence[OpcUaPersistentDataChangeEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.LIVE,
    ) -> HistoricalBatchCommit | None:
        """Return an existing identical batch commit, or fail on identity conflict."""
        batch = _validate_opcua_batch_input(
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        )
        fingerprint = _opcua_batch_fingerprint(batch)
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            return self._lookup_existing_batch_commit(
                connection,
                batch_id=batch_id,
                ingestion_mode=ingestion_mode,
                event_count=len(batch),
                fingerprint=fingerprint,
                fingerprint_version=_OPCUA_FINGERPRINT_VERSION,
            )
        finally:
            connection.close()

    def append_or_recover_opcua_batch(
        self,
        events: Sequence[OpcUaPersistentDataChangeEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.LIVE,
    ) -> HistoricalBatchAppendResult:
        """Atomically persist a batch or report recovery of its identical prior commit."""
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            return self._append_or_recover_opcua_batch_with_connection(
                connection,
                events,
                batch_id=batch_id,
                ingestion_mode=ingestion_mode,
            )
        finally:
            connection.close()

    def append_opcua_batch(
        self,
        events: Sequence[OpcUaPersistentDataChangeEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.LIVE,
    ) -> HistoricalBatchCommit:
        """Atomically persist a batch or recover its already committed identical write."""
        return self.append_or_recover_opcua_batch(
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        ).commit

    def _append_opcua_batch_with_connection(
        self,
        connection: Any,
        events: Sequence[OpcUaPersistentDataChangeEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.LIVE,
    ) -> HistoricalBatchCommit:
        """Persist one batch using an already leased/initialized connection."""
        return self._append_or_recover_opcua_batch_with_connection(
            connection,
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        ).commit

    def _append_or_recover_opcua_batch_with_connection(
        self,
        connection: Any,
        events: Sequence[OpcUaPersistentDataChangeEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.LIVE,
    ) -> HistoricalBatchAppendResult:
        """Persist one batch or recover it using an already leased/initialized connection."""
        batch = _validate_opcua_batch_input(
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        )
        fingerprint = _opcua_batch_fingerprint(batch)
        existing = self._lookup_existing_batch_commit(
            connection,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
            event_count=len(batch),
            fingerprint=fingerprint,
            fingerprint_version=_OPCUA_FINGERPRINT_VERSION,
        )
        if existing is not None:
            return HistoricalBatchAppendResult(
                commit=existing,
                recovered_existing_commit=True,
            )
        self._reject_existing_deliveries(connection, batch)

        transaction_open = False
        try:
            connection.execute("BEGIN TRANSACTION")
            transaction_open = True
            connection.execute(
                f"""
                INSERT INTO {_CATALOG_NAME}.history.ingestion_batch
                    (batch_id, ingestion_mode, event_count)
                VALUES (?, ?, ?)
                """,
                [batch_id, ingestion_mode.value, len(batch)],
            )
            _insert_columns(
                connection,
                "raw.opcua_data_change",
                _OPCUA_RAW_COLUMNS,
                [
                    _raw_event_row(
                        event,
                        batch_id=batch_id,
                        ingestion_mode=ingestion_mode,
                    )
                    for event in batch
                ],
            )
            _insert_columns(
                connection,
                "history.measurement",
                _MEASUREMENT_COLUMNS,
                [
                    _measurement_row(
                        event,
                        batch_id=batch_id,
                        ingestion_mode=ingestion_mode,
                    )
                    for event in batch
                ],
            )
            commit_extra_info = _batch_commit_extra_info(
                batch_id=batch_id,
                ingestion_mode=ingestion_mode,
                event_count=len(batch),
                fingerprint=fingerprint,
                fingerprint_version=_OPCUA_FINGERPRINT_VERSION,
            )
            connection.execute(
                f"CALL {_CATALOG_NAME}.set_commit_message("
                + _quote_sql_literal(_COMMIT_AUTHOR)
                + ", "
                + _quote_sql_literal(f"ingestion batch {batch_id}")
                + ", extra_info => "
                + _quote_sql_literal(commit_extra_info)
                + ")"
            )
            connection.execute("COMMIT")
            transaction_open = False
        except Exception:
            if transaction_open:
                connection.execute("ROLLBACK")
            raise

        snapshot_row = connection.execute(
            f"SELECT id FROM {_CATALOG_NAME}.last_committed_snapshot()"
        ).fetchone()
        if snapshot_row is None or snapshot_row[0] is None:
            raise RuntimeError("DuckLake did not report the committed batch snapshot")
        snapshot_id = _require_int(snapshot_row[0], "snapshot_id")

        committed_at = self._snapshot_time_by_id(connection, snapshot_id)

        self._record_batch_snapshot_index(batch_id, snapshot_id)
        return HistoricalBatchAppendResult(
            commit=HistoricalBatchCommit(
                batch_id=batch_id,
                snapshot_id=snapshot_id,
                event_count=len(batch),
                committed_at=committed_at,
            ),
            recovered_existing_commit=False,
        )

    def get_file_batch_commit(
        self,
        events: Sequence[FileBackfillEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.BACKFILL,
    ) -> HistoricalBatchCommit | None:
        """Return an existing identical FILE batch commit, or fail on conflict."""
        batch = _validate_file_batch_input(
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        )
        fingerprint = _file_batch_fingerprint(batch)
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            return self._lookup_existing_batch_commit(
                connection,
                batch_id=batch_id,
                ingestion_mode=ingestion_mode,
                event_count=len(batch),
                fingerprint=fingerprint,
            )
        finally:
            connection.close()

    def append_file_batch(
        self,
        events: Sequence[FileBackfillEvent],
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode = HistoryIngestionMode.BACKFILL,
    ) -> HistoricalBatchCommit:
        """Persist one FILE backfill segment into raw evidence and common measurement history."""
        batch = _validate_file_batch_input(
            events,
            batch_id=batch_id,
            ingestion_mode=ingestion_mode,
        )
        fingerprint = _file_batch_fingerprint(batch)

        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            existing = self._lookup_existing_batch_commit(
                connection,
                batch_id=batch_id,
                ingestion_mode=ingestion_mode,
                event_count=len(batch),
                fingerprint=fingerprint,
            )
            if existing is not None:
                return existing
            self._reject_existing_file_evidence(connection, batch)

            transaction_open = False
            try:
                connection.execute("BEGIN TRANSACTION")
                transaction_open = True
                connection.execute(
                    f"""
                    INSERT INTO {_CATALOG_NAME}.history.ingestion_batch
                        (batch_id, ingestion_mode, event_count)
                    VALUES (?, ?, ?)
                    """,
                    [batch_id, ingestion_mode.value, len(batch)],
                )
                _insert_columns(
                    connection,
                    "raw.file_measurement",
                    _FILE_RAW_COLUMNS,
                    [
                        _file_raw_event_row(
                            event,
                            batch_id=batch_id,
                            ingestion_mode=ingestion_mode,
                        )
                        for event in batch
                    ],
                )
                _insert_columns(
                    connection,
                    "history.measurement",
                    _MEASUREMENT_COLUMNS,
                    [
                        _file_measurement_row(
                            event,
                            batch_id=batch_id,
                            ingestion_mode=ingestion_mode,
                        )
                        for event in batch
                    ],
                )
                commit_extra_info = _batch_commit_extra_info(
                    batch_id=batch_id,
                    ingestion_mode=ingestion_mode,
                    event_count=len(batch),
                    fingerprint=fingerprint,
                )
                connection.execute(
                    f"CALL {_CATALOG_NAME}.set_commit_message("
                    + _quote_sql_literal(_COMMIT_AUTHOR)
                    + ", "
                    + _quote_sql_literal(f"ingestion batch {batch_id}")
                    + ", extra_info => "
                    + _quote_sql_literal(commit_extra_info)
                    + ")"
                )
                connection.execute("COMMIT")
                transaction_open = False
            except Exception:
                if transaction_open:
                    connection.execute("ROLLBACK")
                raise

            return self._last_committed_batch(connection, batch_id, len(batch))
        finally:
            connection.close()

    def query_file_events(self, source_id: str) -> tuple[FileBackfillEvent, ...]:
        """Return raw FILE evidence in deterministic source-time/provenance order."""
        _validate_identifier(source_id, "source_id")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT
                    raw_evidence_id,
                    source_id,
                    asset_id,
                    measurement_point_id,
                    source_file,
                    source_sha256,
                    source_size_bytes,
                    sample_index,
                    channel_id,
                    source_timestamp,
                    value,
                    source_metadata_json
                FROM {_CATALOG_NAME}.raw.file_measurement
                WHERE source_id = ?
                ORDER BY source_timestamp, source_file, sample_index, channel_id, raw_evidence_id
                """,
                [source_id],
            ).fetchall()
        finally:
            connection.close()
        return tuple(_file_event_from_row(row) for row in rows)

    def current_snapshot_id(self) -> int:
        """Return the current DuckLake snapshot for input-range provenance."""
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            row = connection.execute(
                f"SELECT max(snapshot_id) FROM {_CATALOG_NAME}.snapshots()"
            ).fetchone()
        finally:
            connection.close()
        if row is None or row[0] is None:
            return 0
        return _require_int(row[0], "snapshot_id")

    def runtime_fingerprint(self) -> DuckLakeRuntimeFingerprint:
        """Return DuckDB/DuckLake versions used by this history adapter."""
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            version_row = connection.execute("SELECT version()").fetchone()
            extension_row = connection.execute(
                """
                SELECT extension_version, installed_from, install_mode
                FROM duckdb_extensions()
                WHERE extension_name = 'ducklake'
                """
            ).fetchone()
        finally:
            connection.close()
        if version_row is None:
            raise RuntimeError("DuckDB did not report its version")
        if extension_row is None:
            raise RuntimeError("DuckLake extension metadata is unavailable")
        return DuckLakeRuntimeFingerprint(
            duckdb_version=_require_str(version_row[0], "duckdb_version"),
            ducklake_extension_version=_optional_str(
                extension_row[0], "ducklake_extension_version"
            ),
            ducklake_installed_from=_optional_str(extension_row[1], "ducklake_installed_from"),
            ducklake_install_mode=_optional_str(extension_row[2], "ducklake_install_mode"),
        )

    def inspect_storage(self) -> DuckLakeStorageInspection:
        """Inspect active/logical and physical storage without mutating history."""
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            return self._inspect_storage_with_connection(connection)
        finally:
            connection.close()

    def snapshot_evidence_fingerprint(self, snapshot_id: int) -> str:
        """Hash canonical raw/history rows visible at one existing snapshot."""
        _validate_non_negative_int(snapshot_id, "snapshot_id")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            try:
                self._snapshot_time_by_id(connection, snapshot_id)
            except RuntimeError as error:
                raise ValueError(f"history snapshot does not exist: {snapshot_id}") from error

            digest = hashlib.sha256()
            for schema, table, order_by in _SNAPSHOT_FINGERPRINT_TABLES:
                cursor = connection.execute(
                    f"SELECT * FROM {_CATALOG_NAME}.{schema}.{table} "
                    f"AT (VERSION => {snapshot_id}) ORDER BY {order_by}"
                )
                columns = [description[0] for description in cursor.description]
                digest.update(
                    json.dumps(
                        [schema, table, columns],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode()
                )
                while True:
                    rows = cursor.fetchmany(1000)
                    if not rows:
                        break
                    for row in rows:
                        digest.update(
                            json.dumps(
                                [_canonical_fingerprint_value(value) for value in row],
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ).encode()
                        )
            return digest.hexdigest()
        finally:
            connection.close()

    def compact_adjacent_files(
        self,
        *,
        max_compacted_files: int,
        target_file_size_bytes: int,
        min_file_size_bytes: int | None = None,
        max_file_size_bytes: int | None = None,
    ) -> DuckLakeCompactionResult:
        """Merge active adjacent Parquet files without expiring snapshots or deleting files.

        Each DuckLake table is compacted in a separate provider call and connection.
        This deliberately releases the local catalog lease between tables so writer
        availability and native-memory working sets are not coupled to a whole-catalog
        compaction. The operation is therefore not cross-table atomic; each completed
        DuckLake call remains a valid snapshot and a retry safely continues remaining
        eligible files.

        max_compacted_files follows DuckLake's provider contract: it limits the
        number of compaction output operations produced per table, not the number
        of input files merged into one output. target_file_size_bytes is an explicit,
        persistent physical-layout policy for future writes/compactions, not a
        retention policy. Resource bounds are established by measured scale tests.
        """
        _validate_positive_int(max_compacted_files, "max_compacted_files")
        _validate_positive_int(target_file_size_bytes, "target_file_size_bytes")
        _validate_optional_positive_int(min_file_size_bytes, "min_file_size_bytes")
        _validate_optional_positive_int(max_file_size_bytes, "max_file_size_bytes")
        if (
            min_file_size_bytes is not None
            and max_file_size_bytes is not None
            and min_file_size_bytes >= max_file_size_bytes
        ):
            raise ValueError("min_file_size_bytes must be less than max_file_size_bytes")

        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            connection.execute(
                f"CALL {_CATALOG_NAME}.set_option('target_file_size', "
                + _quote_sql_literal(f"{target_file_size_bytes}B")
                + ")"
            )
            storage_before = self._inspect_storage_with_connection(connection)
            snapshot_before = storage_before.current_snapshot_id
        finally:
            connection.close()

        options = [f"max_compacted_files => {max_compacted_files}"]
        if min_file_size_bytes is not None:
            options.append(f"min_file_size => {min_file_size_bytes}")
        if max_file_size_bytes is not None:
            options.append(f"max_file_size => {max_file_size_bytes}")

        rows: list[tuple[object, object, object, object]] = []
        started = time.perf_counter()
        for schema, table in _HISTORY_DATA_TABLES:
            connection = self._connect()
            try:
                self._ensure_initialized(connection)
                table_rows = connection.execute(
                    f"CALL ducklake_merge_adjacent_files('{_CATALOG_NAME}', "
                    + _quote_sql_literal(table)
                    + ", schema => "
                    + _quote_sql_literal(schema)
                    + ", "
                    + ", ".join(options)
                    + ")"
                ).fetchall()
                rows.extend(table_rows)
            finally:
                connection.close()
        duration_seconds = time.perf_counter() - started
        storage_after = self.inspect_storage()

        tables = tuple(
            DuckLakeCompactedTable(
                schema_name=_require_str(schema, "schema_name"),
                table_name=_require_str(table, "table_name"),
                files_processed=_require_int(files_processed, "files_processed"),
                files_created=_require_int(files_created, "files_created"),
            )
            for schema, table, files_processed, files_created in rows
        )
        return DuckLakeCompactionResult(
            snapshot_before=snapshot_before,
            snapshot_after=storage_after.current_snapshot_id,
            duration_seconds=duration_seconds,
            target_file_size_bytes=target_file_size_bytes,
            tables=tables,
            storage_before=storage_before,
            storage_after=storage_after,
        )

    def apply_live_retention(
        self,
        *,
        cutoff: datetime,
        protection: RetentionProtection,
        dry_run: bool = False,
    ) -> DuckLakeRetentionResult:
        """Delete live OPC UA evidence older than cutoff, then reclaim its storage.

        Live rows are selected by event time (receive time when the event time is
        unknown); rows in a protected source range are kept. FILE rows are never
        deleted. Then snapshots taken before the cutoff are expired except the
        current and protected ones, and files no snapshot references are removed.
        Live files are written in time order, so a file is removed once every row in
        it has passed the cutoff; a file that also holds newer or FILE rows keeps its
        deleted rows physically, hidden from every retained snapshot. Files are not
        rewritten: DuckLake ``rewrite_data_files`` (extension d8a1881e) was measured
        to change earlier snapshots' values of rows deleted from flushed files, which
        would break protected evidence. Deleted catalog-inlined rows are purged by a
        final flush. Each step holds the catalog lease only for itself, like
        compaction; an interrupted run leaves a valid state and a rerun continues.
        Deletion runs in event-time slices of about _RETENTION_ROWS_PER_LEASE rows on
        whole minutes (a minute holding more is one slice) and expiry in chunks of
        _EXPIRE_SNAPSHOTS_PER_LEASE snapshots. Slice discovery (one read of the
        rows before the cutoff), the snapshot listing, cleanup and the flush each
        still take one lease whose length grows with the state they read. A batch
        whose live rows were all deleted is forgotten, so a late retry stores it
        again and the next run deletes it. An exact retry of a batch with rows left
        whose commit snapshot expired fails explicitly instead of writing a duplicate.
        """
        if not isinstance(cutoff, datetime) or cutoff.utcoffset() is None:
            raise ValueError("cutoff must be timezone-aware")
        if not isinstance(protection, RetentionProtection):
            raise ValueError("protection must be RetentionProtection")
        if not isinstance(dry_run, bool):
            raise ValueError("dry_run must be boolean")

        storage_before = self.inspect_storage()
        deleted_observations = protected_observations = deleted_measurements = 0
        event_counts: dict[str, int] = {}
        deleted_by_batch: dict[str, int] = {}
        protected_batches: set[str] = set()
        forgotten: set[str] = set()
        # Rows are deleted in event-time slices, one lease each, so the delete work
        # of a backlog is split instead of held under one lease.
        for timed, low, high in self._retention_slices(cutoff):
            connection = self._connect()
            try:
                self._ensure_initialized(connection)
                self._create_retention_candidates(
                    connection, protection, timed=timed, low=low, high=high
                )
                counts = connection.execute(
                    "SELECT count(*) FILTER (WHERE NOT protected), "
                    "count(*) FILTER (WHERE protected) FROM retention_candidate"
                ).fetchone()
                if counts is None:
                    raise RuntimeError("DuckLake did not report retention candidates")
                deleted_observations += _require_int(counts[0], "deleted_observation_count")
                protected_observations += _require_int(counts[1], "protected_observation_count")
                batches = connection.execute(
                    "SELECT batch_id, count(*) FILTER (WHERE NOT protected), bool_or(protected) "
                    "FROM retention_candidate GROUP BY batch_id"
                ).fetchall()
                for batch_id, deleted, any_protected in batches:
                    key = str(batch_id)
                    deleted_by_batch[key] = deleted_by_batch.get(key, 0) + int(deleted)
                    if any_protected:
                        protected_batches.add(key)
                event_counts.update(
                    (str(batch_id), int(count))
                    for batch_id, count in connection.execute(
                        "SELECT batch_id, event_count "
                        f"FROM {_CATALOG_NAME}.history.ingestion_batch "
                        "WHERE batch_id IN (SELECT unnest(?::VARCHAR[]))",
                        [[str(row[0]) for row in batches]],
                    ).fetchall()
                )
                # A batch whose recorded events are all deleted in this run is forgotten.
                complete = sorted(
                    str(row[0])
                    for row in batches
                    if str(row[0]) not in protected_batches
                    and str(row[0]) not in forgotten
                    and deleted_by_batch[str(row[0])] == event_counts.get(str(row[0]))
                )
                deleted_measurements += self._delete_retention_candidates(
                    connection,
                    timed=timed,
                    low=low,
                    high=high,
                    forgotten_batches=complete,
                    dry_run=dry_run,
                    message=f"live retention before {cutoff.isoformat()}",
                )
                forgotten.update(complete)
            finally:
                connection.close()

        # Batches that lost rows in an earlier run as well are forgotten once none of
        # their rows remain; their stored rows are counted once per run.
        pending = sorted(
            batch_id
            for batch_id, deleted in deleted_by_batch.items()
            if batch_id not in forgotten and batch_id not in protected_batches and deleted
        )
        if pending:
            connection = self._connect()
            try:
                self._ensure_initialized(connection)
                stored = dict(
                    connection.execute(
                        f"""
                        SELECT batch_id, count(*)
                        FROM {_CATALOG_NAME}.raw.opcua_data_change
                        WHERE batch_id IN (SELECT unnest(?::VARCHAR[]))
                        GROUP BY batch_id
                        """,
                        [pending],
                    ).fetchall()
                )
                emptied = [
                    batch_id
                    for batch_id in pending
                    if int(stored.get(batch_id, 0))
                    == (deleted_by_batch[batch_id] if dry_run else 0)
                ]
                if emptied and not dry_run:
                    connection.execute("BEGIN TRANSACTION")
                    try:
                        connection.execute(
                            f"DELETE FROM {_CATALOG_NAME}.history.ingestion_batch "
                            "WHERE batch_id IN (SELECT unnest(?::VARCHAR[]))",
                            [emptied],
                        )
                        connection.execute(
                            f"CALL {_CATALOG_NAME}.set_commit_message("
                            + _quote_sql_literal(_COMMIT_AUTHOR)
                            + ", "
                            + _quote_sql_literal(f"live retention before {cutoff.isoformat()}")
                            + ")"
                        )
                        connection.execute("COMMIT")
                    except Exception:
                        connection.execute("ROLLBACK")
                        raise
                forgotten.update(emptied)
            finally:
                connection.close()
        deleted_batches = len(forgotten)

        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            snapshots = connection.execute(
                f"SELECT snapshot_id, snapshot_time FROM {_CATALOG_NAME}.snapshots()"
            ).fetchall()
        finally:
            connection.close()
        snapshot_times = {
            _require_int(row[0], "snapshot_id"): _require_datetime(row[1], "snapshot_time")
            for row in snapshots
        }
        current = max(snapshot_times)
        expire = sorted(
            snapshot_id
            for snapshot_id, snapshot_time in snapshot_times.items()
            if snapshot_time < cutoff
            and snapshot_id != current
            and snapshot_id not in protection.snapshot_ids
        )
        removed = 0
        if not dry_run:
            # Expiry holds the lease in proportion to the snapshots it expires, so a
            # backlog is expired in bounded chunks with the lease released between
            # them; a collector append waits for one chunk, not the whole backlog.
            for start in range(0, len(expire), _EXPIRE_SNAPSHOTS_PER_LEASE):
                connection = self._connect()
                try:
                    self._ensure_initialized(connection)
                    connection.execute(
                        f"CALL ducklake_expire_snapshots('{_CATALOG_NAME}', "
                        "versions => ?::UBIGINT[])",
                        [expire[start : start + _EXPIRE_SNAPSHOTS_PER_LEASE]],
                    )
                finally:
                    connection.close()
            connection = self._connect()
            try:
                self._ensure_initialized(connection)
                removed = len(
                    connection.execute(
                        f"CALL ducklake_cleanup_old_files('{_CATALOG_NAME}', cleanup_all => true)"
                    ).fetchall()
                )
            finally:
                connection.close()
            # Deleted catalog-inlined rows stay in the catalog until a flush, which
            # moves the remaining inlined rows to Parquet and empties those tables.
            self.flush_inlined_data()
        storage_after = self.inspect_storage()

        return DuckLakeRetentionResult(
            cutoff=cutoff,
            dry_run=dry_run,
            deleted_observation_count=deleted_observations,
            deleted_measurement_count=deleted_measurements,
            deleted_batch_count=deleted_batches,
            protected_observation_count=protected_observations,
            expired_snapshot_count=len(expire),
            kept_protected_snapshot_ids=tuple(
                sorted(item for item in protection.snapshot_ids if item in snapshot_times)
            ),
            missing_protected_snapshot_ids=tuple(
                sorted(item for item in protection.snapshot_ids if item not in snapshot_times)
            ),
            removed_file_count=removed,
            storage_before=storage_before,
            storage_after=storage_after,
        )

    def _inspect_storage_with_connection(self, connection: Any) -> DuckLakeStorageInspection:
        snapshot_row = connection.execute(
            f"SELECT count(*), max(snapshot_id) FROM {_CATALOG_NAME}.snapshots()"
        ).fetchone()
        if snapshot_row is None:
            raise RuntimeError("DuckLake snapshot metadata is unavailable")
        snapshot_count = _require_int(snapshot_row[0], "snapshot_count")
        current_snapshot_id = (
            0 if snapshot_row[1] is None else _require_int(snapshot_row[1], "current_snapshot_id")
        )

        active_sizes: list[int] = []
        for schema, table in _HISTORY_DATA_TABLES:
            rows = connection.execute(
                f"SELECT data_file_size_bytes FROM ducklake_list_files("
                f"'{_CATALOG_NAME}', '{table}', schema => '{schema}')"
            ).fetchall()
            active_sizes.extend(
                _require_int(row[0], "data_file_size_bytes") for row in rows if row[0] is not None
            )
        active_sizes.sort()
        active_count = len(active_sizes)
        active_bytes = sum(active_sizes)
        minimum: int | None
        median: int | None
        maximum: int | None
        if active_sizes:
            minimum = active_sizes[0]
            median = active_sizes[(active_count - 1) // 2]
            maximum = active_sizes[-1]
        else:
            minimum = median = maximum = None

        catalog_path = self._config.catalog_path.expanduser().resolve(strict=False)
        scheduled_row = connection.execute(
            "SELECT count(*) FROM sqlite_scan("
            + _quote_sql_literal(str(catalog_path))
            + ", 'ducklake_files_scheduled_for_deletion')"
        ).fetchone()
        if scheduled_row is None:
            raise RuntimeError("DuckLake scheduled-deletion metadata is unavailable")
        scheduled = _require_int(scheduled_row[0], "scheduled_for_deletion_count")

        data_path = self._config.data_path.expanduser().resolve(strict=False)
        physical_files = tuple(data_path.rglob("*.parquet"))
        return DuckLakeStorageInspection(
            snapshot_count=snapshot_count,
            current_snapshot_id=current_snapshot_id,
            active_data_file_count=active_count,
            active_data_file_bytes=active_bytes,
            active_file_size_min_bytes=minimum,
            active_file_size_median_bytes=median,
            active_file_size_max_bytes=maximum,
            scheduled_for_deletion_count=scheduled,
            physical_parquet_file_count=len(physical_files),
            physical_parquet_bytes=sum(path.stat().st_size for path in physical_files),
            catalog_bytes=catalog_path.stat().st_size if catalog_path.is_file() else 0,
        )

    def flush_inlined_data(self) -> DuckLakeInlinedDataFlush:
        """Move rows DuckLake inlined into the SQLite catalog to Parquet.

        DuckLake keeps a commit's rows for one table in the catalog when there are
        at most 10 of them (its default inlining limit); larger commits are written
        as Parquet. Small live commits and every ingestion-batch row therefore
        accumulate as catalog rows until flushed. The flush holds the same local
        catalog lease as writers and readers.
        """
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"CALL ducklake_flush_inlined_data('{_CATALOG_NAME}')"
            ).fetchall()
            snapshot = connection.execute(
                f"SELECT max(snapshot_id) FROM {_CATALOG_NAME}.snapshots()"
            ).fetchone()
        finally:
            connection.close()
        flushed = tuple(
            sorted(
                (
                    f"{_require_str(schema, 'schema')}.{_require_str(table, 'table')}",
                    _require_int(count, "flushed_rows"),
                )
                for schema, table, count in rows
            )
        )
        if snapshot is None or snapshot[0] is None:
            raise RuntimeError("DuckLake did not report a snapshot after flush")
        return DuckLakeInlinedDataFlush(_require_int(snapshot[0], "snapshot_id"), flushed)

    def query_opcua_events(
        self,
        source_id: str,
    ) -> tuple[OpcUaPersistentDataChangeEvent, ...]:
        """Return one source's raw events in deterministic durable-ingestion order."""
        _validate_identifier(source_id, "source_id")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT
                    source_id,
                    asset_id,
                    endpoint_url,
                    measurement_point_id,
                    channel_id,
                    node_id,
                    value,
                    status_code,
                    status_good,
                    status_text,
                    variant_type,
                    source_timestamp,
                    server_timestamp,
                    received_at,
                    ingested_at,
                    event_at,
                    event_time_basis,
                    collection_index,
                    connection_epoch,
                    event_index,
                    replayed,
                    semantic_binding_json
                FROM {_CATALOG_NAME}.raw.opcua_data_change
                WHERE source_id = ?
                ORDER BY ingested_at, connection_epoch, event_index, raw_evidence_id
                """,
                [source_id],
            ).fetchall()
        finally:
            connection.close()

        return tuple(_opcua_event_from_row(row) for row in rows)

    def query_opcua_events_after(
        self,
        source_id: str,
        *,
        cursor: OpcUaHistoricalEventCursor | None,
        limit: int,
    ) -> tuple[OpcUaPersistentDataChangeEvent, ...]:
        """Return the first bounded page or one page after a durable cursor."""
        _validate_identifier(source_id, "source_id")
        if cursor is not None and not isinstance(cursor, OpcUaHistoricalEventCursor):
            raise ValueError("cursor must be OpcUaHistoricalEventCursor when provided")
        _validate_positive_int(limit, "limit")
        if limit > 10000:
            raise ValueError("limit must not exceed 10000")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            if cursor is None:
                rows = connection.execute(
                    f"""
                    SELECT
                        source_id, asset_id, endpoint_url, measurement_point_id,
                        channel_id, node_id, value, status_code, status_good,
                        status_text, variant_type, source_timestamp, server_timestamp,
                        received_at, ingested_at, event_at, event_time_basis,
                        collection_index, connection_epoch, event_index, replayed,
                        semantic_binding_json
                    FROM {_CATALOG_NAME}.raw.opcua_data_change
                    WHERE source_id = ?
                    ORDER BY ingested_at, connection_epoch, event_index, raw_evidence_id
                    LIMIT ?
                    """,
                    [source_id, limit],
                ).fetchall()
            else:
                rows = connection.execute(
                    f"""
                    SELECT
                        source_id,
                        asset_id,
                        endpoint_url,
                        measurement_point_id,
                        channel_id,
                        node_id,
                        value,
                        status_code,
                        status_good,
                        status_text,
                        variant_type,
                        source_timestamp,
                        server_timestamp,
                        received_at,
                        ingested_at,
                        event_at,
                        event_time_basis,
                        collection_index,
                        connection_epoch,
                        event_index,
                        replayed,
                        semantic_binding_json
                    FROM {_CATALOG_NAME}.raw.opcua_data_change
                    WHERE source_id = ?
                      AND (
                            ingested_at > ?
                         OR (ingested_at = ? AND connection_epoch > ?)
                         OR (
                                ingested_at = ?
                            AND connection_epoch = ?
                            AND event_index > ?
                         )
                      )
                    ORDER BY ingested_at, connection_epoch, event_index, raw_evidence_id
                    LIMIT ?
                    """,
                    [
                        source_id,
                        cursor.ingested_at,
                        cursor.ingested_at,
                        cursor.connection_epoch,
                        cursor.ingested_at,
                        cursor.connection_epoch,
                        cursor.event_index,
                        limit,
                    ],
                ).fetchall()
        finally:
            connection.close()
        return tuple(_opcua_event_from_row(row) for row in rows)

    def query_opcua_events_from_event_time(
        self,
        source_id: str,
        *,
        start_at: datetime | None,
    ) -> tuple[OpcUaPersistentDataChangeEvent, ...]:
        """Return a restart tail ordered by durable ingestion.

        When start_at is provided, timing-unavailable events are excluded because
        they cannot belong to an event-time window. The continuous cursor will
        still observe future timing-unavailable events after bootstrap.
        """
        _validate_identifier(source_id, "source_id")
        if start_at is not None and (
            not isinstance(start_at, datetime) or start_at.utcoffset() is None
        ):
            raise ValueError("start_at must be timezone-aware when provided")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            if start_at is None:
                rows = connection.execute(
                    f"""
                    SELECT
                        source_id, asset_id, endpoint_url, measurement_point_id,
                        channel_id, node_id, value, status_code, status_good,
                        status_text, variant_type, source_timestamp, server_timestamp,
                        received_at, ingested_at, event_at, event_time_basis,
                        collection_index, connection_epoch, event_index, replayed,
                        semantic_binding_json
                    FROM {_CATALOG_NAME}.raw.opcua_data_change
                    WHERE source_id = ?
                    ORDER BY ingested_at, connection_epoch, event_index, raw_evidence_id
                    """,
                    [source_id],
                ).fetchall()
            else:
                rows = connection.execute(
                    f"""
                    SELECT
                        source_id, asset_id, endpoint_url, measurement_point_id,
                        channel_id, node_id, value, status_code, status_good,
                        status_text, variant_type, source_timestamp, server_timestamp,
                        received_at, ingested_at, event_at, event_time_basis,
                        collection_index, connection_epoch, event_index, replayed,
                        semantic_binding_json
                    FROM {_CATALOG_NAME}.raw.opcua_data_change
                    WHERE source_id = ?
                      AND event_at IS NOT NULL
                      AND event_at >= ?
                    ORDER BY ingested_at, connection_epoch, event_index, raw_evidence_id
                    """,
                    [source_id, start_at],
                ).fetchall()
        finally:
            connection.close()
        return tuple(_opcua_event_from_row(row) for row in rows)

    def get_opcua_event(
        self,
        source_id: str,
        *,
        connection_epoch: int,
        event_index: int,
    ) -> OpcUaPersistentDataChangeEvent | None:
        """Restore one raw OPC UA delivery by its application-local identity."""
        _validate_identifier(source_id, "source_id")
        _validate_positive_int(connection_epoch, "connection_epoch")
        _validate_non_negative_int(event_index, "event_index")
        raw_evidence_id = _raw_evidence_id_from_identity(
            source_id,
            connection_epoch,
            event_index,
        )

        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            row = connection.execute(
                f"""
                SELECT
                    source_id,
                    asset_id,
                    endpoint_url,
                    measurement_point_id,
                    channel_id,
                    node_id,
                    value,
                    status_code,
                    status_good,
                    status_text,
                    variant_type,
                    source_timestamp,
                    server_timestamp,
                    received_at,
                    ingested_at,
                    event_at,
                    event_time_basis,
                    collection_index,
                    connection_epoch,
                    event_index,
                    replayed,
                    semantic_binding_json
                FROM {_CATALOG_NAME}.raw.opcua_data_change
                WHERE raw_evidence_id = ?
                """,
                [raw_evidence_id],
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            return None
        return _opcua_event_from_row(row)

    def query_measurements(
        self,
        asset_id: str,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> tuple[HistoricalMeasurement, ...]:
        """Return normalized measurements in event-time order for one asset."""
        validate_asset_history_query(
            asset_id,
            start_at=start_at,
            end_at=end_at,
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT
                    raw_evidence_id,
                    source_id,
                    source_type,
                    asset_id,
                    measurement_point_id,
                    channel_id,
                    event_time_basis,
                    event_at,
                    value,
                    status_good,
                    ingestion_mode
                FROM {_CATALOG_NAME}.history.measurement
                WHERE asset_id = ?
                  AND event_at IS NOT NULL
                  AND event_at >= ?
                  AND event_at < ?
                ORDER BY event_at, raw_evidence_id
                """,
                [asset_id, start_at, end_at],
            ).fetchall()
        finally:
            connection.close()

        return tuple(_historical_measurement_from_row(row) for row in rows)

    def list_history_assets(self, *, limit: int = 1000) -> tuple[HistoryAssetSummary, ...]:
        """Discover a bounded asset population that actually has addressable history."""
        _validate_positive_int(limit, "limit")
        if limit > 1000:
            raise ValueError("asset discovery limit must not exceed 1000")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT asset_id, min(event_at), max(event_at), count(*)
                FROM {_CATALOG_NAME}.history.measurement
                WHERE event_at IS NOT NULL GROUP BY asset_id ORDER BY asset_id LIMIT ?
            """,
                [limit + 1],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > limit:
            raise ValueError("history asset discovery exceeds limit; use a narrower catalog")
        return tuple(
            HistoryAssetSummary(
                _require_str(r[0], "asset_id"),
                _require_datetime(r[1], "start_at"),
                _require_datetime(r[2], "end_at"),
                _require_int(r[3], "measurement_count"),
            )
            for r in rows
        )

    def list_history_channels(self, asset_id: str) -> tuple[str, ...]:
        _validate_identifier(asset_id, "asset_id")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT DISTINCT channel_id FROM {_CATALOG_NAME}.history.measurement
                WHERE asset_id = ? ORDER BY channel_id LIMIT 1001
            """,
                [asset_id],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > 1000:
            raise ValueError("history channel discovery exceeds 1000 channels")
        return tuple(_require_str(row[0], "channel_id") for row in rows)

    def history_channel_extent(
        self, asset_id: str, channel_ids: Sequence[str], *, snapshot_id: int | None = None
    ) -> tuple[datetime, datetime] | None:
        """First and last stored event of these channels, so a view can span the whole record."""
        _validate_identifier(asset_id, "asset_id")
        channels = tuple(channel_ids)
        if not channels:
            raise ValueError("channel_ids must not be empty")
        for channel in channels:
            _validate_identifier(channel, "channel_id")
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            row = connection.execute(
                f"""
                SELECT min(event_at), max(event_at) FROM {_CATALOG_NAME}.history.measurement {at}
                WHERE asset_id = ? AND event_at IS NOT NULL
                  AND channel_id IN ({", ".join("?" for _ in channels)})
            """,
                [asset_id, *channels],
            ).fetchone()
        finally:
            connection.close()
        if row is None or row[0] is None:
            return None
        return _require_datetime(row[0], "start_at"), _require_datetime(row[1], "end_at")

    def history_stream_extent(
        self,
        asset_id: str,
        *,
        source_id: str,
        measurement_point_id: str | None,
        channel_ids: Sequence[str],
        after: datetime | None,
        snapshot_id: int,
    ) -> tuple[datetime, datetime] | None:
        """First event at or after `after` and last event of one stream's channels at a snapshot.

        The same (asset, source, point, channels) population a history-window step reads, so a
        window is judged complete, and a gap is skipped, by that stream's own observations.
        """
        _validate_identifier(asset_id, "asset_id")
        _validate_identifier(source_id, "source_id")
        if measurement_point_id is not None:
            _validate_identifier(measurement_point_id, "measurement_point_id")
        channels = list(channel_ids)
        if not channels:
            raise ValueError("channel_ids must not be empty")
        for channel in channels:
            _validate_identifier(channel, "channel_id")
        if after is not None and after.utcoffset() is None:
            raise ValueError("after must be timezone-aware")
        snapshot = _require_int(snapshot_id, "snapshot_id")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            row = connection.execute(
                f"""
                SELECT min(event_at) FILTER (WHERE ? IS NULL OR event_at >= ?), max(event_at)
                FROM {_CATALOG_NAME}.history.measurement AT (VERSION => {snapshot})
                WHERE asset_id = ? AND source_id = ? AND event_at IS NOT NULL
                  AND measurement_point_id IS NOT DISTINCT FROM ?
                  AND channel_id IN (SELECT unnest(?::VARCHAR[]))
            """,
                [after, after, asset_id, source_id, measurement_point_id, channels],
            ).fetchone()
        finally:
            connection.close()
        if row is None or row[0] is None:
            return None
        return _require_datetime(row[0], "first_at"), _require_datetime(row[1], "last_at")

    def list_history_streams(
        self, asset_id: str, *, snapshot_id: int | None = None
    ) -> tuple[HistoryStream, ...]:
        """Each (source, point) stream of an asset with the channels and period it holds."""
        _validate_identifier(asset_id, "asset_id")
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                SELECT source_id, measurement_point_id, channel_id, min(event_at), max(event_at),
                    min(event_at) FILTER (WHERE value IS NOT NULL)
                FROM {_CATALOG_NAME}.history.measurement {at}
                WHERE asset_id = ? AND event_at IS NOT NULL
                GROUP BY source_id, measurement_point_id, channel_id
                ORDER BY source_id, measurement_point_id NULLS FIRST, channel_id LIMIT 1001
            """,
                [asset_id],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > 1000:
            raise ValueError("history stream discovery exceeds 1000 channels")
        streams: dict[
            tuple[str, str | None], list[tuple[str, datetime, datetime, datetime | None]]
        ] = {}
        for source, point, channel, first, last, valued in rows:
            key = (_require_str(source, "source_id"), _optional_str(point, "measurement_point_id"))
            streams.setdefault(key, []).append(
                (
                    _require_str(channel, "channel_id"),
                    _require_datetime(first, "start_at"),
                    _require_datetime(last, "end_at"),
                    None if valued is None else _require_datetime(valued, "valued_since"),
                )
            )
        return tuple(
            HistoryStream(
                source_id=source,
                measurement_point_id=point,
                channels=tuple(channel for channel, _, _, _ in items),
                start_at=min(first for _, first, _, _ in items),
                end_at=max(last for _, _, last, _ in items),
                valued_since=tuple((channel, valued) for channel, _, _, valued in items),
            )
            for (source, point), items in streams.items()
        )

    def query_measurement_page(
        self,
        asset_id: str,
        *,
        start_at: datetime,
        end_at: datetime,
        channel_id: str,
        point_budget: int = 2000,
        latest: bool = False,
    ) -> MeasurementHistoryPage:
        """Bounded raw points, with conflicts assessed before the response is limited.

        No interpolation, alignment, aggregation or cross-source deduplication.
        A conflict is multiple values (including null) for one source/point/channel/time.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(channel_id, "channel_id")
        _validate_positive_int(point_budget, "point_budget")
        if point_budget > 10000:
            raise ValueError("point_budget must not exceed 10000")
        if not isinstance(latest, bool):
            raise ValueError("latest must be boolean")
        direction = "DESC" if latest else "ASC"
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                WITH raw_file AS (
                    -- FILE raw rows share the measurement asset/channel/time. Filter
                    -- before the outer join so it never builds on the whole raw table;
                    -- equality-only join keys keep it a hash join.
                    SELECT raw_evidence_id, 'file' AS source_type, source_metadata_json,
                        source_file, source_sha256
                    FROM {_CATALOG_NAME}.raw.file_measurement
                    WHERE asset_id = ? AND channel_id = ?
                        AND source_timestamp >= ? AND source_timestamp < ?
                    UNION ALL
                    {_opcua_display_metadata_sql(upper_bound=True)}
                ), selected AS (
                    SELECT *,
                        count(DISTINCT value) OVER identity_window
                        + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END) OVER identity_window
                        > 1 AS conflict
                    FROM {_CATALOG_NAME}.history.measurement
                    WHERE asset_id = ? AND channel_id = ? AND event_at >= ? AND event_at < ?
                    WINDOW identity_window AS (
                        PARTITION BY source_id, measurement_point_id, channel_id, event_at
                    )
                ), bounded AS (
                    SELECT * FROM selected ORDER BY event_at {direction}, raw_evidence_id LIMIT ?
                )
                SELECT m.raw_evidence_id, m.source_id, m.source_type, m.asset_id,
                    m.measurement_point_id, m.channel_id, m.event_time_basis, m.event_at,
                    m.value, m.status_good, m.ingestion_mode, m.conflict, f.source_metadata_json,
                    f.source_file, f.source_sha256
                FROM bounded m LEFT JOIN raw_file f
                    ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                ORDER BY m.event_at {direction}, m.raw_evidence_id
            """,
                [*(asset_id, channel_id, start_at, end_at) * 3, point_budget + 1],
            ).fetchall()
        finally:
            connection.close()
        return MeasurementHistoryPage(
            points=tuple(
                MeasurementHistoryPoint(
                    _historical_measurement_from_row(row[:11]),
                    _require_bool(row[11], "conflict"),
                    _optional_str(row[12], "source_metadata_json"),
                    _optional_str(row[13], "source_file"),
                    _optional_str(row[14], "source_sha256"),
                )
                for row in sorted(rows[:point_budget], key=lambda row: (row[7], row[0]))
            ),
            truncated=len(rows) > point_budget,
            point_budget=point_budget,
        )

    def query_multi_signal_measurement_aggregation(
        self,
        asset_id: str,
        *,
        channel_ids: Sequence[str],
        start_at: datetime,
        end_at: datetime,
        bucket_count: int = 120,
        source_id: str | None = None,
        measurement_point_id: str | None = None,
        interpretation_json: str | None = None,
        snapshot_id: int | None = None,
    ) -> MultiSignalMeasurementHistoryAggregation:
        """Bounded small-multiple buckets for several channels on one event-time axis.

        Channel/source/measurement-point/interpretation identities stay separate.
        Null, protocol non-good and conflicting observations are counted but excluded
        from min/max/mean. No interpolation or cross-channel normalization is performed.
        """

        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        channels = tuple(dict.fromkeys(channel_ids))
        if not channels:
            raise ValueError("channel_ids must not be empty")
        if len(channels) > 8:
            raise ValueError("multi-signal trend supports at most 8 channels")
        for channel_id in channels:
            _validate_identifier(channel_id, "channel_id")
        _validate_positive_int(bucket_count, "bucket_count")
        if bucket_count > 1000:
            raise ValueError("bucket_count must not exceed 1000")
        width = (end_at - start_at).total_seconds() / bucket_count
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                WITH selected AS (
                    SELECT *,
                        count(DISTINCT value) OVER identity_window
                        + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END) OVER identity_window
                        > 1 AS conflict
                    FROM {_CATALOG_NAME}.history.measurement {at}
                    WHERE asset_id = ?
                        AND channel_id IN (SELECT unnest(?::VARCHAR[]))
                        AND event_at >= ? AND event_at < ?
                        AND (? IS NULL OR (source_id = ?
                            AND measurement_point_id IS NOT DISTINCT FROM ?))
                    WINDOW identity_window AS (
                        PARTITION BY source_id, measurement_point_id, channel_id, event_at
                    )
                ), raw_metadata AS (
                    -- Raw rows share the measurement asset, channel and time. Static
                    -- filters let unrelated files be skipped; a hash-ID join alone
                    -- scans every raw row.
                    SELECT f.raw_evidence_id, 'file' AS source_type, f.source_metadata_json
                    FROM (SELECT * FROM {_CATALOG_NAME}.raw.file_measurement {at}) f
                    INNER JOIN selected s
                        ON f.raw_evidence_id = s.raw_evidence_id AND s.source_type = 'file'
                    WHERE f.asset_id = ?
                        AND f.channel_id IN (SELECT unnest(?::VARCHAR[]))
                        AND f.source_timestamp >= ? AND f.source_timestamp < ?
                    UNION ALL
                    SELECT o.raw_evidence_id, 'opcua' AS source_type,
                        CASE WHEN json_extract_string(o.semantic_binding_json, '$.source_id')
                                = o.source_id
                            AND json_extract_string(o.semantic_binding_json, '$.channel_id')
                                = o.channel_id
                        THEN json_object(
                            'schema', 'opcua-semantic-snapshot',
                            'semantics', json(o.semantic_binding_json)
                        )::VARCHAR END AS source_metadata_json
                    FROM (SELECT * FROM {_CATALOG_NAME}.raw.opcua_data_change {at}) o
                    INNER JOIN selected s
                        ON o.raw_evidence_id = s.raw_evidence_id AND s.source_type = 'opcua'
                    WHERE o.asset_id = ?
                        AND o.channel_id IN (SELECT unnest(?::VARCHAR[]))
                        AND o.event_at >= ? AND o.event_at < ?
                ), prepared AS (
                    SELECT m.*,
                        least(floor(epoch(m.event_at - ?) / ?)::BIGINT, ?) AS bucket_index,
                        json_object(
                            'binding', json_extract(f.source_metadata_json, '$.binding'),
                            'semantics', json_extract(f.source_metadata_json, '$.semantics')
                        )::VARCHAR AS interpretation,
                        m.source_type != 'file' AND NOT m.status_good AS non_good,
                        m.value IS NOT NULL AND NOT m.conflict
                            AND (m.source_type = 'file' OR m.status_good) AS usable
                    FROM selected m LEFT JOIN raw_metadata f
                        ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                )
                SELECT channel_id, source_id, source_type, measurement_point_id, bucket_index,
                    min(event_at), max(event_at), count(*), count(*) FILTER (WHERE usable),
                    count(*) FILTER (WHERE value IS NULL), count(*) FILTER (WHERE non_good),
                    count(*) FILTER (WHERE conflict), min(value) FILTER (WHERE usable),
                    max(value) FILTER (WHERE usable),
                    -- The exact mean feeds forecast/capture identities. A hash join may
                    -- reorder equal input populations between requests, so sum in ID order.
                    avg(value ORDER BY raw_evidence_id) FILTER (WHERE usable),
                    interpretation
                FROM prepared
                WHERE (? IS NULL OR interpretation = ?)
                GROUP BY channel_id, source_id, source_type, measurement_point_id,
                    bucket_index, interpretation
                ORDER BY channel_id, bucket_index, source_id, measurement_point_id,
                    interpretation
                LIMIT 10001
                """,
                [
                    asset_id,
                    list(channels),
                    start_at,
                    end_at,
                    source_id,
                    source_id,
                    measurement_point_id,
                    *(asset_id, list(channels), start_at, end_at) * 2,
                    start_at,
                    width,
                    bucket_count - 1,
                    interpretation_json,
                    interpretation_json,
                ],
            ).fetchall()
            snapshot = connection.execute(
                f"SELECT max(snapshot_id) FROM ducklake_snapshots('{_CATALOG_NAME}')"
            ).fetchone()
        finally:
            connection.close()
        if len(rows) > 10000:
            raise MeasurementAggregationLimitError(
                "multi-signal aggregate exceeds 10000 channel/source/point buckets; narrow range"
            )
        return MultiSignalMeasurementHistoryAggregation(
            start_at,
            end_at,
            width,
            int(snapshot[0]) if snapshot_id is None else snapshot_id,
            tuple(
                MultiSignalMeasurementHistoryBucket(
                    _require_str(r[0], "channel_id"),
                    _require_str(r[1], "source_id"),
                    _require_str(r[2], "source_type"),
                    _optional_str(r[3], "measurement_point_id"),
                    start_at + timedelta(seconds=int(r[4]) * width),
                    min(end_at, start_at + timedelta(seconds=(int(r[4]) + 1) * width)),
                    _require_datetime(r[5], "first_event_at"),
                    _require_datetime(r[6], "last_event_at"),
                    int(r[7]),
                    int(r[8]),
                    int(r[9]),
                    int(r[10]),
                    int(r[11]),
                    _optional_float(r[12], "minimum"),
                    _optional_float(r[13], "maximum"),
                    _optional_float(r[14], "mean"),
                    _require_str(r[15], "interpretation"),
                )
                for r in rows
            ),
        )

    def list_stream_meanings(
        self,
        asset_id: str,
        *,
        source_id: str,
        measurement_point_id: str | None,
        start_at: datetime,
        end_at: datetime,
        snapshot_id: int | None = None,
    ) -> tuple[tuple[str, str], ...]:
        """Each channel's stored meanings in one source and point, without reading values.

        Args:
            asset_id: The asset whose history is read.
            source_id: The source.
            measurement_point_id: The measurement point, or None.
            start_at: Start of the range, inclusive.
            end_at: End of the range, exclusive.

        Returns:
            ``(channel_id, interpretation_json)`` pairs, in channel then meaning order.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(source_id, "source_id")
        if measurement_point_id is not None:
            _validate_identifier(measurement_point_id, "measurement_point_id")
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            channels = connection.execute(
                f"""SELECT DISTINCT channel_id FROM {_CATALOG_NAME}.history.measurement {at}
                    WHERE asset_id = ? AND source_id = ?
                        AND measurement_point_id IS NOT DISTINCT FROM ?
                        AND event_at >= ? AND event_at < ? ORDER BY channel_id""",
                [asset_id, source_id, measurement_point_id, start_at, end_at],
            ).fetchall()
            sql = f"""
                WITH selected AS (
                    SELECT raw_evidence_id, source_type, channel_id
                    FROM {_CATALOG_NAME}.history.measurement {at}
                    WHERE asset_id = ? AND source_id = ?
                        AND measurement_point_id IS NOT DISTINCT FROM ?
                        AND event_at >= ? AND event_at < ?
                        AND channel_id IN (SELECT unnest(?::VARCHAR[]))
                ), raw_metadata AS (
                    SELECT f.raw_evidence_id, 'file' AS source_type, f.source_metadata_json
                    FROM (SELECT * FROM {_CATALOG_NAME}.raw.file_measurement {at}) f
                    WHERE f.asset_id = ? AND f.source_timestamp >= ? AND f.source_timestamp < ?
                        AND f.channel_id IN (SELECT unnest(?::VARCHAR[]))
                    UNION ALL
                    SELECT o.raw_evidence_id, 'opcua' AS source_type,
                        CASE WHEN json_extract_string(o.semantic_binding_json, '$.source_id')
                                = o.source_id
                            AND json_extract_string(o.semantic_binding_json, '$.channel_id')
                                = o.channel_id
                        THEN json_object(
                            'schema', 'opcua-semantic-snapshot',
                            'semantics', json(o.semantic_binding_json)
                        )::VARCHAR END AS source_metadata_json
                    FROM (SELECT * FROM {_CATALOG_NAME}.raw.opcua_data_change {at}) o
                    WHERE o.asset_id = ? AND o.event_at >= ? AND o.event_at < ?
                        AND o.channel_id IN (SELECT unnest(?::VARCHAR[]))
                )
                SELECT DISTINCT s.channel_id,
                    json_object(
                        'binding', json_extract(f.source_metadata_json, '$.binding'),
                        'semantics', json_extract(f.source_metadata_json, '$.semantics')
                    )::VARCHAR AS interpretation
                FROM selected s LEFT JOIN raw_metadata f
                    ON s.raw_evidence_id = f.raw_evidence_id AND s.source_type = f.source_type
                ORDER BY 1, 2
            """
            rows = []
            for chunk in batched([row[0] for row in channels], _STREAM_CHANNEL_BATCH, strict=False):
                rows.extend(
                    connection.execute(
                        sql,
                        [
                            asset_id,
                            source_id,
                            measurement_point_id,
                            start_at,
                            end_at,
                            list(chunk),
                            *(asset_id, start_at, end_at, list(chunk)) * 2,
                        ],
                    ).fetchall()
                )
            rows.sort()
        finally:
            connection.close()
        return tuple((_require_str(row[0], "channel_id"), str(row[1])) for row in rows)

    def query_stream_aggregation(
        self,
        asset_id: str,
        *,
        source_id: str,
        measurement_point_id: str | None,
        channel_ids: Sequence[str],
        start_at: datetime,
        end_at: datetime,
        bucket_count: int,
        level: tuple[str, str, Sequence[float]] | None = None,
    ) -> StreamAggregation:
        """Each signal identity of one source and point on its own grid.

        Read complete channel populations in small batches, bounding the wide metadata joins
        without splitting conflicts, meanings or operating levels. Every batch reads the same
        snapshot on its own short lease, so a month of 1-minute records does not keep the
        catalog from other screens' reads for the whole calculation.

        Every channel and meaning gets ``bucket_count`` equal buckets from its first to one
        second past its last observation, so adding another meaning or channel cannot change
        the buckets of one already read. Null, protocol non-good and conflicting observations
        are counted but kept out of min/max/mean.

        With ``level``, each usable value is also counted in the band of the level signal's
        usable value at its own timestamp, so a bucket in which the equipment moved between
        levels gives each level the mean of its own values. Values with no level reading at
        their timestamp are left out of the bands only.

        Args:
            asset_id: The asset whose history is read.
            source_id: The source.
            measurement_point_id: The measurement point, or None.
            channel_ids: The channels to aggregate.
            start_at: Start of the range, inclusive.
            end_at: End of the range, exclusive.
            bucket_count: Buckets per identity, at most 1000.
            level: The level channel, its stored meaning and at most 32 increasing band edges.

        Returns:
            The buckets of every identity, and the band buckets when a level was given.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        channels = tuple(dict.fromkeys(channel_ids))
        if not channels:
            raise ValueError("channel_ids must not be empty")
        for channel_id in channels:
            _validate_identifier(channel_id, "channel_id")
        _validate_identifier(source_id, "source_id")
        if measurement_point_id is not None:
            _validate_identifier(measurement_point_id, "measurement_point_id")
        _validate_positive_int(bucket_count, "bucket_count")
        if bucket_count > 1000:
            raise ValueError("bucket_count must not exceed 1000")
        bands: tuple[float, ...] = ()
        if level is not None:
            _validate_identifier(level[0], "channel_id")
            bands = tuple(float(edge) for edge in level[2])
            if not bands or len(bands) > 32 or not all(isfinite(edge) for edge in bands):
                raise ValueError("edges must be 1 to 32 finite values")
            if any(low >= high for low, high in pairwise(bands)):
                raise ValueError("edges must increase strictly")
        if level is None:
            band, levels, grouping, whole = "NULL::INTEGER", "", "GROUP BY ALL", "1"
            level_parameters: list[Any] = []
        else:
            band = (
                "CASE WHEN l.level IS NULL THEN NULL "
                + " ".join(f"WHEN l.level < ? THEN {index}" for index in range(len(bands)))
                + f" ELSE {len(bands)} END"
            )
            levels = """
                , levels AS (
                    SELECT event_at, any_value(value) AS level FROM points
                    WHERE usable AND channel_id = ? AND interpretation = ?
                    GROUP BY event_at
                )"""
            keys = "channel_id, interpretation, first_at, last_at, bucket_index, source_type"
            grouping = f"GROUP BY GROUPING SETS (({keys}), ({keys}, band))"
            whole = "GROUPING(band)"
            level_parameters = [level[0], level[1]]
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            snapshot = connection.execute(
                f"SELECT max(snapshot_id) FROM ducklake_snapshots('{_CATALOG_NAME}')"
            ).fetchone()
        finally:
            connection.close()
        at = f"AT (VERSION => {int(snapshot[0])})"
        sql = f"""
            WITH selected AS (
                SELECT *,
                    count(DISTINCT value) OVER identity_window
                    + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END) OVER identity_window
                    > 1 AS conflict
                FROM {_CATALOG_NAME}.history.measurement {at}
                WHERE asset_id = ?
                    AND channel_id IN (SELECT unnest(?::VARCHAR[]))
                    AND event_at >= ? AND event_at < ?
                    AND source_id = ? AND measurement_point_id IS NOT DISTINCT FROM ?
                WINDOW identity_window AS (
                    PARTITION BY source_id, measurement_point_id, channel_id, event_at
                )
            ), raw_metadata AS (
                SELECT f.raw_evidence_id, 'file' AS source_type, f.source_metadata_json
                FROM (SELECT * FROM {_CATALOG_NAME}.raw.file_measurement {at}) AS f
                INNER JOIN selected s
                    ON f.raw_evidence_id = s.raw_evidence_id AND s.source_type = 'file'
                WHERE f.asset_id = ?
                    AND f.channel_id IN (SELECT unnest(?::VARCHAR[]))
                    AND f.source_timestamp >= ? AND f.source_timestamp < ?
                UNION ALL
                SELECT o.raw_evidence_id, 'opcua' AS source_type,
                    CASE WHEN json_extract_string(o.semantic_binding_json, '$.source_id')
                            = o.source_id
                        AND json_extract_string(o.semantic_binding_json, '$.channel_id')
                            = o.channel_id
                    THEN json_object(
                        'schema', 'opcua-semantic-snapshot',
                        'semantics', json(o.semantic_binding_json)
                    )::VARCHAR END AS source_metadata_json
                FROM (SELECT * FROM {_CATALOG_NAME}.raw.opcua_data_change {at}) AS o
                INNER JOIN selected s
                    ON o.raw_evidence_id = s.raw_evidence_id AND s.source_type = 'opcua'
                WHERE o.asset_id = ?
                    AND o.channel_id IN (SELECT unnest(?::VARCHAR[]))
                    AND o.event_at >= ? AND o.event_at < ?
            ), points AS MATERIALIZED (
                SELECT *, min(event_at) OVER identity AS first_at,
                    max(event_at) OVER identity AS last_at
                FROM (
                    SELECT m.raw_evidence_id, m.channel_id, m.source_type, m.event_at,
                        m.value, m.conflict,
                        json_object(
                            'binding', json_extract(f.source_metadata_json, '$.binding'),
                            'semantics', json_extract(f.source_metadata_json, '$.semantics')
                        )::VARCHAR AS interpretation,
                        m.source_type != 'file' AND NOT m.status_good AS non_good,
                        m.value IS NOT NULL AND NOT m.conflict
                            AND (m.source_type = 'file' OR m.status_good) AS usable
                    FROM selected m LEFT JOIN raw_metadata f
                        ON m.raw_evidence_id = f.raw_evidence_id
                        AND m.source_type = f.source_type
                )
                WINDOW identity AS (PARTITION BY channel_id, interpretation)
            ){levels}
            SELECT channel_id, interpretation, first_at, last_at, bucket_index, source_type,
                band, {whole} AS whole,
                min(event_at), max(event_at), count(*), count(*) FILTER (WHERE usable),
                count(*) FILTER (WHERE value IS NULL), count(*) FILTER (WHERE non_good),
                count(*) FILTER (WHERE conflict), min(value) FILTER (WHERE usable),
                max(value) FILTER (WHERE usable),
                -- Summed in raw ID order, as the presentation buckets are.
                avg(value ORDER BY raw_evidence_id) FILTER (WHERE usable)
            FROM (
                SELECT p.*,
                    least(floor(epoch(p.event_at - p.first_at)
                        / (epoch(p.last_at + INTERVAL 1 SECOND - p.first_at) / ?))::BIGINT,
                        ?)
                        AS bucket_index,
                    {band} AS band
                FROM points p
                {"LEFT JOIN levels l ON p.event_at = l.event_at" if level else ""}
                WHERE p.channel_id IN (SELECT unnest(?::VARCHAR[]))
            )
            {grouping}
            ORDER BY channel_id, first_at, interpretation, bucket_index, source_type, band
        """
        rows = []
        for chunk in batched(channels, _STREAM_CHANNEL_BATCH, strict=False):
            read = list(dict.fromkeys((*chunk, *((level[0],) if level else ()))))
            # 묶음마다 잠금을 내놓아, 기다리던 다른 화면의 짧은 읽기가 차례로 들어온다.
            connection = self._connect()
            try:
                self._ensure_initialized(connection)
                found = connection.execute(
                    sql,
                    [
                        asset_id,
                        read,
                        start_at,
                        end_at,
                        source_id,
                        measurement_point_id,
                        *(asset_id, read, start_at, end_at) * 2,
                        *level_parameters,
                        bucket_count,
                        bucket_count - 1,
                        *bands,
                        list(chunk),
                    ],
                ).fetchall()
            finally:
                connection.close()
            rows.extend(found)
        rows.sort(
            key=lambda row: (
                row[0],
                row[2],
                row[1],
                row[4],
                row[5],
                -1 if row[6] is None else row[6],
            )
        )
        plain = [row for row in rows if row[7] == 1]
        banded = [row for row in rows if row[7] == 0 and row[6] is not None]

        def grid(first: Any, last: Any, index: Any) -> tuple[datetime, datetime]:
            first_at = _require_datetime(first, "first_at")
            end = _require_datetime(last, "last_at") + timedelta(seconds=1)
            width = (end - first_at).total_seconds() / bucket_count
            return (
                first_at + timedelta(seconds=int(index) * width),
                min(end, first_at + timedelta(seconds=(int(index) + 1) * width)),
            )

        return StreamAggregation(
            int(snapshot[0]),
            bands,
            tuple(
                MultiSignalMeasurementHistoryBucket(
                    _require_str(row[0], "channel_id"),
                    source_id,
                    _require_str(row[5], "source_type"),
                    measurement_point_id,
                    *grid(row[2], row[3], row[4]),
                    _require_datetime(row[8], "first_event_at"),
                    _require_datetime(row[9], "last_event_at"),
                    int(row[10]),
                    int(row[11]),
                    int(row[12]),
                    int(row[13]),
                    int(row[14]),
                    _optional_float(row[15], "minimum"),
                    _optional_float(row[16], "maximum"),
                    _optional_float(row[17], "mean"),
                    str(row[1]),
                )
                for row in plain
            ),
            tuple(
                LevelAggregationBucket(
                    _require_str(row[0], "channel_id"),
                    str(row[1]),
                    *grid(row[2], row[3], row[4]),
                    int(row[6]),
                    int(row[11]),
                    _require_datetime(row[8], "first_event_at"),
                    _require_datetime(row[9], "last_event_at"),
                    float(row[15]),
                    float(row[16]),
                    float(row[17]),
                )
                for row in banded
                if row[11]
            ),
        )

    def query_value_occupancy(
        self,
        asset_id: str,
        *,
        channel_id: str,
        source_id: str,
        measurement_point_id: str | None,
        interpretation_json: str,
        start_at: datetime,
        end_at: datetime,
        edges: Sequence[float] = (),
        bucket_count: int = 1,
        snapshot_id: int | None = None,
    ) -> ValueOccupancy:
        """Count one signal identity's usable values between value edges, per time bucket.

        The counts come from raw observations, one per timestamp, so the time spent in each
        band is exact however long the range is. A conflicting timestamp is never counted.

        Args:
            asset_id: The asset whose history is read.
            channel_id: The channel to count.
            source_id: The source the values came from.
            measurement_point_id: The measurement point, or None for none.
            interpretation_json: The stored meaning; unlike meanings are never counted together.
            start_at: Start of the range, inclusive.
            end_at: End of the range, exclusive.
            edges: At most 256 strictly increasing finite band boundaries.
            bucket_count: Equal time buckets over the range, at most 100000, so that a bucket
                can match one analysis window over a long record.

        Returns:
            The counts per non-empty bucket, with the range's smallest and largest value.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(channel_id, "channel_id")
        _validate_identifier(source_id, "source_id")
        if measurement_point_id is not None:
            _validate_identifier(measurement_point_id, "measurement_point_id")
        bands = tuple(float(edge) for edge in edges)
        if len(bands) > 256 or not all(isfinite(edge) for edge in bands):
            raise ValueError("edges must be at most 256 finite values")
        if any(low >= high for low, high in pairwise(bands)):
            raise ValueError("edges must increase strictly")
        _validate_positive_int(bucket_count, "bucket_count")
        if bucket_count > 100000:
            raise ValueError("bucket_count must not exceed 100000")
        width = (end_at - start_at).total_seconds() / bucket_count
        band = (
            "CASE "
            + " ".join(f"WHEN value < ? THEN {index}" for index in range(len(bands)))
            + f" ELSE {len(bands)} END"
            if bands
            else "0"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            _create_profile_points(
                connection,
                asset_id,
                (channel_id,),
                (("range", start_at, end_at),),
                snapshot_id=snapshot_id,
            )
            rows = connection.execute(
                f"""
                WITH stamps AS (
                    -- Equal duplicates of one timestamp are one observation.
                    SELECT event_at, any_value(value) AS value FROM profile_points
                    WHERE usable AND source_id = ? AND point_key = ? AND interpretation = ?
                    GROUP BY event_at
                )
                SELECT least(floor(epoch(event_at - ?) / ?)::BIGINT, ?) AS bucket_index,
                    {band} AS band, count(*), min(value), max(value)
                FROM stamps
                GROUP BY ALL
                ORDER BY ALL
                """,
                [
                    source_id,
                    measurement_point_id or "",
                    interpretation_json,
                    start_at,
                    width,
                    bucket_count - 1,
                    *bands,
                ],
            ).fetchall()
        finally:
            connection.close()
        counts: dict[int, list[int]] = {}
        for index, position, count, _, _ in rows:
            counts.setdefault(int(index), [0] * (len(bands) + 1))[int(position)] = int(count)
        return ValueOccupancy(
            start_at,
            end_at,
            width,
            bands,
            min((float(row[3]) for row in rows), default=None),
            max((float(row[4]) for row in rows), default=None),
            tuple(
                ValueOccupancyBucket(
                    start_at + timedelta(seconds=index * width),
                    min(end_at, start_at + timedelta(seconds=(index + 1) * width)),
                    tuple(values),
                )
                for index, values in sorted(counts.items())
            ),
        )

    def query_measurement_profiles(
        self,
        asset_id: str,
        *,
        channel_ids: Sequence[str],
        periods: Sequence[tuple[str, datetime, datetime]],
        bins: int = 20,
        level: ProfileLevel | None = None,
        snapshot_id: int | None = None,
    ) -> tuple[MeasurementProfile, ...]:
        """Exact per-period statistics for each channel/source/point/interpretation.

        Two periods share histogram edges so their distributions can be overlaid. Nothing is
        interpolated, resampled or merged across identities; aggregates are computed in the
        catalog from raw observations, never from display buckets. With ``level``, only the
        values of the level's source and point measured while its level signal read within its
        bounds are described.
        """
        channels = tuple(dict.fromkeys(channel_ids))
        _validate_profile_periods(asset_id, channels, periods)
        _validate_positive_int(bins, "bins")
        if bins > 64:
            raise ValueError("bins must not exceed 64")
        keys = "period, channel_id, source_id, source_type, point_key, interpretation"
        identity = "channel_id, source_id, source_type, point_key, interpretation"
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            _create_profile_points(
                connection, asset_id, channels, periods, level, snapshot_id=snapshot_id
            )
            # One value per usable timestamp (a conflict is never usable).
            connection.execute(
                f"""
                CREATE TEMP TABLE profile_steps AS
                SELECT *, lag(event_at) OVER w AS prev_at, lag(value) OVER w AS prev_value
                FROM (
                    SELECT {keys}, event_at, any_value(value) AS value
                    FROM profile_points WHERE usable GROUP BY ALL
                )
                WINDOW w AS (PARTITION BY {keys} ORDER BY event_at)
                """
            )
            stats = connection.execute(
                f"""
                WITH counts AS (
                    SELECT {keys}, count(*) AS total, count(*) FILTER (WHERE usable) AS usable,
                        count(*) FILTER (WHERE value IS NULL) AS nulls,
                        count(*) FILTER (WHERE non_good) AS non_good,
                        count(*) FILTER (WHERE conflict) AS conflicts,
                        min(event_at) AS first_at, max(event_at) AS last_at,
                        min(value) FILTER (WHERE usable) AS low,
                        max(value) FILTER (WHERE usable) AS high,
                        avg(value) FILTER (WHERE usable) AS mean,
                        stddev_samp(value) FILTER (WHERE usable) AS deviation,
                        quantile_cont(value, {list(PROFILE_QUANTILES)}) FILTER (WHERE usable)
                            AS quantiles,
                        count(*) FILTER (WHERE usable AND abs(value) < {SMALL_VALUE_LIMIT})
                            AS small
                    FROM profile_points GROUP BY ALL
                ), timing AS (
                    SELECT {keys}, median(epoch(event_at - prev_at)) AS median_interval,
                        max(epoch(event_at - prev_at)) AS largest_gap,
                        arg_min(prev_at, (-epoch(event_at - prev_at), prev_at)) AS gap_start,
                        arg_min(event_at, (-epoch(event_at - prev_at), prev_at)) AS gap_end
                    FROM profile_steps WHERE prev_at IS NOT NULL GROUP BY ALL
                ), long_gaps AS (
                    SELECT s.period, s.channel_id, s.source_id, s.source_type, s.point_key,
                        s.interpretation, count(*) AS long_gaps
                    FROM profile_steps s JOIN timing t USING ({keys})
                    WHERE s.prev_at IS NOT NULL
                        AND epoch(s.event_at - s.prev_at) > 3 * t.median_interval
                    GROUP BY ALL
                ), runs AS (
                    SELECT {keys}, run, count(*) AS length, min(event_at) AS run_start,
                        max(event_at) AS run_end
                    FROM (
                        SELECT *, sum(CASE WHEN prev_value = value THEN 0 ELSE 1 END)
                            OVER (PARTITION BY {keys} ORDER BY event_at
                                ROWS UNBOUNDED PRECEDING) AS run
                        FROM profile_steps
                    ) GROUP BY ALL
                ), constant AS (
                    SELECT {keys}, max(length) AS longest,
                        arg_min(run_start, (-length, run_start)) AS run_start,
                        arg_min(run_end, (-length, run_start)) AS run_end
                    FROM runs GROUP BY ALL
                )
                SELECT c.*, t.median_interval, t.largest_gap, t.gap_start, t.gap_end,
                    coalesce(g.long_gaps, 0), k.longest, k.run_start, k.run_end
                FROM counts c
                LEFT JOIN timing t USING ({keys})
                LEFT JOIN long_gaps g USING ({keys})
                LEFT JOIN constant k USING ({keys})
                ORDER BY channel_id, source_id, point_key, interpretation, period
                LIMIT 1001
                """
            ).fetchall()
            if len(stats) > 1000:
                raise ValueError("profile exceeds 1000 signal identities; narrow the query")
            histogram = connection.execute(
                f"""
                WITH edges AS (
                    SELECT {identity}, min(value) AS low, max(value) AS high
                    FROM profile_steps GROUP BY ALL
                )
                SELECT s.period, s.channel_id, s.source_id, s.source_type, s.point_key,
                    s.interpretation, e.low, e.high,
                    least(CASE WHEN e.high > e.low
                        THEN floor((s.value - e.low) / (e.high - e.low) * ?)::INTEGER
                        ELSE 0 END, ? - 1) AS bin,
                    count(*)
                FROM profile_steps s JOIN edges e USING ({identity})
                GROUP BY ALL
                """,
                [bins, bins],
            ).fetchall()
            band = connection.execute(
                f"""
                WITH bands AS (
                    SELECT {keys},
                        quantile_cont(value, 0.05) AS low, quantile_cont(value, 0.95) AS high
                    FROM profile_steps GROUP BY ALL
                )
                SELECT s.period, s.channel_id, s.source_id, s.source_type, s.point_key,
                    s.interpretation,
                    count(*) FILTER (WHERE s.value < b.low OR s.value > b.high)
                FROM profile_steps s JOIN bands b
                    ON s.channel_id = b.channel_id AND s.source_id = b.source_id
                    AND s.source_type = b.source_type AND s.point_key = b.point_key
                    AND s.interpretation = b.interpretation AND s.period != b.period
                GROUP BY ALL
                """
            ).fetchall()
        finally:
            connection.close()
        bins_by_key: dict[tuple[str, ...], list[int]] = {}
        edges_by_key: dict[tuple[str, ...], tuple[float, float]] = {}
        for row in histogram:
            key = tuple(row[:6])
            edges_by_key[key[1:]] = (float(row[6]), float(row[7]))
            bins_by_key.setdefault(key, [0] * bins)[int(row[8])] += int(row[9])
        outside = {tuple(row[:6]): int(row[6]) for row in band}
        profiles = []
        for row in stats:
            key = tuple(row[:6])
            low_high = edges_by_key.get(key[1:])
            profiles.append(
                MeasurementProfile(
                    period=_require_str(row[0], "period"),
                    channel_id=_require_str(row[1], "channel_id"),
                    source_id=_require_str(row[2], "source_id"),
                    source_type=_require_str(row[3], "source_type"),
                    measurement_point_id=row[4] or None,
                    interpretation_json=_require_str(row[5], "interpretation"),
                    observation_count=int(row[6]),
                    usable_count=int(row[7]),
                    null_count=int(row[8]),
                    non_good_count=int(row[9]),
                    conflict_count=int(row[10]),
                    first_event_at=row[11],
                    last_event_at=row[12],
                    minimum=_optional_float(row[13], "minimum"),
                    maximum=_optional_float(row[14], "maximum"),
                    mean=_optional_float(row[15], "mean"),
                    standard_deviation=_optional_float(row[16], "standard_deviation"),
                    quantiles=None if row[17] is None else tuple(float(q) for q in row[17]),
                    median_interval_seconds=_optional_float(row[19], "median_interval"),
                    largest_gap_seconds=_optional_float(row[20], "largest_gap"),
                    largest_gap_start=row[21],
                    largest_gap_end=row[22],
                    long_gap_count=int(row[23]),
                    longest_constant_count=int(row[24] or 0),
                    longest_constant_start=row[25],
                    longest_constant_end=row[26],
                    histogram_low=None if low_high is None else low_high[0],
                    histogram_high=None if low_high is None else low_high[1],
                    histogram=tuple(bins_by_key.get(key, [0] * bins)),
                    outside_other_band=outside.get(key) if len(periods) == 2 else None,
                    small_value_count=int(row[18] or 0),
                )
            )
        return tuple(profiles)

    def query_measurement_pairs(
        self,
        asset_id: str,
        *,
        x_channel: str,
        y_channel: str,
        periods: Sequence[tuple[str, datetime, datetime]],
        max_points: int = 1500,
        snapshot_id: int | None = None,
    ) -> tuple[MeasurementPairGroup, ...]:
        """Pair two channels at identical timestamps, per period, source, point and meaning.

        Pearson uses the values; Spearman uses average ranks, so ties count once each way.
        """
        if x_channel == y_channel:
            raise ValueError("pairs need two different channels")
        _validate_profile_periods(asset_id, (x_channel, y_channel), periods)
        _validate_positive_int(max_points, "max_points")
        groups = "period, source_id, point_key, x_meaning, y_meaning"
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            _create_profile_points(
                connection, asset_id, (x_channel, y_channel), periods, snapshot_id=snapshot_id
            )
            connection.execute(
                """
                CREATE TEMP TABLE profile_side AS
                SELECT channel_id, period, source_id, point_key, interpretation, event_at,
                    any_value(value) AS value
                FROM profile_points WHERE usable AND channel_id IN (?, ?) GROUP BY ALL
                """,
                [x_channel, y_channel],
            )
            connection.execute(
                """
                CREATE TEMP TABLE profile_pairs AS
                SELECT x.period, x.source_id, x.point_key, x.interpretation AS x_meaning,
                    y.interpretation AS y_meaning, x.event_at, x.value AS x, y.value AS y
                FROM profile_side x JOIN profile_side y
                    ON x.period = y.period AND x.source_id = y.source_id
                    AND x.point_key = y.point_key AND x.event_at = y.event_at
                WHERE x.channel_id = ? AND y.channel_id = ?
                """,
                [x_channel, y_channel],
            )
            stats = connection.execute(
                f"""
                WITH x_counts AS (
                    SELECT period, source_id, point_key, interpretation AS x_meaning,
                        count(*) AS x_usable
                    FROM profile_side WHERE channel_id = ? GROUP BY ALL
                ), y_counts AS (
                    SELECT period, source_id, point_key, interpretation AS y_meaning,
                        count(*) AS y_usable
                    FROM profile_side WHERE channel_id = ? GROUP BY ALL
                ), ranked AS (
                    SELECT *,
                        rank() OVER (PARTITION BY {groups} ORDER BY x)
                            + (count(*) OVER (PARTITION BY {groups}, x) - 1) / 2.0 AS rx,
                        rank() OVER (PARTITION BY {groups} ORDER BY y)
                            + (count(*) OVER (PARTITION BY {groups}, y) - 1) / 2.0 AS ry
                    FROM profile_pairs
                ), correlations AS (
                    SELECT {groups}, count(*) AS pairs, corr(x, y) AS pearson,
                        corr(rx, ry) AS spearman, median(x) AS x_median, median(y) AS y_median
                    FROM ranked GROUP BY ALL
                )
                SELECT x.period, x.source_id, x.point_key, x.x_meaning, y.y_meaning,
                    x.x_usable, y.y_usable, coalesce(c.pairs, 0), c.pearson, c.spearman,
                    c.x_median, c.y_median
                FROM x_counts x
                JOIN y_counts y USING (period, source_id, point_key)
                LEFT JOIN correlations c USING ({groups})
                ORDER BY x.source_id, x.point_key, x.period, coalesce(c.pairs, 0) DESC
                LIMIT 101
                """,
                [x_channel, y_channel],
            ).fetchall()
            if len(stats) > 100:
                raise ValueError("pairs exceed 100 source/point/meaning groups; narrow the query")
            # y within narrow, equal x ranges of the span both periods share, from every pair.
            ranges = connection.execute(
                f"""
                WITH spans AS (
                    SELECT source_id, point_key, x_meaning, y_meaning,
                        max(low) AS low, min(high) AS high
                    FROM (
                        SELECT {groups}, min(x) AS low, max(x) AS high
                        FROM profile_pairs GROUP BY ALL
                    )
                    GROUP BY ALL HAVING count(*) > 1 AND max(low) < min(high)
                ), binned AS (
                    SELECT p.*, s.low, s.high,
                        least(floor((p.x - s.low) / (s.high - s.low) * ?), ? - 1)::INTEGER AS bin
                    FROM profile_pairs p
                    JOIN spans s USING (source_id, point_key, x_meaning, y_meaning)
                    WHERE p.x BETWEEN s.low AND s.high
                )
                SELECT {groups}, bin, low + (high - low) * bin / ?,
                    low + (high - low) * (bin + 1) / ?,
                    count(*), median(y), quantile_cont(y, 0.25), quantile_cont(y, 0.75)
                FROM binned GROUP BY {groups}, bin, low, high
                ORDER BY bin
                """,
                [_PAIR_X_RANGES] * 4,
            ).fetchall()
            sample = connection.execute(
                f"""
                SELECT {groups}, event_at, x, y FROM (
                    SELECT *, row_number() OVER (PARTITION BY {groups} ORDER BY event_at) AS n,
                        ceil(count(*) OVER (PARTITION BY {groups}) / ?) AS stride
                    FROM profile_pairs
                ) WHERE (n - 1) % stride = 0
                ORDER BY period, source_id, point_key, event_at
                """,
                [max(1, max_points // max(1, len(stats)))],
            ).fetchall()
        finally:
            connection.close()
        points: dict[tuple[str, ...], list[tuple[datetime, float, float]]] = {}
        for row in sample:
            points.setdefault(tuple(row[:5]), []).append((row[5], float(row[6]), float(row[7])))
        by_x: dict[tuple[str, ...], list[PairedXRange]] = {}
        for row in ranges:
            by_x.setdefault(tuple(row[:5]), []).append(
                PairedXRange(
                    bin=int(row[5]),
                    x_low=float(row[6]),
                    x_high=float(row[7]),
                    pair_count=int(row[8]),
                    y_median=float(row[9]),
                    y_q1=float(row[10]),
                    y_q3=float(row[11]),
                )
            )
        return tuple(
            MeasurementPairGroup(
                period=row[0],
                source_id=row[1],
                measurement_point_id=row[2] or None,
                x_interpretation_json=row[3],
                y_interpretation_json=row[4],
                x_usable_count=int(row[5]),
                y_usable_count=int(row[6]),
                pair_count=int(row[7]),
                pearson=_finite(row[8]),
                spearman=_finite(row[9]),
                points=tuple(points.get(tuple(row[:5]), [])),
                by_x=tuple(by_x.get(tuple(row[:5]), [])),
                x_median=_finite(row[10]),
                y_median=_finite(row[11]),
            )
            for row in stats
        )

    def query_measurement_aggregation(
        self,
        asset_id: str,
        *,
        channel_id: str,
        start_at: datetime,
        end_at: datetime,
        bucket_count: int = 200,
    ) -> MeasurementHistoryAggregation:
        """Bounded presentation over the whole interval, with no source/meaning mixing.

        Null, protocol non-good and conflicting groups are counted but excluded
        from min/max/mean. Duplicate equal values remain observations. The mean
        is observation-weighted, never time-weighted or an energy estimate.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(channel_id, "channel_id")
        _validate_positive_int(bucket_count, "bucket_count")
        if bucket_count > 1000:
            raise ValueError("bucket_count must not exceed 1000")
        width = (end_at - start_at).total_seconds() / bucket_count
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                WITH raw_file AS (
                    -- FILE raw rows share the measurement asset/channel/time. Filter
                    -- before the outer join so it never builds on the whole raw table;
                    -- equality-only join keys keep it a hash join.
                    SELECT raw_evidence_id, 'file' AS source_type, source_metadata_json,
                        source_file, source_sha256
                    FROM {_CATALOG_NAME}.raw.file_measurement
                    WHERE asset_id = ? AND channel_id = ?
                        AND source_timestamp >= ? AND source_timestamp < ?
                    UNION ALL
                    {_opcua_display_metadata_sql(upper_bound=True)}
                ), selected AS (
                    SELECT *, count(DISTINCT value) OVER observation
                        + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END)
                            OVER observation > 1 AS conflict
                    FROM {_CATALOG_NAME}.history.measurement
                    WHERE asset_id = ? AND channel_id = ? AND event_at >= ? AND event_at < ?
                    WINDOW observation AS (PARTITION BY source_id, measurement_point_id, event_at)
                ), prepared AS (
                    SELECT m.*, least(floor(epoch(m.event_at - ?) / ?)::BIGINT, ?) AS bucket_index,
                        json_object(
                            'binding', json_extract(f.source_metadata_json, '$.binding'),
                            'semantics', json_extract(f.source_metadata_json, '$.semantics')
                        )::VARCHAR AS interpretation,
                        m.source_type != 'file' AND NOT m.status_good AS non_good,
                        m.value IS NOT NULL AND NOT m.conflict
                            AND (m.source_type = 'file' OR m.status_good) AS usable
                    FROM selected m LEFT JOIN raw_file f
                        ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                )
                SELECT source_id, source_type, measurement_point_id, bucket_index,
                    min(event_at), max(event_at), count(*), count(*) FILTER (WHERE usable),
                    count(*) FILTER (WHERE value IS NULL), count(*) FILTER (WHERE non_good),
                    count(*) FILTER (WHERE conflict), min(value) FILTER (WHERE usable),
                    max(value) FILTER (WHERE usable), avg(value) FILTER (WHERE usable),
                    interpretation
                FROM prepared
                GROUP BY source_id, source_type, measurement_point_id, bucket_index, interpretation
                ORDER BY bucket_index, source_id, measurement_point_id, interpretation LIMIT 2001
                """,
                [
                    *(asset_id, channel_id, start_at, end_at) * 3,
                    start_at,
                    width,
                    bucket_count - 1,
                ],
            ).fetchall()
            snapshot = connection.execute(
                f"SELECT max(snapshot_id) FROM ducklake_snapshots('{_CATALOG_NAME}')"
            ).fetchone()
        finally:
            connection.close()
        if len(rows) > 2000:
            raise ValueError(
                "aggregate exceeds 2000 source/point/interpretation buckets; narrow range"
            )
        return MeasurementHistoryAggregation(
            start_at,
            end_at,
            width,
            int(snapshot[0]),
            tuple(
                MeasurementHistoryBucket(
                    _require_str(r[0], "source_id"),
                    _require_str(r[1], "source_type"),
                    _optional_str(r[2], "measurement_point_id"),
                    start_at + timedelta(seconds=int(r[3]) * width),
                    min(end_at, start_at + timedelta(seconds=(int(r[3]) + 1) * width)),
                    _require_datetime(r[4], "first_event_at"),
                    _require_datetime(r[5], "last_event_at"),
                    int(r[6]),
                    int(r[7]),
                    int(r[8]),
                    int(r[9]),
                    int(r[10]),
                    _optional_float(r[11], "minimum"),
                    _optional_float(r[12], "maximum"),
                    _optional_float(r[13], "mean"),
                    _require_str(r[14], "interpretation"),
                )
                for r in rows
            ),
        )

    def list_channel_semantics(
        self,
        asset_id: str,
        *,
        source_id: str,
        start_at: datetime,
        end_at: datetime,
        snapshot_id: int,
    ) -> tuple[ChannelSemanticCandidate, ...]:
        """Interpretations bound to a source's channels in one range at one snapshot.

        Only identity-verified bindings with an observed property are returned; the
        same rules as query_channel_observations decide what counts as bound.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(source_id, "source_id")
        snapshot = _require_int(snapshot_id, "snapshot_id")
        key = (
            str(self._config.catalog_path.resolve()),
            asset_id,
            source_id,
            start_at,
            end_at,
            snapshot,
        )
        with _SEMANTICS_LOCK:
            if key in _SEMANTICS_CACHE:
                _SEMANTICS_CACHE.move_to_end(key)
                return _SEMANTICS_CACHE[key]
        found = self._channel_semantics(asset_id, source_id, start_at, end_at, snapshot)
        with _SEMANTICS_LOCK:
            _SEMANTICS_CACHE[key] = found
            while len(_SEMANTICS_CACHE) > _SEMANTICS_CACHE_SIZE:
                _SEMANTICS_CACHE.popitem(last=False)
        return found

    def _channel_semantics(
        self,
        asset_id: str,
        source_id: str,
        start_at: datetime,
        end_at: datetime,
        snapshot: int,
    ) -> tuple[ChannelSemanticCandidate, ...]:
        at = f"AT (VERSION => {snapshot})"
        filters = [asset_id, source_id, start_at, end_at]
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            rows = connection.execute(
                f"""
                WITH m AS (
                    SELECT raw_evidence_id, source_type, measurement_point_id, channel_id
                    FROM {_CATALOG_NAME}.history.measurement {at}
                    WHERE asset_id = ? AND source_id = ? AND event_at >= ? AND event_at < ?
                ), {_semantic_ctes(at, channel_filter=False)}
                SELECT m.measurement_point_id, m.channel_id, f.prop, f.scope, f.unit, f.ver,
                    count(*)
                FROM m JOIN f
                    ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                WHERE f.prop IS NOT NULL AND f.ver IS NOT NULL
                GROUP BY ALL
                ORDER BY m.measurement_point_id, m.channel_id, f.ver, f.prop
                LIMIT 10001
                """,
                [*filters, *filters, *filters],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > 10000:
            raise ValueError("channel semantic discovery exceeds 10000 interpretations")
        return tuple(
            ChannelSemanticCandidate(
                measurement_point_id=_optional_str(point, "measurement_point_id"),
                channel_id=_require_str(channel, "channel_id"),
                observed_property=_require_str(prop, "observed_property"),
                scope=_optional_str(scope, "scope"),
                unit=_optional_str(unit, "unit"),
                semantic_version=_require_str(ver, "semantic_version"),
                observation_count=_require_int(count, "observation_count"),
            )
            for point, channel, prop, scope, unit, ver, count in rows
        )

    def query_channel_observations(
        self,
        asset_id: str,
        *,
        source_id: str,
        channel_ids: Sequence[str],
        start_at: datetime,
        end_at: datetime,
        snapshot_id: int,
        max_rows: int = 2_000_000,
    ) -> tuple[ChannelObservation, ...]:
        """Per (point, channel, event time) values and bound semantics at one snapshot.

        Reading at a recorded snapshot makes analysis input reproducible after more
        history is appended. Conflicting values are flagged, never averaged; a group
        whose rows disagree on interpretation carries no semantics.
        """
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        _validate_identifier(source_id, "source_id")
        channels = list(channel_ids)
        if not channels:
            raise ValueError("channel_ids must not be empty")
        for channel_id in channels:
            _validate_identifier(channel_id, "channel_id")
        snapshot = _require_int(snapshot_id, "snapshot_id")
        _validate_positive_int(max_rows, "max_rows")
        at = f"AT (VERSION => {snapshot})"
        filters = [asset_id, source_id, channels, start_at, end_at]
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            with _cache_absent_pandas_import():
                rows = connection.execute(
                    f"""
                    WITH m AS (
                        SELECT raw_evidence_id, source_type, measurement_point_id, channel_id,
                            event_at, value, status_good
                        FROM {_CATALOG_NAME}.history.measurement {at}
                        WHERE asset_id = ? AND source_id = ?
                            AND channel_id IN (SELECT unnest(?::VARCHAR[]))
                            AND event_at >= ? AND event_at < ?
                    ), {_semantic_ctes(at, channel_filter=True)}, joined AS (
                        SELECT m.*, f.ver, f.prop, f.scope, f.unit,
                            concat_ws('|', f.ver, f.prop, f.scope, f.unit) AS interpretation
                        FROM m LEFT JOIN f
                            ON m.raw_evidence_id = f.raw_evidence_id
                            AND m.source_type = f.source_type
                    )
                    SELECT measurement_point_id, channel_id, event_at, min(value),
                        count(DISTINCT value) + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END) > 1,
                        bool_and(source_type = 'file' OR status_good),
                        count(DISTINCT interpretation) = 1 AND count(interpretation) = count(*),
                        min(prop), min(scope), min(unit), min(ver)
                    FROM joined
                    GROUP BY measurement_point_id, channel_id, event_at
                    ORDER BY event_at, measurement_point_id, channel_id
                    LIMIT ?
                    """,
                    [*filters, *filters, *filters, max_rows + 1],
                ).fetchall()
        finally:
            connection.close()
        if len(rows) > max_rows:
            raise ValueError(f"analysis input exceeds {max_rows} observation groups; narrow range")
        result = []
        for point, channel, event_at, value, conflict, good, agreed, prop, scope, unit, ver in rows:
            interpreted = bool(agreed)
            result.append(
                ChannelObservation(
                    source_id=source_id,
                    measurement_point_id=_optional_str(point, "measurement_point_id"),
                    channel_id=_require_str(channel, "channel_id"),
                    # UTC keeps persisted evidence independent of the reader's zone.
                    event_at=_require_datetime(event_at, "event_at").astimezone(UTC),
                    value=_optional_float(value, "value"),
                    conflicting=bool(conflict),
                    source_quality_good=bool(good),
                    observed_property=_optional_str(prop, "prop") if interpreted else None,
                    scope=_optional_str(scope, "scope") if interpreted else None,
                    unit=_optional_str(unit, "unit") if interpreted else None,
                    semantic_version=_optional_str(ver, "version") if interpreted else None,
                )
            )
        return tuple(result)

    def query_latest_asset_measurements(
        self,
        asset_id: str,
        *,
        limit: int = 1000,
    ) -> tuple[MeasurementHistoryPoint, ...]:
        """Latest stored event per source/point/channel for one asset in one bounded read.

        This is the Monitor overview read path. It deliberately avoids issuing one
        latest query per channel; exact raw metadata is joined only for the bounded
        latest rows selected from history.
        """
        _validate_identifier(asset_id, "asset_id")
        _validate_positive_int(limit, "limit")
        if limit > 1000:
            raise ValueError("latest asset measurement limit must not exceed 1000")
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            floor = self._latest_event_floor(connection, asset_id)
            if floor is None:
                return ()
            rows = connection.execute(
                f"""
                WITH ranked AS (
                    SELECT *, row_number() OVER (
                        PARTITION BY source_id, measurement_point_id, channel_id
                        ORDER BY event_at DESC, raw_evidence_id
                    ) observation_rank,
                    count(DISTINCT value) OVER observation
                    + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END)
                        OVER observation > 1 AS has_conflict
                    FROM {_CATALOG_NAME}.history.measurement
                    WHERE asset_id = ? AND event_at >= ?
                    WINDOW observation AS (
                        PARTITION BY source_id, measurement_point_id, channel_id, event_at
                    )
                ), latest AS (
                    SELECT * FROM ranked
                    WHERE observation_rank = 1
                    ORDER BY channel_id, source_id, measurement_point_id
                    LIMIT ?
                ), raw_metadata AS (
                    -- Raw rows share the measurement asset and time. Static filters let
                    -- unrelated files be skipped; a hash-ID join alone scans every raw row.
                    SELECT f.raw_evidence_id, 'file' AS source_type, f.source_metadata_json,
                        f.source_file, f.source_sha256
                    FROM {_CATALOG_NAME}.raw.file_measurement f
                    INNER JOIN latest l
                        ON f.raw_evidence_id = l.raw_evidence_id AND l.source_type = 'file'
                    WHERE f.asset_id = ? AND f.source_timestamp >= ?
                    UNION ALL
                    SELECT o.raw_evidence_id, 'opcua' AS source_type,
                        CASE WHEN json_extract_string(o.semantic_binding_json, '$.source_id')
                                = o.source_id
                            AND json_extract_string(o.semantic_binding_json, '$.channel_id')
                                = o.channel_id
                        THEN json_object(
                            'schema', 'opcua-semantic-snapshot',
                            'semantics', json(o.semantic_binding_json)
                        )::VARCHAR END AS source_metadata_json,
                        NULL::VARCHAR AS source_file, NULL::VARCHAR AS source_sha256
                    FROM {_CATALOG_NAME}.raw.opcua_data_change o
                    INNER JOIN latest l
                        ON o.raw_evidence_id = l.raw_evidence_id AND l.source_type = 'opcua'
                    WHERE o.asset_id = ? AND o.event_at >= ?
                )
                SELECT m.raw_evidence_id, m.source_id, m.source_type, m.asset_id,
                    m.measurement_point_id, m.channel_id, m.event_time_basis, m.event_at,
                    m.value, m.status_good, m.ingestion_mode, m.has_conflict,
                    f.source_metadata_json, f.source_file, f.source_sha256
                FROM latest m LEFT JOIN raw_metadata f
                    ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                ORDER BY m.channel_id, m.source_id, m.measurement_point_id
                """,
                [asset_id, floor, limit + 1, *(asset_id, floor) * 2],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > limit:
            raise ValueError(
                "latest asset measurement population exceeds limit; narrow the monitored asset"
            )
        return tuple(
            MeasurementHistoryPoint(
                _historical_measurement_from_row(row[:11]),
                _require_bool(row[11], "conflict"),
                _optional_str(row[12], "source_metadata_json"),
                _optional_str(row[13], "source_file"),
                _optional_str(row[14], "source_sha256"),
            )
            for row in rows
        )

    def query_latest_measurements(
        self,
        asset_id: str,
        *,
        channel_id: str,
        snapshot_id: int | None = None,
    ) -> tuple[MeasurementHistoryPoint, ...]:
        """Latest stored event per source/measurement point, independent of chart limits.

        Conflicting values at that time remain explicitly marked; the deterministic
        representative row must not be presented as a resolved latest value.
        """
        _validate_identifier(asset_id, "asset_id")
        _validate_identifier(channel_id, "channel_id")
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            floor = self._latest_event_floor(
                connection, asset_id, channel_id=channel_id, snapshot_id=snapshot_id
            )
            if floor is None:
                return ()
            rows = connection.execute(
                f"""
                WITH raw_file AS (
                    SELECT raw_evidence_id, 'file' AS source_type, source_metadata_json,
                        source_file, source_sha256
                    FROM {_CATALOG_NAME}.raw.file_measurement {at}
                    WHERE asset_id = ? AND channel_id = ? AND source_timestamp >= ?
                    UNION ALL
                    {_opcua_display_metadata_sql(upper_bound=False, at=at)}
                ), ranked AS (
                    SELECT *, row_number() OVER (
                        PARTITION BY source_id, measurement_point_id
                        ORDER BY event_at DESC, raw_evidence_id
                    ) observation_rank,
                    count(DISTINCT value) OVER observation
                    + max(CASE WHEN value IS NULL THEN 1 ELSE 0 END)
                        OVER observation > 1 AS has_conflict
                    FROM {_CATALOG_NAME}.history.measurement {at}
                    WHERE asset_id = ? AND channel_id = ? AND event_at >= ?
                    WINDOW observation AS (PARTITION BY source_id, measurement_point_id, event_at)
                )
                SELECT m.raw_evidence_id, m.source_id, m.source_type, m.asset_id,
                    m.measurement_point_id, m.channel_id, m.event_time_basis, m.event_at,
                    m.value, m.status_good, m.ingestion_mode, m.has_conflict,
                    f.source_metadata_json, f.source_file, f.source_sha256
                FROM ranked m LEFT JOIN raw_file f
                    ON m.raw_evidence_id = f.raw_evidence_id AND m.source_type = f.source_type
                WHERE m.observation_rank = 1
                ORDER BY m.source_id, m.measurement_point_id LIMIT 1001
            """,
                [*(asset_id, channel_id, floor) * 3],
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > 1000:
            raise ValueError("latest measurement population exceeds 1000 source/point groups")
        return tuple(
            MeasurementHistoryPoint(
                _historical_measurement_from_row(row[:11]),
                _require_bool(row[11], "conflict"),
                _optional_str(row[12], "source_metadata_json"),
                _optional_str(row[13], "source_file"),
                _optional_str(row[14], "source_sha256"),
            )
            for row in rows
        )

    def _connect(self) -> Any:
        duckdb = _load_duckdb_module()
        catalog_path = self._config.catalog_path.expanduser().resolve(strict=False)
        data_path = self._config.data_path.expanduser().resolve(strict=False)
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        data_path.mkdir(parents=True, exist_ok=True)

        try:
            filelock = importlib.import_module("filelock")
        except ModuleNotFoundError as error:
            raise DuckLakeRuntimeUnavailableError("install the complete 'history' extra") from error
        lock = filelock.FileLock(str(catalog_path) + ".phm.lock")
        timeout = self._config.catalog_lock_timeout_seconds
        started = time.monotonic()
        turn = _catalog_turn(catalog_path)
        if not turn.acquire(timeout):
            raise TimeoutError(f"timed out waiting for local history catalog: {catalog_path}")
        try:
            lock.acquire(timeout=max(0.0, timeout - (time.monotonic() - started)))
        except filelock.Timeout as error:
            turn.release()
            raise TimeoutError(
                f"timed out waiting for local history catalog: {catalog_path}"
            ) from error
        except BaseException:
            turn.release()
            raise
        try:
            connection = duckdb.connect()
        except BaseException:
            try:
                lock.release()
            finally:
                turn.release()
            raise
        try:
            connection.execute("INSTALL ducklake")
            connection.execute("LOAD ducklake")
            connection.execute("INSTALL sqlite")
            connection.execute("LOAD sqlite")
            connection.execute(
                "ATTACH "
                + _quote_sql_literal(f"ducklake:sqlite:{catalog_path}")
                + f" AS {_CATALOG_NAME} "
                + f"(DATA_PATH {_quote_sql_literal(str(data_path))})"
            )
        except BaseException:
            try:
                connection.close()
            finally:
                try:
                    lock.release()
                finally:
                    turn.release()
            raise
        return _LockedConnection(connection, lock, turn)

    def _ensure_initialized(self, connection: Any) -> None:
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {_CATALOG_NAME}.raw")
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {_CATALOG_NAME}.history")
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_CATALOG_NAME}.history.ingestion_batch (
                batch_id VARCHAR NOT NULL,
                ingestion_mode VARCHAR NOT NULL,
                event_count BIGINT NOT NULL
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_CATALOG_NAME}.raw.opcua_data_change (
                raw_evidence_id VARCHAR NOT NULL,
                batch_id VARCHAR NOT NULL,
                ingestion_mode VARCHAR NOT NULL,
                source_id VARCHAR NOT NULL,
                asset_id VARCHAR NOT NULL,
                endpoint_url VARCHAR NOT NULL,
                measurement_point_id VARCHAR,
                channel_id VARCHAR NOT NULL,
                node_id VARCHAR NOT NULL,
                value DOUBLE,
                status_code UBIGINT NOT NULL,
                status_good BOOLEAN NOT NULL,
                status_text VARCHAR NOT NULL,
                variant_type VARCHAR,
                source_timestamp TIMESTAMPTZ,
                server_timestamp TIMESTAMPTZ,
                received_at TIMESTAMPTZ NOT NULL,
                ingested_at TIMESTAMPTZ NOT NULL,
                event_at TIMESTAMPTZ,
                event_time_basis VARCHAR NOT NULL,
                collection_index BIGINT NOT NULL,
                connection_epoch BIGINT NOT NULL,
                event_index BIGINT NOT NULL,
                replayed BOOLEAN NOT NULL,
                semantic_binding_json VARCHAR
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_CATALOG_NAME}.raw.file_measurement (
                raw_evidence_id VARCHAR NOT NULL,
                batch_id VARCHAR NOT NULL,
                ingestion_mode VARCHAR NOT NULL,
                source_id VARCHAR NOT NULL,
                asset_id VARCHAR NOT NULL,
                measurement_point_id VARCHAR,
                source_file VARCHAR NOT NULL,
                source_sha256 VARCHAR NOT NULL,
                source_size_bytes BIGINT NOT NULL,
                sample_index BIGINT NOT NULL,
                channel_id VARCHAR NOT NULL,
                source_timestamp TIMESTAMPTZ NOT NULL,
                value DOUBLE,
                source_metadata_json VARCHAR
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_CATALOG_NAME}.history.measurement (
                raw_evidence_id VARCHAR NOT NULL,
                batch_id VARCHAR NOT NULL,
                source_id VARCHAR NOT NULL,
                source_type VARCHAR NOT NULL,
                asset_id VARCHAR NOT NULL,
                measurement_point_id VARCHAR,
                channel_id VARCHAR NOT NULL,
                event_at TIMESTAMPTZ,
                event_time_basis VARCHAR NOT NULL,
                value DOUBLE,
                status_good BOOLEAN NOT NULL,
                ingestion_mode VARCHAR NOT NULL
            )
            """
        )

    def _reject_existing_deliveries(
        self,
        connection: Any,
        events: Sequence[OpcUaPersistentDataChangeEvent],
    ) -> None:
        raw_evidence_ids = tuple(_raw_evidence_id(event) for event in events)
        with _cache_absent_pandas_import():
            row = connection.execute(
                f"""
                SELECT raw_evidence_id
                FROM {_CATALOG_NAME}.raw.opcua_data_change
                WHERE raw_evidence_id IN (SELECT unnest(?::VARCHAR[]))
                LIMIT 1
                """,
                [list(raw_evidence_ids)],
            ).fetchone()
        if row is not None:
            existing_id = _require_str(row[0], "raw_evidence_id")
            raise ValueError(f"historical delivery already exists: {existing_id}")

    def _reject_existing_file_evidence(
        self,
        connection: Any,
        events: Sequence[FileBackfillEvent],
    ) -> None:
        # FILE raw identity is a function of (source_id, source_sha256, sample_index,
        # ...): equal raw_evidence_id implies equal values for those three columns (see
        # FileBackfillEvent). Scoping the lookup to them returns the same answer, and
        # their per-file statistics let DuckLake skip unrelated Parquet files. A lookup
        # by the hash ID alone cannot be pruned and costs O(stored rows) per batch.
        groups: dict[tuple[str, str], list[FileBackfillEvent]] = {}
        for event in events:
            groups.setdefault((event.source_id, event.source_sha256), []).append(event)
        for (source_id, source_sha256), group in groups.items():
            sample_indexes = [event.sample_index for event in group]
            with _cache_absent_pandas_import():
                row = connection.execute(
                    f"""
                    SELECT raw_evidence_id
                    FROM {_CATALOG_NAME}.raw.file_measurement
                    WHERE source_id = ?
                      AND source_sha256 = ?
                      AND sample_index BETWEEN ? AND ?
                      AND raw_evidence_id IN (SELECT unnest(?::VARCHAR[]))
                    LIMIT 1
                    """,
                    [
                        source_id,
                        source_sha256,
                        min(sample_indexes),
                        max(sample_indexes),
                        [event.raw_evidence_id for event in group],
                    ],
                ).fetchone()
            if row is not None:
                existing_id = _require_str(row[0], "raw_evidence_id")
                raise ValueError(f"historical FILE evidence already exists: {existing_id}")

    def _retention_slices(self, cutoff: datetime) -> tuple[tuple[bool, datetime, datetime], ...]:
        """Event-time slices of at most about _RETENTION_ROWS_PER_LEASE live rows.

        Rows with an event time are sliced by it; rows without one by receive time.
        Each slice is [low, high) on whole minutes and the last one ends at the cutoff.
        """
        connection = self._connect()
        try:
            self._ensure_initialized(connection)
            histograms = (
                (
                    True,
                    connection.execute(
                        f"""
                        SELECT date_trunc('minute', event_at) AS minute, count(*)
                        FROM {_CATALOG_NAME}.raw.opcua_data_change
                        WHERE event_at < ?
                        GROUP BY minute ORDER BY minute
                        """,
                        [cutoff],
                    ).fetchall(),
                ),
                (
                    False,
                    connection.execute(
                        f"""
                        SELECT date_trunc('minute', ingested_at) AS minute, count(*)
                        FROM {_CATALOG_NAME}.raw.opcua_data_change
                        WHERE event_at IS NULL AND ingested_at < ?
                        GROUP BY minute ORDER BY minute
                        """,
                        [cutoff],
                    ).fetchall(),
                ),
            )
        finally:
            connection.close()
        slices: list[tuple[bool, datetime, datetime]] = []
        for timed, rows in histograms:
            low: datetime | None = None
            rows_in_slice = 0
            for minute_raw, count_raw in rows:
                minute = _require_datetime(minute_raw, "retention_minute")
                count = _require_int(count_raw, "retention_minute_count")
                if low is None:
                    low = minute
                elif rows_in_slice and rows_in_slice + count > _RETENTION_ROWS_PER_LEASE:
                    slices.append((timed, low, minute))
                    low, rows_in_slice = minute, 0
                rows_in_slice += count
            if low is not None:
                slices.append((timed, low, cutoff))
        return tuple(slices)

    def _create_retention_candidates(
        self,
        connection: Any,
        protection: RetentionProtection,
        *,
        timed: bool,
        low: datetime,
        high: datetime,
    ) -> None:
        """``retention_candidate``: live rows of one slice and whether each is protected.

        The slice predicate is on the stored time column itself so file statistics
        prune it; live files are time ordered.
        """
        connection.execute(
            "CREATE OR REPLACE TEMP TABLE retention_protected("
            "source_id VARCHAR, start_at TIMESTAMPTZ, end_at TIMESTAMPTZ)"
        )
        if protection.ranges:
            connection.executemany(
                "INSERT INTO retention_protected VALUES (?, ?, ?)",
                [(item.source_id, item.start_at, item.end_at) for item in protection.ranges],
            )
        where = (
            "o.event_at >= ? AND o.event_at < ?"
            if timed
            else "o.event_at IS NULL AND o.ingested_at >= ? AND o.ingested_at < ?"
        )
        connection.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE retention_candidate AS
            SELECT o.raw_evidence_id, o.batch_id, EXISTS (
                SELECT 1 FROM retention_protected p
                WHERE p.source_id = o.source_id
                    AND coalesce(o.event_at, o.ingested_at) BETWEEN p.start_at AND p.end_at
            ) AS protected
            FROM {_CATALOG_NAME}.raw.opcua_data_change o
            WHERE {where}
            """,
            [low, high],
        )

    def _delete_retention_candidates(
        self,
        connection: Any,
        *,
        timed: bool,
        low: datetime,
        high: datetime,
        forgotten_batches: Sequence[str],
        dry_run: bool,
        message: str,
    ) -> int:
        """Delete one slice's unprotected candidates; return its measurement row count."""
        measurement_where = (
            "source_type = 'opcua' AND event_at >= ? AND event_at < ?"
            if timed
            else "source_type = 'opcua' AND event_at IS NULL"
        )
        raw_where = (
            "event_at >= ? AND event_at < ?"
            if timed
            else "event_at IS NULL AND ingested_at >= ? AND ingested_at < ?"
        )
        candidates = (
            "raw_evidence_id IN (SELECT raw_evidence_id FROM retention_candidate "
            "WHERE NOT protected)"
        )
        measurement_params = [low, high] if timed else []
        if dry_run:
            row = connection.execute(
                f"SELECT count(*) FROM {_CATALOG_NAME}.history.measurement "
                f"WHERE {measurement_where} AND {candidates}",
                measurement_params,
            ).fetchone()
            return 0 if row is None else _require_int(row[0], "deleted_measurement_count")
        connection.execute("BEGIN TRANSACTION")
        try:
            row = connection.execute(
                f"DELETE FROM {_CATALOG_NAME}.history.measurement "
                f"WHERE {measurement_where} AND {candidates}",
                measurement_params,
            ).fetchone()
            connection.execute(
                f"DELETE FROM {_CATALOG_NAME}.raw.opcua_data_change "
                f"WHERE {raw_where} AND {candidates}",
                [low, high],
            )
            if forgotten_batches:
                connection.execute(
                    f"DELETE FROM {_CATALOG_NAME}.history.ingestion_batch "
                    "WHERE batch_id IN (SELECT unnest(?::VARCHAR[]))",
                    [list(forgotten_batches)],
                )
            connection.execute(
                f"CALL {_CATALOG_NAME}.set_commit_message("
                + _quote_sql_literal(_COMMIT_AUTHOR)
                + ", "
                + _quote_sql_literal(message)
                + ")"
            )
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        return 0 if row is None else _require_int(row[0], "deleted_measurement_count")

    def _latest_event_floor(
        self,
        connection: Any,
        asset_id: str,
        *,
        channel_id: str | None = None,
        snapshot_id: int | None = None,
    ) -> datetime | None:
        """Oldest per source/point/channel latest event time, or None without events.

        Every latest row is at or after it, so latest reads can bound their ranking
        window and raw joins by time. This grouped max reads only identity and time
        columns; ranking every stored row of the asset grows with its history.
        """
        at = (
            ""
            if snapshot_id is None
            else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
        )
        channel_filter = "AND channel_id = ?" if channel_id is not None else ""
        row = connection.execute(
            f"""
            SELECT min(latest_at) FROM (
                SELECT max(event_at) AS latest_at
                FROM {_CATALOG_NAME}.history.measurement {at}
                WHERE asset_id = ? {channel_filter} AND event_at IS NOT NULL
                GROUP BY source_id, measurement_point_id, channel_id
            )
            """,
            [asset_id] if channel_id is None else [asset_id, channel_id],
        ).fetchone()
        return None if row[0] is None else _require_datetime(row[0], "latest_event_floor")

    def _last_committed_batch(
        self,
        connection: Any,
        batch_id: str,
        event_count: int,
    ) -> HistoricalBatchCommit:
        snapshot_row = connection.execute(
            f"SELECT id FROM {_CATALOG_NAME}.last_committed_snapshot()"
        ).fetchone()
        if snapshot_row is None or snapshot_row[0] is None:
            raise RuntimeError("DuckLake did not report the committed batch snapshot")
        snapshot_id = _require_int(snapshot_row[0], "snapshot_id")
        committed_at = self._snapshot_time_by_id(connection, snapshot_id)
        self._record_batch_snapshot_index(batch_id, snapshot_id)
        return HistoricalBatchCommit(
            batch_id=batch_id,
            snapshot_id=snapshot_id,
            event_count=event_count,
            committed_at=committed_at,
        )

    def _snapshot_metadata_by_id(
        self,
        connection: Any,
        snapshot_id: int,
    ) -> tuple[datetime, str | None, object]:
        """Read one DuckLake snapshot/provenance row from catalog primary keys."""
        catalog_path = self._config.catalog_path.expanduser().resolve(strict=False)
        snapshot_row = connection.execute(
            "SELECT CAST(snapshot_time AS TIMESTAMPTZ) "
            "FROM sqlite_scan(" + _quote_sql_literal(str(catalog_path)) + ", 'ducklake_snapshot') "
            "WHERE snapshot_id = ?",
            [snapshot_id],
        ).fetchone()
        if snapshot_row is None:
            raise RuntimeError("DuckLake committed snapshot metadata is unavailable")
        change_row = connection.execute(
            "SELECT author, commit_extra_info "
            "FROM sqlite_scan("
            + _quote_sql_literal(str(catalog_path))
            + ", 'ducklake_snapshot_changes') "
            "WHERE snapshot_id = ?",
            [snapshot_id],
        ).fetchone()
        if change_row is None:
            raise RuntimeError("DuckLake committed snapshot provenance is unavailable")
        author = None if change_row[0] is None else _require_str(change_row[0], "author")
        return _require_datetime(snapshot_row[0], "snapshot_time"), author, change_row[1]

    def _snapshot_time_by_id(self, connection: Any, snapshot_id: int) -> datetime:
        """Read one DuckLake snapshot timestamp directly from the SQLite catalog primary key."""
        snapshot_time, _, _ = self._snapshot_metadata_by_id(connection, snapshot_id)
        return snapshot_time

    def _batch_provenance_index_path(self) -> Path:
        catalog_path = self._config.catalog_path.expanduser().resolve(strict=False)
        return catalog_path.with_name(catalog_path.name + ".phm-batch-index.sqlite")

    def _lookup_batch_snapshot_index(self, batch_id: str) -> int | None:
        """Return a derived batch→snapshot accelerator entry when available.

        The sidecar is not evidence. Missing/corrupt entries fall back to DuckLake
        commit provenance and are rebuilt from that source of truth.
        """
        path = self._batch_provenance_index_path()
        if not path.is_file():
            return None
        try:
            connection = sqlite3.connect(path)
            try:
                row = connection.execute(
                    "SELECT snapshot_id FROM batch_provenance_index WHERE batch_id = ?",
                    [batch_id],
                ).fetchone()
            finally:
                connection.close()
        except OSError, sqlite3.Error:
            return None
        if row is None:
            return None
        value = row[0]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    def _record_batch_snapshot_index(self, batch_id: str, snapshot_id: int) -> None:
        """Best-effort update of the rebuildable batch provenance accelerator."""
        path = self._batch_provenance_index_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS repository_meta(
                        schema_version INTEGER NOT NULL
                    )
                    """
                )
                row = connection.execute(
                    "SELECT schema_version FROM repository_meta LIMIT 1"
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO repository_meta(schema_version) VALUES (?)",
                        [_BATCH_PROVENANCE_INDEX_SCHEMA],
                    )
                elif row[0] != _BATCH_PROVENANCE_INDEX_SCHEMA:
                    return
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS batch_provenance_index(
                        batch_id TEXT PRIMARY KEY,
                        snapshot_id INTEGER NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO batch_provenance_index(batch_id, snapshot_id)
                    VALUES (?, ?)
                    ON CONFLICT(batch_id) DO UPDATE SET snapshot_id = excluded.snapshot_id
                    """,
                    [batch_id, snapshot_id],
                )
                connection.commit()
            finally:
                connection.close()
        except OSError, sqlite3.Error:
            # This is a derived accelerator only. Durable history/provenance remains
            # in DuckLake and the next recovery can fall back to a source scan.
            return

    def _lookup_existing_batch_commit(
        self,
        connection: Any,
        *,
        batch_id: str,
        ingestion_mode: HistoryIngestionMode,
        event_count: int,
        fingerprint: str,
        fingerprint_version: str | None = None,
    ) -> HistoricalBatchCommit | None:
        batch_rows = connection.execute(
            f"""
            SELECT ingestion_mode, event_count
            FROM {_CATALOG_NAME}.history.ingestion_batch
            WHERE batch_id = ?
            """,
            [batch_id],
        ).fetchall()
        if not batch_rows:
            return None
        if len(batch_rows) != 1:
            raise HistoricalBatchConflictError(
                f"historical batch identity is ambiguous: {batch_id}"
            )

        stored_mode = HistoryIngestionMode(_require_str(batch_rows[0][0], "ingestion_mode"))
        stored_count = _require_int(batch_rows[0][1], "event_count")
        if stored_mode != ingestion_mode or stored_count != event_count:
            raise HistoricalBatchConflictError(
                f"historical batch identity conflicts with stored metadata: {batch_id}"
            )

        def validate_commit_extra(extra_raw: object) -> bool:
            extra = _parse_commit_extra_info(extra_raw)
            if extra is None or extra.get("batch_id") != batch_id:
                return False
            stored_version = extra.get("fingerprint_version")
            if stored_version is None:
                # Only unversioned kinds (FILE) commit without a fingerprint version.
                expected = fingerprint if fingerprint_version is None else None
            elif stored_version == fingerprint_version:
                expected = fingerprint
            else:
                expected = None
            if (
                extra.get("schema") != _COMMIT_EXTRA_SCHEMA
                or extra.get("ingestion_mode") != ingestion_mode.value
                or extra.get("event_count") != event_count
                or expected is None
                or extra.get("fingerprint") != expected
            ):
                raise HistoricalBatchConflictError(
                    f"historical batch identity conflicts with commit provenance: {batch_id}"
                )
            return True

        indexed_snapshot_id = self._lookup_batch_snapshot_index(batch_id)
        if indexed_snapshot_id is not None:
            try:
                snapshot_time, author, extra_raw = self._snapshot_metadata_by_id(
                    connection,
                    indexed_snapshot_id,
                )
            except RuntimeError:
                pass
            else:
                if author == _COMMIT_AUTHOR and validate_commit_extra(extra_raw):
                    return HistoricalBatchCommit(
                        batch_id=batch_id,
                        snapshot_id=indexed_snapshot_id,
                        event_count=event_count,
                        committed_at=snapshot_time,
                    )

        matching_snapshots: list[tuple[int, datetime]] = []
        snapshot_rows = connection.execute(
            f"""
            SELECT snapshot_id, snapshot_time, commit_extra_info
            FROM {_CATALOG_NAME}.snapshots()
            WHERE author = ? AND commit_extra_info IS NOT NULL
            ORDER BY snapshot_id
            """,
            [_COMMIT_AUTHOR],
        ).fetchall()
        for snapshot_id_raw, snapshot_time_raw, extra_raw in snapshot_rows:
            if not validate_commit_extra(extra_raw):
                continue
            snapshot_id = _require_int(snapshot_id_raw, "snapshot_id")
            snapshot_time = _require_datetime(snapshot_time_raw, "snapshot_time")
            matching_snapshots.append((snapshot_id, snapshot_time))

        if len(matching_snapshots) != 1:
            raise HistoricalBatchConflictError(
                f"historical batch commit provenance is unavailable or ambiguous: {batch_id}"
            )
        snapshot_id, committed_at = matching_snapshots[0]
        self._record_batch_snapshot_index(batch_id, snapshot_id)
        return HistoricalBatchCommit(
            batch_id=batch_id,
            snapshot_id=snapshot_id,
            event_count=event_count,
            committed_at=committed_at,
        )


def _validate_opcua_batch_input(
    events: Sequence[OpcUaPersistentDataChangeEvent],
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[OpcUaPersistentDataChangeEvent, ...]:
    _validate_identifier(batch_id, "batch_id")
    if not isinstance(ingestion_mode, HistoryIngestionMode):
        raise ValueError("ingestion_mode must be a HistoryIngestionMode")

    batch = tuple(events)
    if not batch:
        raise ValueError("events must not be empty")
    if not all(isinstance(event, OpcUaPersistentDataChangeEvent) for event in batch):
        raise ValueError("events must contain OpcUaPersistentDataChangeEvent values")
    identities = tuple(event.local_delivery_identity for event in batch)
    if len(set(identities)) != len(identities):
        raise ValueError("events must have distinct local delivery identities")
    return batch


def _validate_file_batch_input(
    events: Sequence[FileBackfillEvent],
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[FileBackfillEvent, ...]:
    _validate_identifier(batch_id, "batch_id")
    if ingestion_mode not in {
        HistoryIngestionMode.BACKFILL,
        HistoryIngestionMode.IMPORT,
    }:
        raise ValueError("FILE historical batches require BACKFILL or IMPORT ingestion mode")
    batch = tuple(events)
    if not batch:
        raise ValueError("events must not be empty")
    if not all(isinstance(event, FileBackfillEvent) for event in batch):
        raise ValueError("events must contain FileBackfillEvent values")
    raw_ids = tuple(event.raw_evidence_id for event in batch)
    if len(set(raw_ids)) != len(raw_ids):
        raise ValueError("FILE events must have distinct raw_evidence_id values")
    return batch


def _file_batch_fingerprint(events: Sequence[FileBackfillEvent]) -> str:
    payload = [
        {
            "raw_evidence_id": event.raw_evidence_id,
            "source_id": event.source_id,
            "asset_id": event.asset_id,
            "measurement_point_id": event.measurement_point_id,
            "source_file": event.source_file,
            "source_sha256": event.source_sha256,
            "source_size_bytes": event.source_size_bytes,
            "sample_index": event.sample_index,
            "channel_id": event.channel_id,
            "event_at": event.event_at.isoformat(),
            "value": event.value,
            **(
                {"source_metadata_json": event.source_metadata_json}
                if event.source_metadata_json is not None
                else {}
            ),
        }
        for event in events
    ]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _batch_commit_extra_info(
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
    event_count: int,
    fingerprint: str,
    fingerprint_version: str | None = None,
) -> str:
    return json.dumps(
        {
            "schema": _COMMIT_EXTRA_SCHEMA,
            "batch_id": batch_id,
            "ingestion_mode": ingestion_mode.value,
            "event_count": event_count,
            "fingerprint": fingerprint,
            **({} if fingerprint_version is None else {"fingerprint_version": fingerprint_version}),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_commit_extra_info(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    raw = _require_str(value, "commit_extra_info")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise HistoricalBatchConflictError(
            "DuckLake commit_extra_info must contain valid JSON"
        ) from error
    if not isinstance(parsed, dict):
        raise HistoricalBatchConflictError("DuckLake commit_extra_info must contain a JSON object")
    return parsed


def _opcua_batch_fingerprint(events: Sequence[OpcUaPersistentDataChangeEvent]) -> str:
    payload: list[dict[str, object]] = []
    for event in events:
        registered = event.event
        observation = registered.notification.observation
        timing = event.event_time
        payload.append(
            {
                "source_id": registered.source_id,
                "asset_id": registered.asset_id,
                "endpoint_url": registered.endpoint_url,
                "measurement_point_id": registered.measurement_point_id,
                "collection_index": registered.collection_index,
                "channel_id": observation.channel_id,
                "node_id": observation.node_id,
                "value": observation.value,
                "status_code": observation.status_code,
                "status_good": observation.status_good,
                "status_text": observation.status_text,
                "variant_type": observation.variant_type,
                "source_timestamp": _format_optional_datetime(observation.source_timestamp),
                "server_timestamp": _format_optional_datetime(observation.server_timestamp),
                "received_at": observation.received_at.isoformat(),
                "ingested_at": timing.ingested_at.isoformat(),
                "event_at": _format_optional_datetime(timing.event_at),
                "event_time_basis": timing.basis.value,
                "connection_epoch": event.connection_epoch,
                "event_index": event.event_index,
                "replayed": registered.notification.replayed,
                # The fingerprint includes the semantic snapshot the rows were stored with.
                **(
                    {"semantic_binding": serialize_channel_semantic_binding(binding)}
                    if (binding := registered.semantic_binding) is not None
                    else {}
                ),
            }
        )
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_duckdb_module() -> Any:
    try:
        return importlib.import_module("duckdb")
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        raise DuckLakeRuntimeUnavailableError(
            "DuckLake history runtime is not installed; install the 'history' extra"
        ) from error


def _raw_event_row(
    event: OpcUaPersistentDataChangeEvent,
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[object, ...]:
    registered = event.event
    observation = registered.notification.observation
    event_time = event.event_time
    return (
        _raw_evidence_id(event),
        batch_id,
        ingestion_mode.value,
        event.source_id,
        registered.asset_id,
        registered.endpoint_url,
        registered.measurement_point_id,
        observation.channel_id,
        observation.node_id,
        observation.value,
        observation.status_code,
        observation.status_good,
        observation.status_text,
        observation.variant_type,
        observation.source_timestamp,
        observation.server_timestamp,
        observation.received_at,
        event_time.ingested_at,
        event_time.event_at,
        event_time.basis.value,
        registered.collection_index,
        event.connection_epoch,
        event.event_index,
        registered.notification.replayed,
        _semantic_binding_json(registered.semantic_binding),
    )


def _semantic_binding_json(binding: ChannelSemanticBinding | None) -> str | None:
    if binding is None:
        return None
    return json.dumps(
        serialize_channel_semantic_binding(binding),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _measurement_row(
    event: OpcUaPersistentDataChangeEvent,
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[object, ...]:
    registered = event.event
    observation = registered.notification.observation
    return (
        _raw_evidence_id(event),
        batch_id,
        event.source_id,
        SourceType.OPCUA.value,
        registered.asset_id,
        registered.measurement_point_id,
        observation.channel_id,
        event.event_time.event_at,
        event.event_time.basis.value,
        observation.value,
        observation.status_good,
        ingestion_mode.value,
    )


def _file_raw_event_row(
    event: FileBackfillEvent,
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[object, ...]:
    return (
        event.raw_evidence_id,
        batch_id,
        ingestion_mode.value,
        event.source_id,
        event.asset_id,
        event.measurement_point_id,
        event.source_file,
        event.source_sha256,
        event.source_size_bytes,
        event.sample_index,
        event.channel_id,
        event.event_at,
        event.value,
        event.source_metadata_json,
    )


def _file_measurement_row(
    event: FileBackfillEvent,
    *,
    batch_id: str,
    ingestion_mode: HistoryIngestionMode,
) -> tuple[object, ...]:
    return (
        event.raw_evidence_id,
        batch_id,
        event.source_id,
        SourceType.FILE.value,
        event.asset_id,
        event.measurement_point_id,
        event.channel_id,
        event.event_at,
        HistoricalEventTimeBasis.SOURCE_TIMESTAMP.value,
        event.value,
        # Legacy availability field; FILE has no asserted protocol quality.
        # HistoricalMeasurement.source_quality exposes UNKNOWN independently.
        event.value is not None,
        ingestion_mode.value,
    )


def _file_event_from_row(row: Sequence[object]) -> FileBackfillEvent:
    if len(row) != 12:
        raise RuntimeError("DuckLake FILE evidence row has an unexpected column count")
    return FileBackfillEvent(
        raw_evidence_id=_require_str(row[0], "raw_evidence_id"),
        source_id=_require_str(row[1], "source_id"),
        asset_id=_require_str(row[2], "asset_id"),
        measurement_point_id=_optional_str(row[3], "measurement_point_id"),
        source_file=_require_str(row[4], "source_file"),
        source_sha256=_require_str(row[5], "source_sha256"),
        source_size_bytes=_require_int(row[6], "source_size_bytes"),
        sample_index=_require_int(row[7], "sample_index"),
        channel_id=_require_str(row[8], "channel_id"),
        event_at=_require_datetime(row[9], "source_timestamp"),
        value=_optional_float(row[10], "value"),
        source_metadata_json=_optional_str(row[11], "source_metadata_json"),
    )


def _historical_measurement_from_row(row: Sequence[object]) -> HistoricalMeasurement:
    if len(row) != 11:
        raise RuntimeError("DuckLake measurement row has an unexpected column count")
    event_at = row[7]
    if event_at is not None and not isinstance(event_at, datetime):
        raise RuntimeError("DuckLake event_at must be a datetime or null")
    value = row[8]
    numeric_value: float | None
    if value is None:
        numeric_value = None
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError("DuckLake measurement value must be numeric or null")
    else:
        numeric_value = float(value)

    return HistoricalMeasurement(
        raw_evidence_id=_require_str(row[0], "raw_evidence_id"),
        source_id=_require_str(row[1], "source_id"),
        source_type=SourceType(_require_str(row[2], "source_type")),
        asset_id=_require_str(row[3], "asset_id"),
        measurement_point_id=_optional_str(row[4], "measurement_point_id"),
        channel_id=_require_str(row[5], "channel_id"),
        event_time_basis=HistoricalEventTimeBasis(_require_str(row[6], "event_time_basis")),
        event_at=event_at,
        value=numeric_value,
        status_good=_require_bool(row[9], "status_good"),
        ingestion_mode=HistoryIngestionMode(_require_str(row[10], "ingestion_mode")),
    )


def _raw_evidence_id(event: OpcUaPersistentDataChangeEvent) -> str:
    return _raw_evidence_id_from_identity(*event.local_delivery_identity)


def _raw_evidence_id_from_identity(
    source_id: str,
    connection_epoch: int,
    event_index: int,
) -> str:
    return "opcua:" + json.dumps(
        [source_id, connection_epoch, event_index],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _parse_semantic_binding_json(value: object) -> ChannelSemanticBinding | None:
    if value is None:
        return None
    try:
        return parse_channel_semantic_binding(json.loads(_require_str(value, "semantic_binding")))
    except (json.JSONDecodeError, ValueError) as error:
        raise RuntimeError(f"DuckLake OPC UA semantic binding is invalid: {error}") from error


def _opcua_event_from_row(row: Sequence[object]) -> OpcUaPersistentDataChangeEvent:
    if len(row) != 22:
        raise RuntimeError("DuckLake OPC UA evidence row has an unexpected column count")

    source_timestamp = _optional_datetime(row[11], "source_timestamp")
    server_timestamp = _optional_datetime(row[12], "server_timestamp")
    received_at = _require_datetime(row[13], "received_at")
    ingested_at = _require_datetime(row[14], "ingested_at")
    event_at = _optional_datetime(row[15], "event_at")
    basis = OpcUaEventTimeBasis(_require_str(row[16], "event_time_basis"))

    observation = OpcUaNodeObservation(
        channel_id=_require_str(row[4], "channel_id"),
        node_id=_require_str(row[5], "node_id"),
        value=_optional_float(row[6], "value"),
        status_code=_require_int(row[7], "status_code"),
        status_good=_require_bool(row[8], "status_good"),
        status_text=_require_str(row[9], "status_text"),
        variant_type=_optional_str(row[10], "variant_type"),
        source_timestamp=source_timestamp,
        server_timestamp=server_timestamp,
        received_at=received_at,
    )
    registered = RegisteredOpcUaDataChangeEvent(
        source_id=_require_str(row[0], "source_id"),
        asset_id=_require_str(row[1], "asset_id"),
        endpoint_url=_require_str(row[2], "endpoint_url"),
        measurement_point_id=_optional_str(row[3], "measurement_point_id"),
        collection_index=_require_int(row[17], "collection_index"),
        notification=OpcUaSubscriptionNotification(
            observation=observation,
            replayed=_require_bool(row[20], "replayed"),
        ),
        semantic_binding=_parse_semantic_binding_json(row[21]),
    )
    event_time = OpcUaEventTimeEvidence(
        basis=basis,
        source_timestamp=source_timestamp,
        server_timestamp=server_timestamp,
        received_at=received_at,
        ingested_at=ingested_at,
        event_at=event_at,
    )
    return OpcUaPersistentDataChangeEvent(
        event=registered,
        connection_epoch=_require_int(row[18], "connection_epoch"),
        event_index=_require_int(row[19], "event_index"),
        event_time=event_time,
    )


_OPCUA_RAW_COLUMNS = (
    ("raw_evidence_id", "VARCHAR"),
    ("batch_id", "VARCHAR"),
    ("ingestion_mode", "VARCHAR"),
    ("source_id", "VARCHAR"),
    ("asset_id", "VARCHAR"),
    ("endpoint_url", "VARCHAR"),
    ("measurement_point_id", "VARCHAR"),
    ("channel_id", "VARCHAR"),
    ("node_id", "VARCHAR"),
    ("value", "DOUBLE"),
    ("status_code", "UBIGINT"),
    ("status_good", "BOOLEAN"),
    ("status_text", "VARCHAR"),
    ("variant_type", "VARCHAR"),
    ("source_timestamp", "TIMESTAMPTZ"),
    ("server_timestamp", "TIMESTAMPTZ"),
    ("received_at", "TIMESTAMPTZ"),
    ("ingested_at", "TIMESTAMPTZ"),
    ("event_at", "TIMESTAMPTZ"),
    ("event_time_basis", "VARCHAR"),
    ("collection_index", "BIGINT"),
    ("connection_epoch", "BIGINT"),
    ("event_index", "BIGINT"),
    ("replayed", "BOOLEAN"),
    ("semantic_binding_json", "VARCHAR"),
)
_FILE_RAW_COLUMNS = (
    ("raw_evidence_id", "VARCHAR"),
    ("batch_id", "VARCHAR"),
    ("ingestion_mode", "VARCHAR"),
    ("source_id", "VARCHAR"),
    ("asset_id", "VARCHAR"),
    ("measurement_point_id", "VARCHAR"),
    ("source_file", "VARCHAR"),
    ("source_sha256", "VARCHAR"),
    ("source_size_bytes", "BIGINT"),
    ("sample_index", "BIGINT"),
    ("channel_id", "VARCHAR"),
    ("source_timestamp", "TIMESTAMPTZ"),
    ("value", "DOUBLE"),
    ("source_metadata_json", "VARCHAR"),
)
_MEASUREMENT_COLUMNS = (
    ("raw_evidence_id", "VARCHAR"),
    ("batch_id", "VARCHAR"),
    ("source_id", "VARCHAR"),
    ("source_type", "VARCHAR"),
    ("asset_id", "VARCHAR"),
    ("measurement_point_id", "VARCHAR"),
    ("channel_id", "VARCHAR"),
    ("event_at", "TIMESTAMPTZ"),
    ("event_time_basis", "VARCHAR"),
    ("value", "DOUBLE"),
    ("status_good", "BOOLEAN"),
    ("ingestion_mode", "VARCHAR"),
)


def _insert_columns(
    connection: Any,
    table: str,
    columns: tuple[tuple[str, str], ...],
    rows: Sequence[Sequence[object]],
) -> None:
    """Bind one typed list per column instead of one parameter set per row.

    Per-row executemany converted every value separately; column lists cut the
    measured AI-Hub insert time about threefold. Rows keep the column order.
    """
    if not rows:
        return
    if any(len(row) != len(columns) for row in rows):
        raise AssertionError(f"{table} row width does not match its column specification")
    names = ", ".join(name for name, _ in columns)
    values = ", ".join(f"unnest(?::{sql_type}[])" for _, sql_type in columns)
    with _cache_absent_pandas_import():
        connection.execute(
            f"INSERT INTO {_CATALOG_NAME}.{table} ({names}) SELECT {values}",
            [list(column) for column in zip(*rows, strict=True)],
        )


def _finite(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)  # type: ignore[arg-type]
    return number if isfinite(number) else None


def _validate_profile_periods(
    asset_id: str, channels: Sequence[str], periods: Sequence[tuple[str, datetime, datetime]]
) -> None:
    if not channels or len(channels) > 8:
        raise ValueError("profiles need 1 to 8 channels")
    for channel_id in channels:
        _validate_identifier(channel_id, "channel_id")
    if not 1 <= len(periods) <= 2 or len({name for name, _, _ in periods}) != len(periods):
        raise ValueError("profiles need one or two named periods")
    for _, start_at, end_at in periods:
        validate_asset_history_query(asset_id, start_at=start_at, end_at=end_at)
        if end_at - start_at > timedelta(days=31):
            raise ValueError("a profile period must not exceed 31 days")


def _create_profile_points(
    connection: Any,
    asset_id: str,
    channels: Sequence[str],
    periods: Sequence[tuple[str, datetime, datetime]],
    level: ProfileLevel | None = None,
    *,
    snapshot_id: int | None = None,
) -> None:
    """Raw observations of the periods with their usability, as temp table profile_points.

    Usable means a value that is neither null, protocol non-good nor one of several values at
    the same source/point/channel/time; the interpretation keeps unlike meanings apart. With a
    level, only the level's source and point at timestamps its level signal read in bounds stay.
    """
    if level is not None:
        _create_profile_points(
            connection,
            asset_id,
            tuple(dict.fromkeys((*channels, level.channel_id))),
            periods,
            snapshot_id=snapshot_id,
        )
        connection.execute(
            """
            DELETE FROM profile_points WHERE NOT (
                source_id = ? AND point_key = ? AND channel_id IN (SELECT unnest(?::VARCHAR[]))
                AND event_at IN (
                    SELECT event_at FROM profile_points
                    WHERE usable AND source_id = ? AND point_key = ? AND channel_id = ?
                        AND interpretation = ?
                        AND (? IS NULL OR value >= ?) AND (? IS NULL OR value < ?)
                )
            )
            """,
            [
                level.source_id,
                level.measurement_point_id or "",
                list(channels),
                level.source_id,
                level.measurement_point_id or "",
                level.channel_id,
                level.interpretation_json,
                level.low,
                level.low,
                level.high,
                level.high,
            ],
        )
        return
    at = (
        "" if snapshot_id is None else f"AT (VERSION => {_require_int(snapshot_id, 'snapshot_id')})"
    )
    low = min(start for _, start, _ in periods)
    high = max(end for _, _, end in periods)
    period_values = ", ".join("(?, ?::TIMESTAMPTZ, ?::TIMESTAMPTZ)" for _ in periods)
    connection.execute(
        f"""
        CREATE TEMP TABLE profile_points AS
        WITH periods(period, start_at, end_at) AS (VALUES {period_values}),
        selected AS (
            SELECT m.*, p.period,
                count(DISTINCT m.value) OVER identity_window
                + max(CASE WHEN m.value IS NULL THEN 1 ELSE 0 END) OVER identity_window
                > 1 AS conflict
            FROM (SELECT * FROM {_CATALOG_NAME}.history.measurement {at}) m
            JOIN periods p ON m.event_at >= p.start_at AND m.event_at < p.end_at
            WHERE m.asset_id = ?
                AND m.channel_id IN (SELECT unnest(?::VARCHAR[]))
                AND m.event_at >= ? AND m.event_at < ?
            WINDOW identity_window AS (
                PARTITION BY p.period, m.source_id, m.measurement_point_id,
                    m.channel_id, m.event_at
            )
        ), raw_metadata AS (
            SELECT f.raw_evidence_id, 'file' AS source_type, f.source_metadata_json
            FROM (SELECT * FROM {_CATALOG_NAME}.raw.file_measurement {at}) f
            WHERE f.asset_id = ?
                AND f.channel_id IN (SELECT unnest(?::VARCHAR[]))
                AND f.source_timestamp >= ? AND f.source_timestamp < ?
            UNION ALL
            SELECT o.raw_evidence_id, 'opcua' AS source_type,
                CASE WHEN json_extract_string(o.semantic_binding_json, '$.source_id')
                        = o.source_id
                    AND json_extract_string(o.semantic_binding_json, '$.channel_id')
                        = o.channel_id
                THEN json_object(
                    'schema', 'opcua-semantic-snapshot',
                    'semantics', json(o.semantic_binding_json)
                )::VARCHAR END AS source_metadata_json
            FROM (SELECT * FROM {_CATALOG_NAME}.raw.opcua_data_change {at}) o
            WHERE o.asset_id = ?
                AND o.channel_id IN (SELECT unnest(?::VARCHAR[]))
                AND o.event_at >= ? AND o.event_at < ?
        )
        SELECT s.period, s.channel_id, s.source_id, s.source_type,
            coalesce(s.measurement_point_id, '') AS point_key, s.event_at, s.value,
            json_object(
                'binding', json_extract(f.source_metadata_json, '$.binding'),
                'semantics', json_extract(f.source_metadata_json, '$.semantics')
            )::VARCHAR AS interpretation,
            s.source_type != 'file' AND NOT s.status_good AS non_good,
            s.conflict,
            s.value IS NOT NULL AND NOT s.conflict
                AND (s.source_type = 'file' OR s.status_good) AS usable
        FROM selected s LEFT JOIN raw_metadata f
            ON s.raw_evidence_id = f.raw_evidence_id AND s.source_type = f.source_type
        """,
        [
            *(item for name, start, end in periods for item in (name, start, end)),
            *(asset_id, list(channels), low, high) * 3,
        ],
    )


def _opcua_display_metadata_sql(*, upper_bound: bool, at: str = "") -> str:
    """OPC UA raw rows as display metadata shaped like FILE metadata semantics.

    Only a semantic snapshot naming the row's own source and channel is shown;
    parameters: asset_id, channel_id, start_at[, end_at].
    """
    time_filter = "AND event_at >= ?" + (" AND event_at < ?" if upper_bound else "")
    return f"""SELECT raw_evidence_id, 'opcua' AS source_type,
                        CASE WHEN json_extract_string(semantic_binding_json, '$.source_id')
                                = source_id
                            AND json_extract_string(semantic_binding_json, '$.channel_id')
                                = channel_id
                        THEN json_object(
                            'schema', 'opcua-semantic-snapshot',
                            'semantics', json(semantic_binding_json)
                        )::VARCHAR END AS source_metadata_json,
                        NULL::VARCHAR AS source_file, NULL::VARCHAR AS source_sha256
                    FROM {_CATALOG_NAME}.raw.opcua_data_change {at}
                    WHERE asset_id = ? AND channel_id = ? {time_filter}"""


def _semantic_ctes(at: str, *, channel_filter: bool) -> str:
    """`bound` and `f` CTEs: FILE and OPC UA bindings in one identity-verified shape.

    Parameters per branch: asset_id, source_id, [channel list,] start_at, end_at.
    """
    channels = "AND channel_id IN (SELECT unnest(?::VARCHAR[]))" if channel_filter else ""
    return f"""bound AS (
                        SELECT raw_evidence_id, 'file' AS source_type, source_id, channel_id,
                            json_extract(source_metadata_json, '$.semantics') AS b
                        FROM {_CATALOG_NAME}.raw.file_measurement {at}
                        WHERE asset_id = ? AND source_id = ? {channels}
                            AND source_timestamp >= ? AND source_timestamp < ?
                        UNION ALL
                        SELECT raw_evidence_id, 'opcua' AS source_type, source_id, channel_id,
                            json(semantic_binding_json) AS b
                        FROM {_CATALOG_NAME}.raw.opcua_data_change {at}
                        WHERE asset_id = ? AND source_id = ? {channels}
                            AND event_at >= ? AND event_at < ?
                    ), f AS (
                        -- A binding counts only for the raw row it names; a snapshot for
                        -- another source or channel is treated as unresolved.
                        SELECT raw_evidence_id, source_type,
                            CASE WHEN identity THEN json_extract_string(b, '$.version') END AS ver,
                            CASE WHEN identity THEN json_extract_string(
                                b, '$.definition.observed_property'
                            ) END AS prop,
                            CASE WHEN identity
                                THEN json_extract_string(b, '$.definition.scope') END AS scope,
                            CASE WHEN identity
                                THEN json_extract_string(b, '$.definition.unit') END AS unit
                        FROM (
                            SELECT *, coalesce(
                                json_extract_string(b, '$.source_id') = source_id
                                AND json_extract_string(b, '$.channel_id') = channel_id,
                                false
                            ) AS identity
                            FROM bound
                        )
                    )"""


def _quote_sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _validate_identifier(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    if value != value.strip():
        raise ValueError(f"{field_name} must not contain surrounding whitespace")


def _require_str(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"DuckLake {field_name} must be a string")
    return value


def _optional_str(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _require_str(value, field_name)


def _require_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError(f"DuckLake {field_name} must be numeric")
    return float(value)


def _optional_float(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError(f"DuckLake {field_name} must be numeric or null")
    return float(value)


def _format_optional_datetime(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _require_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise RuntimeError(f"DuckLake {field_name} must be a timezone-aware datetime")
    return value


def _optional_datetime(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    return _require_datetime(value, field_name)


def _require_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise RuntimeError(f"DuckLake {field_name} must be boolean")
    return value


def _require_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError(f"DuckLake {field_name} must be an integer")
    return value


def _validate_non_negative_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if value < 0:
        raise ValueError(f"{field_name} must not be negative")


def _validate_positive_int(value: int, field_name: str) -> None:
    _validate_non_negative_int(value, field_name)
    if value < 1:
        raise ValueError(f"{field_name} must be at least 1")


def _validate_optional_positive_int(value: int | None, field_name: str) -> None:
    if value is None:
        return
    _validate_positive_int(value, field_name)


def _canonical_fingerprint_value(value: object) -> object:
    if isinstance(value, datetime):
        return {"type": "datetime", "value": value.isoformat()}
    if isinstance(value, bytes):
        return {"type": "bytes", "value": value.hex()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return {"type": type(value).__name__, "value": str(value)}
