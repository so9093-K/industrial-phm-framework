import assert from "node:assert/strict";
import test from "node:test";
import {reasonRangeText, scoreHistoryHref, scoreReason} from "./score-reason.ts";
import type {ModelRun} from "./model-evidence.ts";

const parts = {"R상전류.std": 0.4, "R상전류.max": 0.1, "R상전류고조파.std": 0.3, "전류평균.min": 0.25, "R상역률.mean": 0.15, "R상전압.mean": 0.28};
const measured = [
  {feature: "R상전류.std", label: "R상전류 표준편차", current: 3.92, unit: null, learned: {low: 0.122, high: 1.22}},
  {feature: "전류평균.min", label: "전류평균 최소", current: 49.9, unit: null, learned: {low: 52.8, high: 64.2}},
];
const names = new Map([["R상전류", {label: "R상전류", unit: "A"}], ["전류평균", {label: "전류평균", unit: "A"}]]);

test("three signals lead and the rest is one line, adding up to the whole", () => {
  const reason = scoreReason(parts, measured, names)!;
  assert.deepEqual(reason.rows.map((row) => [row.signal, row.share, row.statistic]),
    [["R상전류", 34, "변동 크기"], ["R상전류고조파", 20, "R상전류고조파.std"], ["R상전압", 19, "R상전압.mean"]]);
  assert.deepEqual(reason.rest, {signals: 2, share: 27});
});

test("a value is read against the model's reference period in the signal's unit", () => {
  const [current] = scoreReason(parts, measured, names)!.rows;
  assert.deepEqual([current.statistic, current.value, current.unit], ["변동 크기", 3.92, "A"]);
  assert.equal(reasonRangeText(current), "학습 범위(0.122~1.22 A)보다 높음");
  const low = scoreReason({"전류평균.min": 1}, measured, names)!.rows[0];
  assert.equal(reasonRangeText(low), "학습 범위(52.8~64.2 A)보다 낮음");
  assert.equal(scoreReason({"전류평균.min": 1}, measured, names)!.rest, null);
});

test("a result without parts has no reason", () => {
  assert.equal(scoreReason(undefined, measured, names), null);
  assert.equal(scoreReason({"a.mean": -1}, measured, null), null);
});

test("the score opens the exact stored window and source without replacing a different observation snapshot", () => {
  const from = "2020-10-04T00:35:00.000Z", to = "2020-10-04T00:40:00.000Z";
  const run: ModelRun = {
    assetId: "compressor", bindingId: "forest", sourceId: "meter", pointId: null, packageId: "package",
    position: Date.parse(to) * 1000, runId: "run", stepKey: "step", changeSeq: 1, state: "analyzed", replay: true,
    eventStart: from, eventEnd: to, processedAt: to, reason: null, evidenceKind: "history-window",
    inputReference: {window_start: from, window_end: to, snapshot_id: 42}, output: {}, features: null,
  };
  const row = {...scoreReason(parts, measured, names)!.rows[0], focus: {source: "meter", point: null, interpretation: "voltage"}};
  const origin = "http://local/web/?page=assets&monitor_asset=compressor&summary_change=selected";
  const target = new URL(scoreHistoryHref(run, row, origin)!, origin).searchParams;
  assert.equal(target.get("tab"), "signals");
  assert.equal(target.get("monitor_channel"), row.signal);
  assert.equal(target.get("monitor_source"), "meter");
  assert.equal(target.get("monitor_point"), "");
  assert.equal(target.get("monitor_interpretation"), "voltage");
  assert.equal(target.get("monitor_pick"), from + "~" + to);
  assert.equal(target.get("observation_snapshot"), "42");
  assert.equal(target.get("summary_change"), "selected");
  assert.equal(scoreHistoryHref(run, row, origin + "&observation_asset=compressor&observation_snapshot=99"), null);
});
