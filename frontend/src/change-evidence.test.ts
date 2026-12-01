import assert from "node:assert/strict";
import {test} from "node:test";
import {comparisonFinding} from "./change-evidence.ts";

test("a comparison says what changed first, then what was compared, then how many values back it", () => {
  const found = comparisonFinding({signal: "R상전압", unit: "V", a: 222.01, b: 226.25, usable: 591, outside: 572, low: 219.2, high: 224.4,
    percent: 96.8, condition: "약 11 A 운전"});
  assert.equal(found?.headline, "R상전압이 초기보다 높아졌습니다.");
  assert.equal(found?.condition, "비슷한 운전 조건(전류 약 11 A)에서 비교");
  assert.equal(found?.delta, "+4.24 V");
  // 무엇을 몇 개 셌는지, 범위의 어느 쪽인지(높았다)까지 말한다. 초기 범위는 정상·허용 범위라고 부르지 않는다.
  assert.equal(found?.evidence?.text, "특이사항 구간의 R상전압 측정값 591개 중 572개(96.8%)가 초기 범위(219~224 V)보다 높았습니다.");
});

test("a value inside the early range is said as such, and a fall as a fall", () => {
  const inside = comparisonFinding({signal: "S상전압", unit: "V", a: 222, b: 222.5, usable: 10, outside: 0, low: 219, high: 224});
  assert.equal(inside?.headline, "S상전압은 초기 범위 안에 있습니다.");
  assert.equal(inside?.evidence?.text, "특이사항 구간의 S상전압 측정값 10개 모두 초기 범위(219~224 V) 안이었습니다.");
  const low = comparisonFinding({signal: "역률", unit: null, a: 0.9, b: 0.7, usable: 4, outside: 4, low: 0.85, high: 0.95});
  assert.equal(low?.headline, "역률이 초기보다 낮아졌습니다.");
  assert.equal(low?.delta, "−0.200");
});
