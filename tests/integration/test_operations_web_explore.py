"""Signal exploration routes over a real workspace: acquisition features and stored history."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread
from typing import Any
from urllib.parse import urlencode

import pytest

from industrial_phm.application.backfill import FileBackfillEvent
from industrial_phm.history import DuckLakeAssetHistory, DuckLakeAssetHistoryConfig
from industrial_phm.runtime.operations_web_http import create_operations_web_read_server
from tests.support.phm import analyze, deliver, phm_workspace

RMS = "feature.Horizontal_vibration_signals.rms"
BASE = datetime(2026, 10, 14, tzinfo=UTC)


def _serve(root: Path):
    server = create_operations_web_read_server(root)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(path: str, **query: Any) -> tuple[int, dict[str, Any]]:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            url = path + ("?" + urlencode(query, doseq=True) if query else "")
            connection.request("GET", url, headers={"Host": f"127.0.0.1:{server.server_port}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def stop() -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    return get, stop


def test_acquisition_ranges_are_compared_by_their_stored_features(tmp_path: Path) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    for ordinal, scale in enumerate((0.5, 0.5, 0.55, 0.5, 3.0, 3.1, 3.0, 3.2), start=1):
        deliver(workspace, tmp_path / "waves", ordinal, scale, amplitude_unit="g")
    analyze(workspace)
    get, stop = _serve(workspace.root)
    try:
        status, sources = get("/api/v1/explore/sources", asset_id="bearing-a")
        assert status == 200 and sources["history"] is None
        acquisition = sources["acquisition"]
        assert (acquisition["first"], acquisition["last"], acquisition["count"]) == (1, 8, 8)
        assert {"key": RMS, "label": "수평 진동 크기 (RMS)"} in acquisition["features"]
        assert [m["task"] for m in acquisition["models"]] == ["anomaly-score", "anomaly-score"]

        status, body = get(
            "/api/v1/explore/profile",
            asset_id="bearing-a",
            kind="acquisition",
            series=[RMS],
            a_from=1,
            a_to=4,
            b_from=5,
            b_to=8,
        )
        assert status == 200 and body["periods"] == {
            "a": {"from": 1, "to": 4},
            "b": {"from": 5, "to": 8},
        }
        (series,) = body["series"]
        a, b = series["periods"]["a"], series["periods"]["b"]
        assert (a["observation_count"], a["usable_count"], a["missing_count"]) == (4, 4, 0)
        assert b["quantiles"][2] > a["quantiles"][2]
        assert series["unit"] == "g"
        assert series["comparison"]["b_outside_a_band"] == 4
        assert series["comparison"]["b_outside_a_band_percent"] == 100
        # A unit alone does not say "current": no measurement below 1 A is counted.
        assert "low_current" not in a and "low_current" not in b
        assert sum(series["histogram"]["a"]) == 4 and sum(series["histogram"]["b"]) == 4
        assert str(tmp_path) not in json.dumps(body)

        ranges = {"a_from": 1, "a_to": 4, "b_from": 5, "b_to": 8}
        status, relation = get(
            "/api/v1/explore/relation",
            asset_id="bearing-a",
            kind="acquisition",
            x=RMS,
            y="feature.Horizontal_vibration_signals.peak_to_peak",
            **ranges,
        )
        assert status == 200 and relation["pairing"] == "same-acquisition"
        assert relation["x_unit"] == relation["y_unit"] == "g"
        assert [g["pair_count"] for g in relation["groups"]] == [4, 4]
        assert all(
            group["binding_id"] == acquisition["binding_id"]
            and group["source_id"] == acquisition["source_id"]
            and group["measurement_point_id"] is None
            for group in relation["groups"]
        )
        assert relation["groups"][1]["points"][0][0] == 5

        status, spectrum = get("/api/v1/explore/spectrum", asset_id="bearing-a", **ranges)
        assert status == 200 and spectrum["sampling_rate_hz"] == 1000
        assert spectrum["acquisitions"] == {"a": [1, 2, 3, 4], "b": [5, 6, 7, 8]}
        horizontal = spectrum["channels"][0]
        assert horizontal["unit"] == "g²/Hz"
        assert len(horizontal["a"]) == len(horizontal["b"]) == len(spectrum["frequencies"])
        # B carries six times the amplitude of A: about 15 dB more power in its strongest band.
        assert max(band["change_db"] for band in horizontal["band_changes"]) > 10
        # Six times the amplitude is about 36 times the energy; each range's shares add up to 1.
        assert 25 < horizontal["power_ratio"] < 50
        for name in ("a", "b"):
            assert sum(band[name] for band in horizontal["band_shares"]) == pytest.approx(1)

        assert get("/api/v1/explore/profile", asset_id="bearing-a", kind="acquisition")[0] == 400
        bad = {"a_from": 4, "a_to": 1, "b_from": 5, "b_to": 8}
        query = {"asset_id": "bearing-a", "kind": "acquisition", "series": [RMS], **bad}
        assert get("/api/v1/explore/profile", **query)[0] == 400
        history = {"a_from": BASE.isoformat(), "a_to": BASE.isoformat()}
        query = {"asset_id": "bearing-a", "kind": "history", "series": ["x"], **history}
        assert get("/api/v1/explore/profile", **query)[0] == 404
    finally:
        stop()


def test_stored_history_periods_are_compared_from_raw_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if find_spec("duckdb") is None:
        pytest.skip("DuckLake history runtime is not installed")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    events = [
        FileBackfillEvent(
            raw_evidence_id=f"file:motor:{'b' * 64}:{index}",
            source_id="motor-file",
            asset_id="motor-01",
            channel_id="current",
            source_file="motor.csv",
            source_sha256="b" * 64,
            source_size_bytes=10,
            sample_index=index,
            event_at=BASE + timedelta(minutes=index),
            value=10.0 + (5.0 if index >= 30 else 0.0) + (index % 3) * 0.1,
            source_metadata_json='{"binding":{"definition":{"unit":"A"}}}',
        )
        for index in range(60)
    ]
    # The voltage mapping changes from V to kV halfway through the second period.
    events += [
        FileBackfillEvent(
            raw_evidence_id=f"file:motor:{'b' * 64}:v{index}",
            source_id="motor-file",
            asset_id="motor-01",
            channel_id="voltage",
            source_file="motor.csv",
            source_sha256="b" * 64,
            source_size_bytes=10,
            sample_index=100 + index,
            event_at=BASE + timedelta(minutes=index),
            value=(380.0 + index) / (1000 if index >= 45 else 1),
            source_metadata_json='{"binding":{"definition":{"unit":"%s"}}}'
            % ("kV" if index >= 45 else "V"),
        )
        for index in range(60)
    ]
    history.append_file_batch(tuple(events), batch_id="motor")
    get, stop = _serve(workspace.root)
    try:
        status, sources = get("/api/v1/explore/sources", asset_id="motor-01")
        assert status == 200 and sources["acquisition"] is None
        assert sources["history"]["channels"] == ["current", "voltage"]
        assert sources["history"]["measurement_count"] == 120
        middle = BASE + timedelta(minutes=30)
        status, body = get(
            "/api/v1/explore/profile",
            asset_id="motor-01",
            kind="history",
            series=["current"],
            a_from=BASE.isoformat(),
            a_to=middle.isoformat(),
            b_from=middle.isoformat(),
            b_to=(BASE + timedelta(hours=1)).isoformat(),
        )
        assert status == 200
        (series,) = body["series"]
        assert series["unit"] == "A" and series["source_id"] == "motor-file"
        a, b = series["periods"]["a"], series["periods"]["b"]
        assert (a["usable_count"], b["usable_count"]) == (30, 30)
        assert a["median_interval_seconds"] == 60 and a["largest_gap"]["seconds"] == 60
        assert series["comparison"]["median_change"] == pytest.approx(5.0)
        assert series["comparison"]["b_outside_a_band_percent"] == 100
        status, relation = get(
            "/api/v1/explore/relation",
            asset_id="motor-01",
            kind="history",
            x="current",
            y="voltage",
            a_from=BASE.isoformat(),
            a_to=middle.isoformat(),
            b_from=middle.isoformat(),
            b_to=(BASE + timedelta(hours=1)).isoformat(),
        )
        assert status == 200
        units = sorted((g["period"], g["y_unit"], g["pair_count"]) for g in relation["groups"])
        assert units == [("a", "V", 30), ("b", "V", 15), ("b", "kV", 15)]
        assert (
            get(
                "/api/v1/explore/spectrum", asset_id="motor-01", a_from=1, a_to=2, b_from=3, b_to=4
            )[0]
            == 404
        )
        # Model-free comparison uses the same stored evidence as signal exploration. It reads the
        # chosen signal (and the current that sets its operating levels), never every signal.
        from industrial_phm.runtime import operations_web_explore as explore

        read: list[list[str]] = []
        real = explore.stream_records

        def spy(history: Any, asset_id: str, channels: list[str], **kwargs: Any) -> Any:
            read.append(list(channels))
            return real(history, asset_id, channels, **kwargs)

        monkeypatch.setattr(explore, "stream_records", spy)
        status, departures = get(
            "/api/v1/explore/anomaly",
            asset_id="motor-01",
            series=["current"],
            baseline="first-30",
            level="all",
        )
        assert status == 200
        assert departures["meaning"] == "departures-from-a-chosen-baseline-not-fault-diagnosis"
        assert departures["asset_id"] == "motor-01"
        assert departures["series"] == ["current"]
        assert departures["baseline"]["name"] == "first-30"
        assert departures["channels"][0]["state"] == "scored"
        assert departures["units"]["current"] == "A"
        assert departures["interval_count"] > 0
        assert all(interval["channel"] == "current" for interval in departures["intervals"])
        assert read[0] == ["current"]
        missing_status, missing = get("/api/v1/explore/anomaly", asset_id="unknown-asset")
        assert missing_status == 404 and missing["error"] == "nothing_to_explore"
    finally:
        stop()


def test_assets_whose_record_ends_away_from_its_baseline_are_named_for_a_look(
    tmp_path: Path,
) -> None:
    if find_spec("duckdb") is None:
        pytest.skip("DuckLake history runtime is not installed")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )

    def events(
        asset: str, step: float, count: int = 60, at: int = 40
    ) -> tuple[FileBackfillEvent, ...]:
        return tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:{asset}:{'c' * 64}:{index}",
                source_id=f"{asset}-file",
                asset_id=asset,
                channel_id="current",
                source_file=f"{asset}.csv",
                source_sha256="c" * 64,
                source_size_bytes=10,
                sample_index=index,
                event_at=BASE + timedelta(minutes=index),
                value=10.0 + (step if index >= at else 0.0) + (index % 3) * 0.1,
                source_metadata_json='{"binding":{"definition":{"unit":"A"}}}',
            )
            for index in range(count)
        )

    # One pump's current steps up and stays there; the other never moves.
    history.append_file_batch(events("pump-moved", 5.0), batch_id="moved")
    history.append_file_batch(events("pump-steady", 0.0), batch_id="steady")
    # A record long enough that coarser buckets would average it differently from the screen.
    history.append_file_batch(events("pump-long", 0.4, 2400, 1800), batch_id="long")
    get, stop = _serve(workspace.root)
    try:
        status, body = get("/api/v1/explore/attention")
        assert status == 200 and body["baseline"] == "first-30"
        long_item, item = body["items"]
        assert long_item["asset_id"] == "pump-long"
        _, long_screen = get(
            "/api/v1/explore/anomaly",
            asset_id="pump-long",
            series="current",
            baseline="first-30",
            level="all",
        )
        assert long_screen["score"][-1][1] == long_item["distance"]
        assert item["asset_id"] == "pump-moved" and item["channel"] == "current"
        assert item["unit"] == "A" and item["direction"] == "up" and item["distance"] >= 3.5
        # The note says the range the end was judged against in amperes, not a multiple of it.
        assert item["usual"]["low"] < item["usual"]["high"]
        # "Since" is the start of the bucket the step falls in, in UTC.
        since = datetime.fromisoformat(item["since"])
        assert since.utcoffset() == timedelta(0)
        assert BASE + timedelta(minutes=39) <= since <= BASE + timedelta(minutes=40)
        # The 기준 구간 이탈 screen for that signal names the same distance and the same start.
        _, screen = get(
            "/api/v1/explore/anomaly",
            asset_id="pump-moved",
            series="current",
            baseline="first-30",
            level="all",
        )
        assert screen["score"][-1][1] == item["distance"]
        latest = max(screen["intervals"], key=lambda interval: interval["end"])
        assert datetime.fromisoformat(latest["start"]) == since
        # The same record asked again is answered from the stored check.
        assert get("/api/v1/explore/attention")[1] == body
        # A screen asks for one asset only; an asset that stays put has nothing to name.
        assert [
            row["asset_id"]
            for row in get("/api/v1/explore/attention", asset_id="pump-moved")[1]["items"]
        ] == ["pump-moved"]
        assert get("/api/v1/explore/attention", asset_id="pump-steady")[1]["items"] == []
        # A record that keeps growing (a live source) is not checked again on every read.
        history.append_file_batch(events("pump-moved", 5.0, 61, 40)[60:], batch_id="moved-one-more")
        (reused,) = get("/api/v1/explore/attention", asset_id="pump-moved")[1]["items"]
        assert reused["distance"] == item["distance"]
        # ...and it still names the record end it judged, not the newer one.
        assert reused["last_at"] == item["last_at"] == (BASE + timedelta(minutes=59)).isoformat()
    finally:
        stop()


def test_the_summary_names_what_the_record_held_even_when_it_ends_as_it_began(
    tmp_path: Path,
) -> None:
    if find_spec("duckdb") is None:
        pytest.skip("DuckLake history runtime is not installed")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    phase = '{"binding":{"definition":{"observed_property":"phase current","unit":"A"}}}'
    # A compressor runs near 60 A, stops (0 A) from minute 60 to 90, then runs as before.
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:comp:{'d' * 64}:{index}",
                source_id="comp-file",
                asset_id="comp-01",
                channel_id="R상전류",
                source_file="comp.csv",
                source_sha256="d" * 64,
                source_size_bytes=10,
                sample_index=index,
                event_at=BASE + timedelta(minutes=index),
                value=0.0 if 60 <= index < 90 else 60.0 + (index % 5) * 0.5,
                source_metadata_json=phase,
            )
            for index in range(120)
        ),
        batch_id="comp",
    )
    # T상전류 reads exactly 60 A until the stop, so its baseline has no spread at all.
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:comp:{'d' * 64}:t{index}",
                source_id="comp-file",
                asset_id="comp-01",
                channel_id="T상전류",
                source_file="comp.csv",
                source_sha256="d" * 64,
                source_size_bytes=10,
                sample_index=1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=0.0 if 60 <= index < 90 else 60.0,
                source_metadata_json=phase,
            )
            for index in range(120)
        ),
        batch_id="comp-t",
    )
    get, stop = _serve(workspace.root)
    try:
        # 관측 현황 asks whether the record ends away from its start: it does not.
        assert get("/api/v1/explore/attention", asset_id="comp-01")[1]["items"] == []
        # The summary asks what the record held: the stop, named as how the compressor ran.
        status, found = get("/api/v1/explore/findings", asset_id="comp-01")
        assert status == 200
        assert found["meaning"] == "departures-from-the-first-30-percent-not-fault-diagnosis"
        assert [(row["label"], row["state"]) for row in found["signals"]] == [
            ("R상전류", "scored"),
            ("T상전류", "constant"),
        ]
        assert found["judged"] == 2 and found["unchecked"] == 0
        # A constant baseline still exposes its observed values, judged while running.
        held = found["signals"][1]
        assert held["held"] == 60.0 and held["later"] == {"low": 60.0, "high": 60.0}
        assert found["bucket_seconds"] > 0
        # The stop is not a change in what was measured; the operation says when it stopped.
        assert found["intervals"] == []
        (operation,) = found["operation"]
        assert operation["shares"]["record"] == [pytest.approx(0.25), pytest.approx(0.75)]
        stopped = [datetime.fromisoformat(at) for at, counts in operation["timeline"] if counts[0]]
        assert BASE + timedelta(minutes=59) <= min(stopped)
        assert max(stopped) <= BASE + timedelta(minutes=90)
        assert get("/api/v1/explore/findings", asset_id="comp-01")[1] == found
        assert get("/api/v1/explore/findings", asset_id="unknown")[1]["intervals"] == []
        # A declared current in A also counts, per period, the measurements below 1 A.
        middle = BASE + timedelta(minutes=60)
        status, body = get(
            "/api/v1/explore/profile",
            asset_id="comp-01",
            kind="history",
            series=["R상전류"],
            a_from=BASE.isoformat(),
            a_to=middle.isoformat(),
            b_from=middle.isoformat(),
            b_to=(BASE + timedelta(hours=2)).isoformat(),
        )
        assert status == 200
        (series,) = body["series"]
        assert series["periods"]["a"]["low_current"] == {"below": 1.0, "count": 0}
        assert series["periods"]["b"]["low_current"] == {"below": 1.0, "count": 30}
    finally:
        stop()


def test_all_signals_are_checked_even_when_nothing_could_be_judged(
    tmp_path: Path,
) -> None:
    if find_spec("duckdb") is None:
        pytest.skip("DuckLake history runtime is not installed")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    # Even the thirteenth signal is read; empty input is distinct from an unchecked signal.
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:empty:{'e' * 64}:{channel}:{index}",
                source_id="empty-file",
                asset_id="empty-01",
                channel_id=f"s{channel:02d}",
                source_file="empty.csv",
                source_sha256="e" * 64,
                source_size_bytes=10,
                sample_index=channel * 100 + index,
                event_at=BASE + timedelta(minutes=index),
                value=None,
            )
            for channel in range(13)
            for index in range(20)
        ),
        batch_id="empty",
    )
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="empty-01")
        assert status == 200
        assert found["judged"] == 0 and found["intervals"] == []
        assert len(found["signals"]) == 13 and found["unchecked"] == 0
        assert {row["state"] for row in found["signals"]} == {"no-values"}
    finally:
        stop()


def test_a_steady_rise_is_a_finding_unless_the_source_declares_a_running_total(
    tmp_path: Path,
) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    # Both rise in every step; only the energy register's name says it is a running total.
    rising = {"온도": lambda i: 40 + 0.2 * i, "누적전력량": lambda i: 1000.0 + 5 * i}
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:rise:{'a' * 64}:{channel}:{index}",
                source_id="rise-file",
                asset_id="rise-01",
                channel_id=channel,
                source_file="rise.csv",
                source_sha256="a" * 64,
                source_size_bytes=10,
                sample_index=offset * 100 + index,
                event_at=BASE + timedelta(minutes=index),
                value=value(index),
            )
            for offset, (channel, value) in enumerate(rising.items())
            for index in range(100)
        ),
        batch_id="rise",
    )
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="rise-01")
        assert status == 200
        states = {row["channel"]: row for row in found["signals"]}
        assert states["온도"]["state"] != "cumulative"
        assert states["누적전력량"]["state"] == "cumulative"
        assert (states["누적전력량"]["first"], states["누적전력량"]["last"]) == (1000.0, 1495.0)
        assert [item["channel"] for item in found["intervals"]] == ["온도"]
        # 판단에서 뺀 누적값은 '같은 구간에 함께 달라진 신호'에도 나오지 않는다.
        assert [row["label"] for row in found["intervals"][0]["related"]] == []
        assert found["intervals"][0]["within"] == []
    finally:
        stop()


def test_changes_come_from_what_drives_the_equipment_not_from_a_miswritten_column(
    tmp_path: Path,
) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )

    def declared(channel: str, observed: str, unit: str) -> str:
        # The shape an import writes: a versioned binding naming its own source and channel.
        return json.dumps(
            {
                "semantics": {
                    "source_id": "comp-file",
                    "channel_id": channel,
                    "version": "test-semantics-v1",
                    "definition": {"observed_property": observed, "unit": unit},
                }
            },
            ensure_ascii=False,
        )

    voltage = declared("R상전압", "phase voltage", "V")
    current = declared("R상전류", "phase current", "A")

    def value(channel: str, index: int) -> float:
        phase = 220 + (index % 5) * 0.2
        if channel == "R상전압":
            return phase
        if channel == "R상선간전압":
            # The source wrote the phase voltage into this column for the first hour.
            return phase if index < 60 else 380 + (index % 5) * 0.3
        if channel == "R상전류":
            return (30.0 if index >= 90 else 60.0) + (index % 3) * 0.5
        if channel.startswith("A"):
            return (5.0 if index >= 110 else 1.0) + (index % 4) * 0.01
        # A derived item that leaves its early range for longer than the current does.
        return (0.95 if index < 40 else 0.6) + (index % 4) * 0.005

    channels = {"R상전압": voltage, "R상선간전압": "{}", "R상전류": current, "역률": "{}"}
    # Items named before the current, which also end away from their start: the capped check
    # on 관측 현황 must still read the current first.
    channels |= {f"A{number}": "{}" for number in range(6)}
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:comp:{'b' * 64}:{offset}:{index}",
                source_id="comp-file",
                asset_id="comp-02",
                channel_id=channel,
                source_file="comp.csv",
                source_sha256="b" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=value(channel, index),
                source_metadata_json=meaning,
            )
            for offset, (channel, meaning) in enumerate(channels.items())
            for index in range(120)
        ),
        batch_id="comp-02",
    )
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="comp-02")
        assert status == 200
        rows = {row["label"]: row for row in found["signals"]}
        copied = rows["R상선간전압"]
        assert copied["state"] == "copied" and copied["copied"]["origin"] == "R상전압"
        assert datetime.fromisoformat(copied["copied"]["from"]) == BASE
        assert BASE + timedelta(minutes=59) <= datetime.fromisoformat(copied["copied"]["to"])
        assert datetime.fromisoformat(copied["copied"]["to"]) <= BASE + timedelta(minutes=60)
        labels = [item["label"] for item in found["intervals"]]
        assert "R상선간전압" not in labels
        # The current's drop from about 60 A to 30 A is how the compressor ran, and shows as two
        # levels; the power factor falling while it still ran near 60 A is the change.
        (operation,) = found["operation"]
        assert [level["typical"] for level in operation["levels"]] == [
            pytest.approx(30.5, abs=1),
            pytest.approx(60.5, abs=1),
        ]
        first = found["intervals"][0]
        assert (first["label"], first["band"], first["direction"]) == ("역률", 2, "down")
        assert "R상전류" not in labels
        # The note on 관측 현황 names the current, not the column that held another item.
        (note,) = get("/api/v1/explore/attention", asset_id="comp-02")[1]["items"]
        assert note["channel"] == "R상전류" and note["direction"] == "down"
    finally:
        stop()


def test_starting_from_a_stop_is_how_the_equipment_ran_not_a_change(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    current = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase current", "unit": "A"}}}
    )

    def value(channel: str, index: int) -> float:
        # Stopped for the first 70 minutes, then running near 9 A. The power factor reads 0
        # while stopped and drops from 0.66 to 0.5 for the last 30 minutes of running.
        if index < 70:
            return 0.0
        if channel == "전류":
            return 9.0 + (index % 5) * 0.1
        return (0.5 if index >= 170 else 0.66) + (index % 4) * 0.005

    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:boiler:{'c' * 64}:{offset}:{index}",
                source_id="boiler-file",
                asset_id="boiler-01",
                channel_id=channel,
                source_file="boiler.csv",
                source_sha256="c" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=value(channel, index),
                source_metadata_json=meaning,
            )
            for offset, (channel, meaning) in enumerate({"전류": current, "역률": "{}"}.items())
            for index in range(200)
        ),
        batch_id="boiler-01",
    )
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="boiler-01")
        assert status == 200
        (operation,) = found["operation"]
        assert operation["label"] == "전류" and operation["stopped_below"] == 1.0
        (level,) = operation["levels"]
        assert level["typical"] == pytest.approx(9.2, abs=0.2)
        assert operation["shares"]["record"] == [pytest.approx(0.35), pytest.approx(0.65)]
        assert operation["excluded"] > 0
        assert sum(sum(counts) for _, counts in operation["timeline"]) == 200
        # Only the drop while running is a change; starting up is not.
        (change,) = found["intervals"]
        assert change["label"] == "역률" and change["direction"] == "down"
        assert datetime.fromisoformat(change["start"]) >= BASE + timedelta(minutes=165)
        assert change["operation"]["interval"] == [0.0, pytest.approx(1.0)]
        assert change["operation"]["baseline"][0] < 0.5
        # The load at the same time is told beside it: running near 9 A in both periods.
        assert change["load"] == {
            "label": "전류",
            "unit": "A",
            "reference": pytest.approx(9.2, abs=0.1),
            "current": pytest.approx(9.2, abs=0.1),
        }
    finally:
        stop()


def test_findings_cover_all_signals_and_compare_only_the_same_measurement_source(
    tmp_path: Path,
) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    events = []
    for channel in range(35):
        for index in range(100):
            value = 1.0 + (index % 3) * 0.1
            if 40 <= index < 70 and channel >= 32:
                value = 40.0 if channel == 34 else 5.0
            events.append(
                FileBackfillEvent(
                    raw_evidence_id=f"file:all:{'f' * 64}:{channel}:{index}",
                    source_id="different" if channel == 33 else "shared",
                    asset_id="all-signals",
                    channel_id=f"signal-{channel:02}",
                    source_file="all.csv",
                    source_sha256="f" * 64,
                    source_size_bytes=10,
                    sample_index=channel * 100 + index,
                    event_at=BASE + timedelta(minutes=index),
                    value=value,
                )
            )
    history.append_file_batch(tuple(events), batch_id="all")
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="all-signals")
        assert status == 200 and found["judged"] == 35 and found["unchecked"] == 0
        change = found["intervals"][0]
        assert change["channel"] == "signal-34" and change["reason"] == "sustained"
        assert change["reference_value"] == pytest.approx(1.1)
        assert change["typical_value"] == 40.0
        related = {row["channel"]: row["state"] for row in change["related"]}
        assert related["signal-32"] == "higher"
        assert "within" in related.values()
        assert "signal-33" not in related  # A different source is not a simultaneous comparison.
    finally:
        stop()


def test_a_change_on_an_electrical_asset_always_says_what_the_current_did() -> None:
    from industrial_phm.runtime.operations_web_explore import related

    def row(channel: str, current: bool = False) -> dict[str, object]:
        return {"channel": channel, "current_signal": current}

    # Compressor 1338 stopping: power factors fall furthest, the current falls less far.
    changed = [row("T상역률"), row("역률평균"), row("R상전류", current=True)]
    similar = [row("T상전압고조파")]
    assert [item["channel"] for item in related(changed, similar)] == [
        "T상역률",
        "역률평균",
        "T상전압고조파",
        "R상전류",
    ]
    # Without a current signal nothing is added.
    assert len(related(changed[:2], similar)) == 3


def test_adding_another_source_does_not_change_existing_findings(tmp_path: Path) -> None:
    from industrial_phm.runtime.operations_web_explore import record_findings

    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )

    def append(
        source: str, point: str | None, start: datetime, count: int, changing: bool | None
    ) -> None:
        history.append_file_batch(
            tuple(
                FileBackfillEvent(
                    raw_evidence_id=f"file:{source}:{point}:{'a' * 64}:{i}",
                    source_id=source,
                    asset_id="motor",
                    channel_id="temperature",
                    source_file=source + ".csv",
                    source_sha256="a" * 64,
                    source_size_bytes=10,
                    sample_index=i,
                    event_at=start + timedelta(minutes=i),
                    value=None if changing is None else float(100 if changing and i >= 60 else 0),
                    measurement_point_id=point,
                )
                for i in range(count)
            ),
            batch_id=f"{source}-{point}",
        )

    append("b", "bearing", BASE, 120, True)
    original = record_findings(workspace, "motor")["intervals"]
    assert len(original) == 1 and original[0]["kind"] == "level-change"
    # A far longer stable source must not coarsen B's grid, baseline or result identity.
    append("a", None, BASE - timedelta(days=5), 800, False)
    mixed = record_findings(workspace, "motor")
    assert mixed["intervals"] == original
    # Another point in the same source is a separate record, even with an identical channel.
    append("b", "motor", BASE + timedelta(days=1), 120, True)
    mixed = record_findings(workspace, "motor")
    assert {row["measurement_point_id"] for row in mixed["intervals"]} == {"bearing", "motor"}
    assert mixed["baseline"] is None
    get, stop = _serve(workspace.root)
    try:
        chosen = original[0]
        status, body = get(
            "/api/v1/explore/anomaly",
            asset_id="motor",
            series="temperature",
            record_key=chosen["key"],
        )
        assert status == 200 and body["record"]["measurement_point_id"] == "bearing"
        assert {key: body["baseline"][key] for key in ("from", "to")} == chosen["baseline"]
        assert body["intervals"][0]["start"] == chosen["start"]
        assert len(body["records"]) == 3
        # An empty record stays selectable but cannot mask usable records on the first visit.
        append("0-empty", None, BASE, 30, None)
        status, default = get("/api/v1/explore/anomaly", asset_id="motor", series="temperature")
        assert status == 200 and default["record"]["source_id"] != "0-empty"
        assert any(record["source_id"] == "0-empty" for record in default["records"])
    finally:
        stop()


def test_two_periods_compare_within_one_operating_level(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    current = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase current", "unit": "A"}}}
    )
    volts = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase voltage", "unit": "V"}}}
    )

    def value(channel: str, index: int) -> float:
        # Alternating minutes at 10 A and 60 A; in the second hour the voltage falls at 60 A only.
        loaded = index % 2 == 1
        if channel == "전류":
            return (60.0 if loaded else 10.0) + (index % 3) * 0.1
        if not loaded:
            return 230.0 + (index % 3) * 0.1
        return (210.0 if index >= 60 else 220.0) + (index % 3) * 0.1

    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:levels:{'f' * 64}:{offset}:{index}",
                source_id="levels-file",
                asset_id="motor-03",
                channel_id=channel,
                source_file="levels.csv",
                source_sha256="f" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=value(channel, index),
                source_metadata_json=meaning,
            )
            for offset, (channel, meaning) in enumerate({"전류": current, "전압": volts}.items())
            for index in range(120)
        ),
        batch_id="motor-03",
    )
    periods = {
        "a_from": BASE.isoformat(),
        "a_to": (BASE + timedelta(hours=1)).isoformat(),
        "b_from": (BASE + timedelta(hours=1)).isoformat(),
        "b_to": (BASE + timedelta(hours=2)).isoformat(),
    }
    get, stop = _serve(workspace.root)
    try:

        def compare(**level: str) -> dict[str, Any]:
            status, body = get(
                "/api/v1/explore/profile",
                asset_id="motor-03",
                kind="history",
                series=["전압"],
                **periods,
                **level,
            )
            assert status == 200
            return body

        whole = compare()
        operation = whole["operation"]
        assert operation["label"] == "전류" and len(operation["levels"]) == 2
        assert operation["shares"]["a"] == [0.0, 0.5, 0.5]
        assert whole["level"] is None
        (series,) = whole["series"]
        assert series["periods"]["a"]["usable_count"] == 60
        # Within the 60 A level only the loaded minutes are compared, and the fall shows.
        (loaded,) = compare(level="2")["series"]
        assert loaded["periods"]["a"]["usable_count"] == 30
        assert loaded["comparison"]["median_change"] == pytest.approx(-10.0)
        (light,) = compare(level="1")["series"]
        assert light["comparison"]["median_change"] == pytest.approx(0.0)
        assert (
            get(
                "/api/v1/explore/profile",
                asset_id="motor-03",
                kind="history",
                series=["전압"],
                level="9",
                **periods,
            )[0]
            == 400
        )
    finally:
        stop()


def test_one_read_per_source_gives_the_records_the_summary_has_always_read(
    tmp_path: Path,
) -> None:
    pytest.importorskip("duckdb")
    from industrial_phm.runtime.operations_web_explore import signal_records, stream_records

    workspace = phm_workspace(tmp_path / "ws", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )

    def meaning(unit: str, version: int = 1) -> str:
        definition = {"observed_property": "x", "unit": unit, "version": version}
        return json.dumps({"binding": {"definition": definition}})

    def event(source: str, channel: str, index: int, minute: int, value: float | None, how: str):
        return FileBackfillEvent(
            raw_evidence_id=f"file:{source}:{channel}:{index}",
            source_id=source,
            asset_id="motor",
            channel_id=channel,
            source_file=f"{source}.csv",
            source_sha256="e" * 64,
            source_size_bytes=1,
            sample_index=index,
            event_at=BASE + timedelta(minutes=minute),
            value=value,
            source_metadata_json=how,
        )

    events = [event("a", "current", i, i, 10.0 + (i % 7), meaning("A")) for i in range(200)]
    # The temperature's meaning changes half way; one timestamp conflicts, one is missing.
    events += [
        event(
            "a",
            "temp",
            1000 + i,
            i,
            20.0 + i * 0.1 if i != 60 else None,
            meaning("C", 1 + i // 100),
        )
        for i in range(200)
    ]
    events.append(event("a", "temp", 2000, 50, 99.0, meaning("C")))
    events += [
        event("b", "voltage", 3000 + i, 30 + i, 220.0 + (i % 3), meaning("V")) for i in range(150)
    ]
    history.append_file_batch(tuple(events), batch_id="records")
    channels = list(history.list_history_channels("motor"))
    expected = signal_records(history, "motor", channels)
    actual = stream_records(history, "motor", channels)[0]
    fields = (
        "key",
        "channel",
        "source_id",
        "point_id",
        "interpretation",
        "unit",
        "usable_count",
        "observations",
        "bucket_seconds",
        "record",
        "points",
    )
    assert len(expected) == 4
    assert [{f: r[f] for f in fields} for r in actual] == [
        {f: r[f] for f in fields} for r in expected
    ]


def test_overlapping_meanings_recover_discovery_budget_without_coarsening_results(
    tmp_path: Path,
) -> None:
    from industrial_phm.history.ducklake import MeasurementAggregationLimitError

    workspace = phm_workspace(tmp_path / "versions", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:versions:{version}:{index}",
                source_id="versions",
                asset_id="motor",
                channel_id="temperature",
                source_file=f"v{version}.csv",
                source_sha256=f"{version + 1:064x}",
                source_size_bytes=1,
                sample_index=index,
                event_at=BASE + timedelta(minutes=index),
                value=0 if index < 500 else 1,
                source_metadata_json=json.dumps(
                    {
                        "binding": {
                            "definition": {
                                "observed_property": "temperature",
                                "unit": "C",
                                "version": version,
                            }
                        }
                    }
                ),
            )
            for version in range(12)
            for index in range(950)
        ),
        batch_id="overlapping-versions",
    )
    with pytest.raises(MeasurementAggregationLimitError):
        history.query_multi_signal_measurement_aggregation(
            "motor",
            channel_ids=["temperature"],
            start_at=BASE,
            end_at=BASE + timedelta(minutes=949, seconds=1),
            bucket_count=1000,
            source_id="versions",
        )
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/findings", asset_id="motor")
        assert status == 200 and len(found["signals"]) == 12 and found["judged"] == 12
        assert len({row["interpretation_id"] for row in found["signals"]}) == 12
        assert found["interval_count"] == 12
        assert found["bucket_seconds"] == pytest.approx((949 * 60 + 1) / 1000)
        assert all(
            item["reference_value"] == 0 and item["typical_value"] == 1
            for item in found["intervals"]
        )
    finally:
        stop()


def test_vibration_changes_are_found_by_acquisition_number(tmp_path: Path) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    # Twenty-two acquisitions near 0.5 g, then a step to about 3 g that lasts to the end.
    for ordinal in range(1, 31):
        scale = (0.5 if ordinal < 23 else 3.0) + 0.01 * (ordinal % 3)
        deliver(workspace, tmp_path / "waves", ordinal, scale, amplitude_unit="g")
    analyze(workspace)
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/vibration", asset_id="bearing-a")
        assert status == 200
        assert (found["first"], found["last"]) == (1, 30) and found["period_seconds"] == 60.0
        assert found["judged"] > 0
        first = found["intervals"][0]
        # RMS is looked at first, and the step is named from the acquisition it began at.
        assert first["feature"] == RMS and first["label"] == "수평 진동 크기 (RMS)"
        assert first["unit"] == "g" and first["direction"] == "up"
        assert (first["from"], first["to"]) == (23, 30)
        assert first["baseline"]["from"] == 1 and first["baseline"]["to"] < 23
        assert first["typical_value"] > 4 * first["reference_value"]
        assert [point[0] for point in first["trace"]][:2] == [1, 2]
        assert first["trace"][-1][0] == 30
        # The same step shows in the other amplitude features of the axis.
        moved = {row["feature"]: row for row in first["related"]}
        assert moved and all(row["state"] == "higher" for row in moved.values())
        # An asset without acquisitions has nothing to say, not an error.
        status, empty = get("/api/v1/explore/vibration", asset_id="unknown")
        assert status == 200 and empty["intervals"] == [] and empty["first"] is None
    finally:
        stop()


def test_each_acquisitions_spectrum_shows_from_when_the_energy_rose(tmp_path: Path) -> None:
    workspace = phm_workspace(tmp_path / "ws")
    for ordinal in range(1, 13):
        deliver(workspace, tmp_path / "waves", ordinal, 0.5 if ordinal < 9 else 3.0)
    analyze(workspace)
    get, stop = _serve(workspace.root)
    try:
        status, found = get("/api/v1/explore/waterfall", asset_id="bearing-a")
        assert status == 200
        assert found["acquisitions"] == list(range(1, 13))
        assert 0 < len(found["frequencies"]) <= 200 and found["floor_db"] == -60.0
        horizontal = next(c for c in found["channels"] if c["channel"].startswith("Horizontal"))
        rows = horizontal["decibels"]
        assert len(rows) == 12 and all(len(row) == len(found["frequencies"]) for row in rows)
        assert max(max(row) for row in rows) == 0.0
        # The rows from acquisition 9 on carry more power than the ones before.
        before = sum(max(row) for row in rows[:8]) / 8
        after = sum(max(row) for row in rows[8:]) / 4
        assert after > before + 10
        assert get("/api/v1/explore/waterfall", asset_id="unknown")[0] == 404
    finally:
        stop()


def test_an_overview_row_leads_with_the_change_the_summary_leads_with(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws")
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    current = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase current", "unit": "A"}}}
    )

    def value(channel: str, index: int) -> float:
        if index < 70:
            return 0.0
        if channel == "전류":
            return 9.0 + (index % 5) * 0.1
        return (0.5 if index >= 170 else 0.66) + (index % 4) * 0.005

    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:row:{'c' * 64}:{offset}:{index}",
                source_id="boiler-file",
                asset_id="boiler-01",
                channel_id=channel,
                source_file="boiler.csv",
                source_sha256="c" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=value(channel, index),
                source_metadata_json=meaning,
            )
            for offset, (channel, meaning) in enumerate({"전류": current, "역률": "{}"}.items())
            for index in range(200)
        ),
        batch_id="boiler-01",
    )
    for ordinal in range(1, 31):
        scale = (0.5 if ordinal < 23 else 3.0) + 0.01 * (ordinal % 3)
        deliver(workspace, tmp_path / "waves", ordinal, scale, amplitude_unit="g")
    analyze(workspace)
    get, stop = _serve(workspace.root)
    try:
        status, row = get("/api/v1/explore/overview", asset_id="boiler-01")
        assert status == 200 and row["kind"] == "history"
        summary = get("/api/v1/explore/findings", asset_id="boiler-01")[1]
        assert row["finding"]["label"] == summary["intervals"][0]["label"] == "역률"
        assert row["history_interval"] == summary["intervals"][0]
        assert row["history_interval"]["operation"]["key"] == row["operation"]["key"]
        first = row["history_interval"]
        status, explored = get(
            "/api/v1/explore/anomaly",
            asset_id="boiler-01",
            series=first["channel"],
            record_key=first["key"],
        )
        assert status == 200 and explored["operating_level"] == first["band"]
        assert explored["baseline"]["from"] == first["baseline"]["from"]
        assert explored["baseline"]["to"] == first["baseline"]["to"]
        assert any(item["start"] == first["start"] for item in explored["intervals"])
        assert first["change_distance"] > 3.5 and first["reference_spread"] > 0

        assert row["finding_count"] == len(summary["intervals"])
        assert row["operation"]["shares"] == [pytest.approx(0.35), pytest.approx(0.65)]
        # 변화한 신호(역률) 아래 같은 시간축에 부하 신호(전류)를 함께 그린다.
        companion = row["companion"]
        assert row["group"]["unit"] != "A" and companion["unit"] == "A"
        assert [member["label"] for member in companion["series"]] == ["전류"]
        assert companion["record"] == row["group"]["record"]
        main = row["main"]
        assert main["label"] == "전류" and main["unit"] == "A" and main["axis"] == "time"
        assert main["latest"]["value"] == pytest.approx(9.4)
        # 마지막 값은 대표 신호(전류)가 아니라 변화한 신호(역률)의 값이고, 상태 요약과 같은
        # 마지막 구간 평균이다.
        own = next(signal for signal in summary["signals"] if signal["key"] == first["key"])
        assert row["finding"]["latest"] == own["latest"] | {"position": None}
        assert row["finding"]["latest"]["value"] == pytest.approx(0.515, abs=0.01)
        assert 0 < len(main["trace"]) <= 48
        assert len(main["trace_join"]) == len(main["trace"]) and not main["trace_join"][0]
        # 관제 화면은 변화한 신호를 기록 전체에 걸쳐 그린다. 상(R·S·T)이 없는 신호는 혼자다.
        group = row["group"]
        assert group["focus"] == first["key"] and group["label"] == "역률"
        assert group["record"] == first["record"] and group["axis"] == "time"
        assert [member["key"] for member in group["series"]] == [first["key"]]
        assert 0 < len(group["series"][0]["trace"]) == len(group["series"][0]["trace_join"])
        status, row = get("/api/v1/explore/overview", asset_id="bearing-a")
        assert status == 200 and row["kind"] == "vibration" and row["operation"] is None
        assert row["finding"]["label"] == "수평 진동 크기 (RMS)" and row["finding"]["from"] == 23
        assert row["history_interval"] is None
        vibration = get("/api/v1/explore/vibration", asset_id="bearing-a")[1]
        assert row["vibration_interval"] == vibration["intervals"][0] | {
            "binding_id": "anomaly-a",
            "source_id": "bench",
            "period_seconds": 60.0,
        }
        assert len(row["vibration_interval"]["trace_join"]) == len(
            row["vibration_interval"]["trace"]
        )
        assert row["main"]["unit"] == "g" and row["main"]["latest"]["position"] == 30
        assert row["finding"]["latest"]["position"] == 30
        assert row["finding"]["latest"]["at"] is None
        group = row["group"]
        assert group["focus"] == row["vibration_interval"]["feature"]
        assert group["axis"] == "acquisition" and group["record"] == {"from": 1, "to": 30}
        assert all(member["key"].endswith(".rms") for member in group["series"])
        assert [point[0] for point in group["series"][0]["trace"]] == list(range(1, 31))
        status, empty = get("/api/v1/explore/overview", asset_id="unknown")
        assert status == 200 and empty["kind"] is None and empty["finding"] is None
    finally:
        stop()


def test_an_overview_draws_a_changed_phase_with_its_other_phases(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "ws")
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    voltage = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase voltage", "unit": "V"}}}
    )
    channels = ("R상전압", "S상전압", "T상전압", "상전압평균")
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:row:{'d' * 64}:{offset}:{index}",
                source_id="press-file",
                asset_id="press-01",
                channel_id=channel,
                source_file="press.csv",
                source_sha256="d" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=(226.0 if index >= 150 else 220.0) + (index % 4) * 0.1 + offset * 0.2,
                source_metadata_json=voltage,
            )
            for offset, channel in enumerate(channels)
            for index in range(200)
        ),
        batch_id="press-01",
    )
    get, stop = _serve(workspace.root)
    try:
        status, row = get("/api/v1/explore/overview", asset_id="press-01")
        assert status == 200 and row["kind"] == "history"
        group = row["group"]
        # 평균(상전압평균)은 상이 아니라 함께 그리지 않는다.
        assert [member["label"] for member in group["series"]] == list(channels[:3])
        assert [member["short"] for member in group["series"]] == ["R상", "S상", "T상"]
        assert group["label"] == "상전압" and group["unit"] == "V"
        assert group["focus"] == row["history_interval"]["key"]
        assert all(member["trace"][-1][1] > 225 for member in group["series"])
        # 부하(전류) 신호가 없는 기록에는 함께 그릴 것이 없다.
        assert row["companion"] is None
        # 데이터셋의 다른 설비와 같은 신호를 보도록 이름으로 묶음을 고를 수 있다.
        status, liked = get("/api/v1/explore/overview", asset_id="press-01", like="T상전압")
        chosen = next(m for m in liked["group"]["series"] if m["channel"] == "T상전압")
        assert status == 200 and liked["group"]["focus"] == chosen["key"]
        assert [m["channel"] for m in liked["group"]["series"]] == list(channels[:3])
        status, missing = get("/api/v1/explore/overview", asset_id="press-01", like="없는 신호")
        assert status == 200 and missing["group"] is None
    finally:
        stop()


def test_screens_asking_for_one_summary_together_compute_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("duckdb")
    from industrial_phm.runtime import operations_web_explore as explore

    workspace = phm_workspace(tmp_path / "ws")
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    history.append_file_batch(
        tuple(
            FileBackfillEvent(
                raw_evidence_id=f"file:row:{'d' * 64}:{offset}:{index}",
                source_id="pump-file",
                asset_id="pump-01",
                channel_id=channel,
                source_file="pump.csv",
                source_sha256="d" * 64,
                source_size_bytes=10,
                sample_index=offset * 1000 + index,
                event_at=BASE + timedelta(minutes=index),
                value=float(index % 7) + (5.0 if channel == "압력" and index > 150 else 0.0),
                source_metadata_json="{}",
            )
            for offset, channel in enumerate(("압력", "유량"))
            for index in range(200)
        ),
        batch_id="pump-01",
    )
    computing, release = Event(), Event()
    calls: list[str] = []
    original = explore.stream_records

    def held(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[1])
        computing.set()
        release.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(explore, "stream_records", held)
    results: list[dict[str, Any]] = []
    readers = [
        Thread(target=lambda: results.append(explore.record_findings(workspace, "pump-01")))
        for _ in range(2)
    ]
    readers[0].start()
    assert computing.wait(30)
    readers[1].start()
    # The second reader waits for the first computation instead of starting its own.
    readers[1].join(0.2)
    release.set()
    for reader in readers:
        reader.join(60)
    assert calls == ["pump-01"]
    assert len(results) == 2 and results[0] is results[1]


def test_a_monitor_row_is_ready_before_anyone_opens_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("duckdb")
    from industrial_phm.runtime import operations_web_explore as explore
    from industrial_phm.runtime import operations_web_overview as overview

    workspace = phm_workspace(tmp_path / "ws")
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    voltage = json.dumps(
        {"semantics": {"definition": {"observed_property": "phase voltage", "unit": "V"}}}
    )

    def append(asset_id: str, first: int, count: int) -> None:
        history.append_file_batch(
            tuple(
                FileBackfillEvent(
                    raw_evidence_id=f"file:{asset_id}:{'d' * 64}:{offset}:{index}",
                    source_id=asset_id + "-file",
                    asset_id=asset_id,
                    channel_id=channel,
                    source_file=asset_id + ".csv",
                    source_sha256="d" * 64,
                    source_size_bytes=10,
                    sample_index=offset * 1000 + index,
                    event_at=BASE + timedelta(minutes=index),
                    value=(226.0 if index >= 150 else 220.0) + (index % 4) * 0.1,
                    source_metadata_json=voltage,
                )
                for offset, channel in enumerate(("R상전압", "S상전압", "T상전압"))
                for index in range(first, first + count)
            ),
            batch_id=f"{asset_id}-{first}",
        )

    append("press-01", 0, 200)
    computed: list[str] = []
    original = explore.stream_records

    def counted(*args: Any, **kwargs: Any) -> Any:
        computed.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(explore, "stream_records", counted)
    preparation = overview.OverviewPreparation(workspace)
    assert preparation.run_once() == ["press-01"]
    row = overview.asset_overview(workspace, "press-01")
    assert row["kind"] == "history" and row["group"] is not None
    # The screen reads the prepared row; another asset's write leaves this record as it was.
    append("pump-01", 0, 200)
    assert overview.asset_overview(workspace, "press-01") is row
    assert explore.record_findings(workspace, "press-01")["intervals"]
    assert computed == ["press-01"]
    # A record still being written is left to the screen until it holds still for one pass.
    append("press-01", 200, 20)
    assert preparation.run_once() == []
    assert preparation.run_once() == ["press-01", "pump-01"]
    assert overview.asset_overview(workspace, "press-01") is not row
    assert computed == ["press-01", "press-01", "pump-01"]


def test_selected_observation_keeps_signal_comparison_and_relation_at_its_snapshot(
    tmp_path: Path,
) -> None:
    """Late observations change the latest read, not an investigation already selected."""
    from dataclasses import replace

    pytest.importorskip("duckdb")
    workspace = phm_workspace(tmp_path / "fixed-observation", bind=False)
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
    )
    events = tuple(
        FileBackfillEvent(
            raw_evidence_id=f"file:meter:{'b' * 64}:{channel}:{index}",
            source_id="meter",
            asset_id="motor",
            channel_id=channel,
            measurement_point_id="panel",
            source_file="motor.csv",
            source_sha256="b" * 64,
            source_size_bytes=10,
            sample_index=index,
            event_at=BASE + timedelta(minutes=index),
            value=(10 if index < 8 else 60) + index / 10 if channel == "current" else 230 + index,
            source_metadata_json=json.dumps({"binding": {"definition": {"unit": unit}}}),
        )
        for channel, unit in (("current", "A"), ("voltage", "V"))
        for index in range(16)
    )
    history.append_file_batch(events, batch_id="initial-meter")
    snapshot = history.current_snapshot_id()
    periods = dict(
        a_from=BASE.isoformat(),
        a_to=(BASE + timedelta(minutes=8)).isoformat(),
        b_from=(BASE + timedelta(minutes=8)).isoformat(),
        b_to=(BASE + timedelta(minutes=16)).isoformat(),
    )
    queries = [
        (
            "/api/v1/history/trend",
            dict(channel_id="current", range="all", anchor="latest", buckets=16),
        ),
        (
            "/api/v1/explore/profile",
            dict(
                kind="history",
                series=["current"],
                level_source="meter",
                level_point="panel",
                **periods,
            ),
        ),
        ("/api/v1/explore/relation", dict(kind="history", x="current", y="voltage", **periods)),
    ]

    def measured(body: dict[str, Any]) -> Any:
        # Parallel floating-point aggregates may differ in their last binary digit.
        return json.loads(
            json.dumps({k: v for k, v in body.items() if k != "assessed_at"}),
            parse_float=lambda value: round(float(value), 9),
        )

    get, stop = _serve(workspace.root)
    try:
        before = []
        for path, query in queries:
            status, body = get(path, asset_id="motor", snapshot=snapshot, **query)
            assert status == 200 and body["snapshot_id"] == snapshot
            before.append(body)
        assert before[1]["operation"] is not None  # The operating-level inputs are pinned too.
        late = tuple(
            replace(
                event,
                raw_evidence_id=event.raw_evidence_id + ":late",
                sample_index=100,
                event_at=BASE + timedelta(minutes=14, seconds=30),
                value=1000.0,
            )
            for event in (events[0], events[16])
        )
        history.append_file_batch(late, batch_id="late-meter")
        for (path, query), expected in zip(queries, before, strict=True):
            status, held = get(path, asset_id="motor", snapshot=snapshot, **query)
            assert status == 200 and held["snapshot_id"] == snapshot
            # Assessment time may advance, the measured inputs and computed results may not.
            assert measured(held) == measured(expected)
            status, latest = get(path, asset_id="motor", snapshot="latest", **query)
            assert status == 200 and latest["snapshot_id"] > snapshot
            key = (
                "buckets"
                if path.endswith("trend")
                else "series"
                if path.endswith("profile")
                else "groups"
            )
            assert latest[key] != expected[key]
        for path, query in queries[1:]:
            assert get(path, asset_id="motor", snapshot="-1", **query)[0] == 400
    finally:
        stop()


def test_only_packages_this_code_can_run_count_as_model_evidence(tmp_path: Path) -> None:
    """A retired estimator's package keeps its files, but it is not an anomaly model anymore."""
    from industrial_phm.runtime.operations_web_explore import package_task
    from industrial_phm.runtime.operations_workspace import OperationsWorkspace

    workspace = OperationsWorkspace(tmp_path / "ws")
    for package_id, kind in (
        ("forest", "isolation-forest-refit-v1"),
        ("retired", "lstm-autoencoder-v1"),
    ):
        folder = workspace.models_path / package_id
        folder.mkdir(parents=True)
        (folder / "package.json").write_text(
            json.dumps({"estimator_kind": kind, "output": {"task": "anomaly-score"}}),
            encoding="utf-8",
        )
    assert package_task(workspace, "forest") == "anomaly-score"
    assert package_task(workspace, "retired") is None
    assert package_task(workspace, "missing") is None
