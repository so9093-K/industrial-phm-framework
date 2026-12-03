/** 요약 화면이 판단에 쓰는 한 가지: 지금 속도로 기준(정격 전류·교체 검토 기준)에 언제 닿는가.
 * 전망 화면과 같은 요청·같은 읽기로 계산해, 두 화면이 같은 시점을 말한다. */
import {loadOptions, loadPaired, suggestedHorizon, type Horizon} from "./projections.ts";
import {loadAcquisitionOptions, loadAcquisitionPair} from "./acquisition-outlook.ts";
import {worseThanPersistence} from "./forecast-fit.ts";
import {reachReading, reachSummary} from "./outlook-view.ts";
import {acquisitionAt, acquisitionCount} from "./time-axis.ts";
import {clockText, dayText, KST_OFFSET_MS} from "./date-format.ts";
import {measure} from "./chart-axis.ts";

/** at: 닿는 때(시계열은 ms, 진동은 측정 순번). when: '약 1.8일 뒤'. lead: '최근 10분 속도가 이어지면 ' 같은 조건. place: 닿는 때를 부르는 말. */
export type CriterionReach = {at: number; value: number; last: number; lastValue: number; when: string; lead: string; place: string};

/** 판단을 가르는 한 줄: 언제 기준을 넘고, 넘으면 무엇이 될 수 있으며, 지금 얼마나 남았는가.
 * '이대로 오르면 약 1.8일 뒤인 2월 5일(금) 18시쯤 정격 전류 약 300 A를 넘어 과부하가 될 수 있습니다. 지금 정격까지 41 A 남았습니다.' */
export function criterionSentence(reach: CriterionReach, said: {name: string; short: string; consequence: string; rising: string},
  unit: string | null): string {
  if (reach.when === "이미 넘음") return "이미 " + said.name + "를 넘었습니다. " + said.consequence + ".";
  return (reach.lead || said.rising) + reach.when + "인 " + reach.place + " " + said.name + "를 넘어 " + said.consequence + ". 지금 "
    + said.short + "까지 " + measure(reach.value - reach.lastValue, unit, 2) + " 남았습니다.";
}

/** 이미 계산한 도달 시점: 모니터링 목록·요약·전망이 같은 기준을 잇달아 물을 때 다시 계산하지 않는다.
 * 화면을 옮기면 그래프가 한 번에 그려진다(늦게 도착한 도달 시점에 가로축이 다시 늘어나지 않는다). */
const kept = new Map<string, {at: number; reach: CriterionReach | null}>();
const KEEP_MS = 60_000;
function keptReach(key: string): {reach: CriterionReach | null} | null {
  const row = kept.get(key);
  return row && Date.now() - row.at < KEEP_MS ? row : null;
}
function keep(keys: string[], reach: CriterionReach | null): CriterionReach | null {
  for (const key of keys) kept.set(key, {at: Date.now(), reach});
  return reach;
}

/** AI에게 질문과 함께 넘기는, 화면이 보여 준 판단. values는 '화면의 판단'으로 가고, question은 첫 추천 질문이다. */
export type ScreenJudgement = {values: Record<string, string>; question: string};

/** 기준 도달로 읽은 판단: 요약·모니터링이 보여 준 그대로(판단, 견준 기준, 마지막 값, 남은 여유, 닿는 때).
 * kind: rated는 정격 전류, review는 교체 검토 기준. */
export function reachJudgement(reach: CriterionReach, limit: {kind: "rated" | "review"; name: string; unit: string | null},
  verdict: string | null): ScreenJudgement {
  const values: Record<string, string> = {};
  if (verdict) values["판단"] = verdict;
  values["견준 기준"] = limit.name;
  values["마지막 값"] = measure(reach.lastValue, limit.unit, 3) + " · 기준의 " + Math.round(100 * reach.lastValue / reach.value) + "%";
  if (reach.when === "이미 넘음") values["기준 도달"] = "이미 넘음";
  else {
    values["남은 여유"] = measure(reach.value - reach.lastValue, limit.unit, 2);
    values["기준 도달"] = (reach.lead || (limit.kind === "review" ? "이대로 커지면 " : "이대로 오르면 ")) + reach.when + " (" + reach.place + ")";
  }
  const question = limit.kind === "rated" ? "계속 운전해도 되나요?" : verdict ? "지금 교체해야 하나요?" : "언제 교체를 검토해야 하나요?";
  return {values, question};
}

const offsetOf = (reach: {state: string; expected: number | null; earliest: number | null} | null | undefined) =>
  !reach ? null : reach.state === "expected" ? reach.expected : reach.state === "possible" ? reach.earliest : null;

/** 시계열 신호(공기압축기 전류)가 기준에 닿는 때. 전망 화면처럼 기본 설정 예측(current)으로 읽는다. */
export async function historyReach(assetId: string, channel: string, recordKey: string | null, limit: number,
  signal: AbortSignal): Promise<CriterionReach | null> {
  const asked = ["h", assetId, channel, recordKey ?? "", limit].join("\u0000");
  const known = keptReach(asked);
  if (known) return known.reach;
  const options = await loadOptions(assetId, signal, {channel, trainingPoints: null, ...(recordKey ? {recordKey} : {}), focus: null});
  const resolved = ["h", assetId, channel, options.recordKey ?? "", limit].join("\u0000");
  const same = keptReach(resolved);
  if (same) return keep([asked], same.reach);
  return keep([asked, resolved], await historyReachOf(assetId, channel, limit, options, signal));
}

async function historyReachOf(assetId: string, channel: string, limit: number, options: Awaited<ReturnType<typeof loadOptions>>,
  signal: AbortSignal): Promise<CriterionReach | null> {
  const record = options.records?.find(row => row.key === options.recordKey);
  const length = record ? (Date.parse(record.record.to) - Date.parse(record.record.from)) / 1000 : null;
  const horizon = suggestedHorizon(options.horizons, length)
    ?? (["1h", "24h", "7d", "30d"] as Horizon[]).find(key => options.horizons[key] === null);
  if (!horizon) return null;
  const projection = await loadPaired(assetId, channel, horizon, {direction: "upper", management: limit, end: null}, signal, undefined, options.recordKey);
  const current = projection.scenarios.find(item => item.id === "current") ?? projection.scenarios[0];
  const offset = offsetOf(current?.management);
  const last = Date.parse(projection.record.last), lastValue = projection.history?.at(-1)?.value;
  if (offset === null || !Number.isFinite(offset) || lastValue === undefined) return null;
  const at = last + offset * 1000;
  return {at, value: limit, last, lastValue, when: reachSummary(current?.management, "time", null, clockText, last, null).headline,
    lead: "", place: dayText(at, true) + " " + new Date(at + KST_OFFSET_MS).getUTCHours() + "시쯤"};
}

/** 진동 특징(베어링 RMS)이 기준에 닿는 때. 전망 화면처럼 예측이 단순 지속보다 못하면 최근 속도로 읽는다. */
export async function vibrationReach(assetId: string, feature: string, limit: number,
  signal: AbortSignal): Promise<CriterionReach | null> {
  const asked = ["v", assetId, feature, limit].join("\u0000");
  const known = keptReach(asked);
  if (known) return known.reach;
  return keep([asked], await vibrationReachOf(assetId, feature, limit, signal));
}

async function vibrationReachOf(assetId: string, feature: string, limit: number,
  signal: AbortSignal): Promise<CriterionReach | null> {
  const options = await loadAcquisitionOptions(assetId, signal);
  const own = options?.features.find(item => item.id === feature && item.countForecast);
  if (!options || !own) return null;
  const count = Math.min(30, Math.max(1, Math.floor(own.validPoints / 2)));
  const projection = await loadAcquisitionPair(options, feature, count, null, {direction: "upper", management: limit, end: null}, signal);
  const reading = reachReading(projection.scenarios, "management", worseThanPersistence(projection.checks?.[0]));
  const offset = offsetOf(reading?.management);
  const lastValue = projection.history.at(-1)?.value;
  if (offset === null || !Number.isFinite(offset) || lastValue === undefined) return null;
  const period = projection.timeBasis === "ordinal" ? null : projection.effectivePeriod;
  const last = projection.record.last, at = last + offset;
  const lead = reading?.id === "linear" && projection.evolution ? "최근 " + acquisitionCount(projection.evolution.ratePoints, period) + " 속도가 이어지면 " : "";
  return {at, value: limit, last, lastValue, lead,
    when: reachSummary(reading?.management, "acquisition", period, x => acquisitionAt(Math.round(x), period), last, null).headline,
    place: acquisitionAt(Math.round(at), period).replace(/^기록 시작 후 /, "") + "쯤"};
}
