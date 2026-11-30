import assert from "node:assert/strict";
import {test} from "node:test";
import {investigationHref, judgmentsOf, latestEpisode, parseGroup, pointInBucket, positionAt, readFleetChanges, sharedSpan, visibleSeries, type FleetGroup} from "./fleet-observation.ts";

const hour = 3600_000;
const phases = parseGroup({label: "상전압", unit: "V", axis: "time", focus: "r", bucket_seconds: 3600, period_seconds: null,
  record: {from: "2020-10-04T00:00:00Z", to: "2020-10-04T03:00:00Z"},
  series: ["R", "S"].map(name => ({key: name.toLowerCase(), label: name + "상전압", short: name + "상",
    trace: [["2020-10-04T00:00:00Z", 220], ["2020-10-04T01:00:00Z", 221], ["2020-10-04T02:00:00Z", 226]], trace_join: [false, true, true]}))})!;

test("a replay draws only the time buckets that have fully passed", () => {
  const start = Date.parse("2020-10-04T00:00:00Z");
  // 02:30에는 02:00–03:00 구간 평균이 아직 정해지지 않았다.
  assert.deepEqual(visibleSeries(phases, start + 2.5 * hour)[0].points.map(point => point.value), [220, 221]);
  assert.deepEqual(visibleSeries(phases, start + 3 * hour)[1].points.map(point => point.value), [220, 221, 226]);
});

test("aligned chart readings use the bucket at the shared time and leave gaps empty", () => {
  const voltage = phases.series[0].points;
  const start = voltage[0].x;
  const load = [{x: start + 0.5 * hour, value: 41, join: false}, {x: start + 2 * hour, value: 23, join: false}];
  assert.equal(pointInBucket(voltage, start + hour, hour)?.value, 221);
  assert.equal(pointInBucket(load, start + hour, hour)?.value, 41);
  assert.equal(pointInBucket(load, start + 1.5 * hour, hour), null);
  assert.equal(pointInBucket(load, start + 2 * hour, hour)?.value, 23);
  assert.equal(pointInBucket(load, start + 2.5 * hour, null), null);
  assert.equal(pointInBucket(load, start + 2 * hour, null)?.value, 23);
});

test("the replay position is a share of each record; acquisitions stay whole numbers", () => {
  assert.equal(positionAt(phases, 0.5), Date.parse("2020-10-04T01:30:00Z"));
  const bearing = parseGroup({label: "진동 RMS", unit: "g", axis: "acquisition", focus: "v", bucket_seconds: null, period_seconds: 60,
    record: {from: 1, to: 123}, series: [{key: "v", label: "수직 진동 RMS", short: "수직", trace: [[1, 0.5]], trace_join: [false]}]})!;
  assert.equal(positionAt(bearing, 0.5), 62);
  assert.equal(positionAt(bearing, 0), 1);
});

test("investigating a replayed change keeps the change and the measured window", () => {
  const from = Date.parse("2020-10-04T01:00:00Z"), to = Date.parse("2020-10-04T02:00:00Z");
  const ref = JSON.stringify(["history", "r", from, to]);
  const href = investigationHref("compressor", phases, to, {
    key: "r", channel: "r", label: "R상전압", from, to, up: true, before: 220, after: 226, ref,
  });
  const params = new URL(href, "http://local").searchParams;
  assert.equal(params.get("record_until"), new Date(to).toISOString());
  assert.equal(params.get("summary_change"), ref);
});

test("the latest episode joins changes that overlap through a chain", () => {
  // 공기압축기 1306: R 00:19–22:31, S 00:19–08:19, T 18:05–21:38 → 세 상이 한 시기.
  const change = (key: string, from: number, to: number) => ({key, channel: key, label: key, from, to, up: true, before: null, after: null});
  const found = latestEpisode([change("early", -50, -40), change("r", 0, 22), change("s", 0, 8), change("t", 18, 21)]);
  assert.deepEqual(found.map(row => row.key).sort(), ["r", "s", "t"]);
  assert.deepEqual(latestEpisode([]), []);
});

test("a group without series or with a malformed trace is not drawn", () => {
  assert.equal(parseGroup(null), null);
  assert.throws(() => parseGroup({label: "x", unit: null, axis: "time", focus: "x", record: {from: "2020-10-04T00:00:00Z", to: "2020-10-04T01:00:00Z"},
    series: [{key: "x", label: "x", short: "x", trace: [["2020-10-04T00:00:00Z", 1]], trace_join: []}]}));
});

test("records share one axis only when they can be compared on it", () => {
  const group = (axis: "time" | "acquisition", from: number, to: number) => ({...phases, axis, record: {from, to}});
  // 베어링 수명시험: 모두 1번째 측정부터 세므로 123회와 491회도 같은 축(시험 시작 후 경과)에 놓는다.
  assert.deepEqual(sharedSpan([group("acquisition", 1, 123), group("acquisition", 1, 491)]), {from: 1, to: 491});
  // 서로 다른 시기의 현장 기록(9~10월, 10~11월)은 각자의 축을 쓴다.
  const day = 86_400_000;
  assert.equal(sharedSpan([group("time", 0, 37 * day), group("time", 34 * day, 67 * day)]), null);
  assert.deepEqual(sharedSpan([group("time", 0, 37 * day), group("time", 2 * day, 36 * day)]), {from: 0, to: 37 * day});
  assert.equal(sharedSpan([group("acquisition", 1, 123), group("acquisition", 1, 2538)]), null);
});

test("a 특이사항's judgment is its latest decision, last record time and latest memo", () => {
  const event = (eventId: string, action: "acknowledge" | "note" | "close", note: string, at: string, decision: "inspect" | "observe" | null) =>
    ({eventId, action, note, recordedAt: at, decision});
  const capture = {id: "change-review-" + "a".repeat(64), assetId: "c", capturedAt: "2026-11-22T03:00:00Z", kind: "history",
    finding: {reviewKey: "k".repeat(64)},
    review: {status: "acknowledged", events: [event("1", "acknowledge", "부하가 줄 때 전압 상승", "2026-11-22T03:09:00Z", "inspect"),
      event("2", "note", "", "2026-11-22T04:00:00Z", null)]}} as never;
  assert.deepEqual(judgmentsOf([capture])["k".repeat(64)],
    {decision: "inspect", closed: false, at: "2026-11-22T04:00:00Z", note: "부하가 줄 때 전압 상승"});
  const unjudged = {...(capture as object), finding: {reviewKey: "u".repeat(64)}, review: {status: "open", events: []}} as never;
  assert.equal(judgmentsOf([unjudged])["u".repeat(64)], undefined, "기록 없는 검토는 판단으로 보이지 않는다");
});

test("a replayed card asks only for the signals it draws; the whole record reads what the asset screen shows", async () => {
  const original = globalThis.fetch, asked: string[] = [];
  globalThis.fetch = async (url) => {
    asked.push(String(url));
    return new Response(JSON.stringify({schema_version: 1, asset_id: "a", intervals: []}), {headers: {"content-type": "application/json"}});
  };
  try {
    await readFleetChanges("a", phases, Date.parse("2020-10-04T02:00:00Z"), new AbortController().signal).catch(() => []);
    await readFleetChanges("a", phases, null, new AbortController().signal).catch(() => []);
  } finally { globalThis.fetch = original; }
  const [replayed, whole] = asked.map(url => new URL(url, "http://local").searchParams);
  // 재생 위치마다 한 달 기록의 모든 신호를 다시 판정하지 않도록, 카드가 그리는 신호만 묻는다.
  assert.deepEqual(replayed.getAll("channel_id"), phases.series.map(row => row.channel));
  assert.equal(replayed.get("record_until"), "2020-10-04T02:00:00.000Z");
  assert.deepEqual(whole.getAll("channel_id"), []);
});
