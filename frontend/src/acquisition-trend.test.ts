import assert from "node:assert/strict";
import {test} from "node:test";
import {parseAcquisitionTrend, trendChart, vibrationTrendReadout} from "./acquisition-trend.ts";

const body = (points: unknown[]) => ({schema_version: 1, asset_id: "bearing-a", source_id: "bench",
  binding_id: "anomaly-a", feature: "feature.rms", label: "RMS", period_seconds: 60, analyzed: 3,
  sampled: false, points, meaning: "stored-acquisition-features-not-asset-health"});

test("a stored vibration feature is read in acquisition order and drawn on that axis", () => {
  const trend = parseAcquisitionTrend(body([[1, 0.5], [2, 0.6], [5, 1.2]]), "bearing-a", "feature.rms");
  assert.deepEqual(trend.points.map((point) => point.ordinal), [1, 2, 5]);
  const chart = trendChart(trend);
  assert.ok(chart);
  assert.equal(chart.first, 1);
  assert.equal(chart.last, 5);
  assert.equal(chart.high, 1.2);
  assert.match(chart.line, /^M0\.0 /);
  assert.equal(trendChart(parseAcquisitionTrend(body([[1, 0.5]]), "bearing-a", "feature.rms")), null);
});

test("a trend for another asset, feature or out-of-order acquisitions is refused", () => {
  assert.throws(() => parseAcquisitionTrend(body([[1, 0.5]]), "other", "feature.rms"), /형식/);
  assert.throws(() => parseAcquisitionTrend(body([[1, 0.5]]), "bearing-a", "feature.peak"), /형식/);
  assert.throws(() => parseAcquisitionTrend(body([[2, 0.5], [1, 0.6]]), "bearing-a", "feature.rms"), /형식/);
  assert.throws(() => parseAcquisitionTrend(body([[1, null]]), "bearing-a", "feature.rms"), /형식/);
  for (const period_seconds of [0, -60, NaN, Infinity])
    assert.throws(() => parseAcquisitionTrend({...body([[1, 0.5]]), period_seconds}, "bearing-a", "feature.rms"), /형식/);
});

test("a selected point stays separate from the full vibration trend sent to AI", () => {
  const trend = parseAcquisitionTrend(
    {...body([[1, 0.6], [2, 0.7], [4, 2], [5, 3.63], [6, 4.34], [7, 7.27]]), unit: "g"},
    "bearing-a", "feature.rms",
  );
  const readout = vibrationTrendReadout(trend, 5, {from: 4, to: 7});
  assert.equal(readout?.["처음과 마지막 값"], "0.600 g → 7.27 g");
  assert.equal(readout?.["변화 전 값의 범위"], "0.600 g ~ 0.700 g");
  assert.equal(readout?.["그래프에서 선택한 점"], "4분 · 3.63 g");
  assert.equal(readout?.["연속한 측정에서 가장 큰 변화"], "5분 ~ 6분 · 4.34 g → 7.27 g");
  assert.equal(vibrationTrendReadout({...trend, sampled: true}, 5, null)?.["연속한 측정에서 가장 큰 변화"], undefined);
  assert.equal(vibrationTrendReadout({...trend, points: trend.points.slice(0, 3)}, 4, null)?.["연속한 측정에서 가장 큰 변화"], "기록 시작 ~ 1분 · 0.600 g → 0.700 g");
});
