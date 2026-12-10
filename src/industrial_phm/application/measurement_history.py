"""Bounded measurement-history read models for the Operations trend surface."""

from dataclasses import dataclass
from datetime import datetime

from industrial_phm.application.asset_history import HistoricalMeasurement


@dataclass(frozen=True, slots=True)
class HistoryAssetSummary:
    asset_id: str
    start_at: datetime
    end_at: datetime
    measurement_count: int


@dataclass(frozen=True, slots=True)
class HistoryStream:
    """One (source, measurement point) stream of an asset: its channels and stored extent."""

    source_id: str
    measurement_point_id: str | None
    channels: tuple[str, ...]
    start_at: datetime
    end_at: datetime
    # 신호마다 처음 값이 기록된 시각(값 없이 시각만 있는 신호는 None).
    valued_since: tuple[tuple[str, datetime | None], ...] = ()


@dataclass(frozen=True, slots=True)
class MeasurementHistoryPoint:
    measurement: HistoricalMeasurement
    conflicting_duplicate: bool
    source_metadata_json: str | None = None
    source_file: str | None = None
    source_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class MeasurementHistoryPage:
    points: tuple[MeasurementHistoryPoint, ...]
    truncated: bool
    point_budget: int

    def __post_init__(self) -> None:
        if not 1 <= self.point_budget <= 10000 or len(self.points) > self.point_budget:
            raise ValueError("history page exceeds the supported point budget")


@dataclass(frozen=True, slots=True)
class MeasurementHistoryBucket:
    source_id: str
    source_type: str
    measurement_point_id: str | None
    bucket_start: datetime
    bucket_end: datetime
    first_event_at: datetime
    last_event_at: datetime
    observation_count: int
    usable_count: int
    null_count: int
    non_good_count: int
    conflict_count: int
    minimum: float | None
    maximum: float | None
    mean: float | None
    interpretation_json: str


@dataclass(frozen=True, slots=True)
class MeasurementHistoryAggregation:
    """Presentation-only buckets over the full requested interval, not source statistics."""

    start_at: datetime
    end_at: datetime
    bucket_seconds: float
    snapshot_id: int
    buckets: tuple[MeasurementHistoryBucket, ...]


@dataclass(frozen=True, slots=True)
class MultiSignalMeasurementHistoryBucket:
    channel_id: str
    source_id: str
    source_type: str
    measurement_point_id: str | None
    bucket_start: datetime
    bucket_end: datetime
    first_event_at: datetime
    last_event_at: datetime
    observation_count: int
    usable_count: int
    null_count: int
    non_good_count: int
    conflict_count: int
    minimum: float | None
    maximum: float | None
    mean: float | None
    interpretation_json: str


@dataclass(frozen=True, slots=True)
class MultiSignalMeasurementHistoryAggregation:
    """Bounded per-channel presentation buckets sharing one requested time axis."""

    start_at: datetime
    end_at: datetime
    bucket_seconds: float
    snapshot_id: int
    buckets: tuple[MultiSignalMeasurementHistoryBucket, ...]


@dataclass(frozen=True, slots=True)
class MeasurementProfile:
    """Exact statistics of one signal identity in one period, from its raw observations.

    Usable values exclude nulls, protocol non-good and conflicting observations. Intervals
    are between consecutive usable timestamps; a constant run is consecutive usable
    observations with one value. The histogram shares its edges with the other period.
    """

    period: str
    channel_id: str
    source_id: str
    source_type: str
    measurement_point_id: str | None
    interpretation_json: str
    observation_count: int
    usable_count: int
    null_count: int
    non_good_count: int
    conflict_count: int
    first_event_at: datetime | None
    last_event_at: datetime | None
    minimum: float | None
    maximum: float | None
    mean: float | None
    standard_deviation: float | None
    quantiles: tuple[float, ...] | None  # 5, 25, 50, 75, 95 %
    median_interval_seconds: float | None
    largest_gap_seconds: float | None
    largest_gap_start: datetime | None
    largest_gap_end: datetime | None
    long_gap_count: int
    longest_constant_count: int
    longest_constant_start: datetime | None
    longest_constant_end: datetime | None
    histogram_low: float | None
    histogram_high: float | None
    histogram: tuple[int, ...]
    outside_other_band: int | None  # values outside the other period's 5-95 % range
    # Usable values whose size is below SMALL_VALUE_LIMIT. Only a current in A reports it, as a
    # count of low-current measurements (the electrical analysis' 1 A floor), never as a stop.
    small_value_count: int = 0


@dataclass(frozen=True, slots=True)
class ValueOccupancyBucket:
    """Usable observations of one time bucket counted per value band.

    ``counts[i]`` holds the values below ``edges[i]`` and at or above ``edges[i - 1]``; the
    last count holds the values at or above the last edge.
    """

    bucket_start: datetime
    bucket_end: datetime
    counts: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ValueOccupancy:
    """How long one signal identity stayed in each value band, per time bucket.

    Counts are of usable raw observations, one per timestamp, so a share of time is exact; a
    bucket mean would blend the bands the signal moved between. Empty buckets are left out.
    """

    start_at: datetime
    end_at: datetime
    bucket_seconds: float
    edges: tuple[float, ...]
    minimum: float | None
    maximum: float | None
    buckets: tuple[ValueOccupancyBucket, ...]


@dataclass(frozen=True, slots=True)
class LevelAggregationBucket:
    """One signal identity's usable values in one time bucket while one level band held.

    The band of a value is that of the level signal measured at the same timestamp.
    """

    channel_id: str
    interpretation_json: str
    bucket_start: datetime
    bucket_end: datetime
    band: int
    usable_count: int
    first_event_at: datetime
    last_event_at: datetime
    minimum: float
    maximum: float
    mean: float


@dataclass(frozen=True, slots=True)
class ProfileLevel:
    """Describe only values measured while a level signal read within bounds.

    The level signal is one identity of one source and point; ``low`` is inclusive and
    ``high`` exclusive, and None leaves that side open.
    """

    source_id: str
    measurement_point_id: str | None
    channel_id: str
    interpretation_json: str
    low: float | None
    high: float | None


@dataclass(frozen=True, slots=True)
class StreamAggregation:
    """The signal identities of one source and point, each on its own bucket grid.

    ``buckets`` hold every observation; ``level_buckets`` split the usable values by the band
    of the level signal at the same timestamp, when a level was asked for.
    """

    snapshot_id: int
    edges: tuple[float, ...]
    buckets: tuple[MultiSignalMeasurementHistoryBucket, ...]
    level_buckets: tuple[LevelAggregationBucket, ...]


PROFILE_QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)
SMALL_VALUE_LIMIT = 1.0


@dataclass(frozen=True, slots=True)
class PairedXRange:
    """The y values of one period's pairs whose x fell in one narrow range.

    The ranges split the x span both periods share into equal widths, so a period's range ``bin``
    covers the same x as the other period's range ``bin``: comparing them asks whether y changed
    at the same x, which a correlation alone cannot say.
    """

    bin: int
    x_low: float
    x_high: float
    pair_count: int
    y_median: float
    y_q1: float
    y_q3: float


@dataclass(frozen=True, slots=True)
class MeasurementPairGroup:
    """Two channels paired at identical timestamps of one source and measurement point.

    Only usable observations pair; nothing is interpolated or shifted in time. Each channel's
    interpretation (unit and meaning) is part of the group, so a mapping that changed within
    the period yields separate groups instead of one mixed correlation. Correlations use every
    pair; ``points`` is an even sample of them for drawing.
    """

    period: str
    source_id: str
    measurement_point_id: str | None
    x_interpretation_json: str
    y_interpretation_json: str
    x_usable_count: int
    y_usable_count: int
    pair_count: int
    pearson: float | None
    spearman: float | None
    points: tuple[tuple[datetime, float, float], ...]
    by_x: tuple[PairedXRange, ...] = ()
    x_median: float | None = None
    y_median: float | None = None
