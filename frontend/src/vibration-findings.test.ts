import assert from "node:assert/strict";
import {test} from "node:test";
import {parseVibrationFindings, reviewLine, vibrationLinks} from "./vibration-findings.ts";

const body = (intervals: unknown[]) => ({schema_version: 1, asset_id: "bearing", first: 1, last: 123, period_seconds: 60,
  judged: 14, features: 14, meaning: "departures-from-the-first-30-percent-not-fault-diagnosis", intervals});
const change = {feature: "feature.Horizontal_vibration_signals.rms", label: "수평 진동 RMS", unit: "g", direction: "up",
  reason: "record-end", kind: "departure", from: 77, to: 123, baseline: {from: 1, to: 37},
  reference_value: 0.56, typical_value: 7.27, value: 9.1, usual: {low: 0.4, high: 0.7}, trace: [[1, 0.5], [77, 6.9], [123, 7.3]],
  related: [{feature: "feature.Vertical_vibration_signals.rms", label: "수직 진동 RMS", unit: "g", reference: 0.6, current: 2.3, state: "higher"}]};

test("vibration changes read by acquisition number and open the feature at the change", () => {
  const found = parseVibrationFindings(body([change]), "bearing");
  const [first] = found.intervals;
  assert.equal(first.from, 77);
  assert.deepEqual(first.trace[1], {at: 77, value: 6.9});
  assert.equal(first.related[0].label, "수직 진동 RMS");
  // 기록 끝의 값이 없으면 null: 화면은 구간 대표값으로 보인다.
  assert.equal(first.related[0].latest, null);
  const latest = parseVibrationFindings(body([{...change, related: [{...change.related[0], latest: 3.1}]}]), "bearing").intervals[0];
  assert.equal(latest.related[0].latest, 3.1);
  assert.throws(() => parseVibrationFindings(body([{...change, related: [{...change.related[0], state: "within"}]}]), "bearing"));
  const links = vibrationLinks("bearing", first);
  const signal = new URL(links.signal, "http://local").searchParams;
  assert.equal(signal.get("vibration_feature"), change.feature);
  // 실측 신호는 특이사항의 마지막 측정(지금 값)을 연다.
  assert.equal(signal.get("vibration_at"), String(first.to));
  const compare = new URL(links.compare, "http://local").searchParams;
  assert.deepEqual(["feature_a_from", "feature_a_to", "feature_b_from", "feature_b_to"].map(key => compare.get(key)), ["1", "37", "77", "123"]);
  const spectrum=new URL(links.spectrum,"http://local").searchParams;
  assert.equal(spectrum.get("spectrum_channel"),"Horizontal_vibration_signals");
  assert.deepEqual(["spectrum_a_from","spectrum_a_to","spectrum_b_from","spectrum_b_to"].map(key=>spectrum.get(key)),["1","37","77","123"]);
  assert.equal(new URL(links.outlook,"http://local").searchParams.get("acq_forecast_feature"),change.feature);
  assert.throws(() => parseVibrationFindings(body([{...change, from: 130}]), "bearing"));
  assert.throws(() => parseVibrationFindings(body([change]), "other"));
  assert.equal(parseVibrationFindings({...body([]), first: null, last: null}, "bearing").first, null);
});

test("the replacement review line is drawn only once the vibration is at least half way to it", () => {
  // 베어링 1-1: 비교 기간 최대 0.815 g의 10배 = 8.15 g, 마지막 7.27 g.
  const limit = {value: 8.153, multiple: 10, highest: 0.8153};
  assert.deepEqual(reviewLine(limit, "g", [0.7, 3.3, 7.27]), {value: 8.153, label: "교체 검토 기준 8.15 g"});
  assert.equal(reviewLine(limit, "g", [0.7, 3.3]), null);
  assert.equal(reviewLine(null, "g", [7.27]), null);
});
