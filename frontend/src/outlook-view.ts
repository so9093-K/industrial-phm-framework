/** 전망 그래프가 무엇을 어디까지 그리는지: 관제·조사 화면과 같은 규칙(처음 수준·처음 범위·찾은 변화)에
 * 예측과 기준선, 기준에 닿는 자리를 더한다. 그리기는 OutlookChart가, 계산은 여기서 한다. */
import type {Reach, Scenario} from "./projections.ts";
import {lastJump, quantityName, subject} from "./change-story.ts";
import {measure} from "./chart-axis.ts";
import {acquisitionCount, cadenceDuration} from "./time-axis.ts";

export type OutlookPoint = {x: number; value: number; join?: boolean};
export type OutlookFuture = {x: number; estimate: number; lower: number | null; upper: number | null};
export type OutlookLimits = {management: number | null; end: number | null};
export type OutlookWindow = {from: number; to: number};

/** 보이는 기간: 예측 길이의 두 배 앞부터. 조사에서 넘어온 변화가 있으면 그 변화가 보이도록 더 앞에서 시작한다. */
export function outlookWindow(history: OutlookPoint[], future: OutlookFuture[], change: OutlookWindow | null): OutlookWindow {
  const first = history[0]?.x ?? future[0]?.x ?? 0;
  const last = history.at(-1)?.x ?? first;
  if (!future.length) return {from: first, to: Math.max(last, first + 1)};
  const end = Math.max(future.at(-1)?.x ?? last, last);
  const span = Math.max(end - last, 1);
  let from = last - 2 * span;
  if (change) from = Math.min(from, change.from - Math.max(span, (last - change.from) * .15));
  return {from: Math.max(first, from), to: Math.max(end, Math.max(first, from) + 1)};
}

/** 세로 범위: 보이는 측정·예측·처음 범위와 기준선. 기준이 자료 폭의 세 배보다 멀면 그래프에 넣지 않고 밖에 있다고 표시한다. */
export function outlookScale(values: number[], baseline: {median: number | null; low: number | null; high: number | null} | null,
  limits: OutlookLimits): {low: number; high: number; outside: {management: boolean; end: boolean}} {
  const own = values.filter(Number.isFinite);
  const extra = baseline ? [baseline.median, baseline.low, baseline.high].filter((v): v is number => v !== null && Number.isFinite(v)) : [];
  const dataLow = Math.min(...own, ...extra), dataHigh = Math.max(...own, ...extra);
  const width = Math.max(dataHigh - dataLow, Math.abs(dataHigh) * .02, 1e-9);
  const near = (limit: number | null) => limit !== null && limit >= dataLow - 3 * width && limit <= dataHigh + 3 * width;
  const shown = [limits.management, limits.end].filter((limit): limit is number => near(limit));
  return {
    low: Math.min(dataLow, ...shown), high: Math.max(dataHigh, ...shown),
    outside: {management: limits.management !== null && !near(limits.management), end: limits.end !== null && !near(limits.end)},
  };
}

/** 기준에 닿는 자리(가로축 값): 예측선이 닿으면 그 시점, 예측 범위만 닿으면 가장 이른 시점. 이미 넘었으면 마지막 측정. */
export function reachAt(reach: Reach | null | undefined, last: number, axis: "time" | "acquisition"): {x: number; sure: boolean; already?: boolean} | null {
  if (!reach) return null;
  if (reach.state === "already") return {x: last, sure: true, already: true};
  const offset = reach.state === "expected" ? reach.expected : reach.state === "possible" ? reach.earliest : null;
  if (offset === null || !Number.isFinite(offset) || offset < 0) return null;
  return {x: last + (axis === "time" ? offset * 1000 : offset), sure: reach.state === "expected"};
}

const reachOffset = (reach: Reach | null | undefined) => !reach ? Infinity : reach.state === "already" ? 0
  : reach.state === "expected" ? reach.expected ?? Infinity : reach.state === "possible" ? reach.earliest ?? Infinity : Infinity;
/** When the model fits poorly, offer the sooner measured pace as a conditional reading. */
export function reachReading(scenarios: Scenario[], key: "management" | "end", weakForecast: boolean): Scenario | undefined {
  const current = scenarios.find(item => item.id === "current") ?? scenarios[0];
  const linear = scenarios.find(item => item.id === "linear");
  return weakForecast && linear?.[key]?.state === "expected"
    && reachOffset(linear[key]) < reachOffset(current?.[key]) ? linear : current;
}

/** 조사 화면에서 고른 변화(summary_change)가 이 신호의 것이면 그 구간. 다른 신호의 변화는 그리지 않는다. */
export function investigatedChange(search: string, kind: "history" | "vibration", key: string | undefined): OutlookWindow | null {
  if (!key) return null;
  try {
    const raw: unknown = JSON.parse(new URLSearchParams(search).get("summary_change") ?? "null");
    if (!Array.isArray(raw) || raw.length !== 4 || raw[0] !== kind || raw[1] !== key) return null;
    const [from, to] = kind === "history" ? [Date.parse(String(raw[2])), Date.parse(String(raw[3]))] : [Number(raw[2]), Number(raw[3])];
    return Number.isFinite(from) && Number.isFinite(to) && from <= to ? {from, to} : null;
  } catch { return null; }
}

/** 가장 가까운 측정·예측 한 점(포인터를 올린 자리의 값 읽기). */
export function nearestAt(history: OutlookPoint[], future: OutlookFuture[], at: number):
  {kind: "measured"; point: OutlookPoint} | {kind: "forecast"; point: OutlookFuture} | null {
  let best: {kind: "measured"; point: OutlookPoint} | {kind: "forecast"; point: OutlookFuture} | null = null, distance = Infinity;
  for (const point of history) { const d = Math.abs(point.x - at); if (d < distance) { distance = d; best = {kind: "measured", point}; } }
  for (const point of future) { const d = Math.abs(point.x - at); if (d < distance) { distance = d; best = {kind: "forecast", point}; } }
  return best;
}

export type LimitSuggestion = {label: string; value: number; direction: "upper" | "lower"; source: string};
/** Extend the measured change per acquisition to an example limit. */
export function measuredPaceReach(last: number, rate: number, limit: number, direction: LimitSuggestion["direction"]): Reach | null {
  if (direction === "upper" ? last >= limit || rate <= 0 : last <= limit || rate >= 0) return null;
  const expected = Math.ceil((limit - last) / rate - 1e-6);
  return Number.isSafeInteger(expected) && expected > 0 ? {state: "expected", expected, earliest: null, latest: null} : null;
}
const round3 = (n: number) => Number(n.toPrecision(3));
/** 기준을 비워 둔 사람에게 한 번에 고를 수 있는 기준. 처음 범위(이 기록의 처음 30%가 흔들린 폭)의 끝과,
 * 220 V 계통 전압이면 공급 전압 허용 범위(표준전압 220 V ± 13 V)를 낸다. 값은 화면에서 고쳐 쓸 수 있다.
 * 마지막 값이 이미 지난 기준은 '얼마나 남았나'에 답하지 못해 내지 않는다. 기록이 초기 범위 위(아래)로 벗어나
 * 있으면 그 쪽 기준만 낸다. 배수가 뜻을 갖는 값(진동 크기, ratio)이 초기 범위 위로 벗어나 있으면 마지막 값의
 * 두 배를 내, 지금 흐름으로 얼마나 남았는지 볼 수 있게 한다. */
export function limitSuggestions(unit: string | null, baseline: {median: number | null; low: number | null; high: number | null} | null,
  label: string, latest: number | null = null, ratio = false,
  rated: {currentA: number; basis: string | null} | null = null): LimitSuggestion[] {
  const out: LimitSuggestion[] = [];
  // 전류는 설비 정격과 견준다(공기압축기 5650: 마지막 259 A, 정격 약 300 A).
  if (unit === "A" && rated && rated.currentA > 0 && /전류/.test(label))
    out.push({label: "정격 전류 약 " + rated.currentA + " A", value: rated.currentA, direction: "upper",
      source: rated.basis ?? "설비 정보의 정격 용량과 전압으로 어림한 정격 전류"});
  if (unit === "V" && baseline?.median != null && baseline.median >= 200 && baseline.median <= 240 && /전압/.test(label) && !/선간/.test(label))
    out.push({label: "공급 전압 상한 233 V", value: 233, direction: "upper", source: "표준전압 220 V의 허용 범위 207~233 V(전기사업법 시행규칙 별표 3)"},
      {label: "공급 전압 하한 207 V", value: 207, direction: "lower", source: "표준전압 220 V의 허용 범위 207~233 V(전기사업법 시행규칙 별표 3)"});
  if (baseline?.high != null) out.push({label: "비교 범위 상단 " + round3(baseline.high) + (unit ? " " + unit : ""), value: round3(baseline.high), direction: "upper",
    source: "이 기록 처음 30%의 값이 흔들린 범위의 위쪽 끝"});
  if (baseline?.low != null && baseline.low > 0) out.push({label: "비교 범위 하단 " + round3(baseline.low) + (unit ? " " + unit : ""), value: round3(baseline.low), direction: "lower",
    source: "이 기록 처음 30%의 값이 흔들린 범위의 아래쪽 끝"});
  if (latest === null || !Number.isFinite(latest)) return out;
  const above = baseline?.high != null && latest > baseline.high, below = baseline?.low != null && latest < baseline.low;
  const ahead = out.filter(item => (item.direction === "upper" ? item.value > latest : item.value < latest)
    && !(above && item.direction === "lower") && !(below && item.direction === "upper"));
  const suffix = unit ? " " + unit : "";
  if (ratio && above && latest > 0)
    ahead.push({label: "마지막 값의 2배 " + round3(latest * 2) + suffix, value: round3(latest * 2), direction: "upper",
      source: "마지막 값 " + round3(latest) + suffix + "의 두 배"});
  return ahead;
}

/** 지금까지 이어서 기준을 넘고 있는 구간의 시작(마지막 측정이 기준 안이면 null). '이미 넘음'을 측정 사실로 말한다. */
export function crossedSince(history: OutlookPoint[], limit: number, direction: "upper" | "lower"): number | null {
  const beyond = (value: number) => direction === "upper" ? value > limit : value < limit;
  let since: number | null = null;
  for (let i = history.length - 1; i >= 0 && beyond(history[i].value); i--) since = history[i].x;
  return since;
}

const duration = (seconds: number) => {
  const hours = seconds / 3600;
  // 하루가 넘으면 날로 센다('약 42.2시간'보다 '약 1.8일'이 바로 읽힌다).
  return hours < 1 ? "약 " + Math.max(1, Math.round(seconds / 60)) + "분" : hours < 24 ? "약 " + hours.toFixed(1) + "시간" : "약 " + (hours / 24).toFixed(1) + "일";
};
/** 전망의 현상 한 문장: 기준에 언제 닿는지. reachSummary의 짧은 답(약 19분 뒤 · 빠르면 … · 이미 넘음 ·
 * 닿지 않음)을 사람이 읽는 문장으로 옮긴다. 오른쪽 '기준 도달' 칸과 같은 계산이다. */
export function reachSentence(target: string, when: string, lead = "", consequence = ""): string {
  if (when === "이미 넘음") return "이미 " + target + "에 닿았습니다.";
  if (when === "계산 안 됨") return target + "에 닿는 시점은 계산하지 못했습니다.";
  if (when.startsWith("계산한 범위")) return lead + "예측 범위 안에서는 " + target + "에 닿지 않습니다.";
  // 넘으면 무엇이 될 수 있는지 아는 기준(정격 전류·교체 검토 기준)은 요약 화면과 같은 말로 잇는다.
  return consequence ? lead + when + " " + target + "를 넘어 " + consequence + "." : lead + when + " " + target + "에 닿습니다.";
}

/** 기준이 이름으로 알려 주는 뜻: 정격 전류를 넘으면 과부하, 교체 검토 기준을 넘으면 설비 손상. */
export function criterionConsequence(target: string): string {
  return target.startsWith("정격 전류") ? "과부하가 될 수 있습니다" : target.startsWith("교체 검토 기준") ? "설비 손상으로 이어질 수 있습니다" : "";
}

/** 계산 방식마다 기준에 닿는 때가 다르면 그 폭(시계열): '약 1.6~2.7일'. 한 가지로 모이면 null. */
export function reachRange(scenarios: Scenario[], key: "management" | "end"): string | null {
  const offsets = scenarios.map(item => item[key]).flatMap(reach => reach?.state === "expected" && reach.expected !== null && Number.isFinite(reach.expected) ? [reach.expected] : []);
  if (offsets.length < 2) return null;
  const low = duration(Math.min(...offsets)), high = duration(Math.max(...offsets));
  if (low === high) return null;
  const unit = (text: string) => text.replace(/^약 [\d.]+/u, "");
  return unit(low) === unit(high) ? low.replace(/[^\d.]+$/u, "") + "~" + high.replace(/^약 /u, "") : low + "~" + high.replace(/^약 /u, "");
}

/** 기준까지의 여유를 큰 글씨 한 줄과 설명 한 줄로. 시간 간격을 모르는 진동 기록은 측정 횟수로 말한다. */
export function reachSummary(reach: Reach | null | undefined, axis: "time" | "acquisition", period: number | null,
  place: (x: number) => string, last: number, since: number | null, line = "예측선 도달"): {headline: string; detail: string} {
  if (!reach) return {headline: "계산 안 됨", detail: ""};
  if (reach.state === "already") return {headline: "이미 넘음", detail: since !== null ? place(since) + "부터 이어서 넘음" : "마지막 측정이 기준 밖"};
  const offset = reach.state === "expected" ? reach.expected : reach.state === "possible" ? reach.earliest : null;
  if (offset === null || !Number.isFinite(offset)) return {headline: "계산한 범위 안에서 닿지 않음", detail: ""};
  const seconds = axis === "time" ? offset : period !== null ? offset * period : null;
  const when = seconds !== null ? duration(seconds) + " 뒤" : "추가 측정 " + Math.round(offset) + "회 뒤";
  const at = place(last + (axis === "time" ? offset * 1000 : offset));
  return reach.state === "expected" ? {headline: when, detail: line + " · " + at}
    : {headline: "빠르면 " + when, detail: "예측 범위에서만 닿음 · " + at};
}

/** 예측이 최근 측정을 따라가지 못할 때의 현상 문장: 최근에 무엇이 얼마나 빨리 움직였기에 따라가지 못하는지부터 말한다.
 * 마지막 두 측정의 급변(1.5배 넘게)과 최근 속도(그 전 같은 길이보다 3배 넘게 빠름)를 실제 측정에서 읽는다. */
export function apartHeadline(input: {
  label: string; unit: string | null; history: {value: number}[];
  rate: number | null; earlierRate: number | null; ratePoints: number; period: number | null;
}): string {
  const {label, unit, history, rate, earlierRate, ratePoints, period} = input;
  const noun = subject(quantityName(label));
  const [before, last] = history.slice(-2);
  const up = rate === null ? (last?.value ?? 0) >= (before?.value ?? 0) : rate >= 0;
  const jump = before && last ? lastJump([{at: 0, value: before.value}, {at: 1, value: last.value}], up ? "up" : "down") : null;
  const fast = rate !== null && rate !== 0 && (earlierRate === null || Math.sign(earlierRate) !== Math.sign(rate) || Math.abs(rate) >= 3 * Math.abs(earlierRate));
  const timed = period !== null && period > 0;
  const speed = rate === null ? "" : (timed ? "분당 " : "측정마다 ") + measure(Math.abs(timed ? rate * 60 / period : rate), unit) + "씩 " + (up ? "올라" : "내려");
  const window = "최근 " + acquisitionCount(ratePoints, period) + " 동안 ";
  const jumped = jump ? noun + " " + (cadenceDuration(period) ?? "마지막 측정에서") + " " + measure(jump.before, unit) + "에서 " + measure(jump.value, unit) + "까지 크게 " : "";
  if (jump && fast) return jumped + (up ? "늘었고" : "줄었고") + ", " + window + speed + " 예측이 따라가지 못합니다.";
  if (jump) return jumped + (up ? "늘어" : "줄어") + " 예측이 따라가지 못합니다.";
  if (fast) return window + noun + " " + speed + " 예측이 따라가지 못합니다.";
  return "예측이 최근 측정을 따라가지 못합니다.";
}

/** 처음 열 때 적용할 기준: 정격 전류가 있으면 그것, 전압이면 움직이는 쪽의 공급 전압 허용 한계. 그 밖에는 사람이 고른다. */
export function defaultLimit(items: LimitSuggestion[], outside: "upper" | "lower" | null): LimitSuggestion | null {
  // 전압은 마지막 값이 이미 비교 범위를 벗어나 그 한계 쪽으로 가 있을 때만. 범위 안이면 예측 범위 끝만 닿아도 경고가 된다.
  return items.find(item => item.label.startsWith("정격 전류"))
    ?? items.find(item => item.label.startsWith("공급 전압") && item.direction === outside)
    ?? null;
}

/** 적용한 기준을 부르는 말: 제안한 기준이면 그 이름(정격 전류 약 300 A), 아니면 '관리 기준 300 A'. */
export function criterionLabel(items: LimitSuggestion[], value: number, direction: "upper" | "lower", fallback: string): string {
  return items.find(item => item.value === value && item.direction === direction && !item.label.startsWith("비교 범위"))?.label ?? fallback;
}
