import {measure} from "./chart-axis.ts";
import {acquisitionSpan} from "./time-axis.ts";
import type {ChangeFollowup} from "./change-evidence.ts";
import type {Pointed} from "./change-investigation.ts";
import {plainLabel} from "./change-story.ts";
import {clockText, dayText, spanText} from "./date-format.ts";
import {investigationHref, visibleSeries, type FleetChange, type FleetGroup, type FleetRead} from "./fleet-observation.ts";
import {assetOptionLabel, attentionLabel, type Asset, type Snapshot} from "./monitor.ts";
import type {PlaybackScope} from "./record-playback.ts";
import {DECISION_LABEL} from "./review-writes.ts";
import {investigationOriginUrl, routeUrl, systemUrl} from "./routes.ts";

export type MonitorQuestion = {
  assetId: string; name: string; signal: string; range: string; origin: string; reviewKey: string; scope: PlaybackScope | null;
  followup: ChangeFollowup | null; analyses: Record<string, ChangeFollowup>;
  savedJudgment: {label: string; note: string | null; at: string} | null; compareLoad?: boolean;
};
export type MonitorChatPoint = {point: Pointed; clear: () => void};
type Activity = {id: string; name: string; title: string; detail: string; href: string};
export type ChangeActivity = Activity & {kind: "change"; assetId: string; change: FleetChange; question: MonitorQuestion | null};
export type MonitorActivity = ChangeActivity | (Activity & {kind: "alert" | "analysis"});

/** The activity and the graph use the same visible representative change: the first change in the
 * order the findings come in, which is the change every screen of the asset starts from (a change
 * still going comes first; days the equipment ran differently come before the value changes inside
 * them). A signal change carries the change of operation it falls in (`during`), so the card states
 * both. */
export function monitorLead(changes: FleetChange[], until: number | null): FleetChange | null {
  if (until === null) return null;
  const visible = changes.filter(change => change.from <= until);
  const operations = visible.filter(change => change.kind === "operation");
  // 운전이 달라진 날들이 찾은 순서의 처음이면(그 안에서 값이 달라졌으면) 그 날들이 대표다.
  const head = changes[0];
  const lead = head?.kind === "operation" && head.from <= until ? head
    : visible.find(change => change.kind !== "operation") ?? operations.at(-1);
  if (!lead) return null;
  const during = lead.kind === "operation" ? null
    : operations.find(change => change.from <= lead.to && change.to >= lead.from) ?? null;
  return {...lead, to: Math.min(lead.to, until), during: during && {...during, to: Math.min(during.to, until)}};
}

/** 재생 중 판정은 위치보다 늦게 도착한다. 판정한 위치까지 이어지던 진동 변화는 그 뒤에 그래프가 그린
 * 측정까지 카드에 적는다: 마지막 값과 초기 대비 배수, 범위의 끝. 시작과 초기 값은 판정한 그대로다. */
export function caughtUp(lead: FleetChange, group: FleetGroup, until: number, analyzed: number | null): FleetChange {
  if (group.axis !== "acquisition" || analyzed === null || analyzed >= until || !lead.current) return lead;
  const last = visibleSeries(group, until).find(row => row.key === lead.key || row.channel === lead.channel)?.points.at(-1);
  if (!last || last.x <= lead.to) return lead;
  const ratio = last.value / lead.current.reference;
  const ratioLabel = ratio >= 1 ? ratio.toFixed(1) + "배" : (ratio * 100).toFixed(1) + "%";
  return {...lead, to: last.x, current: {...lead.current, value: last.value, ratioLabel}};
}

/** 부하가 바뀐 날들의 전류 구간별 측정 비율. */
export const shareText = (row: {name: string; before: number; after: number}) =>
  row.name + " 비중 " + Math.round(row.before * 100) + "% → " + Math.round(row.after * 100) + "%";

export function changeRange(change: FleetChange, axis: FleetGroup["axis"], period: number | null = null): string {
  // 부하 변화는 하루씩 견주었으므로 날짜로 적는다('9월 27일(일) ~ 10월 7일(수) · 11일').
  if (change.kind === "operation") return dayText(change.from, true) + " ~ " + dayText(change.to - 1, true)
    + " · " + Math.round((change.to - change.from) / 86_400_000) + "일";
  if (axis === "time") return change.from === change.to ? clockText(change.from) : spanText(change.from, change.to);
  return acquisitionSpan(change.from, change.to, period);
}

export function changeActivity(assetId: string, name: string, read: FleetRead, group: FleetGroup, change: FleetChange,
  scope: PlaybackScope | null, origin: string): ChangeActivity {
  const href = read.live ? change.href ?? read.href : investigationHref(assetId, group, scope?.until ?? null, change);
  const operation = change.kind === "operation";
  const title = operation ? "부하" : plainLabel(change.label, change.channel);
  const range = changeRange(change, group.axis, group.periodSeconds ?? null);
  const before = change.current?.reference ?? change.before, after = change.current?.value ?? change.after;
  const value = operation ? (change.shares?.[0] ? shareText(change.shares[0]) : "")
    : before !== null && after !== null ? `${measure(before, group.unit, 3)} → ${measure(after, group.unit, 3)}` : "";
  const withOrigin = (link: ChangeFollowup) => ({...link, href: investigationOriginUrl(link.href, new URL(href, origin).href)});
  const judged = change.reviewKey ? read.judgments?.[change.reviewKey] : null;
  return {kind: "change", assetId, name, id: JSON.stringify([assetId, change.ref ?? change.key, change.from, change.to]),
    // 언제부터 언제까지인지만 적는다. 저장·재생·관측 같은 출처 꼬리표는 사람이 판단할 일을 바꾸지 않는다.
    title: value ? `${title} · ${value}` : title, detail: range,
    href, change, question: change.reviewKey && !read.live ? {
      assetId, name, signal: title, range, origin: href, reviewKey: change.reviewKey, scope,
      followup: change.followup ? withOrigin(change.followup) : null,
      analyses: Object.fromEntries(Object.entries(change.analyses ?? {}).map(([key, link]) => [key, withOrigin(link)])),
      savedJudgment: judged ? {label: judged.closed ? "검토 종료" : judged.decision ? DECISION_LABEL[judged.decision] : "확인함", note: judged.note, at: judged.at} : null,
      compareLoad: change.compareLoad,
    } : null};
}

const RECEIPT_ALERTS = new Set(["source-connection-lost", "source-no-new-data", "source-delayed", "source-flow-error", "collection-worker-error"]);

export function monitorActivities(snapshot: Pick<Snapshot, "assessedAt" | "operationsAttention" | "analyses">,
  assets: Asset[], changes: ChangeActivity[], replaying: boolean): MonitorActivity[] {
  const active = new Map(assets.map(asset => [asset.assetId, asset]));
  const alerts = new Map<string, MonitorActivity>();
  for (const item of snapshot.operationsAttention?.items ?? []) {
    const asset = item.assetId ? active.get(item.assetId) : null;
    if (!asset || asset.flow === "stored-history" || !item.code || !RECEIPT_ALERTS.has(item.code)) continue;
    // The feed is a view of current issues. Repeated reads don't create new events.
    const id = JSON.stringify([item.assetId, item.sourceId]);
    if (alerts.has(id)) continue;
    alerts.set(id, {id: item.id, kind: "alert", name: assetOptionLabel(assets, asset.assetId), title: attentionLabel(item),
      detail: asset.lastReceivedAt ? "마지막 수신 " + clockText(asset.lastReceivedAt) : "연결 상태 확인",
      href: systemUrl(item.destination === "system" ? "status" : "connections")});
  }
  const completed = new Map<string, MonitorActivity>();
  const assessedAt = Date.parse(snapshot.assessedAt ?? "");
  // Completion time is a wall-clock event. It has no position in stored-record playback.
  if (!replaying && snapshot.analyses.available && Number.isFinite(assessedAt)) {
    for (const item of snapshot.analyses.records) {
      const at = Date.parse(item.completedAt ?? "");
      if (!active.has(item.assetId) || completed.has(item.assetId) || !Number.isFinite(at) || at > assessedAt || assessedAt - at > 86_400_000) continue;
      const href = routeUrl({page: "investigations", assetId: item.assetId, tab: "summary", method: null, data: null})
        + "#" + encodeURIComponent("record-" + item.evidenceId);
      completed.set(item.assetId, {id: JSON.stringify([item.runId, item.evidenceId]), kind: "analysis", name: assetOptionLabel(assets, item.assetId),
        title: item.kind === "phase" ? "3상 분석 결과 저장" : "측정 파일 분석 결과 저장", detail: clockText(at), href});
    }
  }
  return [...alerts.values(), ...changes, ...completed.values()];
}
