import assert from "node:assert/strict";
import {test} from "node:test";
import {criterionSentence} from "./criterion-reach.ts";

test("the decision line says when the limit is reached and how much is left", () => {
  // 공기압축기 5650: 마지막 259 A, 정격 약 300 A, 현재 설정 예측으로 약 1.8일 뒤.
  const reach = {at: 0, value: 300, last: 0, lastValue: 258.7, when: "약 1.8일 뒤", lead: "", place: "2월 5일(금) 18시쯤"};
  assert.equal(criterionSentence(reach, "정격 전류 약 300 A", "A"),
    "이대로 오르면 약 1.8일 뒤, 2월 5일(금) 18시쯤 정격 전류 약 300 A에 닿습니다. 남은 여유는 41 A입니다.");
  // 베어링 1-1: 예측이 따라가지 못해 최근 속도로 읽었다.
  const bearing = {at: 0, value: 8.15, last: 0, lastValue: 7.268, when: "약 3분 뒤", lead: "최근 10분 속도가 이어지면 ", place: "2시간 5분쯤"};
  assert.equal(criterionSentence(bearing, "교체 검토 기준 8.15 g", "g", "이대로 커지면 "),
    "최근 10분 속도가 이어지면 약 3분 뒤, 2시간 5분쯤 교체 검토 기준 8.15 g에 닿습니다. 남은 여유는 0.88 g입니다.");
  assert.equal(criterionSentence({...reach, when: "이미 넘음"}, "정격 전류 약 300 A", "A"), "이미 정격 전류 약 300 A를 넘었습니다.");
});
