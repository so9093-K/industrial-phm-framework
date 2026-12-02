import {clockText} from "./date-format.ts";
import {scopeParams, type PlaybackScope} from "./record-playback.ts";
import {phaseSiblings} from "./history.ts";
/** What one asset's whole stored record held: where its signals left the first 30% of the record,
 * representative sustained, recent and large changes (GET /api/v1/explore/findings). The summary says these as observed facts: when,
 * for how long, which signal, against which range, and how far. It never names a cause. */
import {recordContext, recordParams, type RecordContext} from "./record-context.ts";
import {assetTabUrl} from "./routes.ts";
import {elapsedText} from "./time-axis.ts";
import {validatePeriods, type Periods} from "./comparison.ts";
import {periodParams, windowParams, zoomWindow} from "./signal-selection.ts";
import {object} from "./writes.ts";
import {overviewKind, parseOverview, type OverviewKind, type OverviewRow} from "./record-overview.ts";

export type FoundInterval = {
  trace?:{at:string;value:number;join?:boolean}[];
  /** 기록 전체의 표시용 계열과, 판단한 값이 기록 전체와 어떻게 다른지. */
  overview?: OverviewRow[]; overviewKind?: OverviewKind;
  reviewKey?: string; context?: RecordContext | null; bucketSeconds?: number | null;
  /** operation: 하루의 부하별 비율이 초기 날들의 범위를 벗어난 날들(값은 전류의 모든 수준 평균). */
  kind?: "departure" | "level-change" | "operation";
  /** The operating level the change was judged within, when the source's levels are known. */
  band?: number | null;
  start: string; end: string; channel: string; label: string; unit: string | null;
  direction: "up" | "down"; value: number;
  /** The range the departure was judged by: the first 30% median ± its spread times the threshold. */
  usual: {low: number; high: number};
  /** Other signals with a representative shift in this interval. */
  within: string[];
  baseline: {from: string; to: string} | null;
  /** 하루 안에 이어진 변화의 묶음(시기). 관제·조사 화면이 이 시기로 변화를 묶는다. */
  period?: {from: string; to: string} | null;
  reference: number | null; typical: number | null;
  referenceSpread?: number | null; effectDistance?: number | null;
  related: {context?: RecordContext|null; channel: string; label: string; unit: string | null; reference: number; current: number; state: "higher" | "lower" | "within"}[];
  /** How the equipment ran in the change and in its reference period: shares per band, stopped first. */
  operation?: {key: string; interval: number[] | null; baseline: number[] | null} | null;
};
/** How one source and point ran, read from its current: stopped below a floor, then each running
 * level, as found in the record's own current. */
export type Operation = {
  key: string; label: string; unit: string | null; context?: RecordContext | null;
  /** 부하를 나눈 신호(예: 전류평균)의 채널. 조사 화면이 같은 시간축에 그 추이를 그린다. */
  channel?: string | null;
  stoppedBelow: number;
  levels: {low: number; high: number | null; typical: number}[];
  /** 평소 멈추는 요일과 시각(기록의 여러 주에 걸쳐 같은 때 멈춘 시간). 정지가 늘 있던 일인지 읽게 한다. */
  usualStops?: {text: string; short: string} | null;
  /** The current's own first 30%, which the shares before and after are split at. */
  baseline: {from: string; to: string} | null;
  /** Share of time per band, stopped first: over the record, its first 30% and after it. */
  shares: {record: number[] | null; baseline: number[] | null; after: number[] | null};
  bucketSeconds: number;
  /** Observations per band in each time bucket that holds any. */
  timeline: {at: string; counts: number[]}[];
  /** Time buckets left out of the change judgment because the equipment was mostly stopped. */
  excluded: number;
};
/** Whether a signal was judged, and if not why; a signal not judged never reads as unchanged. */
export type SignalState = "scored" | "level-change" | "short-baseline" | "constant" | "cumulative" | "copied" | "no-values";
export type CheckedSignal = {
  preview?:{x:number;value:number;join:boolean}[];
  context?: RecordContext | null; channel: string; label: string; unit: string | null; state: SignalState;
  /** For a baseline held at one value: that value, and the range the record took afterwards. */
  held: number | null; later: {low: number; high: number} | null;
  /** For a running total its source declares: where the record began and ended. */
  first?: number | null; last?: number | null;
  /** For a signal that held another item's values for a while: that item and the period. */
  copied?: {origin: string; from: string; to: string} | null;
  latest?:{at:string;value:number}|null; range?:{low:number;high:number}|null;
};
export type RecordFindings = {
  assetId: string;
  baseline: {from: string; to: string} | null;
  record: {from: string; to: string} | null;
  /** Each value is a mean over this many seconds; null when nothing was read. */
  bucketSeconds: number | null;
  signals: CheckedSignal[]; judged: number; unchecked: number;
  intervals: FoundInterval[]; count: number;
  operation: Operation[];
  /** 설비 정보(제조사·연식·정격 용량·전압과 그것으로 어림한 정격 전류). 라벨이 없으면 null. */
  nameplate?: Nameplate | null;
};
export type Nameplate = {vendor: string | null; year: number | null; capacityKw: number | null; voltageV: number | null;
  ratedCurrentA: number | null; basis: string | null};

function invalid(): never { throw new Error("기록 특이사항의 형식이 올바르지 않습니다."); }
const finite = (raw: unknown): number => typeof raw === "number" && Number.isFinite(raw) ? raw : invalid();
const text = (raw: unknown): string => typeof raw === "string" && raw ? raw : invalid();
const instant = (raw: unknown): string => Number.isFinite(Date.parse(text(raw))) ? raw as string : invalid();

/** One representative interval, shared by the summary and first-screen overview. */
export function parseFindingInterval(item: unknown): FoundInterval {
  const row = object(item), usual = object(row?.usual);
  if (!row || !usual || (row.direction !== "up" && row.direction !== "down") || !Array.isArray(row.within)) invalid();
  if(row.trace_join!==undefined&&(!Array.isArray(row.trace_join)||!Array.isArray(row.trace)||row.trace_join.length!==row.trace.length||!row.trace_join.every(value=>typeof value==="boolean")))invalid();
  const joins=Array.isArray(row.trace_join)?row.trace_join:[];
  const low = finite(usual.low), high = finite(usual.high);
  if (low > high) invalid();
  return {overview: parseOverview(row.overview), overviewKind: overviewKind(row.overview_kind),
    trace:Array.isArray(row.trace)?row.trace.map((v:unknown,i:number)=>{if(!Array.isArray(v)||v.length!==2)invalid();return {at:instant(v[0]),value:finite(v[1]),join:joins[i] as boolean|undefined};}):[],reviewKey: typeof row.review_key === "string" ? row.review_key : undefined, context: recordContext(row), kind: row.kind === "level-change" || row.kind === "operation" ? row.kind : "departure",
    bucketSeconds: typeof row.bucket_seconds === "number" ? finite(row.bucket_seconds) : null, start: instant(row.start), end: instant(row.end), channel: text(row.channel), label: text(row.label),
    unit: typeof row.unit === "string" && row.unit.trim() ? row.unit : null, direction: row.direction,
    value: finite(row.value), usual: {low, high}, within: row.within.map(text),
    baseline: row.baseline == null ? null : period(row.baseline),
    period: row.period == null ? null : period(row.period),
    reference: row.reference_value === undefined || row.reference_value === null ? null : finite(row.reference_value),
    referenceSpread: row.reference_spread == null ? null : finite(row.reference_spread),
    effectDistance: row.change_distance == null ? null : finite(row.change_distance),
    typical: row.typical_value === undefined || row.typical_value === null ? null : finite(row.typical_value),
    operation: parseShift(row.operation),
    band: typeof row.band === "number" && Number.isInteger(row.band) && row.band > 0 ? row.band : null,
    related: (Array.isArray(row.related) ? row.related : []).map((entry: unknown) => {
      const other = object(entry);
      if (!other || !["higher", "lower", "within"].includes(String(other.state))) invalid();
      return {context:recordContext(other), channel: text(other.channel), label: text(other.label), unit: typeof other.unit === "string" ? other.unit : null,
        reference: finite(other.reference), current: finite(other.current), state: other.state as "higher" | "lower" | "within"};
    })};
}

export function parseRecordFindings(raw: unknown, assetId: string): RecordFindings {
  const root = object(raw);
  if (!root || root.schema_version !== 1 || root.asset_id !== assetId
    || root.meaning !== "departures-from-the-first-30-percent-not-fault-diagnosis"
    || !Array.isArray(root.intervals) || !Array.isArray(root.signals)) invalid();
  const range = (value: unknown) => {
    if (value === null) return null;
    const row = object(value);
    return row ? {from: instant(row.from), to: instant(row.to)} : invalid();
  };
  const intervals = root.intervals.map(parseFindingInterval);
  const states: readonly SignalState[] = ["scored", "level-change", "short-baseline", "constant", "cumulative", "copied", "no-values"];
  const signals = root.signals.map((item: unknown): CheckedSignal => {
    const row = object(item);
    if (!row || !states.includes(row.state as SignalState)) invalid();
    const later = row.later === undefined || row.later === null ? null : object(row.later);
    if (row.later !== undefined && row.later !== null && !later) invalid();
    const latest=object(row.latest),extent=object(row.range),copy=object(row.copied);
    if (row.state === "copied" && !copy) invalid();
    return {preview:Array.isArray(row.preview)?row.preview.map((entry:unknown)=>{if(!Array.isArray(entry)||entry.length!==3||typeof entry[2]!=="boolean")invalid();return {x:Date.parse(instant(entry[0])),value:finite(entry[1]),join:entry[2]};}):[],latest:latest?{at:instant(latest.at),value:finite(latest.value)}:null,
      range:extent?{low:finite(extent.low),high:finite(extent.high)}:null,
      context: recordContext(row), channel: text(row.channel), label: text(row.label),
      unit: typeof row.unit === "string" && row.unit.trim() ? row.unit : null, state: row.state as SignalState,
      held: row.held === undefined || row.held === null ? null : finite(row.held),
      first: row.first === undefined || row.first === null ? null : finite(row.first),
      last: row.last === undefined || row.last === null ? null : finite(row.last),
      later: later ? {low: finite(later.low), high: finite(later.high)} : null,
      copied: copy ? {origin: text(copy.origin), from: instant(copy.from), to: instant(copy.to)} : null};
  });
  const judged = finite(root.judged);
  if (judged !== signals.filter((row) => (row.state === "scored" || row.state === "level-change" || row.state === "constant")).length) invalid();
  if (intervals.length && !judged) invalid();
  const count = finite(root.interval_count);
  if (count < intervals.length) invalid();
  const operation = (Array.isArray(root.operation) ? root.operation : []).map(parseOperation);
  for (const item of intervals) {
    const own = operation.find(entry => entry.key === item.operation?.key);
    if (item.operation && (!own || [item.operation.interval, item.operation.baseline].some(shares => shares && shares.length !== own.levels.length + 1))) invalid();
    if (item.band != null && (!own || item.band > own.levels.length)) invalid();
  }
  return {assetId, baseline: range(root.baseline), record: range(root.record ?? null),
    bucketSeconds: root.bucket_seconds === null ? null : finite(root.bucket_seconds),
    signals, judged, unchecked: finite(root.unchecked), intervals, count, operation, nameplate: parseNameplate(root.nameplate)};
}

export function parseNameplate(raw: unknown): Nameplate | null {
  if (raw === null || raw === undefined) return null;
  const row = object(raw);
  if (!row) invalid();
  const number = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
  const words = (value: unknown) => typeof value === "string" && value.trim() ? value.trim() : null;
  return {vendor: words(row.vendor), year: number(row.year), capacityKw: number(row.capacity_kw), voltageV: number(row.voltage_v),
    ratedCurrentA: number(row.rated_current_a), basis: words(row.rated_current_basis)};
}
/** 설비 정보 한 줄: "잉가솔랜드 · 2017년 · 정격 152 kW · 380 V". */
export function nameplateText(plate: Nameplate): string {
  return [plate.vendor, plate.year ? plate.year + "년" : null,
    plate.capacityKw ? "정격 " + plate.capacityKw.toLocaleString("ko-KR") + " kW" : null,
    plate.voltageV ? plate.voltageV.toLocaleString("ko-KR") + " V" : null].filter(Boolean).join(" · ");
}
/** 전류 그래프에 긋는 정격 전류선. 값이 정격의 절반에도 못 미치면 긋지 않는다: 먼 선은 그래프를 납작하게
 * 만들고, 그때는 '정격의 몇 %'라는 말로 충분하다. */
export function ratedLine(plate: Nameplate | null | undefined, unit: string | null, values: number[]): {value: number; label: string} | null {
  if (!plate?.ratedCurrentA || unit !== "A" || !values.length) return null;
  return Math.max(...values) >= plate.ratedCurrentA / 2 ? {value: plate.ratedCurrentA, label: "정격 전류 약 " + plate.ratedCurrentA + " A"} : null;
}

const period = (raw: unknown) => {
  const row = object(raw);
  return row ? {from: instant(row.from), to: instant(row.to)} : invalid();
};
const shareList = (raw: unknown): number[] | null => {
  if (raw === null || raw === undefined) return null;
  if (!Array.isArray(raw) || !raw.length) invalid();
  const shares = raw.map(finite);
  return shares.every(share => share >= 0 && share <= 1) ? shares : invalid();
};

function parseShift(raw: unknown): FoundInterval["operation"] {
  if (raw === null || raw === undefined) return null;
  const row = object(raw);
  return row ? {key: text(row.key), interval: shareList(row.interval), baseline: shareList(row.baseline)} : invalid();
}

export function parseOperation(raw: unknown): Operation {
  const row = object(raw), shares = object(row?.shares);
  if (!row || !shares || !Array.isArray(row.levels) || !Array.isArray(row.timeline)) invalid();
  const levels = row.levels.map((entry: unknown) => {
    const level = object(entry);
    if (!level) invalid();
    return {low: finite(level.low), high: level.high === null ? null : finite(level.high), typical: finite(level.typical)};
  });
  const bands = levels.length + 1;
  const timeline = row.timeline.map((entry: unknown) => {
    if (!Array.isArray(entry) || entry.length !== 2 || !Array.isArray(entry[1]) || entry[1].length !== bands) invalid();
    return {at: instant(entry[0]), counts: (entry[1] as unknown[]).map(finite)};
  });
  const read = {record: shareList(shares.record), baseline: shareList(shares.baseline), after: shareList(shares.after)};
  if (Object.values(read).some(list => list && list.length !== bands)) invalid();
  return {key: text(row.key), label: text(row.label), unit: typeof row.unit === "string" && row.unit.trim() ? row.unit : null,
    context: recordContext(row.context ?? null), channel: typeof object(row.context)?.channel === "string" ? String(object(row.context)!.channel) : null,
    stoppedBelow: finite(row.stopped_below), levels, shares: read, usualStops: parseUsualStops(row.usual_stops),
    baseline: row.baseline === null || row.baseline === undefined ? null : period(row.baseline),
    bucketSeconds: finite(row.bucket_seconds), timeline, excluded: finite(row.excluded)};
}

function parseUsualStops(raw: unknown): Operation["usualStops"] {
  if (raw === null || raw === undefined) return null;
  const row = object(raw);
  if (!row) invalid();
  return {text: text(row.text), short: text(row.short)};
}
/** 부하 범례의 이름. 정지에는 평소 멈추는 때를 붙인다: 그래프의 0 A가 늘 있던 정지인지 바로 읽힌다. */
export function legendName(operation: LevelNames & Pick<Operation, "usualStops">, band: number): string {
  return band === 0 && operation.usualStops ? "정지 · " + operation.usualStops.short : bandName(operation, band);
}

const about = (number: number) => number.toLocaleString("ko-KR", {maximumSignificantDigits: 2});
/** What it takes to name an operating band: the stop floor and each running level. */
export type LevelNames = Pick<Operation, "levels" | "unit" | "stoppedBelow">;
/** A band as people say it: "정지", or a running level by the current it usually drew. */
export function bandName(operation: LevelNames, band: number): string {
  if (band === 0) return "정지";
  return "약 " + about(operation.levels[band - 1].typical) + (operation.unit ? " " + operation.unit : "") + " 운전";
}
/** The current a band covers. */
export function bandRange(operation: LevelNames, band: number): string {
  const unit = operation.unit ? " " + operation.unit : "";
  if (band === 0) return about(operation.stoppedBelow) + unit + " 미만";
  const level = operation.levels[band - 1];
  return level.high === null ? about(level.low) + unit + " 이상" : about(level.low) + "~" + about(level.high) + unit;
}
/** 부하의 색: 정지는 회색, 운전은 한 색의 옅음(낮은 전류)~짙음(높은 전류). */
export function levelColors(levels: number): string[] {
  const ramp = ["#b3dbe5", "#7cbccd", "#4a9bb3", "#1f7690", "#0b5068"];
  return ["#c3ccd2", ...Array.from({length: levels}, (_, index) =>
    ramp[levels === 1 ? 2 : Math.round(index * (ramp.length - 1) / (levels - 1))] ?? ramp[ramp.length - 1])];
}
/** 한 시각이 든 시간 칸의 부하별 비율(그 칸에 측정이 없으면 null). */
export function sharesAt(operation: Pick<Operation, "timeline" | "bucketSeconds">, at: number): number[] | null {
  const width = operation.bucketSeconds * 1000;
  const bucket = operation.timeline.find(row => { const start = Date.parse(row.at); return start <= at && at < start + width; });
  const total = bucket ? bucket.counts.reduce((a, b) => a + b, 0) : 0;
  return bucket && total ? bucket.counts.map(count => count / total) : null;
}
/** Shares as a percentage people read; a band held for under half a percent reads as 0%. */
export const percent = (share: number) => Math.round(share * 100) + "%";
/** How the equipment mostly ran in a change, beside the share the same state had in the first 30%. */
export function shiftText(operation: Operation, shift: NonNullable<FoundInterval["operation"]>): string {
  if (!shift.interval) return "";
  const band = shift.interval.indexOf(Math.max(...shift.interval));
  return "이 구간은 " + bandName(operation, band) + " " + percent(shift.interval[band])
    + (shift.baseline ? " · 처음 30%에는 " + percent(shift.baseline[band]) : "");
}
/** 부하별 비율이 초기에서 변화 구간으로 움직인 양, 많이 움직인 수준부터. */
export function shareChanges(operation: LevelNames, shift: Pick<NonNullable<FoundInterval["operation"]>, "interval" | "baseline">): {name: string; before: number; after: number}[] {
  const before = shift.baseline, after = shift.interval;
  if (!before || !after || before.length !== after.length) return [];
  return after.map((share, band) => ({name: bandName(operation, band), before: before[band], after: share}))
    .filter(row => Math.round(row.before * 100) !== Math.round(row.after * 100))
    .sort((a, b) => Math.abs(b.after - b.before) - Math.abs(a.after - a.before));
}
/** The bands a period spent time in, most first, as "약 62 A 운전 73% · 정지 5%". */
export function sharesText(operation: Operation, shares: number[] | null): string {
  if (!shares) return "";
  // 한 수준뿐이면 비율을 붙이지 않는다('약 62 A 운전 100%' → '약 62 A 운전').
  const only = shares.findIndex(share => share >= 0.995);
  if (only >= 0) return bandName(operation, only);
  return shares.map((share, band) => ({share, band})).filter(row => row.share >= 0.005)
    .sort((a, b) => b.share - a.share).map(row => bandName(operation, row.band) + " " + percent(row.share)).join(" · ");
}

export async function readRecordFindings(assetId: string, signal: AbortSignal, scope: PlaybackScope | null = null): Promise<RecordFindings> {
  const response = await fetch("/api/v1/explore/findings?" + new URLSearchParams({asset_id: assetId, ...scopeParams(scope)}),
    {signal, cache: "no-store", credentials: "same-origin"});
  if (!response.ok) {
    await response.body?.cancel().catch(() => {});
    throw new Error("기록의 특이사항을 읽지 못했습니다.");
  }
  return parseRecordFindings(await response.json() as unknown, assetId);
}

const clock = (iso: string) => clockText(iso);
const value = (number: number, unit: string | null) =>
  number.toLocaleString("ko-KR", {maximumSignificantDigits: 3}) + (unit ? " " + unit : "");

export const changeValue = value;

/** When, for how long, and what was observed; a value is a bucket mean, so it says so. */
export function findingText(item: FoundInterval, bucketSeconds: number | null): {when: string; what: string} {
  bucketSeconds = item.bucketSeconds ?? bucketSeconds;
  const seconds = (Date.parse(item.end) - Date.parse(item.start)) / 1000;
  const down = item.direction === "down";
  const mean = bucketSeconds ? elapsedText(bucketSeconds) + " 평균으로 " : "";
  return {
    when: clock(item.start) + " ~ " + clock(item.end) + (seconds >= 60 ? " (약 " + elapsedText(seconds) + ")" : ""),
    what: item.reference !== null && item.typical !== null
      ? (item.kind === "level-change" ? "일정하던 값의 변화 · " : "대표값 ") + value(item.reference, null) + " → " + value(item.typical, item.unit)
      : item.label + " · 비교 범위(" + value(item.usual.low, null) + "~" + value(item.usual.high, item.unit)
      + ")보다 " + (down ? "낮았습니다" : "높았습니다") + " · " + mean + "가장 " + (down ? "낮을" : "높을") + " 때 "
      + value(item.value, item.unit),
  };
}

/** The first 30% a change was judged against as A, and the change itself as B; null when either
 * is longer than one comparison may be. */
export function departurePeriods(item: FoundInterval, baseline: RecordFindings["baseline"], bucketSeconds: number | null): Periods | null {
  baseline = item.baseline ?? baseline;
  if (!baseline) return null;
  const span = changeSpan(item, bucketSeconds);
  const periods = {a: {from: baseline.from, to: baseline.to},
    b: {from: new Date(span.from).toISOString(), to: new Date(span.to).toISOString()}};
  try { validatePeriods(periods); } catch { return null; }
  return periods;
}
/** A change's start and end, at least one aggregation interval long. */
function changeSpan(item: FoundInterval, bucketSeconds: number | null): {from: number; to: number} {
  bucketSeconds = item.bucketSeconds ?? bucketSeconds;
  const from = Date.parse(item.start);
  return {from, to: Math.max(Date.parse(item.end), from + Math.max((bucketSeconds ?? 0) * 1000, 1000))};
}

/** Both the main action and AI suggestions open the actual related signals of this record. */
export function relatedSignalHref(href:string,item:FoundInterval,signals:Pick<CheckedSignal,"channel"|"unit"|"context">[]):string {
  if(!item.context)return href;
  const own=signals.filter(row=>row.context?.sourceId===item.context!.sourceId&&row.context?.pointId===item.context!.pointId);
  const candidates=item.unit==="V"||item.unit==="A"
    ? [...phaseSiblings(own.map(row=>row.channel),item.channel),...own.filter(row=>row.unit==="A").map(row=>row.channel)]
    : item.related.map(row=>row.channel);
  const companions=[...new Set(candidates)].filter(id=>id!==item.channel&&own.some(row=>row.channel===id)).slice(0,5);
  const url=new URL(href,"http://local");
  if(companions.length)url.searchParams.set("monitor_with",companions.join(","));
  return url.pathname+url.search+url.hash;
}

/** The interval in the signal graph, and compared with the first 30% it was judged against. */
export function findingLinks(assetId: string, item: FoundInterval, baseline: RecordFindings["baseline"],
  bucketSeconds: number | null, record: RecordFindings["record"] = null): {signal: string | null; compare: string | null; previous: string | null; relation: {href: string; label: string} | null; outlook: string} {
  // A change found within one operating level is compared within the same level.
  const within = item.band != null ? {compare_level: String(item.band)} : {};
  const link = (href: string, params: Record<string, string>) => {
    const url = new URL(href, "http://local");
    const compared = "compare_a" in params ? within : {};
    for (const [key, entry] of Object.entries({...recordParams(item.context), ...params, ...compared})) url.searchParams.set(key, entry);
    return url.pathname + url.search;
  };
  record = item.context?.record ?? record;
  const span = changeSpan(item, bucketSeconds);
  const inspection = {...span, to: Math.min(span.to, span.from + 31 * 86400000)};
  const window = zoomWindow(inspection);
  const signal = window ? link(assetTabUrl(assetId, "signals", null, null, item.channel), windowParams(window, inspection)) : null;
  let compare: string | null = null;
  let previous: string | null = null;
  const prior = {from: inspection.from - (inspection.to - inspection.from), to: inspection.from};
  if (record && prior.from >= Date.parse(record.from)) {
    const periods = {a: {from: new Date(prior.from).toISOString(), to: new Date(prior.to).toISOString()},
      b: {from: new Date(inspection.from).toISOString(), to: new Date(inspection.to).toISOString()}};
    previous = link(assetTabUrl(assetId, "change", "compare", "history", item.channel), periodParams(periods, "previous"));
  }
  const departure = departurePeriods(item, baseline, bucketSeconds);
  if (departure) compare = link(assetTabUrl(assetId, "change", "compare", "history", item.channel), periodParams(departure, "summary"));
  const other = relationCompanion(item, item.related) ?? item.related.find(row => row.state !== "within") ?? item.related[0];
  const compared = previous ?? compare;
  let relation: {href: string; label: string} | null = null;
  if (other && compared) {
    const url = new URL(compared, "http://local");
    url.searchParams.set("method", "relation");
    // Relation compares complete periods; it does not apply the period view's level filter.
    url.searchParams.delete("compare_level");
    url.searchParams.set("relation_x", item.channel);
    url.searchParams.set("relation_y", other.channel);
    relation = {href: url.pathname + url.search, label: item.label + "–" + other.label + " 관계 보기" + (item.band != null ? " (모든 운전 상태)" : "")};
  }
  return {signal, compare, previous, relation, outlook: link(assetTabUrl(assetId, "outlook", null, "history", item.channel), {})};
}

/** 전류 변화와 함께 볼 신호: 같은 상의 유효전력, 없으면 같은 상의 전압, 없으면 전류가 아닌 신호.
 * 다른 상 전류나 평균 전류는 같은 전류라 함께 오르는 것이 당연해 관계가 아무것도 말하지 않는다. */
export function relationCompanion<T extends {channel: string; unit: string | null}>(item: {channel: string; unit: string | null}, rows: T[]): T | undefined {
  if (item.unit !== "A") return undefined;
  const phase = (channel: string) => /^([RST])상/u.exec(channel)?.[1] ?? null;
  const own = phase(item.channel);
  const same = (row: T) => own !== null && phase(row.channel) === own;
  return rows.find(row => same(row) && /유효전력/u.test(row.channel)) ?? rows.find(row => same(row) && /전압/u.test(row.channel))
    ?? rows.find(row => row.unit !== "A" && row.channel !== item.channel);
}

const WHY: Record<Exclude<SignalState, "scored" | "level-change">, string> = {
  "short-baseline": "비교 기간의 값이 너무 적어 비교 범위를 정하지 못함",
  constant: "비교 기간과 이후 기록에서 같은 값이 유지됨",
  cumulative: "누적값이라 기록 처음 대비 변화로 판단하지 않음",
  copied: "일부 기간에 다른 항목의 값이 기록되어 변화로 판단하지 않음",
  "no-values": "저장된 값이 없음",
};
/** Why a signal was not judged, with what a held baseline and the record afterwards showed. */
export function unjudgedText(signal: CheckedSignal): string {
  if (signal.state === "scored" || signal.state === "level-change") return signal.label;
  const held = signal.state === "constant" && signal.held !== null
    ? " · 처음 30%는 " + value(signal.held, signal.unit) + (signal.later
      ? ", 그 뒤 " + value(signal.later.low, null) + "~" + value(signal.later.high, signal.unit) : "")
    : signal.state === "cumulative" && signal.first != null && signal.last != null
      ? " · " + value(signal.first, null) + " → " + value(signal.last, signal.unit) : "";
  return signal.label + "(" + WHY[signal.state] + held + ")";
}

/** Signals that held another item's values, grouped by the period so one recording change reads once. */
export function copiedGroups(signals: CheckedSignal[]): {from: string; to: string; items: {label: string; origin: string}[]}[] {
  const groups = new Map<string, {from: string; to: string; items: {label: string; origin: string}[]}>();
  for (const signal of signals) {
    if (signal.state !== "copied" || !signal.copied) continue;
    const key = signal.copied.from + "|" + signal.copied.to;
    const group = groups.get(key) ?? {from: signal.copied.from, to: signal.copied.to, items: []};
    group.items.push({label: signal.label, origin: signal.copied.origin});
    groups.set(key, group);
  }
  return [...groups.values()].sort((a, b) => Date.parse(a.from) - Date.parse(b.from));
}


/** Keep nearby measured context around a change, without pulling a distant record across a gap. */
export function focusChange(finding: FoundInterval): FoundInterval {
  const start=Date.parse(finding.start), end=Date.parse(finding.end);
  const margin=Math.max((end-start)*.2,(finding.bucketSeconds??0)*3000);
  const trace=finding.trace?.filter(row=>Date.parse(row.at)>=start-margin&&Date.parse(row.at)<=end+margin);
  return trace?.length ? {...finding,trace} : finding;
}
