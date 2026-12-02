import test from "node:test";
import assert from "node:assert/strict";
import {apartHeadline, criterionConsequence, criterionLabel, crossedSince, defaultLimit, investigatedChange, limitSuggestions, nearestAt, outlookScale, outlookWindow, reachAt, reachRange, reachSentence, reachSummary, reachReading} from "./outlook-view.ts";

const history = Array.from({length: 100}, (_, i) => ({x: i + 1, value: 1 + i / 100}));
const future = Array.from({length: 10}, (_, i) => ({x: 101 + i, estimate: 2, lower: 1.8, upper: 2.2}));

test("the outlook starts early enough to show the change the investigation came from", () => {
  assert.deepEqual(outlookWindow(history, future, null), {from: 80, to: 110});
  const window = outlookWindow(history, future, {from: 40, to: 60});
  assert.ok(window.from < 40 && window.from >= 1);
  assert.equal(window.to, 110);
});

test("a limit far beyond the measured values is named, not drawn", () => {
  const near = outlookScale([1, 2], {median: 1, low: .9, high: 1.1}, {management: 2.5, end: 50});
  assert.equal(near.high, 2.5);
  assert.deepEqual(near.outside, {management: false, end: true});
  assert.equal(near.low, .9);
});

test("a reach sits where the forecast meets the limit, or at the earliest possible point", () => {
  assert.deepEqual(reachAt({state: "expected", expected: 3600, earliest: 1800, latest: 7200}, 1000, "time"), {x: 1000 + 3_600_000, sure: true});
  assert.deepEqual(reachAt({state: "possible", expected: null, earliest: 5, latest: 9}, 123, "acquisition"), {x: 128, sure: false});
  assert.deepEqual(reachAt({state: "already", expected: null, earliest: null, latest: null}, 123, "acquisition"), {x: 123, sure: true, already: true});
  assert.equal(reachAt({state: "beyond", expected: null, earliest: null, latest: null}, 123, "acquisition"), null);
});

test("only the investigated change of this very signal is carried over", () => {
  const search = "summary_change=" + encodeURIComponent(JSON.stringify(["vibration", "feature.v.rms", 72, 123]));
  assert.deepEqual(investigatedChange(search, "vibration", "feature.v.rms"), {from: 72, to: 123});
  assert.equal(investigatedChange(search, "vibration", "feature.v.kurtosis"), null);
  assert.equal(investigatedChange(search, "history", "feature.v.rms"), null);
  assert.equal(investigatedChange("summary_change=%5Bbroken", "vibration", "feature.v.rms"), null);
});

test("reading a point picks the nearest measurement or forecast", () => {
  assert.equal(nearestAt(history, future, 50.2)?.kind, "measured");
  assert.deepEqual(nearestAt(history, future, 104.6), {kind: "forecast", point: future[4]});
});

test("limits to pick from: the early range, and the supply tolerance for a 220 V phase voltage", () => {
  const voltage = limitSuggestions("V", {median: 218.4, low: 211.2, high: 225.6}, "R상전압");
  assert.deepEqual(voltage.map(row => [row.label, row.value, row.direction]), [
    ["공급 전압 상한 233 V", 233, "upper"], ["공급 전압 하한 207 V", 207, "lower"],
    ["비교 범위 상단 226 V", 226, "upper"], ["비교 범위 하단 211 V", 211, "lower"],
  ]);
  assert.equal(limitSuggestions("V", {median: 380, low: 370, high: 390}, "R상선간전압").some(row => row.label.startsWith("공급")), false);
  assert.deepEqual(limitSuggestions("g", {median: .6, low: .55, high: .65}, "수직 진동 RMS").map(row => row.value), [.65, .55]);
  assert.deepEqual(limitSuggestions(null, null, "x"), []);
  // 마지막 값이 이미 지난 기준은 내지 않고, 초기 범위를 벗어난 기록에는 지금의 두 배를 낸다.
  const bearing = limitSuggestions("g", {median: .7, low: .43, high: .999}, "수평 진동 RMS", 7.27, true);
  assert.deepEqual(bearing.map(row => [row.label, row.direction]), [["마지막 값의 2배 14.5 g", "upper"]]);
  const voltage2 = limitSuggestions("V", {median: 218.4, low: 211.2, high: 225.6}, "R상전압", 213.9);
  assert.deepEqual(voltage2.map(row => row.value), [233, 207, 226, 211]);
  // 초기 범위 아래로 벗어난 전압: 아래쪽 기준 중 아직 닿지 않은 것만, 배수 기준은 없다.
  assert.deepEqual(limitSuggestions("V", {median: 218.4, low: 211.2, high: 225.6}, "R상전압", 209).map(row => row.label),
    ["공급 전압 하한 207 V"]);
});

test("an exceeded limit is told from the measurements: since when it has stayed beyond", () => {
  const points = [.6, .62, .7, .65, .8, 1.2, 2.4].map((value, i) => ({x: i + 1, value}));
  assert.equal(crossedSince(points, .691, "upper"), 5);
  assert.equal(crossedSince(points, 3, "upper"), null);
  assert.equal(crossedSince(points, .61, "lower"), null);
});

test("the margin reads as one short headline and one line of where it comes from", () => {
  const place = (x: number) => x + "번째";
  assert.deepEqual(reachSummary({state: "already", expected: null, earliest: null, latest: null}, "acquisition", 60, place, 123, 73),
    {headline: "이미 넘음", detail: "73번째부터 이어서 넘음"});
  assert.deepEqual(reachSummary({state: "possible", expected: null, earliest: 10.6 * 86400, latest: null}, "time", null, x => String(x), 0, null),
    {headline: "빠르면 약 10.6일 뒤", detail: "예측 범위에서만 닿음 · " + 10.6 * 86400 * 1000});
  assert.deepEqual(reachSummary({state: "expected", expected: 5, earliest: 3, latest: 9}, "acquisition", null, place, 123, null),
    {headline: "추가 측정 5회 뒤", detail: "예측선 도달 · 128번째"});
  assert.equal(reachSummary({state: "expected", expected: 30, earliest: 3, latest: 9}, "acquisition", 60, place, 123, null).headline, "약 30분 뒤");
  assert.equal(reachSummary({state: "beyond", expected: null, earliest: null, latest: null}, "time", null, place, 0, null).headline, "계산한 범위 안에서 닿지 않음");
  assert.equal(reachSummary({state: "expected", expected: 19, earliest: null, latest: null}, "acquisition", 60, place, 123, null, "최근 10회 속도 유지 시 도달").detail,
    "최근 10회 속도 유지 시 도달 · 142번째");
});

test("a weak forecast can use the recent measured pace", () => {
  const reach = (state: string, expected: number | null = null, earliest: number | null = null) => ({state, expected, earliest, latest: null});
  // 베어링: 추세 예측은 계산한 범위 안에서 닿지 않지만, 마지막 10회 속도로는 19회 뒤 관리 기준에 닿는다.
  const failing = [{id: "current", management: reach("beyond"), end: null}, {id: "recent", management: reach("expected", 3), end: null},
    {id: "linear", management: reach("expected", 19), end: null}];
  assert.equal(reachReading(failing, "management", true)?.id, "linear");
  assert.equal(reachReading(failing, "management", false)?.id, "current");
  // 예측이 먼저 닿거나 둘 다 이미 넘었으면 추세 예측으로 답한다. 그래프에 없는 다른 계산 방식은 고르지 않는다.
  assert.equal(reachReading([{id: "current", management: reach("possible", null, 8), end: null}, {id: "linear", management: reach("expected", 19), end: null}], "management", true)?.id, "current");
  assert.equal(reachReading([{id: "current", management: reach("already"), end: null}, {id: "linear", management: reach("already"), end: null}], "management", true)?.id, "current");
  assert.equal(reachReading([{id: "linear", management: reach("expected", 19), end: null}], "end", true)?.id, "linear");
});

test("a forecast that cannot follow says what the latest measurements did first", () => {
  // 베어링 1-1: 마지막 두 측정 4.34 → 7.27 g, 최근 10회 측정당 +0.381 g(1분마다 측정), 그 전 10회 +0.00795 g.
  const base = {label: "수평 진동 크기 (RMS)", unit: "g", history: [{value: 4.34}, {value: 7.27}], rate: 0.381, earlierRate: 0.00795, ratePoints: 10, period: 60};
  assert.equal(apartHeadline(base), "진동이 약 1분 만에 4.34 g에서 7.27 g까지 크게 늘었고, 최근 10분 동안 분당 0.381 g씩 올라 예측이 따라가지 못합니다.");
  assert.equal(apartHeadline({...base, history: [{value: 7}, {value: 7.27}]}), "최근 10분 동안 진동이 분당 0.381 g씩 올라 예측이 따라가지 못합니다.");
  assert.equal(apartHeadline({...base, earlierRate: 0.3}), "진동이 약 1분 만에 4.34 g에서 7.27 g까지 크게 늘어 예측이 따라가지 못합니다.");
  assert.equal(apartHeadline({...base, history: [{value: 7}, {value: 7.27}], earlierRate: 0.3}), "예측이 최근 측정을 따라가지 못합니다.");
});

test("a current outlook starts from the rated current and a voltage outlook from the supply limit it moves toward", () => {
  // 공기압축기 5650: 비교 기간 약 88 A, 마지막 259 A, 정격 약 300 A.
  const rated = {currentA: 300, basis: "정격 152 kW·380 V에서 역률 0.85·효율 0.9로 어림"};
  const current = limitSuggestions("A", {median: 88, low: 60, high: 110}, "T상전류", 259, false, rated);
  assert.equal(current[0].label, "정격 전류 약 300 A");
  assert.deepEqual(defaultLimit(current, "upper")?.value, 300);
  assert.equal(criterionLabel(current, 300, "upper", "관리 기준 300 A"), "정격 전류 약 300 A");
  assert.equal(criterionLabel(current, 280, "upper", "관리 기준 280 A"), "관리 기준 280 A");
  // 공기압축기 1306: R상전압이 비교 범위(219~224 V) 위 226 V → 공급 전압 상한 233 V.
  const voltage = limitSuggestions("V", {median: 222, low: 219, high: 224}, "R상전압", 226);
  assert.equal(defaultLimit(voltage, "upper")?.label, "공급 전압 상한 233 V");
  // 마지막 값이 비교 범위 안이면(1306의 기록 끝 214 V) 사람이 고른다.
  assert.equal(defaultLimit(limitSuggestions("V", {median: 220, low: 209, high: 227}, "R상전압", 214), null), null);
  // 정격도 공급 전압도 아니면 사람이 고른다.
  assert.equal(defaultLimit(limitSuggestions("g", {median: 0.7, low: 0.6, high: 0.8}, "수평 진동", 3), "upper"), null);
});

test("an outlook headline says what passing a known limit can mean, and a spread of readings is a range", () => {
  // 공기압축기 5650: 요약 화면과 같은 말로 잇는다.
  const target = "정격 전류 약 300 A";
  assert.equal(reachSentence(target, "약 1.8일 뒤", "", criterionConsequence(target)), "약 1.8일 뒤 정격 전류 약 300 A를 넘어 과부하가 될 수 있습니다.");
  assert.equal(reachSentence("관리 기준 280 A", "약 1.8일 뒤", "", criterionConsequence("관리 기준 280 A")), "약 1.8일 뒤 관리 기준 280 A에 닿습니다.");
  const reach = (expected: number) => ({state: "expected", expected, earliest: null, latest: null});
  // 계산 방식별 1.63일 · 1.76일 · 1.84일 · 2.75일.
  const scenarios = [141028, 151910, 159031, 237360].map((seconds, i) => ({id: String(i), management: reach(seconds), end: null}));
  assert.equal(reachRange(scenarios, "management"), "약 1.6~2.7일");
  assert.equal(reachRange(scenarios.slice(0, 1), "management"), null);
});
