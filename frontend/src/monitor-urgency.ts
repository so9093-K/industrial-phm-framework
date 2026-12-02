/** 모니터링 목록에서 어느 설비부터 볼지: 기준에 다가가는 것, 변화가 이어지는 것, 변화가 끝난 것 순서.
 * 각 설비에 한 줄로 그 까닭을 적는다(정격의 86% · 약 1.8일 뒤 도달, 이어지는 변화 없음 · 정격의 49%). */
import {ongoing, type FleetChange, type FleetGroup} from "./fleet-observation.ts";
import type {CriterionReach} from "./criterion-reach.ts";

export type UrgencyTone = "replace" | "limit" | "watch" | "calm" | "quiet";
/** text: 카드에 그대로 쓰는 한 줄. short·detail: 좁은 목록에서 두 줄로 나눠 쓴다(교체 권장 / 기준의 89% · 약 3분 뒤 도달). */
export type Urgency = {tone: UrgencyTone; text: string; rank: number; seconds: number; short?: string; detail?: string};
/** 기준까지 남은 때. kind: rated는 정격 전류, review는 교체 검토 기준. */
export type ReachFact = {kind: "rated" | "review"; reach: CriterionReach; periodSeconds: number | null};

/** 교체 검토 기준을 이미 넘었거나, 최근 속도로 다음 이만큼의 측정 안에 넘으면 교체를 권장한다. */
export const REPLACE_WITHIN_MEASUREMENTS = 10;

export function replaceRecommended(fact: ReachFact | null): boolean {
  return !!fact && fact.kind === "review"
    && (fact.reach.when === "이미 넘음" || fact.reach.at - fact.reach.last <= REPLACE_WITHIN_MEASUREMENTS);
}

export function monitorUrgency(input: {group: FleetGroup | null; lead: FleetChange | null; all: FleetChange[];
  fact: ReachFact | null; rated: number | null; last: number | null; name: (change: FleetChange) => string}): Urgency {
  const {group, lead, all, fact, rated, last, name} = input;
  if (fact) {
    const share = Math.round(100 * fact.reach.lastValue / fact.reach.value);
    const limitName = fact.kind === "rated" ? "정격" : "교체 검토 기준";
    const offset = fact.reach.at - fact.reach.last;
    const seconds = fact.kind === "rated" ? offset / 1000 : offset * (fact.periodSeconds ?? 1);
    const when = fact.reach.when === "이미 넘음" ? limitName + "을 넘음" : limitName + "의 " + share + "% · " + fact.reach.when + " 도달";
    const brief = fact.reach.when === "이미 넘음" ? "기준을 넘음" : (fact.kind === "rated" ? "정격" : "기준") + "의 " + share + "% · " + fact.reach.when + " 도달";
    return replaceRecommended(fact) ? {tone: "replace", text: "교체 권장 · " + when, rank: 0, seconds, short: "교체 권장", detail: brief}
      : {tone: "limit", text: when, rank: 1, seconds};
  }
  if (!group || !lead) return {tone: "quiet", text: "변화 없음", rank: 4, seconds: Infinity};
  const going = [lead, ...all].find(change => ongoing(group, [change]));
  if (going) return {tone: "watch", text: name(going) + " 이어짐", rank: 2, seconds: Infinity};
  const share = rated && last !== null && last > 0 && group.unit === "A" ? " · 정격의 " + Math.round(100 * last / rated) + "%" : "";
  return {tone: "calm", text: "이어지는 변화 없음" + share, rank: 3, seconds: Infinity};
}
