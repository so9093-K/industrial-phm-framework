import {currentPlayback, scopedUrl} from "./record-playback.ts";
/** One stored vibration feature per acquisition (GET /api/v1/acquisition/trend); nothing is fitted. */
import {measure, yTicks, type Tick} from "./chart-axis.ts";
import {acquisitionAt, acquisitionSpan} from "./time-axis.ts";
import {rise, subject, topic, versusStart} from "./change-story.ts";

export type AcquisitionTrend = {
  assetId: string; sourceId: string; bindingId?: string | null; feature: string; label: string; unit: string | null;
  periodSeconds: number | null; analyzed: number; sampled: boolean;
  points: {ordinal: number; value: number}[];
};

function object(raw: unknown): Record<string, unknown> | null {
  return raw !== null && typeof raw === "object" && !Array.isArray(raw) ? raw as Record<string, unknown> : null;
}
function invalid(): never { throw new Error("진동 특징 기록의 형식이 올바르지 않습니다."); }

export function parseAcquisitionTrend(raw: unknown, assetId: string, feature: string): AcquisitionTrend {
  const root = object(raw);
  if (!root || root.schema_version !== 1 || root.asset_id !== assetId || root.feature !== feature
    || typeof root.source_id !== "string" || typeof root.label !== "string" || !Array.isArray(root.points)
    || typeof root.analyzed !== "number" || typeof root.sampled !== "boolean"
    || (root.period_seconds !== null && (typeof root.period_seconds !== "number"
      || !Number.isFinite(root.period_seconds) || root.period_seconds <= 0))) invalid();
  let before = 0;
  const points = root.points.map((item: unknown) => {
    if (!Array.isArray(item) || item.length !== 2) invalid();
    const [ordinal, value] = item;
    if (typeof ordinal !== "number" || !Number.isSafeInteger(ordinal) || ordinal <= before
      || typeof value !== "number" || !Number.isFinite(value)) invalid();
    before = ordinal;
    return {ordinal, value};
  });
  return {assetId, sourceId: root.source_id, bindingId:typeof root.binding_id==="string"?root.binding_id:null, feature, label: root.label,
    unit: typeof root.unit === "string" && root.unit.trim() ? root.unit : null,
    periodSeconds: root.period_seconds as number | null, analyzed: root.analyzed, sampled: root.sampled, points};
}

export async function readAcquisitionTrend(assetId: string, feature: string, signal: AbortSignal): Promise<AcquisitionTrend> {
  const response = await fetch(scopedUrl("/api/v1/acquisition/trend?" + new URLSearchParams({asset_id: assetId, feature}),currentPlayback()),
    {signal, cache: "no-store", credentials: "same-origin"});
  if (!response.ok) {
    await response.body?.cancel().catch(() => {});
    throw new Error("진동 특징 기록을 불러오지 못했습니다.");
  }
  return parseAcquisitionTrend(await response.json() as unknown, assetId, feature);
}

/** 실측 진동 화면의 결론: 이 특징이 언제부터 어느 쪽으로 움직였는지와, 마지막 측정이 비교 기간 값과 견줘
 * 얼마인지. 비교 기간은 상태 요약과 같은 기록 처음 30%이고, 변화 구간은 요약이 찾은 이 특징의 변화다. */
export type TrendStatement = {headline: string; reference: number; latest: number;
  baseline: {from: number; to: number}; usual: {low: number; high: number} | null; window: {from: number; to: number} | null};
export function trendStatement(trend: AcquisitionTrend, change: {from: number; to: number; direction: "up" | "down";
  baseline: {from: number; to: number}; reference: number | null; usual: {low: number; high: number}} | null,
  baseline: {from: number; to: number} | null): TrendStatement | null {
  const last = trend.points.at(-1);
  const span = change?.baseline ?? baseline;
  if (!last || !span) return null;
  const inside = trend.points.filter(point => point.ordinal >= span.from && point.ordinal <= span.to).map(point => point.value).sort((a, b) => a - b);
  const middle = inside.length ? (inside.length % 2 ? inside[inside.length >> 1] : (inside[inside.length / 2 - 1] + inside[inside.length / 2]) / 2) : null;
  const reference = change?.reference ?? middle;
  if (reference === null) return null;
  const versus = versusStart(last.value, reference, trend.unit);
  const said = versus ? (versus.endsWith("높음") || versus.endsWith("낮음") ? versus.slice(0, -1) + "습니다"
    : versus.endsWith("같음") ? versus.slice(0, -1) + "습니다" : versus + "입니다") : null;
  const when = acquisitionAt(change?.from ?? last.ordinal, trend.periodSeconds);
  const headline = change && change.from > (span.to)
    ? subject(trend.label) + " " + when + "부터 " + rise(trend.label, change.direction === "up").replace(/습니다$/, "고")
      + ", 마지막 측정 " + topic(measure(last.value, trend.unit)) + " " + (said ?? "비교 기간 값과 같습니다")
    : topic(trend.label) + " 마지막 측정에서 " + (said ?? "비교 기간 값과 같습니다");
  return {headline: headline.replace(/\.?$/, "."), reference, latest: last.value, baseline: span,
    usual: change?.usual ?? null, window: change ? {from: change.from, to: change.to} : null};
}

export function vibrationTrendReadout(trend: AcquisitionTrend, selected: number | null,
  change: {from: number; to: number} | null): Record<string, string> | null {
  const {points, unit, periodSeconds, sampled} = trend;
  const first = points[0], last = points.at(-1);
  if (!first || !last) return null;

  const when = (ordinal: number) => acquisitionAt(ordinal, periodSeconds);
  const span = (from: number, to: number) => acquisitionSpan(from, to, periodSeconds);
  const reading = (point: typeof first) => measure(point.value, unit);
  const point = points.find(item => item.ordinal === selected);
  const detail: Record<string, string> = {
    "진동 신호": trend.label,
    "조회 범위": span(first.ordinal, last.ordinal),
    "처음과 마지막 값": reading(first) + " → " + reading(last),
  };

  if (sampled) detail["그래프에 표시한 값"] = "전체 측정 중 일부를 골라 표시";
  if (change && first.ordinal < change.from && change.to <= last.ordinal) {
    const before = points.filter(item => item.ordinal < change.from);
    const values = before.map(item => item.value);
    detail["변화 전 값의 범위"] = measure(Math.min(...values), unit) + " ~ " + measure(Math.max(...values), unit);
    const during = points.filter(item => item.ordinal >= change.from && item.ordinal <= change.to);
    if (during.length) {
      const middle = during[Math.floor(during.length / 2)];
      detail["조사 중인 변화 구간"] = span(change.from, change.to)
        + " · 구간 중간 " + when(middle.ordinal) + "에 " + reading(middle);
    }
  }

  let step: {from: typeof first; to: typeof first; size: number} | null = null;
  if (!sampled) {
    for (let i = 1; i < points.length; i++) {
      const from = points[i - 1], to = points[i];
      const size = Math.abs(to.value - from.value);
      if (to.ordinal === from.ordinal + 1 && size > (step?.size ?? 0)) step = {from, to, size};
    }
  }
  if (step) detail["연속한 측정에서 가장 큰 변화"] =
    span(step.from.ordinal, step.to.ordinal) + " · " + reading(step.from) + " → " + reading(step.to);
  if (point && point !== last) detail["그래프에서 선택한 점"] = when(point.ordinal) + " · " + reading(point);
  return detail;
}

export type TrendChart = {width: number; height: number; low: number; high: number; first: number; last: number;
  line: string; ticks: Tick[]; marks: {ordinal: number; value: number; x: number; y: number}[];
  /** 측정 번호와 값을 그래프 좌표로: 비교 범위·변화 구간을 같은 축에 겹쳐 그린다. */
  x: (ordinal: number) => number; y: (value: number) => number};
/** The stored values on the acquisition axis. */
export function trendChart(trend: AcquisitionTrend): TrendChart | null {
  const points = trend.points;
  if (points.length < 2) return null;
  const width = 800, height = 220, top = 8, bottom = 212;
  const values = points.map((point) => point.value);
  const low = Math.min(...values), high = Math.max(...values);
  const padding = low === high ? Math.max(Math.abs(low) * 0.05, 1) : (high - low) * 0.06;
  const lo = low - padding, hi = high + padding;
  const first = points[0].ordinal, last = points[points.length - 1].ordinal;
  const x = (at: number) => ((at - first) / Math.max(1, last - first)) * width;
  const y = (value: number) => bottom - ((value - lo) / (hi - lo)) * (bottom - top);
  return {width, height, low, high, first, last, ticks: yTicks(lo, hi, top, bottom), x, y,
    marks: points.map(point => ({...point, x: x(point.ordinal), y: y(point.value)})),
    line: points.map((point, i) => (i ? "L" : "M") + x(point.ordinal).toFixed(1) + " " + y(point.value).toFixed(1)).join(" ")};
}
