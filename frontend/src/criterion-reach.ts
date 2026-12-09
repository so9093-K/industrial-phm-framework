/** 기준(정격 전류·교체 검토 기준)에 언제 닿고 그것이 무슨 뜻인가. 서버 전망이 한 번 계산하고 말로 옮긴 것을
 * 요약·모니터링·AI가 그대로 읽어, 같은 기록을 화면마다 다른 때·다른 말로 말하지 않는다. */
import {currentPlayback, scopedUrl} from "./record-playback.ts";

/** AI에게 질문과 함께 넘기는, 화면이 보여 준 판단. values는 '화면의 판단'으로 가고, question은 첫 추천 질문이다. */
export type ScreenJudgement = {values: Record<string, string>; question: string};

/** rated: 정격 전류. review: 진동 크기의 교체 검토 기준. */
export type CriterionKind = "rated" | "review";
/** 무엇을 어떤 기준과 견주는가. record는 시계열 기록의 출처(없으면 서버가 고르는 기본 기록). */
/** basis: 교체 검토 기준이 무엇에서 나왔는지(비교 기간 최대값·배수). 판단이 그 근거를 말한다. */
export type CriterionAsk = {kind: CriterionKind; series: string; record: string | null; limit: number; basis?: {highest: number; multiple: number}};

/** 그래프는 at·value·last·lastValue·place로 도달 점선을 긋고(시계열은 ms, 진동은 측정 순번),
 * 문장·카드·AI는 서버가 쓴 말(sentence·status·brief·judgement)을 그대로 쓴다. */
export type CriterionReach = {
  at: number; value: number; last: number; lastValue: number; place: string; when: string;
  /** 마지막 값이 기준의 몇 %인지(서버가 반올림한 값). 카드·요약이 같은 수를 쓴다. */
  share: number;
  /** 닿기까지: 시계열은 초, 진동은 측정 횟수. */
  offset: number;
  kind: CriterionKind; verdict: string | null; sentence: string; status: string; brief: string;
  judgement: ScreenJudgement;
};

const text = (value: unknown, max = 600): string => {
  if (typeof value !== "string" || value.length > max) throw new Error("기준 도달 판단의 형식이 올바르지 않습니다.");
  return value;
};
const finite = (value: unknown): number => {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error("기준 도달 판단의 수치가 올바르지 않습니다.");
  return value;
};
const record = (value: unknown): Record<string, unknown> => {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("기준 도달 판단의 형식이 올바르지 않습니다.");
  return value as Record<string, unknown>;
};
/** 시계열의 시각은 ISO 문자열, 진동의 측정 위치는 순번이다. */
const coordinate = (value: unknown): number => typeof value === "string" ? finite(Date.parse(value)) : finite(value);

/** 서버 전망의 judgement를 화면이 쓰는 모양으로. 기준에 닿지 않으면(judgement가 null) null. */
export function parseCriterionReach(raw: unknown): CriterionReach | null {
  const outlook = record(raw);
  if (outlook.judgement === null || outlook.judgement === undefined) return null;
  const judged = record(outlook.judgement), told = record(judged.reading), shown = record(judged.values);
  const kind = judged.kind;
  if (kind !== "rated" && kind !== "review") throw new Error("기준 도달 판단의 기준 종류가 올바르지 않습니다.");
  const values: Record<string, string> = {};
  for (const [key, value] of Object.entries(shown)) values[text(key, 40)] = text(value, 200);
  return {
    at: coordinate(told.at), value: finite(judged.value), last: coordinate(record(outlook.record).last), lastValue: finite(judged.last), share: finite(judged.share),
    place: told.place === null ? "" : text(told.place, 80), when: text(told.when, 80), offset: finite(told.offset), kind,
    verdict: judged.verdict === null ? null : text(judged.verdict, 40),
    sentence: text(judged.sentence), status: text(judged.status, 200), brief: text(judged.brief, 200),
    judgement: {values, question: text(judged.question, 200)},
  };
}

/** 이미 받은 판단: 모니터링 목록·요약이 같은 기준을 잇달아 물을 때 다시 묻지 않는다.
 * 화면을 옮기면 그래프가 한 번에 그려진다(늦게 도착한 도달 시점에 가로축이 다시 늘어나지 않는다). */
const kept = new Map<string, {at: number; reach: CriterionReach | null}>();
const KEEP_MS = 60_000;

/** 지금 속도로 기준에 언제 닿는가. 서버가 예측을 하나 골라(예측이 최근 측정을 따라가지 못하면 최근 속도) 읽는다. */
export async function criterionReach(assetId: string, ask: CriterionAsk, signal: AbortSignal): Promise<CriterionReach | null> {
  const key = [assetId, ask.kind, ask.series, ask.record ?? "", ask.limit, ask.basis ? ask.basis.highest + "x" + ask.basis.multiple : ""].join("\u0000");
  const known = kept.get(key);
  if (known && Date.now() - known.at < KEEP_MS) return known.reach;
  const query = new URLSearchParams({asset_id: assetId, kind: ask.kind === "rated" ? "history" : "acquisition", series: ask.series,
    direction: "upper", management_limit: String(ask.limit), criterion: ask.kind, ...(ask.record ? {record_key: ask.record} : {}),
    ...(ask.basis ? {review_highest: String(ask.basis.highest), review_multiple: String(ask.basis.multiple)} : {})});
  const response = await fetch(scopedUrl("/api/v1/outlook?" + query, currentPlayback()), {signal, cache: "no-store", credentials: "same-origin"});
  // 전망할 수 없는 기록(측정이 적음 등)은 도달 시점이 없는 것이지 실패가 아니다.
  if (response.status === 404 || response.status === 422) {
    await response.body?.cancel().catch(() => {});
    kept.set(key, {at: Date.now(), reach: null});
    return null;
  }
  if (!response.ok) {
    await response.body?.cancel().catch(() => {});
    throw new Error("기준 도달 시점을 계산하지 못했습니다.");
  }
  const reach = parseCriterionReach(await response.json());
  kept.set(key, {at: Date.now(), reach});
  return reach;
}
