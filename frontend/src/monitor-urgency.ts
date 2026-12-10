/** 모니터링 목록에서 어느 설비부터 볼지: 기준에 다가가는 것, 변화가 이어지는 것, 변화가 끝난 것 순서.
 * 각 설비에 한 줄로 그 까닭을 적는다(정격의 86% · 약 1.8일 뒤 도달, 이어지는 변화 없음 · 정격의 49%). */
import {ongoing, type FleetChange, type FleetGroup} from "./fleet-observation.ts";
import type {CriterionReach} from "./criterion-reach.ts";

export type UrgencyTone = "replace" | "limit" | "watch" | "calm" | "quiet";
/** text: 카드에 그대로 쓰는 한 줄. short·detail: 좁은 목록에서 두 줄로 나눠 쓴다(교체 권장 / 기준의 89% · 약 3분 뒤 도달). */
export type Urgency = {tone: UrgencyTone; text: string; rank: number; seconds: number; short?: string; detail?: string};
/** 기준까지 남은 때(서버가 계산하고 말로 옮긴 판단). periodSeconds는 진동 측정 간격으로, 급한 순서를 정할 때만 쓴다. */
export type ReachFact = {reach: CriterionReach; periodSeconds: number | null};

export function monitorUrgency(input: {group: FleetGroup | null; lead: FleetChange | null; all: FleetChange[];
  fact: ReachFact | null; rated: number | null; last: number | null; name: (change: FleetChange) => string;
  /** 재생 중이면 그 위치: 변화가 이 위치까지 닿으면 이어지는 변화다(기록 끝과 견주면 재생 중에는 늘 끝난 변화였다). */
  until?: number | null}): Urgency {
  const {group, lead, all, fact, rated, last, name, until = null} = input;
  if (fact) {
    const {reach} = fact;
    const seconds = reach.kind === "rated" ? reach.offset : reach.offset * (fact.periodSeconds ?? 1);
    return reach.verdict ? {tone: "replace", text: reach.verdict + " · " + reach.status, rank: 0, seconds, short: reach.verdict, detail: reach.brief}
      : {tone: "limit", text: reach.status, rank: 1, seconds};
  }
  if (!group || !lead) return {tone: "quiet", text: "변화 없음", rank: 4, seconds: Infinity};
  const going = [lead, ...all].find(change => ongoing(group, [change], until ?? group.record.to));
  if (going) return {tone: "watch", text: name(going) + " 이어짐", rank: 2, seconds: Infinity};
  const share = rated && last !== null && last > 0 && group.unit === "A" ? " · 정격의 " + Math.round(100 * last / rated) + "%" : "";
  return {tone: "calm", text: "이어지는 변화 없음" + share, rank: 3, seconds: Infinity};
}
