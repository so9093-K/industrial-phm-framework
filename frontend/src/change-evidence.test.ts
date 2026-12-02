import assert from "node:assert/strict";
import {test} from "node:test";
import {comparisonFinding, growingVibration, investigationFinding, loadFinding, type EvidenceFocus} from "./change-evidence.ts";

test("the change matches the displayed medians and counts range departures in both directions", () => {
  const found = comparisonFinding({signal: "R상전압", unit: "V", a: 222.01, b: 226.25, usable: 591, outside: 572, low: 219.2, high: 224.4,
    condition: "전류 약 11 A인 운전 상태에서 비교"});
  assert.equal(found?.headline, "전압이 비교 기간보다 약 4 V 높아졌습니다.");
  assert.equal(found?.condition, "전류 약 11 A인 운전 상태에서 비교");
  assert.deepEqual([found?.a, found?.b], ["222 V", "226 V"]);
  assert.equal(found?.evidence, "변화 구간 측정값 591개 중 572개(96.8%)가 비교 기간 값의 범위(219~224 V)를 벗어났습니다.");
});

test("a value inside the early range is said as such, and a fall as a fall", () => {
  const inside = comparisonFinding({signal: "S상전압", unit: "V", a: 222, b: 222.5, usable: 10, outside: 0, low: 219, high: 224});
  assert.equal(inside?.headline, "전압은 비교 기간 값의 범위(219~224 V) 안에 있습니다.");
  assert.equal(inside?.evidence, "변화 구간 측정값 10개 모두 비교 기간 값의 범위(219~224 V) 안에 있었습니다.");
  const low = comparisonFinding({signal: "역률", unit: null, a: 0.9, b: 0.7, usable: 4, outside: 4, low: 0.85, high: 0.95});
  assert.equal(low?.headline, "역률이 비교 기간보다 약 0.200 낮아졌습니다.");
  // 주어는 사람이 부르는 양이다(전압, 진동). 진동 크기는 '커졌다'고 말한다.
  const vib = comparisonFinding({signal: "수평 진동 크기 (RMS)", unit: "g", a: 0.716, b: 3.3, usable: 48, outside: 48, low: 0.589, high: 0.8});
  assert.equal(vib?.headline, "진동이 비교 기간의 약 4.6배로 커졌습니다.");
  assert.equal(low?.evidence, "변화 구간 측정값 4개 모두 비교 기간 값의 범위(0.850~0.950)를 벗어났습니다.");
});

test("a named phase current stays distinct from the operating current used to filter the comparison", () => {
  const result = comparisonFinding({
    signal: "T상전류", quantityLabel: "T상 전류", unit: "A", a: 99.3, b: 189,
    usable: 500, outside: 420, low: 93.6, high: 114,
    condition: "비교 조건 · 세 상의 평균 전류 1 A 이상인 측정끼리",
  });
  assert.match(result!.headline, /^T상 전류가/);
  assert.match(result!.condition!, /세 상의 평균 전류 1 A 이상/);
});

test("a load compared over every level says how its time moved between levels, not a band that holds anything", () => {
  const levels = {levels: [{low: 1, high: 118.5, typical: 76.3}, {low: 118.5, high: null, typical: 151}], unit: "A", stoppedBelow: 1};
  // 공기압축기 1337: 정지·약 76 A·약 150 A 비율이 비교 기간 13·23·64%에서 변화 구간 22·64·15%로.
  const found = loadFinding(levels, {a: [0.13, 0.23, 0.64], b: [0.22, 0.64, 0.15]}, {a: 148, b: 74}, "A")!;
  assert.equal(found.headline, "부하가 줄었습니다.");
  assert.equal(found.evidence, "약 150 A 운전 비중이 64%에서 15%로 줄고, 약 76 A 운전 비중이 23%에서 64%로 늘었습니다.");
  assert.equal(found.a, "148 A");
  assert.equal(loadFinding(levels, {a: [0.13, 0.23, 0.64], b: [0.1, 0.2, 0.7]}, {a: 148, b: 150}, "A")!.headline, "부하가 늘었습니다.");
});

test("the investigation leads with a three-phase rise and measured active power", () => {
  const focus = {
    kind: "history",
    item: {
      channel: "T상전류", unit: "A", direction: "up",
      related: [
        {channel: "R상전류", unit: "A", state: "higher", reference: 98, current: 183},
        {channel: "S상전류", unit: "A", state: "higher", reference: 99, current: 187},
        {channel: "T상유효전력", unit: "W", state: "higher", reference: 7962, current: 14243},
      ],
    },
    record: {nameplate: null, signals: []},
  } as unknown as Extract<EvidenceFocus, {kind: "history"}>;
  assert.deepEqual(investigationFinding(focus), {
    headline: "세 상의 전류가 함께 높아졌고 전력 사용도 늘었습니다.",
    detail: "T상유효전력 7.96 kW → 14.2 kW",
    consequence: null,
  });
  // 정격을 알고 기록 끝 값이 변화 구간 값보다 더 높으면 이대로 오를 때 이어질 일을 말한다(5650: 185 → 249 A, 정격 약 300 A).
  const rated = {...focus, item: {...focus.item, typical: 185}, record: {nameplate: {ratedCurrentA: 300},
    signals: [{channel: "T상전류", latest: {at: "2021-02-03T14:56:00Z", value: 249}}]}} as unknown as Extract<EvidenceFocus, {kind: "history"}>;
  assert.equal(investigationFinding(rated)?.consequence, "이대로 오르면 정격 전류(약 300 A)를 넘어 과부하가 될 수 있습니다.");
  const steady = {...rated, record: {...rated.record, signals: [{channel: "T상전류", latest: {at: "2021-02-03T14:56:00Z", value: 190}}]}} as typeof rated;
  assert.equal(investigationFinding(steady)?.consequence, null);
  focus.item.related[0].state = "within";
  assert.equal(investigationFinding(focus), null);
});

test("the final vibration jump needs two adjacent measurements at the actual end", () => {
  const focus = {
    kind: "vibration", record: {last: 123, periodSeconds: 60},
    change: {
      feature: "feature.Horizontal_vibration_signals.rms", label: "수평 진동 RMS",
      unit: "g", direction: "up", from: 76, to: 123, usual: {low: 0.6, high: 0.8},
      trace: [{at: 122, value: 4.34}, {at: 123, value: 7.27}],
    },
  } as Extract<EvidenceFocus, {kind: "vibration"}>;
  assert.deepEqual(investigationFinding(focus), {
    headline: "진동이 커졌고, 마지막 측정에서 다시 크게 늘었습니다.",
    detail: "약 1분 만에 4.34 g → 7.27 g",
    consequence: "이대로 커지면 설비 손상으로 이어질 수 있습니다.",
  });
  assert.equal(investigationFinding({...focus, record: {...focus.record, periodSeconds: null}})?.detail, "4.34 g → 7.27 g");
  // 두 측정이 이웃하지 않으면 마지막 급변이라 말하지 않고 화면의 기본 문장을 쓴다.
  assert.equal(investigationFinding(focus, [{at: 121, value: 4.34}, {at: 123, value: 7.27}]), null);
});

test("vibration still growing at the end of the record says so and what it can lead to", () => {
  // 베어링 1-1: 비교 기간 0.716 g, 변화 구간 3.30 g, 마지막 측정 7.27 g.
  const facts = {signal: "수평 진동 크기 (RMS)", unit: "g", a: 0.716, b: 3.3, last: 7.27, atEnd: true};
  assert.equal(growingVibration(facts), "마지막 측정(7.27 g)은 비교 기간의 약 10.2배로, 진동이 아직 커지고 있습니다. 이대로 커지면 설비 손상으로 이어질 수 있습니다.");
  // 마지막이 변화 구간 수준이거나, 기록 끝이 아니거나, 진동이 아니면 말하지 않는다.
  assert.equal(growingVibration({...facts, last: 3.5}), null);
  assert.equal(growingVibration({...facts, atEnd: false}), null);
  assert.equal(growingVibration({...facts, signal: "R상전압", unit: "V"}), null);
});
