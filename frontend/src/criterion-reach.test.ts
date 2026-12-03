import assert from "node:assert/strict";
import {test} from "node:test";
import {criterionSentence, reachJudgement} from "./criterion-reach.ts";

const rated = {name: "정격 전류 약 300 A", short: "정격", consequence: "과부하가 될 수 있습니다", rising: "이대로 오르면 "};
const review = {name: "교체 검토 기준 8.15 g", short: "기준", consequence: "설비 손상으로 이어질 수 있습니다", rising: "이대로 커지면 "};

test("the decision line says when the limit is passed, what that can mean and how much is left", () => {
  // 공기압축기 5650: 마지막 259 A, 정격 약 300 A, 현재 설정 예측으로 약 1.8일 뒤.
  const reach = {at: 0, value: 300, last: 0, lastValue: 258.7, when: "약 1.8일 뒤", lead: "", place: "2월 5일(금) 18시쯤"};
  assert.equal(criterionSentence(reach, rated, "A"),
    "이대로 오르면 약 1.8일 뒤인 2월 5일(금) 18시쯤 정격 전류 약 300 A를 넘어 과부하가 될 수 있습니다. 지금 정격까지 41 A 남았습니다.");
  // 베어링 1-1: 예측이 따라가지 못해 최근 속도로 읽었다.
  const bearing = {at: 0, value: 8.15, last: 0, lastValue: 7.268, when: "약 3분 뒤", lead: "최근 10분 속도가 이어지면 ", place: "2시간 5분쯤"};
  assert.equal(criterionSentence(bearing, review, "g"),
    "최근 10분 속도가 이어지면 약 3분 뒤인 2시간 5분쯤 교체 검토 기준 8.15 g를 넘어 설비 손상으로 이어질 수 있습니다. 지금 기준까지 0.88 g 남았습니다.");
  assert.equal(criterionSentence({...reach, when: "이미 넘음"}, rated, "A"), "이미 정격 전류 약 300 A를 넘었습니다. 과부하가 될 수 있습니다.");
});

test("the AI is handed the judgement the screen shows, with the decision question it answers first", () => {
  const bearing = {at: 126, value: 8.15, last: 123, lastValue: 7.27, when: "약 3분 뒤", lead: "최근 10분 속도가 이어지면 ", place: "2시간 5분쯤"};
  assert.deepEqual(reachJudgement(bearing, {kind: "review", name: "교체 검토 기준 8.15 g", unit: "g"}, "교체 권장"), {
    values: {"판단": "교체 권장", "견준 기준": "교체 검토 기준 8.15 g", "마지막 값": "7.27 g · 기준의 89%", "남은 여유": "0.88 g",
      "기준 도달": "최근 10분 속도가 이어지면 약 3분 뒤 (2시간 5분쯤)"},
    question: "지금 교체해야 하나요?",
  });
  const compressor = {at: 0, value: 300, last: 0, lastValue: 259, when: "약 1.8일 뒤", lead: "", place: "2월 5일(금) 18시쯤"};
  const rated = reachJudgement(compressor, {kind: "rated", name: "정격 전류 약 300 A", unit: "A"}, null);
  assert.equal(rated.values["기준 도달"], "이대로 오르면 약 1.8일 뒤 (2월 5일(금) 18시쯤)");
  assert.equal(rated.values["남은 여유"], "41 A");
  assert.equal(rated.question, "계속 운전해도 되나요?");
  assert.deepEqual(reachJudgement({...compressor, when: "이미 넘음", lastValue: 310}, {kind: "rated", name: "정격 전류 약 300 A", unit: "A"}, null).values,
    {"견준 기준": "정격 전류 약 300 A", "마지막 값": "310 A · 기준의 103%", "기준 도달": "이미 넘음"});
});
