import assert from "node:assert/strict";
import {test} from "node:test";
import {parseCriterionReach} from "./criterion-reach.ts";

// 서버 전망이 보낸 판단(베어링 1-1: 최근 속도로 3회 측정 뒤 교체 검토 기준에 닿음).
const bearing = {
  record: {first: 1, last: 123, points: 123},
  judgement: {
    kind: "review", name: "교체 검토 기준 8.15 g", value: 8.15, unit: "g", last: 7.268, share: 89, margin: "0.88 g",
    reading: {scenario: "linear", state: "expected", offset: 3, at: 126, when: "약 3분 뒤", place: "2시간 5분쯤",
      lead: "최근 10분 속도가 이어지면 ", spread: "약 3분~1.0시간"},
    verdict: "교체 권장",
    sentence: "최근 10분 속도가 이어지면 약 3분 뒤인 2시간 5분쯤 교체 검토 기준 8.15 g를 넘어 설비 손상으로 이어질 수 있습니다. 지금 기준까지 0.88 g 남았습니다.",
    status: "교체 검토 기준의 89% · 약 3분 뒤 도달", brief: "기준의 89% · 약 3분 뒤 도달",
    values: {"판단": "교체 권장", "견준 기준": "교체 검토 기준 8.15 g", "마지막 값": "7.27 g · 기준의 89%", "남은 여유": "0.88 g",
      "기준을 넘는 때": "최근 10분 속도가 이어지면 약 3분 뒤 (2시간 5분쯤)"},
    question: "지금 교체해야 하나요?",
  },
};

test("the screen draws and says the server's judgement as it was sent", () => {
  const reach = parseCriterionReach(bearing)!;
  // 그래프는 마지막 측정(123)에서 닿는 곳(126)까지 점선을 긋는다.
  assert.deepEqual([reach.last, reach.lastValue, reach.share, reach.at, reach.value, reach.place], [123, 7.268, 89, 126, 8.15, "2시간 5분쯤"]);
  assert.equal(reach.verdict, "교체 권장");
  assert.equal(reach.sentence, bearing.judgement.sentence);
  assert.deepEqual(reach.judgement, {values: bearing.judgement.values, question: "지금 교체해야 하나요?"});
});

test("a time record is placed on the clock, and no judgement means the limit is not reached", () => {
  // 공기압축기 5650: 시계열은 시각(ISO)으로 온다.
  const compressor = {...bearing, record: {first: "2021-01-12T15:31:56+00:00", last: "2021-02-03T14:59:56+00:00", points: 1000},
    judgement: {...bearing.judgement, kind: "rated", verdict: null,
      reading: {...bearing.judgement.reading, scenario: "current", offset: 151910.4, at: "2021-02-05T09:11:46.400000+00:00", lead: ""}}};
  const reach = parseCriterionReach(compressor)!;
  assert.equal(reach.at - reach.last, 151910.4 * 1000);
  assert.equal(reach.kind, "rated");
  assert.equal(parseCriterionReach({...bearing, judgement: null}), null);
  assert.throws(() => parseCriterionReach({...bearing, judgement: {...bearing.judgement, kind: "other"}}));
});
