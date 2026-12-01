/** 선택한 변화의 맥락과 두 기간 비교의 범위 이탈 요약. */
import {countShare} from "./analysis-messages.ts";
import {subject, topic} from "./change-story.ts";
import {findingLinks, relatedSignalHref, type FoundInterval, type RecordFindings} from "./record-findings.ts";
import {vibrationLinks, type VibrationChange, type VibrationFindings} from "./vibration-findings.ts";
import {significant} from "./chart-axis.ts";

/** 근거를 찾을 변화: 시계열 기록의 한 구간, 또는 진동 기록의 한 변화. */
export type EvidenceFocus =
  | {kind: "history"; item: FoundInterval; record: RecordFindings; condition: string | null}
  | {kind: "vibration"; change: VibrationChange; record: VibrationFindings};

export type ChangeFollowup = {label: string; href: string};

export function changeFollowup(asset: string, focus: EvidenceFocus, replaying = false): ChangeFollowup | null {
  if (focus.kind === "history") {
    const {item, record} = focus;
    const {relation, compare, previous} = findingLinks(asset, item, record.baseline, record.bucketSeconds, record.record);
    if (relation) return relation;
    const href = compare ?? previous;
    return href ? {label: "변화 전후 값 비교", href} : null;
  }
  if (!focus.record.bindingId) return null;
  // 대화가 말한 변화를 그대로 보여 주는 비교로 잇는다. 변화가 시작된 측정의 이상 점수는 '임계값 이하'로
  // 나올 수 있어(베어링 1-1의 72번째: 0.568 < 0.754), 대화와 반대로 읽혔다.
  return {label: replaying ? "이 시점까지의 진동 비교" : "초기와 변화 구간의 진동 비교",
    href: vibrationLinks(asset, focus.change).compare};
}

/** AI가 대화에서 고른 분석 화면으로 가는 링크(서버의 분석 이름 → 이 변화의 신호·기간으로 연 화면).
 * 이미 있는 화면의 링크를 그대로 쓴다. 이 변화에서 열 수 없는 화면은 빠진다. */
export function changeAnalyses(asset: string, focus: EvidenceFocus): Record<string, ChangeFollowup> {
  const out: Record<string, ChangeFollowup> = {};
  if (focus.kind === "history") {
    const {item, record} = focus;
    const own = findingLinks(asset, item, record.baseline, record.bucketSeconds, record.record);
    const compare = own.compare ?? own.previous;
    if (compare) out.open_compare = {label: "기간 비교에서 보기", href: compare};
    if (own.relation) out.open_relation = {label: "신호 관계에서 보기", href: own.relation.href};
    if (own.signal) {
      out.open_signals = {label: "실측 신호에서 보기", href: relatedSignalHref(own.signal, item, record.signals)};
      // 3상 전력: 같은 구간을 연 신호 화면 주소에서 분석만 바꾸고, 비교 기준은 기간 비교와 같게.
      const url = new URL(own.signal, "http://local");
      url.searchParams.set("tab", "change");
      url.searchParams.set("method", "electrical");
      const reference = compare ? new URL(compare, "http://local").searchParams.get("compare_a") : null;
      if (reference) url.searchParams.set("compare_a", reference);
      out.open_phase_balance = {label: "3상 전력에서 보기", href: url.pathname + url.search};
    }
    return out;
  }
  const own = vibrationLinks(asset, focus.change);
  out.open_compare = {label: "기간 비교에서 보기", href: own.compare};
  out.open_spectrum = {label: "주파수에서 보기", href: own.spectrum};
  out.open_signals = {label: "실측 신호에서 보기", href: own.signal};
  out.open_outlook = {label: "전망에서 보기", href: own.outlook};
  return out;
}

const count = (value: number) => value.toLocaleString("ko-KR");
/** 문장 안의 값: 유효 숫자 세 자리. */
// 범위의 두 끝도 같은 자릿수로 읽는다(0.589~0.800 g).
const value = (raw: number) => significant(raw);
const withUnit = (raw: number, unit: string | null) => value(raw) + (unit ? " " + unit : "");

/** 두 기간 비교의 결과를 읽는 순서대로: 무엇이 어느 쪽으로 달라졌나(현상) → 무엇끼리 견줬나(조건) →
 * 얼마나(중앙값과 변화량) → 그 근거(몇 개의 측정값이 초기 범위의 어느 쪽에 있었나). 초기 범위는 초기 값의
 * 5~95%가 있던 범위다. 정상 범위나 허용 범위라고 부르지 않는다. */
export type ComparisonFinding = {
  headline: string; condition: string | null; delta: string | null;
  evidence: {text: string; outside: number; usable: number} | null;
};
export function comparisonFinding(facts: {signal: string; unit: string | null; a: number | null; b: number | null;
  usable: number; outside: number | null; low: number | null; high: number | null; percent?: number | null;
  condition?: string | null}, names: {a: string; b: string} = {a: "초기", b: "특이사항 구간"}): ComparisonFinding | null {
  const {signal, unit, a, b, usable, outside, low, high, percent = null, condition = null} = facts;
  if (a === null || b === null) return null;
  const ranged = low !== null && high !== null;
  const side = ranged ? (b > high! ? "up" : b < low! ? "down" : "inside") : b > a ? "up" : b < a ? "down" : "inside";
  const headline = side === "up" ? subject(signal) + " " + names.a + "보다 높아졌습니다."
    : side === "down" ? subject(signal) + " " + names.a + "보다 낮아졌습니다."
    : topic(signal) + " " + (ranged ? names.a + " 범위 안에 있습니다." : names.a + "와 같습니다.");
  const gap = b - a;
  const delta = gap === 0 ? "변화 없음" : (gap > 0 ? "+" : "−") + withUnit(Math.abs(gap), unit);
  // 같은 운전 수준끼리 견줬으면 그 이유(부하가 달라 생긴 차이를 빼려고)가 읽히게 조건으로 적는다.
  const level = condition ? "비슷한 운전 조건(전류 " + condition.replace(/ 운전$/, "") + ")에서 비교" : null;
  let evidence: ComparisonFinding["evidence"] = null;
  if (usable && outside !== null && ranged) {
    const range = names.a + " 범위(" + value(low!) + "~" + withUnit(high!, unit) + ")";
    const where = side === "up" ? "보다 높았습니다." : side === "down" ? "보다 낮았습니다." : " 밖이었습니다.";
    const lead = names.b + "의 " + signal + " 측정값 " + count(usable) + "개";
    const text = outside === 0 ? lead + " 모두 " + range + " 안이었습니다."
      : outside >= usable ? lead + " 모두 " + range + where
      : lead + " 중 " + count(outside) + "개(" + (percent !== null ? percent.toFixed(1) + "%" : countShare(outside, usable)) + ")가 " + range + where;
    evidence = {text, outside, usable};
  }
  return {headline, condition: level, delta, evidence};
}
