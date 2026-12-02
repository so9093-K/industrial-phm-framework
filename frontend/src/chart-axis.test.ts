import assert from "node:assert/strict";
import {test} from "node:test";
import {measure, niceTicks, tickLabel, yTicks} from "./chart-axis.ts";

test("a value axis never keeps a single label", () => {
  // 모니터링 진동 그래프: 0.56~7.27 g에 여백. 예전에는 '5 g' 하나만 남았다.
  assert.deepEqual(niceTicks(0.02, 7.81, 3), [2, 4, 6]);
  assert.deepEqual(yTicks(0.02, 7.81, 4, 196, 3).map(tick => tick.value), [2, 4, 6]);
});

test("a round step that already gives enough labels stays", () => {
  assert.deepEqual(niceTicks(0, 10, 4), [0, 2.5, 5, 7.5, 10]);
  assert.deepEqual(niceTicks(213, 227, 4), [215, 220, 225]);
});

test("values keep three significant digits and ticks stay short", () => {
  assert.equal(measure(3.3, "g"), "3.30 g");
  assert.equal(measure(0.8, "g"), "0.800 g");
  assert.equal(measure(226.4, "V"), "226 V");
  assert.equal(measure(17.5, "%"), "17.5%");
  assert.equal(tickLabel(2.5, "g"), "2.5 g");
  assert.equal(tickLabel(220, "V"), "220 V");
  // 2.5 간격 눈금은 반올림하지 않는다(222.5가 223이 되면 간격이 들쭉날쭉해 보인다).
  assert.equal(tickLabel(222.5, null), "222.5");
});

test("a short chart keeps its value labels apart", () => {
  // 76 높이 그래프에 10~60 A: 여섯 눈금이 11 간격으로 겹쳤다. 하나씩 걸러 20 넘게 띄운다.
  const ticks = yTicks(5, 65, 0, 76, 5);
  assert.ok(ticks.length >= 2);
  for (let i = 1; i < ticks.length; i++) assert.ok(Math.abs(ticks[i].y - ticks[i - 1].y) >= 20);
});

test("power reads in kilo units past a thousand, other units keep their own", () => {
  assert.equal(measure(7962, "W"), "7.96 kW");
  assert.equal(measure(14243, "W"), "14.2 kW");
  assert.equal(measure(155000, "var"), "155 kvar");
  assert.equal(measure(850, "W"), "850 W");
  assert.equal(measure(1250, "A"), "1,250 A");
});
