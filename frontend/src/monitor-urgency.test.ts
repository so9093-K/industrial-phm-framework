import assert from "node:assert/strict";
import {test} from "node:test";
import {monitorUrgency, replaceRecommended} from "./monitor-urgency.ts";
import type {FleetChange, FleetGroup} from "./fleet-observation.ts";

const day = 86_400_000;
const group = (unit: string): FleetGroup => ({label: "전류평균", unit, axis: "time", focus: "a", record: {from: 0, to: 30 * day},
  bucketMs: 60_000, periodSeconds: null, series: []});
const change = (from: number, to: number, kind?: "operation"): FleetChange =>
  ({key: "c", channel: "전류평균", label: "전류평균", from, to, up: false, before: 100, after: 60, ...(kind ? {kind} : {})});
const name = (item: FleetChange) => item.kind === "operation" ? "부하 감소" : "전류 하락";

test("a limit within reach comes first, then a change still going on, then one that ended", () => {
  // 공기압축기 5650: 마지막 259 A, 정격 약 300 A, 약 1.8일 뒤.
  const rated = {kind: "rated" as const, periodSeconds: null,
    reach: {at: 1.8 * day, value: 300, last: 0, lastValue: 258.7, when: "약 1.8일 뒤", lead: "", place: ""}};
  const near = monitorUrgency({group: group("A"), lead: change(20 * day, 30 * day), all: [], fact: rated, rated: 300, last: 258.7, name});
  assert.deepEqual([near.tone, near.text], ["limit", "정격의 86% · 약 1.8일 뒤 도달"]);
  // 공기압축기 1337: 부하 감소가 기록 끝까지.
  const going = monitorUrgency({group: group("A"), lead: change(20 * day, 30 * day, "operation"), all: [], fact: null, rated: 170, last: 0, name});
  assert.deepEqual([going.tone, going.text], ["watch", "부하 감소 이어짐"]);
  // 공기압축기 1306: 모든 변화가 끝났고 마지막 64 A, 정격 약 130 A.
  const calm = monitorUrgency({group: group("A"), lead: change(10 * day, 20 * day, "operation"), all: [change(25 * day, 26 * day)], fact: null, rated: 130, last: 64, name});
  assert.deepEqual([calm.tone, calm.text], ["calm", "이어지는 변화 없음 · 정격의 49%"]);
  assert.ok(near.rank < going.rank && going.rank < calm.rank);
});

test("replacement is recommended once the review limit is passed or due within ten measurements", () => {
  // 베어링 1-1: 기준의 89%, 최근 속도로 2.4회 측정 뒤.
  const soon = {kind: "review" as const, periodSeconds: 60,
    reach: {at: 125.4, value: 8.15, last: 123, lastValue: 7.27, when: "약 3분 뒤", lead: "", place: ""}};
  assert.equal(replaceRecommended(soon), true);
  const text = monitorUrgency({group: {...group("g"), axis: "acquisition"}, lead: null, all: [], fact: soon, rated: null, last: null, name}).text;
  assert.equal(text, "교체 권장 · 교체 검토 기준의 89% · 약 3분 뒤 도달");
  const listed = monitorUrgency({group: {...group("g"), axis: "acquisition"}, lead: null, all: [], fact: soon, rated: null, last: null, name});
  assert.deepEqual([listed.short, listed.detail], ["교체 권장", "기준의 89% · 약 3분 뒤 도달"]);
  assert.equal(replaceRecommended({...soon, reach: {...soon.reach, at: 160}}), false);
  assert.equal(replaceRecommended({...soon, kind: "rated"}), false);
});
