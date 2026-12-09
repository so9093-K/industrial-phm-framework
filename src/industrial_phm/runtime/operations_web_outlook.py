"""Read-only condition outlook of one stored signal: degradation, remaining margin, evidence.

The same series the forecast reads (1,000 buckets of one signal identity, or analyzed
acquisition features on the acquisition axis) is measured against its own early baseline and
forecast towards the management level and end condition the user sets. Nothing is stored.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qs

import numpy as np

from industrial_phm.application.condition_outlook import degradation, linear_reach
from industrial_phm.application.criterion_reach import (
    CriterionKind,
    criterion_applies,
    judgement,
    reading,
    rounded,
)
from industrial_phm.application.forecast import (
    DEFAULT_CHANGEPOINT_PRIOR_SCALE,
    DEFAULT_CHANGEPOINT_RANGE,
    HISTORY_PER_HORIZON,
    MIN_POINTS,
    ForecastUnavailable,
    backtest,
    limit_reach,
)
from industrial_phm.application.outlook_text import outlook_sentences
from industrial_phm.application.phm_analysis import (
    PhmAnalysisError,
    PhmBinding,
    SqlitePhmAnalysisStore,
    StepState,
)
from industrial_phm.models.package import ModelTask
from industrial_phm.runtime.operations_live import OperationsReadError
from industrial_phm.runtime.operations_web_explore import package_task, record_selection
from industrial_phm.runtime.operations_web_forecast import (
    _ORIGIN,
    acquisition_points,
    history_points,
    measurement_version,
    recent_feature_values,
)
from industrial_phm.runtime.operations_workspace import OperationsWorkspace
from industrial_phm.runtime.public_datasets import asset_nameplate

OUTLOOK_ROUTE = "/api/v1/outlook"
# A forecast that follows trend changes readily, for comparison with the chosen settings.
RESPONSIVE_PRIOR = 0.3
RECENT_SHARE = 0.3
_TIME_STEPS = 400
RECENT_RESULTS = 10


def handle_outlook_read(
    workspace: OperationsWorkspace, raw_query: str
) -> tuple[HTTPStatus, dict[str, Any]]:
    try:
        query = parse_qs(raw_query, strict_parsing=False, keep_blank_values=True)
        if any(len(values) != 1 for values in query.values()):
            raise ValueError("repeated query parameter")
        params = {name: values[0] for name, values in query.items()}
        return HTTPStatus.OK, condition_outlook(workspace, **outlook_arguments(params))
    except ForecastUnavailable as error:
        return HTTPStatus.UNPROCESSABLE_ENTITY, {
            "error": "outlook_unavailable",
            "reason": error.reason,
        }
    except LookupError:
        return HTTPStatus.NOT_FOUND, {"error": "nothing_to_outlook"}
    except ValueError:
        return HTTPStatus.BAD_REQUEST, {"error": "invalid_outlook_query"}
    except OperationsReadError, PhmAnalysisError, OSError, sqlite3.Error:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "outlook_store_unavailable"}


def outlook_arguments(params: dict[str, str]) -> dict[str, Any]:
    """The outlook a query names, checked against the same ranges as the forecast."""
    asset_id = params.get("asset_id", "")
    if not 0 < len(asset_id) <= 512:
        raise ValueError("asset_id is required")
    kind = params.get("kind", "")
    if kind not in {"history", "acquisition"} or not 0 < len(params.get("series", "")) <= 512:
        raise ValueError("kind and series are required")
    direction = params.get("direction", "upper")
    if direction not in {"upper", "lower"}:
        raise ValueError("invalid direction")
    limits = {
        name: _finite(params[key])
        for name, key in (("management", "management_limit"), ("end", "end_limit"))
        if params.get(key)
    }
    prior = _finite(params.get("changepoint_prior_scale", str(DEFAULT_CHANGEPOINT_PRIOR_SCALE)))
    change_range = _finite(params.get("changepoint_range", str(DEFAULT_CHANGEPOINT_RANGE)))
    training = int(params["training_points"]) if params.get("training_points") else None
    assumed = (
        _finite(params["assumed_period_seconds"]) if params.get("assumed_period_seconds") else None
    )
    seasonality = params.get("seasonality", "auto")
    criterion = params.get("criterion") or None
    # 교체 검토 기준이 무엇에서 나왔는지(비교 기간 최대값과 배수): 판단이 그 근거를 말한다.
    highest, multiple = params.get("review_highest"), params.get("review_multiple")
    if bool(highest) != bool(multiple):
        raise ValueError("review basis needs its highest value and multiple")
    basis = (
        {"highest": _finite(highest), "multiple": _finite(multiple)}
        if highest and multiple
        else None
    )
    if (
        not 0.001 <= prior <= 0.5
        or not 0.5 <= change_range <= 0.95
        or (training is not None and not 20 <= training <= 1000)
        or (assumed is not None and (kind != "acquisition" or not 1 <= assumed <= 86400))
        or seasonality not in {"auto", "off"}
        or criterion not in {None, "rated", "review"}
        or (basis is not None and (criterion != "review" or "management" not in limits))
        or (
            basis is not None
            and rounded(basis["multiple"] * basis["highest"]) != limits["management"]
        )
    ):
        raise ValueError("forecast setting out of range")
    return {
        "asset_id": asset_id,
        "kind": kind,
        "series": params["series"],
        "limits": limits,
        "upper": direction == "upper",
        "changepoint_prior_scale": prior,
        "changepoint_range": change_range,
        "training_points": training,
        "seasonal": seasonality != "off",
        "assumed_period_seconds": assumed,
        "record_selector": record_selection(params),
        "criterion": criterion,
        "basis": basis,
    }


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("value must be finite")
    return value


def verify_outlook_provenance(outlook: dict[str, Any], params: dict[str, str]) -> None:
    """Reject a recomputed outlook whose provenance differs from what the browser showed.

    Optional selectors identify the displayed source and time basis. A submitted
    selector must match the supervisor's freshly computed facts before any write;
    ``measurement_version`` alone does not bind a model or time basis.
    """
    for selector in ("source_id", "binding_id", "measurement_version", "time_basis", "record_key"):
        if selector in params and outlook.get(selector) != params[selector]:
            raise ValueError(f"outlook evidence changed: {selector}")
    if "recorded_period_seconds" in params:
        recorded = outlook.get("recorded_period_seconds")
        if recorded is None or float(params["recorded_period_seconds"]) != recorded:
            raise ValueError("outlook evidence changed: recorded acquisition interval")


def condition_outlook(
    workspace: OperationsWorkspace,
    asset_id: str,
    *,
    kind: str,
    series: str,
    limits: dict[str, float],
    upper: bool = True,
    changepoint_prior_scale: float = DEFAULT_CHANGEPOINT_PRIOR_SCALE,
    changepoint_range: float = DEFAULT_CHANGEPOINT_RANGE,
    training_points: int | None = None,
    seasonal: bool = True,
    assumed_period_seconds: float | None = None,
    record_selector: dict[str, str] | None = None,
    criterion: CriterionKind | None = None,
    basis: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Degradation indicator, remaining margin under four readings, and the evidence used.

    ``criterion`` names the management level as a vibration's replacement-review level (or the
    rated current, which is also recognised without it); the outlook then also says what
    reaching it means.
    """
    if kind == "history":
        times, values, meta = history_points(workspace, asset_id, series, record_selector)
        meta.pop("available_records", None)
    else:
        times, values, meta = acquisition_points(
            workspace,
            asset_id,
            series,
            assumed_period_seconds=assumed_period_seconds,
            count_mode=True,
            selection=record_selector,
        )
        seasonal = False
    pairs = [(t, v) for t, v in zip(times, values, strict=True) if math.isfinite(v)]
    if len(pairs) < MIN_POINTS:
        raise ForecastUnavailable("few-points")
    times, values = [t for t, _ in pairs], [v for _, v in pairs]
    version = measurement_version(asset_id, kind, series, times, values, meta)
    acquisitions = kind == "acquisition"
    period = meta.get("period_seconds") or 1.0
    span = (times[-1] - times[0]).total_seconds()
    if acquisitions:
        scale = period
        axis = [1 + (t - _ORIGIN).total_seconds() / period for t in times]
        labels: list[Any] = [round(x) for x in axis]
        rate_unit = "acquisition"
    else:
        rate_unit = "day" if span >= 3 * 86_400 else "hour"
        scale = 86_400 if rate_unit == "day" else 3_600
        axis = [(t - times[0]).total_seconds() / scale for t in times]
        labels = [t.astimezone(UTC).isoformat() for t in times]
    recent_readings = (
        recent_feature_values(
            SqlitePhmAnalysisStore(workspace.phm_analysis_path), meta["binding_id"], labels[-1]
        ).get(series, {})
        if acquisitions
        else None
    )
    indicator = degradation(axis, values, counted=acquisitions, recent_readings=recent_readings)
    for window in ("baseline", "recent"):
        part = indicator[window]
        part["from"], part["to"] = labels[part["first_index"]], labels[part["last_index"]]
    departure = indicator["departure"]
    if departure is not None:
        since = departure["since_index"]
        departure["since"] = None if since is None else labels[since]

    used = len(values) if training_points is None else min(training_points, len(values))
    train_span = (times[-1] - times[len(values) - used]).total_seconds()
    search_seconds = train_span / HISTORY_PER_HORIZON
    steps = _TIME_STEPS
    if acquisitions:
        steps = max(1, min(2000, math.floor(search_seconds / period)))
        search_seconds = steps * period
    if search_seconds <= 0:
        raise ForecastUnavailable("short-history")

    scenarios = []
    if limits:
        readings = [("current", changepoint_prior_scale, training_points)]
        recent = max(MIN_POINTS, round(len(values) * RECENT_SHARE))
        if recent < used:
            readings.append(("recent", changepoint_prior_scale, recent))
        responsive = (
            RESPONSIVE_PRIOR
            if changepoint_prior_scale < RESPONSIVE_PRIOR
            else DEFAULT_CHANGEPOINT_PRIOR_SCALE
        )
        readings.append(("responsive", responsive, training_points))
        for name, prior, training in readings:
            result = limit_reach(
                times,
                values,
                limits,
                upper=upper,
                search_seconds=search_seconds,
                steps=steps,
                seasonal=seasonal,
                changepoint_prior_scale=prior,
                changepoint_range=changepoint_range,
                training_points=training,
            )
            scenarios.append(
                {
                    "id": name,
                    "changepoint_prior_scale": prior,
                    "training_points": result["points"],
                    **result,
                }
            )
        scenarios.append(
            {
                "id": "linear",
                **linear_reach(
                    values[-1],
                    indicator["rate"] / scale,
                    indicator["rate_points"],
                    limits,
                    upper=upper,
                    search_seconds=search_seconds,
                ),
            }
        )
        for scenario in scenarios:
            for reached in scenario["limits"].values():
                for key in ("expected", "earliest", "latest"):
                    if reached[key] is not None and acquisitions:
                        # The first whole acquisition at or after the reaching point.
                        reached[key] = math.ceil(reached[key] / period - 1e-6)

    # How far the same reading can be trusted: hide the latest stretch it would have to
    # foresee, predict it from what came before and compare. Only with conditions to reach.
    trained = len(values) - used
    check = (
        backtest(
            times[trained:],
            np.asarray(values[trained:], dtype=float),
            search_seconds,
            seasonal,
            changepoint_prior_scale=changepoint_prior_scale,
            changepoint_range=changepoint_range,
        )
        if limits
        else None
    )
    models = anomaly_models(
        workspace,
        asset_id,
        source_id=meta["source_id"],
        measurement_point_id=meta.get("measurement_point_id"),
        kind=kind,
        feature=series,
    )
    anomaly = models[0] if models else None
    # A saved outlook must be tied to the exact observations and anomaly evidence
    # that produced it, not merely the same selected form fields.
    revision = hashlib.sha256(
        json.dumps(
            {
                "presentation_version": 2,
                "measurements": [(t.isoformat(), v) for t, v in zip(times, values, strict=True)],
                "source_id": meta["source_id"],
                "measurement_point_id": meta.get("measurement_point_id"),
                "anomaly": models,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    body = {
        "data_version": revision,
        "measurement_version": version,
        "schema_version": 1,
        "asset_id": asset_id,
        "kind": kind,
        "series": series,
        "axis": "acquisition" if acquisitions else "time",
        **meta,
        "record": {"first": labels[0], "last": labels[-1], "points": len(values)},
        "rate_unit": rate_unit,
        "degradation": indicator,
        "conditions": {
            "direction": "upper" if upper else "lower",
            "management": limits.get("management"),
            "end": limits.get("end"),
        },
        "settings": {
            "changepoint_prior_scale": changepoint_prior_scale,
            "changepoint_range": changepoint_range,
            "training_points": training_points,
            "seasonality": "auto" if seasonal else "off",
        },
        "search": {
            "seconds": search_seconds,
            "acquisitions": steps if acquisitions else None,
            "until": round(axis[-1]) + steps
            if acquisitions
            else (times[-1] + timedelta(seconds=search_seconds)).astimezone(UTC).isoformat(),
        },
        "offset_unit": "acquisition" if acquisitions else "second",
        "scenarios": scenarios,
        # The model with the most results first; every model is kept so one that stays quiet
        # is never the only model shown.
        "anomaly_model": anomaly,
        "anomaly_models": models,
        # 정격(공개 데이터의 설비 정보): 전류 전망은 정격 전류를 기본 기준으로 삼는다.
        "nameplate": asset_nameplate(asset_id) if kind == "history" else None,
        "check": check,
        "meaning": "remaining-margin-to-user-conditions-not-a-diagnosis",
    }
    if criterion is not None and not criterion_applies(body, criterion):
        raise ValueError("criterion does not apply to this signal and level")
    # 전류의 관리 기준이 설비 정격 전류와 같으면 묻지 않아도 정격 전류로 읽는다. 교체 검토 기준은
    # 고른 변화의 비교 기간에서 나와 서버가 따로 알 수 없으므로 화면이 알려 준다.
    if criterion is None and criterion_applies(body, "rated"):
        criterion = "rated"
    # 요약·모니터링·전망 화면·저장 기록·AI가 읽는 하나의 기준 도달.
    body["reading"] = {name: reading(body, name) for name in ("management", "end")}
    body["judgement"] = judgement(body, criterion, basis) if criterion is not None else None
    # The screen's sentences, worded once for the screen and its saved records.
    body["sentences"] = outlook_sentences(body)
    return body


def anomaly_models(
    workspace: OperationsWorkspace,
    asset_id: str,
    *,
    source_id: str,
    measurement_point_id: str | None,
    kind: str,
    feature: str,
) -> list[dict[str, Any]]:
    """Only connect analysis evidence from the selected signal's source and input axis."""
    store = SqlitePhmAnalysisStore(workspace.phm_analysis_path)
    if not store.path.exists():
        return []
    bindings = [
        binding
        for binding in store.list_bindings()
        if binding.asset_id == asset_id
        and binding.source_id == source_id
        and (measurement_point_id is None or binding.measurement_point_id == measurement_point_id)
        and binding.step_kind.value
        in (
            {"acquisition-snapshot"}
            if kind == "acquisition"
            else {"observation-window", "history-window"}
        )
        and package_task(workspace, binding.package_id) == ModelTask.ANOMALY_SCORE.value
        and (kind != "acquisition" or _package_uses_feature(workspace, binding.package_id, feature))
    ]
    counts = {
        binding.binding_id: store.count_between(binding.binding_id, 0, 2**62).get("analyzed", 0)
        for binding in bindings
    }
    ordered = sorted(bindings, key=lambda binding: -counts[binding.binding_id])
    return [_evidence(store, binding, counts[binding.binding_id]) for binding in ordered]


def _evidence(store: SqlitePhmAnalysisStore, best: PhmBinding, count: int) -> dict[str, Any]:
    latest = store.latest_result(best.binding_id, state=StepState.ANALYZED)
    intervals = store.list_intervals(best.binding_id)
    exceeding_count, first_exceeding = store.analyzed_threshold_exceedance(best.binding_id)
    recent = store.recent_analyzed(best.binding_id, limit=RECENT_RESULTS)

    def at(value: datetime | None) -> str | None:
        return None if value is None else value.astimezone(UTC).isoformat()

    output = dict(latest.output) if latest is not None else {}
    return {
        "binding_id": best.binding_id,
        "package_id": best.package_id,
        "step_kind": best.step_kind,
        "results": count,
        "read": count,
        "exceeding": exceeding_count,
        "first_exceeding": None
        if first_exceeding is None
        else {
            "position": first_exceeding.position,
            "at": at(first_exceeding.event_start),
        },
        "recent": {
            "results": len(recent),
            "exceeding": sum(r.output.get("exceeds_threshold") is True for r in recent),
        },
        "latest": None
        if latest is None
        else {
            "position": latest.position,
            "at": at(latest.event_start),
            "score": output.get("score"),
            "threshold": output.get("threshold"),
            "exceeds": output.get("exceeds_threshold"),
        },
        "intervals": [
            {
                "start_position": interval.start_position,
                "end_position": interval.end_position,
                "start_at": at(interval.start_event_at),
                "steps": interval.step_count,
                "peak_score": interval.peak_score,
                "open": interval.open,
            }
            for interval in intervals[-5:]
        ],
        "interval_count": len(intervals),
    }


def _package_uses_feature(workspace: OperationsWorkspace, package_id: str, feature: str) -> bool:
    """Only show model scores tied to the selected feature in the declared package input."""
    try:
        manifest = json.loads((workspace.models_path / package_id / "package.json").read_text())
        names = manifest["input"]["feature_names"]
    except OSError, ValueError, TypeError, KeyError:
        return False
    return isinstance(names, list) and feature in names
