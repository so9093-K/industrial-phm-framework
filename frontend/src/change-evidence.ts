/** 선택한 변화의 맥락과 두 기간 비교의 범위 이탈 요약. */
import {countShare} from "./analysis-messages.ts";
import {GROWING_VIBRATION_RISK, lastJump, quantityName, rise, subject, topic, versusStart, vibrationDirection, withAnd} from "./change-story.ts";
import {findingLinks, relatedSignalHref, shareChanges, type FoundInterval, type LevelNames, type RecordFindings} from "./record-findings.ts";
import {vibrationLinks, type VibrationChange, type VibrationFindings} from "./vibration-findings.ts";
import {cadenceDuration} from "./time-axis.ts";
import {measure, significant} from "./chart-axis.ts";

/** 근거를 찾을 변화: 시계열 기록의 한 구간, 또는 진동 기록의 한 변화. */
export type EvidenceFocus =
  | {kind: "history"; item: FoundInterval; record: RecordFindings; condition: string | null}
  | {kind: "vibration"; change: VibrationChange; record: VibrationFindings};

/** Lead with the phenomenon when the selected measurements describe one together. */
export function investigationFinding(focus: EvidenceFocus, trace?: {at: number; value: number}[]) {
  if (focus.kind === "history") {
    const {item} = focus;
    const selectedPhase = /^([RST])상\s*전류$/u.exec(item.channel)?.[1];
    if (!selectedPhase || item.unit !== "A" || item.direction !== "up" || item.kind === "operation") return null;
    const related = item.related.filter(row => !item.context || !row.context
      || (row.context.sourceId === item.context.sourceId && row.context.pointId === item.context.pointId));
    const phases = new Set([selectedPhase]);
    for (const row of related) {
      const phase = /^([RST])상\s*전류$/u.exec(row.channel)?.[1];
      if (phase && row.unit === "A" && row.state === "higher") phases.add(phase);
    }
    if (phases.size !== 3) return null;
    const power = related.find(row => row.state === "higher" && (row.unit === "W" || row.unit === "kW")
      && row.channel.replace(/\s/g, "") === selectedPhase + "상유효전력");
    // 문장은 쉬운 말로, 숫자 줄은 측정한 신호 이름 그대로 적는다.
    return {
      headline: power ? "세 상의 전류가 함께 높아졌고 전력 사용도 늘었습니다." : "세 상의 전류가 함께 높아졌습니다.",
      detail: power ? power.channel + " " + measure(power.reference,power.unit) + " → " + measure(power.current,power.unit) : null,
      consequence: towardRating(focus),
    };
  }
  const {change,record} = focus;
  if (!vibrationDirection(change.label) || !change.feature.endsWith(".rms") || change.direction !== "up") return null;
  const points = trace ?? change.trace;
  const last = points.at(-1), previous = points.at(-2);
  const atEnd = change.to === record.last;
  const jump = atEnd && last && previous && last.at === record.last && previous.at === last.at - 1
    ? lastJump(points,change.direction) : null;
  // 마지막 급변이 없으면 화면의 기본 문장('진동이 커졌습니다')을 쓴다.
  if (!jump || !previous) return null;
  const alreadyHigh = previous.value > change.usual.high && previous.at > change.from;
  return {
    headline: alreadyHigh ? "진동이 커졌고, 마지막 측정에서 다시 크게 늘었습니다." : "진동이 마지막 측정에서 크게 늘었습니다.",
    detail: [cadenceDuration(record.periodSeconds), measure(jump.before,change.unit) + " → " + measure(jump.value,change.unit)].filter(Boolean).join(" "),
    // 기록 끝에서 크게 늘었다는 관측에서 한 걸음 더: 이대로 이어지면 무엇이 될 수 있는지.
    consequence: GROWING_VIBRATION_RISK,
  };
}

/** 전류가 기록 끝에서 변화 구간 값보다 더 높고 정격의 절반을 넘었으면, 이대로 오를 때 이어질 일을 말한다
 * (공기압축기 5650: 변화 구간 185 A, 마지막 249 A, 정격 약 300 A). */
function towardRating(focus: Extract<EvidenceFocus, {kind: "history"}>): string | null {
  const {item, record} = focus;
  const rated = record.nameplate?.ratedCurrentA;
  const own = record.signals.find(row => item.context ? row.context?.key === item.context.key : row.channel === item.channel);
  const last = own?.latest?.value;
  if (!rated || last === undefined || item.typical === null || last < rated / 2 || last <= 1.1 * item.typical || last >= rated) return null;
  return "이대로 오르면 정격 전류(약 " + rated + " A)를 넘어 과부하가 될 수 있습니다.";
}

/** 부하가 줄어든 공기압축기에서 그 변화가 왜 판단할 일인지(압축기 일반 특성). 요약 자막과 AI가 같은 말을 쓴다. */
export const LIGHTER_LOAD = {
  title: "낮은 부하 운전이 늘었을 때",
  meaning: "압축기는 부하가 낮을수록 만드는 공기에 비해 전력을 많이 씁니다.",
  check: "공기 사용량이 줄어든 것이라면, 운전 대수나 운전 방식을 사용량에 맞게 줄일 수 있는지 확인할 때입니다.",
};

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
  return {label: replaying ? "이 시점까지의 진동 비교" : "비교 기간과 변화 구간의 진동 비교",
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
  condition?: string | null; when?: string | null; quantityLabel?: string}, names: {a: string; b: string} = {a: "비교 기간", b: "변화 구간"}): ComparisonFinding | null {
  const {signal, unit, a, b, usable, outside, low, high, condition = null, when = null} = facts;
  if (a === null || b === null) return null;
  const range = low === null || high === null ? null : {low, high};
  // 근거 문장은 비교한 기간을 이름(변화 구간) 대신 때(when: '1시간 15분 ~ 2시간 2분', '10월 4일 ~ 5일')로 말한다.
  const before = names.a;
  const after = when ?? names.b;
  const band = range ? `${before} 값의 범위(${measure(range.low, null)}~${measure(range.high, unit)})` : `${before} 값의 범위`;
  // 차이는 화면에 보이는 두 중앙값의 자릿수에 맞춘다.
  const gap = Number((displayed(b) - displayed(a)).toPrecision(12));
  // 주어는 사람이 부르는 양(전압, 진동). 어느 신호인지는 화면 제목이 말한다. 통계 이름(중앙값)은 수치 칸이 말한다.
  const spoken = facts.quantityLabel ?? quantityName(signal);
  // 크게 달라졌으면 배수로 말한다('약 2.58 g'보다 '약 4.6배'가 얼마나 큰지 바로 읽힌다). 요약 화면과 같은 규칙이다.
  const scaled = versusStart(displayed(b), displayed(a), unit, before);
  const multiple = scaled && (scaled.endsWith("배") || scaled.endsWith("%") && scaled.startsWith(before + "의")) ? scaled : null;
  const headline = range && b >= range.low && b <= range.high
    ? `${topic(spoken)} ${band} 안에 있습니다.`
    : gap === 0 ? `${topic(spoken)} ${withAnd(before)} 같습니다.`
    : multiple ? `${subject(spoken)} ${multiple}로 ${rise(signal, gap > 0)}.`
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

/** 진동이 기록 끝까지 커지고 있으면 그 사실과 뜻을 한 줄로 말한다. 변화 구간이 기록 끝까지 이어지고, 마지막 측정이
 * 변화 구간 중앙값의 1.5배 이상일 때만이다(베어링 1-1: 7.27 g, 중앙값 3.30 g). */
export function growingVibration(facts: {signal: string; unit: string | null; a: number | null; b: number | null;
  last: number | null; atEnd: boolean}, before = "비교 기간"): string | null {
  const {signal, unit, a, b, last, atEnd} = facts;
  if (!/진동/u.test(signal) || !atEnd || a === null || b === null || last === null || !(a > 0) || b <= a || last < 1.5 * b) return null;
  // 배수는 화면에 보이는 두 값(0.716 g, 7.27 g)으로 계산해 요약 화면의 배수와 같게 한다.
  return `마지막 측정(${measure(last, unit)})은 ${versusStart(displayed(last), displayed(a), unit, before)}로, 진동이 아직 커지고 있습니다. ${GROWING_VIBRATION_RISK}`;
}

/** 부하(전류)를 모든 운전 단계에 걸쳐 견준 결과. 정지와 여러 단계를 섞은 값의 범위는 무엇이든 품어
 * '범위 안'이 되므로, 운전 단계마다 머문 시간의 비율이 얼마나 옮겨 갔는지로 말한다(공기압축기 1337:
 * 약 150 A 운전 64% → 15%). */
export function loadFinding(levels: LevelNames, shares: {a: number[]; b: number[]},
  medians: {a: number | null; b: number | null}, unit: string | null): ComparisonFinding | null {
  const {a, b} = medians;
  if (a === null || b === null) return null;
  const moved = shareChanges(levels, {baseline: shares.a, interval: shares.b}).slice(0, 2);
  const pct = (share: number) => Math.round(share * 100) + "%";
  const clauses = moved.map((row, index) => `${row.name} 비중이 ${pct(row.before)}에서 ${pct(row.after)}로 `
    + (row.after < row.before ? (index < moved.length - 1 ? "줄고" : "줄었습니다.") : (index < moved.length - 1 ? "늘고" : "늘었습니다.")));
  const gap = displayed(b) - displayed(a);
  return {headline: gap === 0 ? "부하는 비교 기간과 같습니다." : gap < 0 ? "부하가 줄었습니다." : "부하가 늘었습니다.",
    condition: null, a: measure(a, unit), b: measure(b, unit), evidence: clauses.length ? clauses.join(", ") : null};
}
