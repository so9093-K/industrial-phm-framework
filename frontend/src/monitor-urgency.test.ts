import assert from "node:assert/strict";
import {test} from "node:test";
import {monitorUrgency} from "./monitor-urgency.ts";
import type {CriterionReach} from "./criterion-reach.ts";
import type {FleetChange, FleetGroup} from "./fleet-observation.ts";

const day = 86_400_000;
const group = (unit: string): FleetGroup => ({label: "전류평균", unit, axis: "time", focus: "a", record: {from: 0, to: 30 * day},
  bucketMs: 60_000, periodSeconds: null, series: []});
const change = (from: number, to: number, kind?: "operation"): FleetChange =>
  ({key: "c", channel: "전류평균", label: "전류평균", from, to, up: false, before: 100, after: 60, ...(kind ? {kind} : {})});
const name = (item: FleetChange) => item.kind === "operation" ? "부하 감소" : "전류 하락";
// 서버가 쓴 판단에서 카드가 읽는 것만.
const reach = (part: Partial<CriterionReach>): CriterionReach => ({at: 0, value: 0, last: 0, lastValue: 0, share: 0, place: "", when: "", offset: 0,
  kind: "rated", verdict: null, sentence: "", status: "", brief: "", judgement: {values: {}, question: ""}, ...part});

test("a limit within reach comes first, then a change still going on, then one that ended", () => {
  // 공기압축기 5650: 마지막 259 A, 정격 약 300 A, 약 1.8일 뒤.
  const rated = {periodSeconds: null, reach: reach({kind: "rated", offset: 1.8 * 86_400, status: "정격의 86% · 약 1.8일 뒤 도달"})};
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

test("the card leads with the server's verdict and puts sooner reaches first", () => {
  // 베어링 1-1: 기준의 89%, 최근 속도로 3회 측정 뒤(측정 간격 1분).
  const soon = {periodSeconds: 60, reach: reach({kind: "review", offset: 3, verdict: "교체 권장",
    status: "교체 검토 기준의 89% · 약 3분 뒤 도달", brief: "기준의 89% · 약 3분 뒤 도달"})};
  const listed = monitorUrgency({group: {...group("g"), axis: "acquisition"}, lead: null, all: [], fact: soon, rated: null, last: null, name});
  assert.deepEqual([listed.tone, listed.text, listed.short, listed.detail, listed.seconds],
    ["replace", "교체 권장 · 교체 검토 기준의 89% · 약 3분 뒤 도달", "교체 권장", "기준의 89% · 약 3분 뒤 도달", 180]);
  const later = monitorUrgency({group: {...group("g"), axis: "acquisition"}, lead: null, all: [],
    fact: {periodSeconds: 60, reach: reach({kind: "review", offset: 37, status: "교체 검토 기준의 60% · 약 37분 뒤 도달"})}, rated: null, last: null, name});
  assert.deepEqual([later.tone, later.text], ["limit", "교체 검토 기준의 60% · 약 37분 뒤 도달"]);
});
