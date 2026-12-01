/** 선택한 변화의 맥락과 두 기간 비교의 범위 이탈 요약. */
import {countShare} from "./analysis-messages.ts";
import {quantityName, rise, subject, topic} from "./change-story.ts";
import {findingLinks, relatedSignalHref, type FoundInterval, type RecordFindings} from "./record-findings.ts";
import {vibrationLinks, type VibrationChange, type VibrationFindings} from "./vibration-findings.ts";
import {measure, significant} from "./chart-axis.ts";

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
  // 대화가 말한 변화를 그대로 보여 주는 비교로 잇는다. 변화가 시작된 측정의 이상 점수는 '이상 판정 기준 이하'로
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
const displayed = (value: number) => Number(significant(value).replaceAll(",", ""));

/** 비교 범위를 벗어난 수는 하한 미만과 상한 초과를 합한 값이다. */
export type ComparisonFinding = {
  headline: string; condition: string | null; a: string; b: string; evidence: string | null;
};
export function comparisonFinding(facts: {signal: string; unit: string | null; a: number | null; b: number | null;
  usable: number; outside: number | null; low: number | null; high: number | null;
  condition?: string | null; when?: string | null}, names: {a: string; b: string} = {a: "초기", b: "특이사항 구간"}): ComparisonFinding | null {
  const {signal, unit, a, b, usable, outside, low, high, condition = null, when = null} = facts;
  if (a === null || b === null) return null;
  const range = low === null || high === null ? null : {low, high};
  // 문장은 사용자의 말로 쓴다. '초기'는 기록 처음 30%를 가리키는 시스템의 이름이라 문장에서는 '기록 초기',
  // 비교한 기간은 이름(특이사항 구간) 대신 때(when: '1시간 15분 ~ 2시간 2분', '10월 4일 ~ 5일')로 말한다.
  const before = names.a === "초기" ? "기록 초기" : names.a;
  const after = when ?? names.b;
  const band = range ? `${before} 값의 범위(${measure(range.low, null)}~${measure(range.high, unit)})` : `${before} 값의 범위`;
  // 차이는 화면에 보이는 두 중앙값의 자릿수에 맞춘다.
  const gap = Number((displayed(b) - displayed(a)).toPrecision(12));
  // 주어는 사람이 부르는 양(전압, 진동). 어느 신호인지는 화면 제목이 말한다. 통계 이름(중앙값)은 수치 칸이 말한다.
  const spoken = quantityName(signal);
  const headline = range && b >= range.low && b <= range.high
    ? `${topic(spoken)} ${band} 안에 있습니다.`
    : gap === 0 ? `${topic(spoken)} ${before}와 같습니다.`
    : `${subject(spoken)} ${before}보다 약 ${measure(Math.abs(gap), unit)} ${rise(signal, gap > 0)}.`;
  let evidence: string | null = null;
  if (usable && outside !== null && range) {
    const lead = `${after} 측정값 ${count(usable)}개`;
    const share = 100 * outside / usable;
    const percent = share >= 0.1 && share <= 99.9 ? share.toFixed(1) + "%" : countShare(outside, usable);
    evidence = outside === 0 ? `${lead} 모두 ${band} 안에 있었습니다.`
      : outside >= usable ? `${lead} 모두 ${band}를 벗어났습니다.`
      : `${lead} 중 ${count(outside)}개(${percent})가 ${band}를 벗어났습니다.`;
  }
  return {headline, condition, a: measure(a, unit), b: measure(b, unit), evidence};
}
