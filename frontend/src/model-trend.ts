import {clockText} from "./date-format.ts";
import type {ChangeRef} from "./analysis-chat.ts";
/** A model's stored scores over its whole input order, its threshold-exceedance intervals and
 * the raw input of one measurement. Nothing is rescored; a skipped step stays a gap. */
import {isUnjudged,type ModelBinding,type StepPointer} from "./model-evidence.ts";
import {object} from "./writes.ts";
import {sinceStart} from "./time-axis.ts";
import {withAnd} from "./change-story.ts";

export type TrendPoint={pointer:StepPointer;score:number|null;threshold:number|null;exceeds:boolean|null;eventStart:string|null;eventEnd?:string|null;
  /** The model's per-feature parts of this score, when it gives them, and the input features. */
  contributions?:unknown;features?:Record<string,unknown>|null};
export type Interval={start:number;end:number;steps:number;peak:number|null;open:boolean};
export type ScoreTrend={points:TrendPoint[];intervals:Interval[];truncated:boolean};

/** Include complete model inputs in the change, with no time inferred from their index. */
export function changeScores(points: TrendPoint[], change: ChangeRef): TrendPoint[] {
  if (change.kind === "vibration") return points.filter(({pointer}) => pointer.position >= change.from && pointer.position <= change.to);
  const start = Date.parse(change.start), end = Date.parse(change.end);
  return points.filter(point => {
    const from = Date.parse(point.eventStart ?? ""), to = Date.parse(point.eventEnd ?? "");
    return from >= start && from < end && to >= from && to <= end;
  });
}

/** 판정한 점수의 중앙값(없으면 null). */
export function scoreMedian(points: readonly TrendPoint[]): number | null {
  const values = points.flatMap(point => point.score === null ? [] : [point.score]).sort((a, b) => a - b);
  if (!values.length) return null;
  const mid = Math.floor(values.length / 2);
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
}

/** 기록 처음 30%(다른 화면의 '비교 기간')에 든 점수. 변화 구간에 든 점수는 빼서, 같은 모델이
 * 평소에 매기던 수준과 변화 구간의 점수를 견줄 수 있게 한다. */
function initialPoints(points: readonly TrendPoint[], change: readonly TrendPoint[]): TrendPoint[] {
  const scored = points.filter(point => point.score !== null);
  if (scored.length < 2) return [];
  const first = scored[0].pointer.position, last = scored.at(-1)!.pointer.position;
  const start = change.length ? Math.min(...change.map(point => point.pointer.position)) : Infinity;
  return scored.filter(point => point.pointer.position <= first + (last - first) * 0.3 && point.pointer.position < start);
}

/** 변화 구간에서 모델이 어떻게 반응했는지. 이상 점수 화면의 제목과 AI에 넘기는 결과가 이 하나를 읽는다. */
export type ModelResponse = {
  /** 판정한 변화 구간 측정. */
  judged: TrendPoint[];
  /** 비교 기간 점수의 중앙값과 범위. 비교 기간 점수가 없으면 null. */
  usual: {median: number; low: number; high: number} | null;
  /** 비교 기간 범위의 최고값보다 점수가 높았던 측정 수. */
  above: number;
  /** 모델 기준선을 넘은 측정. */
  crossed: TrendPoint[];
  /** 변화 구간 점수의 중앙값. */
  level: number | null;
};

export function modelResponse(points: readonly TrendPoint[], change: readonly TrendPoint[]): ModelResponse {
  const judged = change.filter(point => point.score !== null && point.exceeds !== null);
  const before = initialPoints(points, change), values = before.map(point => point.score as number);
  const usual = values.length ? {median: scoreMedian(before)!, low: Math.min(...values), high: Math.max(...values)} : null;
  return {judged, usual, above: usual ? judged.filter(point => (point.score as number) > usual.high).length : 0,
    crossed: judged.filter(point => point.exceeds), level: scoreMedian(judged)};
}

/** 모델 반응 한 문장: 비교 기간 범위와 견준 현상, 이어 모델 기준선을 넘은 때.
 * 기준선을 넘은 때만 말하면 '마지막에야 알아챘다'로 읽혔다. 점수는 변화 구간 내내 높았다.
 * at은 측정을 화면의 시각 이름으로 바꾸고, unit은 측정(회)·시간 구간(개)을 센다. */
export function modelResponseText(response: ModelResponse, at: (point: TrendPoint) => string, unit: "회" | "개"): string {
  const {judged, usual, above, crossed} = response, count = judged.length;
  const lead = usual === null ? null
    : above === count ? `변화 구간 ${count}${unit} 모두 이상 점수가 비교 기간 범위보다 높았`
    : above ? `변화 구간 ${count}${unit} 중 ${above}${unit}는 이상 점수가 비교 기간 범위보다 높았`
    : "변화 구간의 이상 점수는 비교 기간 범위 안에 있었";
  const when = crossed.length === 1 ? at(crossed[0]) + "에는"
    : crossed.length === 2 ? withAnd(at(crossed[0])) + " " + at(crossed[1]) + "에는"
    : crossed.length ? at(crossed[0]) + "부터 " + crossed.length + unit : null;
  if (lead === null) return when ? `${when} 이상 점수가 모델 기준선을 넘었습니다.` : "변화 구간의 이상 점수는 모델 기준선을 넘지 않았습니다.";
  return lead + "고, " + (when ? `${when} 모델 기준선을 넘었습니다.` : "모델 기준선은 넘지 않았습니다.");
}

/** Reduce dense drawing without averaging away a peak or joining across skipped input.
 * Each horizontal bin retains its first, last, minimum and maximum actual measurement. */
export function drawTrend(points: TrendPoint[], bins: number): TrendPoint[] {
  if (points.length <= bins * 4 || bins < 1) return points;
  const first = points[0].pointer.position, span = Math.max(1, points.at(-1)!.pointer.position-first);
  const drawn: TrendPoint[] = [];
  let group: TrendPoint[] = [], held = -1;
  const flush = () => {
    if (!group.length) return;
    const low = group.reduce((a,b)=>a.score! <= b.score! ? a : b);
    const high = group.reduce((a,b)=>a.score! >= b.score! ? a : b);
    const kept = new Map([group[0],low,high,group.at(-1)!].map(point=>[point.pointer.position,point]));
    drawn.push(...[...kept.values()].sort((a,b)=>a.pointer.position-b.pointer.position));
    group=[];
  };
  for (const point of points) {
    if (point.score === null) { flush(); drawn.push(point); held=-1; continue; }
    const bin = Math.min(bins-1,Math.floor((point.pointer.position-first)/span*bins));
    if (bin !== held) flush();
    group.push(point); held=bin;
  }
  flush();
  return drawn;
}

/** How much of each horizontal bin was over the model's threshold, for a strip under the chart:
 * a dense record that crosses back and forth reads as a share per stretch, not as a band of
 * colour over the whole plot. Bins without a judged score are left out. */
export function exceedanceLane(points: TrendPoint[], bins: number): {start: number; end: number; judged: number; over: number}[] {
  const judged = points.filter(point => point.score !== null && point.exceeds !== null);
  if (!judged.length || bins < 1) return [];
  const first = points[0].pointer.position, span = Math.max(1, points.at(-1)!.pointer.position - first);
  const lane = new Map<number, {start: number; end: number; judged: number; over: number}>();
  for (const point of judged) {
    const bin = Math.min(bins - 1, Math.floor((point.pointer.position - first) / span * bins));
    const row = lane.get(bin) ?? {start: point.pointer.position, end: point.pointer.position, judged: 0, over: 0};
    row.end = point.pointer.position; row.judged++; if (point.exceeds) row.over++;
    lane.set(bin, row);
  }
  return [...lane.values()];
}

/** Representative runs on this model's own scale. Keep the full chronology available
 * separately rather than making a person scan every run before inspecting a result. */
export function priorityIntervals(intervals: Interval[]): {label: string; interval: Interval}[] {
  if (!intervals.length) return [];
  const chosen: {label: string; interval: Interval}[] = [];
  const pick = (label: string, sorted: Interval[]) => {
    const interval = sorted[0];
    if (interval && !chosen.some(row => row.interval.start === interval.start && row.interval.end === interval.end))
      chosen.push({label, interval});
  };
  pick("가장 최근 구간", [...intervals].sort((a,b) => b.end - a.end));
  pick("가장 길게 이어진 구간", [...intervals].sort((a,b) => (b.end-b.start)-(a.end-a.start) || b.steps-a.steps));
  pick("점수가 가장 높았던 구간", [...intervals].filter(row=>row.peak!==null).sort((a,b)=>(b.peak! - a.peak!)));
  return chosen;
}
export type ThresholdExceedance = TrendPoint & {score: number; threshold: number; exceeds: true};

/** What a person reads first about a model's crossings. A run still going on comes first, then
 * a latest crossing that is not part of a run, then "below now" after earlier crossings. Earlier
 * runs and one-off crossings are counted, and the first crossing is kept for reference, so a
 * one-off crossing never reads like a sustained change. */
export type ExceedanceStory = {
  state: "ongoing" | "latest" | "below" | "none";
  /** The measurement the headline names, and where the graph's dotted line goes. */
  anchor: ThresholdExceedance | null;
  ongoing: Interval | null;
  /** Whether the latest analyzed measurement is over the threshold; a run stays open for the
   * model's allowed gap, so it can still be open while the latest one is below. */
  lastExceeds: boolean | null;
  /** Before the anchor: runs that ended, measurements over the threshold outside any run, and every
   * measurement over the threshold, counted one by one. */
  earlierRuns: number; earlierSingles: number; earlierCount: number;
  first: ThresholdExceedance | null;
};
export function exceedanceStory(trend: ScoreTrend): ExceedanceStory {
  const over = trend.points.filter((point): point is ThresholdExceedance =>
    point.score !== null && point.threshold !== null && point.threshold > 0 && point.exceeds === true);
  const at = (position: number) => over.find((point) => point.pointer.position === position) ?? null;
  const inRun = (position: number) => trend.intervals.some((run) => run.start <= position && position <= run.end);
  const ongoing = trend.intervals.find((run) => run.open) ?? null;
  const last = trend.points.filter((point) => point.score !== null).at(-1);
  const state = ongoing ? "ongoing" : last && last.exceeds === true ? "latest" : over.length ? "below" : "none";
  const anchor = state === "ongoing" ? at(ongoing!.start) : state === "latest" ? at(last!.pointer.position)
    : over.at(-1) ?? null;
  const before = anchor?.pointer.position ?? Infinity;
  return {state, anchor, ongoing, lastExceeds: last?.exceeds ?? null,
    earlierRuns: trend.intervals.filter((run) => !run.open && run.end < before).length,
    earlierSingles: over.filter((point) => point.pointer.position < before && !inRun(point.pointer.position)).length,
    earlierCount: over.filter((point) => point.pointer.position < before).length,
    first: over[0] ?? null};
}
/** The headline and the line under it for a story, in the words of the screen. Only what was
 * observed is said: where the measurements over the threshold are, how many, and how the latest
 * analyzed one stands. The model's run rule tolerates measurements below the threshold inside a run,
 * so a run is never called "continuous", and a lone crossing is never called "not continuous". */
export function exceedanceText(story: ExceedanceStory, place: (position: number) => string,
  /** What the last analyzed measurement is to the reader: the latest one, or the one a past review
   * was about when the record is cut there. */
  last = "최근 측정"): {headline: string; earlier: string | null} | null {
  if (story.state === "none" || !story.anchor) return null;
  const at = place(story.anchor.pointer.position);
  const headline = story.state === "ongoing"
    ? at + " 이후 모델 기준선 초과 " + story.ongoing!.steps + "회 · " + last + "은 " + (story.lastExceeds === false ? "모델 기준선 이하" : "모델 기준선 초과")
    : story.state === "latest" ? last + "(" + at + ")에서 모델 기준선 초과"
    : last + "은 모델 기준선 이하 · 마지막 초과 " + at;
  const parts: string[] = [];
  if (story.earlierCount) parts.push("모델 기준선 초과 " + story.earlierCount + "회");
  if (story.first && story.first.pointer.position < story.anchor.pointer.position)
    parts.push("처음 초과 " + place(story.first.pointer.position));
  return {headline, earlier: parts.length ? "그 전 · " + parts.join(" · ") : null};
}

export function measurementTime(point: TrendPoint, period: number | null): string | null {
  if (point.eventStart && /(?:Z|[+-]\d{2}:\d{2})$/i.test(point.eventStart)
    && Number.isFinite(Date.parse(point.eventStart)))
    return clockText(point.eventStart, "second");
  return period !== null && Number.isFinite(period) && period > 0
    ? sinceStart(point.pointer.position, period) : null;
}
export type Envelope={channel:string;bands:[number,number][]};
export type Waveform=
  |{available:false;reason:string}
  |{available:true;fileName:string;rateHz:number;samples:number;perBin:number;channels:Envelope[];
    /** Values that are not finite numbers, when the server counted them. */
    nonFinite:number|null};
export type WindowChannel={channel:string;unit:string|null;property?:string|null;scope?:string|null;points:{at:string;value:number|null}[]};
export type WindowInput=
  |{available:false;reason:string}
  |{available:true;start:string;end:string;channels:WindowChannel[];
    quality:{good:number;unusable:number;conflict:number}};

const MAX_PAGES=4;

function invalid(what:string):never{throw new Error("모델 "+what+"의 형식이 올바르지 않습니다.");}
function finite(raw:unknown):number|null{return typeof raw==="number"&&Number.isFinite(raw)?raw:null;}
function whole(raw:unknown,what:string):number{
  if(typeof raw!=="number"||!Number.isSafeInteger(raw)||raw<0)invalid(what);
  return raw;
}

function pointer(raw:Record<string,unknown>):StepPointer{
  if(raw.state!=="analyzed"&&raw.state!=="skipped")invalid("결과 상태");
  if(typeof raw.analysis_run_id!=="string"||typeof raw.step_key!=="string")invalid("실행 기록");
  return {position:whole(raw.position,"입력 순서"),runId:raw.analysis_run_id,state:raw.state,stepKey:raw.step_key,
    changeSeq:whole(raw.change_seq,"변경 순번"),reason:typeof raw.reason==="string"?raw.reason:null};
}

/** One page of stored results for this binding, merged by position into what was read before. */
export function mergeSeries(raw:unknown,binding:ModelBinding,known:Map<number,TrendPoint>):{
  intervals:Interval[];cursor:number;more:boolean;
}{
  const root=object(raw);
  const owner=object(root?.binding);
  if(!root||root.schema_version!==1||owner?.binding_id!==binding.bindingId||!Array.isArray(root.steps)
    ||!Array.isArray(root.intervals))invalid("점수 기록");
  for(const item of root.steps){
    const row=object(item);
    if(!row)invalid("점수 기록");
    const output=object(row.output)??{};
    const step=pointer(row);
    known.set(step.position,{pointer:step,score:step.state==="analyzed"?finite(output.score):null,
      threshold:finite(output.threshold),
      exceeds:typeof output.exceeds_threshold==="boolean"?output.exceeds_threshold:null,
      eventStart:typeof row.event_start==="string"?row.event_start:null,eventEnd:typeof row.event_end==="string"?row.event_end:null,
      contributions:output.feature_contributions??null,
      features:object(row.features)});
  }
  const intervals=root.intervals.map((item:unknown):Interval=>{
    const row=object(item);
    if(!row)invalid("모델 기준선 초과 구간");
    return {start:whole(row.start_position,"구간 시작"),end:whole(row.end_position,"구간 끝"),
      steps:whole(row.step_count,"구간 길이"),peak:finite(row.peak_score),open:row.open===true};
  });
  return {intervals,cursor:whole(root.change_seq,"변경 순번"),more:root.has_more===true};
}

async function read(url:string,signal:AbortSignal,failure:string):Promise<unknown>{
  const response=await fetch(url,{signal,cache:"no-store",credentials:"same-origin"});
  if(!response.ok){
    await response.body?.cancel().catch(()=>{});
    throw new Error(failure);
  }
  return await response.json() as unknown;
}

/** All stored results up to a bounded number of pages, in input order. */
export async function readScoreTrend(binding:ModelBinding,signal:AbortSignal):Promise<ScoreTrend>{
  const known=new Map<number,TrendPoint>();
  let cursor=0,intervals:Interval[]=[],more=true,pages=0;
  while(more&&pages<MAX_PAGES){
    const page=mergeSeries(await read("/api/v1/phm/series?"+new URLSearchParams({binding_id:binding.bindingId,since:String(cursor)}),
      signal,"점수 추이를 불러오지 못했습니다. 기록이 없다는 뜻은 아닙니다."),binding,known);
    cursor=page.cursor;intervals=page.intervals;more=page.more;pages++;
  }
  return {points:[...known.values()].sort((a,b)=>a.pointer.position-b.pointer.position),intervals,truncated:more};
}

export function parseWaveform(raw:unknown,position:number):Waveform{
  const root=object(raw);
  if(!root||root.position!==position)invalid("원본 파형");
  if(root.available===false)return {available:false,reason:typeof root.reason==="string"?root.reason:"원본을 읽을 수 없습니다"};
  if(root.available!==true||!Array.isArray(root.channels)||typeof root.file_name!=="string")invalid("원본 파형");
  const channels=root.channels.map((item:unknown):Envelope=>{
    const row=object(item);
    if(!row||typeof row.channel!=="string"||!Array.isArray(row.envelope))invalid("원본 파형");
    return {channel:row.channel,bands:row.envelope.map((band:unknown):[number,number]=>{
      if(!Array.isArray(band)||band.length!==2||finite(band[0])===null||finite(band[1])===null)invalid("원본 파형");
      return [band[0] as number,band[1] as number];
    })};
  });
  const checks=object(root.checks);
  const nonFinite=checks?.sha256_matches===true&&typeof checks.non_finite_values==="number"
    &&Number.isSafeInteger(checks.non_finite_values)?checks.non_finite_values:null;
  return {available:true,fileName:root.file_name,rateHz:finite(root.sampling_rate_hz)??0,
    samples:whole(root.sample_count,"표본 수"),perBin:whole(root.samples_per_bin,"묶음 크기"),channels,nonFinite};
}

export function parseWindow(raw:unknown,position:number):WindowInput{
  const root=object(raw);
  if(!root)invalid("관측 구간");
  if(root.available===false)return {available:false,reason:typeof root.reason==="string"?root.reason:"관측을 읽을 수 없습니다"};
  if(root.available!==true||root.position!==position||!Array.isArray(root.channels)
    ||typeof root.start!=="string"||typeof root.end!=="string")invalid("관측 구간");
  const quality={good:0,unusable:0,conflict:0};
  return {available:true,start:root.start,end:root.end,quality,channels:root.channels.map((item:unknown):WindowChannel=>{
    const row=object(item);
    if(!row||typeof row.channel_id!=="string"||!Array.isArray(row.points))invalid("관측 구간");
    return {channel:row.channel_id,unit:typeof row.unit==="string"?row.unit:null,
      property:typeof row.observed_property==="string"?row.observed_property:null,scope:typeof row.scope==="string"?row.scope:null,
      points:row.points.map((point:unknown)=>{
        const value=object(point);
        if(!value||typeof value.at!=="string")invalid("관측 구간");
        quality[value.quality==="good"?"good":value.quality==="conflict"?"conflict":"unusable"]++;
        return {at:value.at,value:value.quality==="good"?finite(value.value):null};
      })};
  })};
}

/** One line on what was checked about the raw input before it is drawn. */
export function inputCheck(input:Waveform|WindowInput):string|null{
  if(!input.available)return null;
  if("fileName" in input){
    if(input.nonFinite===null)return null;
    return "원본 확인 · 전달 당시 확인값(SHA-256)과 일치 · 표본 "+input.samples.toLocaleString("ko-KR")+"개 × "
      +input.channels.length+"채널 · "+(input.nonFinite?"숫자가 아닌 값 "+input.nonFinite.toLocaleString("ko-KR")+"개":"결측 없음");
  }
  const {good,unusable,conflict}=input.quality;
  return "원본 확인 · 측정값 "+(good+unusable+conflict).toLocaleString("ko-KR")+"개 · "
    +(unusable||conflict?[unusable?"쓸 수 없는 값 "+unusable+"개":"",conflict?"값 충돌 "+conflict+"개":""].filter(Boolean).join(" · "):"표시된 값에 사용 불가·충돌 없음");
}

export async function readInput(binding:ModelBinding,position:number,signal:AbortSignal):Promise<Waveform|WindowInput>{
  const query=new URLSearchParams({binding_id:binding.bindingId,position:String(position)});
  if(binding.stepKind==="acquisition-snapshot"){
    query.set("bins","400");
    return parseWaveform(await read("/api/v1/phm/snapshot?"+query,signal,"원본 파형을 불러오지 못했습니다."),position);
  }
  return parseWindow(await read("/api/v1/phm/window?"+query,signal,"관측 구간을 불러오지 못했습니다."),position);
}

/** Plain counts that say what the trend shows before anyone reads the graph. */
export function trendSummary(trend:ScoreTrend):{analyzed:number;skipped:number;unjudged:number;exceeded:number;open:number}{
  let analyzed=0,skipped=0,unjudged=0,exceeded=0;
  for(const point of trend.points){
    // 학습하지 않은 부하의 구간은 입력 문제로 뺀 것이 아니라 판정하지 않은 것이다(ADR-0034).
    if(point.pointer.state==="skipped"&&isUnjudged(point.pointer.reason))unjudged++;
    else if(point.pointer.state==="skipped")skipped++;
    else{analyzed++;if(point.exceeds)exceeded++;}
  }
  return {analyzed,skipped,unjudged,exceeded,open:trend.intervals.filter(item=>item.open).length};
}

/** The last analyzed measurement before the over-threshold interval that holds `position`,
 * its first measurement included: the natural "before" to compare a flagged measurement against. */
export function beforeInterval(intervals:Interval[],analyzed:number[],position:number):number|null{
  const holding=intervals.find(item=>item.start<=position&&position<=item.end);
  if(!holding)return null;
  return analyzed.filter(at=>at<holding.start).reduce<number|null>((best,at)=>best===null||at>best?at:best,null);
}
