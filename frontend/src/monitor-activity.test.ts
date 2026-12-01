import assert from "node:assert/strict";
import test from "node:test";
import type {AnalysisRecord} from "./analysis-records.ts";
import type {FleetChange, FleetGroup, FleetRead} from "./fleet-observation.ts";
import {caughtUp, changeActivity, monitorActivities, monitorLead} from "./monitor-activity.ts";
import type {Asset, OperationAttention, Snapshot} from "./monitor.ts";

const group: FleetGroup = {axis: "acquisition", focus: "rms", label: "진동", unit: "g", record: {from: 1, to: 123},
  bucketMs: null, periodSeconds: 60, series: []};
const change: FleetChange = {key: "rms", channel: "rms", label: "진동", from: 76, to: 123, up: true,
  before: 0.716, after: 7.27, reviewKey: "selected-review", ref: "selected-change"};
const read: FleetRead = {group, live: false, href: "/web/", changes: [change], companion: null};

test("a replay entry follows the graph range and keeps its bounded question scope", () => {
  assert.equal(monitorLead([change], 75), null);
  assert.equal(monitorLead([change], null), null);
  const lead = monitorLead([change], 95)!;
  const entry = changeActivity("record", "베어링", read, group, lead, {kind: "vibration", until: 95}, "http://local");
  assert.equal(lead.to, 95);
  assert.equal(entry.detail, "1시간 15분 ~ 1시간 34분");
  assert.equal(entry.question?.range, "1시간 15분 ~ 1시간 34분");
  const href = new URL(entry.href, "http://local");
  assert.equal(href.searchParams.get("summary_change"), "selected-change");
  assert.equal(href.searchParams.get("acquisition_until"), "95");
});

test("the card leads with the first change the findings name; a signal change carries the change of operation it falls in", () => {
  const day = 86_400_000;
  const signal = (key: string, from: number, to: number): FleetChange => ({key, channel: key, label: key, from, to, up: true, before: 1, after: 2});
  const operation: FleetChange = {...signal("load", 11 * day, 21 * day), kind: "operation"};
  // 찾은 순서가 곧 설비의 모든 화면이 시작하는 순서다. 늦게 찾은 짧은 변화가 대표를 바꾸지 않는다.
  const first = signal("R", 18 * day, 19 * day), later = signal("R", 25 * day, 25.1 * day);
  const lead = monitorLead([first, later, operation], 30 * day)!;
  assert.equal(lead.from, first.from);
  assert.equal(lead.during?.key, "load");
  assert.equal(monitorLead([later, operation], 30 * day)!.during, null);
  assert.equal(monitorLead([operation], 30 * day)!.kind, "operation");
  // 값의 변화가 운전이 달라진 날들 안에 있으면 찾은 순서가 그 날들을 앞에 둔다(공기압축기 1337).
  const covering = monitorLead([operation, first, later], 30 * day)!;
  assert.equal(covering.kind, "operation");
  assert.equal(covering.during, null);
  assert.equal(monitorLead([operation, first], 15 * day)!.kind, "operation");
  assert.equal(monitorLead([first, later], 20 * day)!.from, first.from);
  assert.equal(monitorLead([later, first], 20 * day)!.from, first.from, "재생 위치 뒤의 변화는 아직 고르지 않는다");
});

test("only active receiving alerts and recent stored analyses appear beside record changes", () => {
  const asset = (assetId: string, flow: string): Asset => ({assetId, flow, attentionCount: null, lastObservedAt: null, lastReceivedAt: null});
  const assets = [asset("live", "delayed"), asset("record", "stored-history")];
  const alert = (id: string, assetId: string, code = "source-no-new-data"): OperationAttention => ({id, assetId, code,
    sourceId: "input", findingId: null, title: "No new data", status: "delayed", destination: "asset-signals", at: null});
  const result = (evidenceId: string, completedAt: string): AnalysisRecord => ({assetId: "record", evidenceId, completedAt, kind: "phase",
    runId: "run", sourceId: "file", pointId: null, capabilityId: "phase", version: null, observedStart: null, observedEnd: null,
    quality: null, issues: [], quantities: [], features: [], sha256: null});
  const snapshot: Pick<Snapshot, "assessedAt" | "operationsAttention" | "analyses"> = {assessedAt: "2026-11-28T03:00:00Z",
    operationsAttention: {complete: true, items: [alert("1", "live"), alert("2", "live", "source-connection-lost"), alert("3", "record"),
      alert("4", "live", "data-quality-review")]},
    analyses: {available: true, truncated: false, skipped: [], skippedComplete: true,
      records: [result("future", "2026-11-28T03:30:00Z"), result("latest", "2026-11-28T02:00:00Z"), result("old", "2026-11-26T02:00:00Z")]}};
  const entry = changeActivity("record", "베어링", read, group, change, null, "http://local");
  const normal = monitorActivities(snapshot, assets, [entry], false);
  assert.deepEqual(normal.map(item => item.kind), ["alert", "change", "analysis"]);
  assert.match(normal[2].href, /#record-latest$/);
  assert.deepEqual(monitorActivities(snapshot, assets, [entry], true).map(item => item.kind), ["alert", "change"]);
});

test("while the judgment of a replay lags, a continuing vibration change reads on to the drawn measurement", () => {
  const points = Array.from({length: 123}, (_, index) => ({x: index + 1, value: index < 75 ? 0.7 : 0.7 + (index - 74) * 0.13, join: true}));
  const drawn: FleetGroup = {...group, series: [{key: "rms", channel: "rms", label: "수평", short: "수평", points}]};
  // 105번째까지 판정했고, 그래프는 123번째까지 그렸다.
  const judged: FleetChange = {...change, from: 75, to: 105, current: {value: 4.6, reference: 0.709, ratioLabel: "6.5배"}};
  const read = caughtUp(judged, drawn, 123, 105);
  assert.equal(read.to, 123);
  assert.equal(read.from, 75);
  assert.equal(read.current?.value, points[122].value);
  assert.equal(read.current?.ratioLabel, (points[122].value / 0.709).toFixed(1) + "배");
  // 판정한 위치에서 이미 끝난 변화(지금 값이 없는 변화)와 따라잡은 판정은 그대로 둔다.
  assert.equal(caughtUp({...judged, current: null}, drawn, 123, 105).to, 105);
  assert.equal(caughtUp(judged, drawn, 105, 105), judged);
});
