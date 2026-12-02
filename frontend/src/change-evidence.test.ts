import assert from "node:assert/strict";
import {test} from "node:test";
import {comparisonFinding, loadFinding} from "./change-evidence.ts";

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
  assert.equal(vib?.headline, "진동이 비교 기간보다 약 2.58 g 커졌습니다.");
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
