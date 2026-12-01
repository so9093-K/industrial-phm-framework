/** Why one result went over its model's threshold: the signals that raised its score, each with the
 * value that raised it most and where that value sits against the model's reference period. */
import {against} from "./analysis-messages.ts";
import {measurementName, plainLabel} from "./change-story.ts";
import {measure, significant} from "./chart-axis.ts";
import {groupHistory, readSignalNames, readTrends, type HistoryGroup, type SignalNames} from "./history.ts";
import {readComparison} from "./model-comparison.ts";
import type {ModelBinding, ModelRun} from "./model-evidence.ts";
import {withObservation} from "./observation-context.ts";
import {assetTabUrl, investigationOriginUrl} from "./routes.ts";
import {scoreRaisers} from "./score-raisers.ts";
import {focusParams, MAX_SPAN_MS, windowParams, type SourceFocus} from "./signal-selection.ts";

export type ReasonRow = {
  signal: string; name: string; share: number; feature: string; statistic: string;
  value: number | null; unit: string | null; learned: {low: number; high: number} | null;
  focus?: SourceFocus;
};
export type ScoreReason = {rows: ReasonRow[]; rest: {signals: number; share: number} | null};
type Measured = {feature: string; label: string; current: number; unit?: string | null; learned?: {low: number; high: number} | null};

const SHOWN = 3;

/** The first three signals that raised the score and one line for the rest, or null without parts. */
export function scoreReason(contributions: unknown, measured: Measured[], names: SignalNames | null,
  history?: ReadonlyMap<string, HistoryGroup>): ScoreReason | null {
  const every = scoreRaisers(contributions, Infinity);
  if (!every.length) return null;
  const rows = every.slice(0, SHOWN).map((raiser): ReasonRow => {
    const found = measured.find((item) => item.feature === raiser.feature);
    const named = names?.get(raiser.signal);
    const group = history?.get(raiser.signal);
    const label = plainLabel(found?.label ?? raiser.feature, raiser.feature);
    const featureIsSignal = raiser.signal === raiser.feature;
    const statistic = featureIsSignal ? "" : label.startsWith(raiser.signal + " ") ? label.slice(raiser.signal.length + 1) : label;
    return {signal: raiser.signal, name: measurementName(named?.label ?? (featureIsSignal ? label : raiser.signal)), share: raiser.share, feature: raiser.feature,
      statistic: statistic.replace(/ \((?:RMS|표준편차|피크-피크)\)$/u, ""),
      value: found?.current ?? null, unit: group?.unit ?? found?.unit ?? named?.unit ?? null, learned: found?.learned ?? null,
      ...(group ? {focus: {source: group.sourceId, point: group.pointId, interpretation: group.interpretationId}} : {})};
  });
  const share = 100 - rows.reduce((sum, row) => sum + row.share, 0);
  return {rows, rest: every.length > rows.length && share > 0 ? {signals: every.length - rows.length, share} : null};
}

/** "표준편차 3.92 A · 학습 범위(0.122~1.22 A)보다 높음": 모델이 정상으로 배운 기간의 값과 견준다. */
export function reasonRangeText(row: ReasonRow): string | null {
  if (!row.learned || row.value === null) return null;
  const span = "학습 범위(" + significant(row.learned.low) + "~" + measure(row.learned.high, row.unit) + ")";
  return {above: span + "보다 높음", below: span + "보다 낮음", inside: span + " 안"}[against(row.value, row.learned)];
}

function historyWindow(run: ModelRun) {
  if (run.evidenceKind !== "history-window") return null;
  const {window_start, window_end, snapshot_id} = run.inputReference;
  if (typeof window_start !== "string" || typeof window_end !== "string" || typeof snapshot_id !== "number"
    || !Number.isSafeInteger(snapshot_id) || snapshot_id < 0) return null;
  const span = {from: Date.parse(window_start), to: Date.parse(window_end)};
  const length = span.to - span.from;
  return length >= 1000 && length <= MAX_SPAN_MS
    ? {span, query: {from: window_start, to: window_end}, snapshot: snapshot_id} : null;
}

/** Reopen the exact source, measuring point, interpretation and input period of the chosen result. */
export function scoreHistoryHref(run: ModelRun, row: ReasonRow, currentHref: string): string | null {
  const input = historyWindow(run);
  if (!input || !row.focus || row.focus.source !== run.sourceId || row.focus.point !== run.pointId) return null;
  const current = new URL(currentHref);
  // An observation's frozen snapshot is its return context. If it differs, the model's original-input view can still be opened.
  if (current.searchParams.get("observation_asset") === run.assetId && current.searchParams.has("observation_snapshot")
    && Number(current.searchParams.get("observation_snapshot")) !== input.snapshot) return null;
  const url = new URL(assetTabUrl(run.assetId, "signals", null, null, row.signal), current);
  const params = {...windowParams(input.span, input.span), ...focusParams(row.focus), model_binding: run.bindingId, model_position: String(run.position)};
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  const context = withObservation(url.href, currentHref, run.assetId);
  const target = new URL(investigationOriginUrl(context, currentHref), current);
  target.searchParams.set("observation_asset", run.assetId);
  target.searchParams.set("observation_snapshot", String(input.snapshot));
  return target.pathname + target.search;
}

/** Read the selected result's values and the model's reference ranges, then name what raised it. */
export async function readScoreReason(binding: ModelBinding, run: ModelRun, signal: AbortSignal): Promise<ScoreReason | null> {
  const ranked = scoreRaisers(run.output.feature_contributions, SHOWN);
  if (!ranked.length) return null;
  const stored = historyWindow(run);
  const names = binding.stepKind === "history-window" ? readSignalNames(binding.assetId) : Promise.resolve(null);
  const signals = stored ? readTrends(run.assetId, ranked.map(row => row.signal), stored.query, "latest", signal,
    run.sourceId, stored.snapshot).catch(() => null) : Promise.resolve(null);
  const [comparison, labels, measured] = await Promise.all([readComparison(binding, run, null, signal), names, signals]);
  const history = new Map<string, HistoryGroup>();
  for (const [channel, trend] of measured ?? []) {
    const groups = groupHistory(trend).filter(group => group.sourceId === run.sourceId && group.pointId === run.pointId
      && group.buckets.some(bucket => bucket.usableCount > 0));
    if (groups.length === 1) history.set(channel, groups[0]);
  }
  return scoreReason(run.output.feature_contributions, comparison.features, labels, history);
}
