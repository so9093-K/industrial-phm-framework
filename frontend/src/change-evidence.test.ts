import assert from "node:assert/strict";
import {test} from "node:test";
import {comparisonFinding} from "./change-evidence.ts";

test("the change matches the displayed medians and counts range departures in both directions", () => {
  const found = comparisonFinding({signal: "R상전압", unit: "V", a: 222.01, b: 226.25, usable: 591, outside: 572, low: 219.2, high: 224.4,
    condition: "전류 약 11 A인 운전 상태에서 비교"});
  assert.equal(found?.headline, "전압이 기록 초기보다 약 4 V 높아졌습니다.");
  assert.equal(found?.condition, "전류 약 11 A인 운전 상태에서 비교");
  assert.deepEqual([found?.a, found?.b], ["222 V", "226 V"]);
  assert.equal(found?.evidence, "특이사항 구간 측정값 591개 중 572개(96.8%)가 기록 초기 값의 범위(219~224 V)를 벗어났습니다.");
});

test("a value inside the early range is said as such, and a fall as a fall", () => {
  const inside = comparisonFinding({signal: "S상전압", unit: "V", a: 222, b: 222.5, usable: 10, outside: 0, low: 219, high: 224});
  assert.equal(inside?.headline, "전압은 기록 초기 값의 범위(219~224 V) 안에 있습니다.");
  assert.equal(inside?.evidence, "특이사항 구간 측정값 10개 모두 기록 초기 값의 범위(219~224 V) 안에 있었습니다.");
  const low = comparisonFinding({signal: "역률", unit: null, a: 0.9, b: 0.7, usable: 4, outside: 4, low: 0.85, high: 0.95});
  assert.equal(low?.headline, "역률이 기록 초기보다 약 0.200 낮아졌습니다.");
  // 주어는 사람이 부르는 양이다(전압, 진동). 진동 크기는 '커졌다'고 말한다.
  const vib = comparisonFinding({signal: "수평 진동 크기 (RMS)", unit: "g", a: 0.716, b: 3.3, usable: 48, outside: 48, low: 0.589, high: 0.8});
  assert.equal(vib?.headline, "진동이 기록 초기보다 약 2.58 g 커졌습니다.");
  assert.equal(low?.evidence, "특이사항 구간 측정값 4개 모두 기록 초기 값의 범위(0.850~0.950)를 벗어났습니다.");
});
