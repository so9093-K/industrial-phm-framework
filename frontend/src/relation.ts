import {currentPlayback, scopedUrl} from "./record-playback.ts";
/** Paired stored measurements from the authoritative history relation endpoint. */
import {assertObservationSnapshot} from "./observation-context.ts";
import {validatePeriods, type Periods} from "./comparison.ts";
import {subject, topic, withAnd} from "./change-story.ts";

export type PairedGroup = {
  id: string;
  period: "a" | "b";
  source: string;
  point: string | null;
  meaning: string; xMeaning?:string|null; yMeaning?:string|null;
  xUnit: string | null;
  yUnit: string | null;
  xUsable: number;
  yUsable: number;
  pairCount: number;
  pearson: number | null;
  spearman: number | null;
  sampled: boolean;
  points: {at: string; x: number; y: number}[];
  /** y over every pair whose x fell in one narrow range of the x span both periods share. */
  byX: XRange[];
};
export type XRange = {bin: number; low: number; high: number; pairs: number; median: number; q1: number; q3: number};
export type Relation = { asset: string; x: string; y: string; groups: PairedGroup[] };
export class RelationUnavailable extends Error {}
function rec(raw: unknown): Record<string,unknown> | null {
  return raw !== null && typeof raw === "object" && !Array.isArray(raw)
    ? raw as Record<string,unknown> : null;
}
function string(raw: unknown): string {
  if(typeof raw !== "string" || !raw) throw new Error("두 신호 관계의 식별자가 올바르지 않습니다.");
  return raw;
}
function nonnegative(raw: unknown): number {
  if(typeof raw !== "number" || !Number.isSafeInteger(raw) || raw < 0)
    throw new Error("신호 관계 결과의 건수가 올바르지 않습니다.");
  return raw;
}
function coefficient(raw: unknown): number | null {
  if (raw === null) return null;
  if (typeof raw !== "number" || !Number.isFinite(raw) || Math.abs(raw)>1.000001)
    throw new Error("두 측정의 관계 계수가 올바르지 않습니다.");
  return raw;
}
function time(raw: unknown): string {
  const value=string(raw);
  if(!/(?:Z|[+-]\d{2}:\d{2})$/i.test(value)||!Number.isFinite(Date.parse(value)))
    throw new Error("측정 짝의 시각이 올바르지 않습니다.");
  return value;
}
function finite(raw: unknown): number {
  if(typeof raw!=="number"||!Number.isFinite(raw))
    throw new Error("측정 짝의 값이 올바르지 않습니다.");
  return raw;
}
export function parseRelation(payload: unknown, asset: string, x: string, y: string): Relation {
  const data=rec(payload);
  if(!data || data.schema_version!==1 || data.asset_id!==asset || data.kind!=="history"
    || data.x!==x || data.y!==y || x===y
    || data.pairing!=="same-source-point-and-timestamp" || !Array.isArray(data.groups))
    throw new Error("받은 결과가 선택한 설비·신호와 맞지 않아 표시하지 않았습니다.");
  const seen=new Set<string>();
  const groups=data.groups.map((raw: unknown):PairedGroup=>{
    const group=rec(raw);
    if(!group||!["a","b"].includes(String(group.period))||!Array.isArray(group.points))
      throw new Error("관계 분석의 구간 또는 짝 데이터가 올바르지 않습니다.");
    const period=group.period as "a"|"b";
    const source=string(group.source_id);
    const point=group.measurement_point_id === null ? null : string(group.measurement_point_id);
    const meaning=string(group.meaning_id);
    const id=JSON.stringify([period,source,point,meaning]);
    if(seen.has(id)) throw new Error("동일 출처의 관계가 중복 반환됐습니다.");
    seen.add(id);
    const points=group.points.map((entry:unknown)=>{
      if(!Array.isArray(entry)||entry.length!==3)
        throw new Error("관측 짝의 구조가 올바르지 않습니다.");
      return {at:time(entry[0]),x:finite(entry[1]),y:finite(entry[2])};
    });
    const byX=(Array.isArray(group.by_x)?group.by_x:[]).map((entry:unknown):XRange=>{
      const range=rec(entry);
      if(!range)throw new Error("같은 범위 비교의 구조가 올바르지 않습니다.");
      const item={bin:nonnegative(range.bin),low:finite(range.x_low),high:finite(range.x_high),pairs:nonnegative(range.pair_count),
        median:finite(range.y_median),q1:finite(range.y_q1),q3:finite(range.y_q3)};
      if(item.low>item.high||item.q1>item.median||item.median>item.q3)throw new Error("같은 범위 비교의 값이 올바르지 않습니다.");
      return item;
    });
    const pairCount=nonnegative(group.pair_count);
    if(pairCount<points.length) throw new Error("측정 짝 수가 그래프 자료보다 적어 결과를 표시하지 않았습니다.");
    return {
      id,period,source,point,meaning,
      xMeaning:typeof group.x_interpretation_id === "string" ? group.x_interpretation_id : null,
      yMeaning:typeof group.y_interpretation_id === "string" ? group.y_interpretation_id : null,
      xUnit:typeof group.x_unit==="string"?group.x_unit:null,
      yUnit:typeof group.y_unit==="string"?group.y_unit:null,
      xUsable:nonnegative(group.x_usable_count),
      yUsable:nonnegative(group.y_usable_count),
      pairCount,pearson:coefficient(group.pearson),spearman:coefficient(group.spearman),
      sampled:group.sampled===true,points,byX,
    };
  });
  return {asset,x,y,groups};
}
export async function readRelation(asset:string,x:string,y:string,periods:Periods,signal:AbortSignal,snapshot:number|null=null):Promise<Relation>{
  if(x===y)throw new Error("서로 다른 두 신호를 선택해야 관계를 비교할 수 있습니다.");
  validatePeriods(periods);
  const params=new URLSearchParams({
    asset_id:asset,kind:"history",x,y,
    a_from:periods.a.from,a_to:periods.a.to,b_from:periods.b.from,b_to:periods.b.to,
  });
  if(snapshot!==null)params.set("snapshot",String(snapshot));
  const response=await fetch(scopedUrl("/api/v1/explore/relation?"+params,currentPlayback()),{signal,cache:"no-store",credentials:"same-origin"});
  if(response.status===404){
    const detail:unknown=await response.json().catch(()=>null);
    if(rec(detail)?.error==="nothing_to_explore")throw new RelationUnavailable("저장된 측정 짝이 없습니다.");
  }
  if (!response.ok) {
    await response.body?.cancel().catch(() => {});
    throw new Error("신호 관계 조회가 실패했습니다. 비교할 짝이 없다는 뜻이 아닙니다.");
  }
  const payload:unknown=await response.json();
  assertObservationSnapshot(payload,snapshot);
  return parseRelation(payload,asset,x,y);
}

/** 상관이 두 신호에서 무슨 뜻인지와 용어: 'R상전압이 높을수록 S상전압도 높음 (강한 양의 상관)'. */
export function strength(coefficient: number, x = "첫 값", y = "둘째 값"): string {
  const size = Math.abs(coefficient);
  if (size < 0.3) return withAnd(x) + " " + y + " 사이에 뚜렷한 관계 없음 (뚜렷한 상관 없음)";
  const term = (size >= 0.7 ? "강한 " : "") + (coefficient > 0 ? "양의 상관" : "음의 상관");
  return subject(x) + " 높을수록 " + (coefficient > 0 ? y + "도 높음" : topic(y) + " 낮음") + " (" + term + ")";
}

/** A range of x with enough pairs in both periods to compare y at the same x. */
export type SameX = {low: number; high: number; a: XRange; b: XRange};
const LEAST_PAIRS = 20;
export function sameXRanges(a: PairedGroup | null, b: PairedGroup | null): SameX[] {
  if (!a || !b) return [];
  return a.byX.flatMap(left => {
    const right = b.byX.find(item => item.bin === left.bin);
    return right && left.pairs >= LEAST_PAIRS && right.pairs >= LEAST_PAIRS
      ? [{low: Math.min(left.low, right.low), high: Math.max(left.high, right.high), a: left, b: right}] : [];
  });
}
/** Where B's median left A's middle 50% at the same x: how many of the compared ranges, and the one
 * with the most pairs on both sides to quote. */
export type MovedAtSameX = {shown: SameX; outside: number; total: number};
export function movedAtSameX(ranges: SameX[], within: {low: number; high: number | null} | null = null): MovedAtSameX | null {
  // 상태 요약이 한 운전 수준에서 찾은 변화라면, 결론도 그 수준의 범위에서 말해야 두 화면의 숫자가 같다.
  const inBand = (range: SameX) => !within || (range.high > within.low && (within.high === null || range.low < within.high));
  const considered = ranges.filter(inBand);
  const outside = considered.filter(range => range.b.median < range.a.q1 || range.b.median > range.a.q3);
  const support = (range: SameX) => Math.min(range.a.pairs, range.b.pairs);
  const shown = outside.reduce<SameX | null>((best, range) => !best || support(range) > support(best) ? range : best, null);
  return shown ? {shown, outside: outside.length, total: considered.length} : null;
}
