<script lang="ts">
  import {clockText} from "../date-format";
  import {exposeAnalysis} from "../analysis-readout.svelte";
  import SignalGroupChart from "./SignalGroupChart.svelte";
  import {observationSnapshot,withObservation} from "../observation-context";
  import AnalysisControls from "./AnalysisControls.svelte";
  import TimeRange from "./TimeRange.svelte";
  import SourceIdentity from "./SourceIdentity.svelte";
  import {onMount, tick} from "svelte";
  import {sourceSummary,readSourceNames, sourceLabel} from "../operations-status";
  import {measure} from "../chart-axis";
  import ValueAxis from "./ValueAxis.svelte";
  import XAxis from "./XAxis.svelte";
  import StatusNotice from "./StatusNotice.svelte";
  import {assetTabUrl, systemUrl} from "../routes";
  import {propertyLabel} from "../format";
  import {
    groupHistory, latestUnit, phaseSiblings, readChannels, recordEnd, readTrends, signalChart, signalName, valueRange, RANGE_PRESETS,
    type ChannelList, type ChartFrame, type HistoryGroup, type HistoryTrend, type RangePreset, type SignalChart, type TimeAnchor,
  } from "../history";
  import {
    atFinest, covers, EDGE_MS, focusFrom, focusGroups, focusParams, type SourceFocus, periodParams, periodsBefore, pickFrom, previousSpan, snapInside, snapSpan, summarize, zoomWindow, windowParams, MAX_SPAN_MS,
    type Span,
  } from "../signal-selection";
  import {defaultChannel} from "../summary-defaults";
  import {spanStatement} from "../analysis-messages";
  import {changeRef} from "../analysis-chat";
  // The source's own quality code, said in words; an unknown code stays as recorded.
  const QUALITY: Record<string, string> = {good: "양호", bad: "불량", uncertain: "불확실", unknown: "기록 없음"};

  type LoadState = "idle" | "loading" | "ready" | "empty" | "failed";
  type Props = {assetId: string};
  let {assetId}: Props = $props();
  let sources: Map<string, string> = $state(new Map());
  $effect(() => { void readSourceNames().then((value) => sources = value); });

  let channelState: LoadState = $state("loading");
  let trendState: LoadState = $state("idle");
  let channels: ChannelList | null = $state(null);
  let trend: HistoryTrend | null = $state(null);
  let error = $state("");
  const params = new URLSearchParams(location.search);
  const chosenRange = params.get("monitor_range");
  const chosenAnchor = params.get("monitor_anchor");
  let selectedChannel = $state(params.get("monitor_channel") ?? "");
  // Signals drawn under the chosen one on the same time axis; a pick or a zoom applies to all.
  const MAX_COMPANIONS = 5;
  let companions: string[] = $state((params.get("monitor_with") ?? "").split(",").filter(Boolean).slice(0, MAX_COMPANIONS));
  let companionTrends: Record<string, HistoryTrend> = $state({});
  // A window chosen on the chart (zoom) replaces the preset; anything unreadable shows all.
  function chosenWindow(): Span | null {
    if (chosenRange !== "window") return null;
    const from = Date.parse(params.get("monitor_from") ?? ""), to = Date.parse(params.get("monitor_to") ?? "");
    return Number.isFinite(from) && Number.isFinite(to) && to - from >= 1000 && to - from <= MAX_SPAN_MS ? {from, to} : null;
  }
  // 기간 비교·신호 관계는 살펴본 구간을 그대로 확대 범위로 넘긴다. 그 구간만 보이면 직전 구간과 견줄 수 없어
  // 앞(같은 길이)과 뒤를 함께 연다. 사람이 직접 고른 확대 범위는 그대로 둔다.
  function withContext(window: Span | null, pick: Span | null): Span | null {
    if (!window || !pick || Math.abs(window.from - pick.from) > 60_000 || Math.abs(window.to - pick.to) > 60_000) return window;
    return zoomWindow(pick) ?? window;
  }
  const initialZoom = withContext(chosenWindow(), pickFrom(params.get("monitor_pick")));
  let zoom: Span | null = $state(initialZoom);
  // Without a chosen window the whole stored record shows, so a 4-hour file fills the chart.
  let range: RangePreset | "window" = $state(initialZoom ? "window" : RANGE_PRESETS.find((item) => item === chosenRange) ?? "all");
  // A picked moment or span stays while the signal changes, so the same time can be read on another signal.
  let picked: Span | null = $state(null);
  let drag: {key: string; from: number; to: number; x: number} | null = $state(null);
  // One card per source chart; a pick scrolls to the card under the chart that was clicked.
  const cards: Record<string, HTMLElement | null> = {};
  // A moment or span handed over from another screen (a scatter point, a departure) is picked once the chart loads.
  let pending = pickFrom(params.get("monitor_pick"));
  // 요약의 특이사항(summary_change)이 이 신호의 변화면, 고른 구간이 없을 때 그 변화 구간을 골라 둔다.
  let changeSpan: Span | null = $state(null);
  let changeChecked = false;
  function summaryChange(channel: string): Span | null {
    const ref = changeRef(location.search), label = new URLSearchParams(location.search).get("summary_label");
    // 요약은 기록 위치의 열쇠(해시)를 넘기기도 해, 특이사항 이름으로도 이 신호의 변화인지 본다.
    const named = !!label && (label === channel || label === channels?.names.get(channel)?.label);
    if (ref?.kind !== "history" || (ref.key !== channel && !ref.key.endsWith(":" + channel) && !named)) return null;
    const from = Date.parse(ref.start), to = Date.parse(ref.end);
    return Number.isFinite(from) && Number.isFinite(to) && from < to ? {from, to} : null;
  }
  let anchor: TimeAnchor = $state(chosenAnchor === "now" ? "now" : "latest");
  let channelAbort: AbortController | null = null;
  let trendAbort: AbortController | null = null;
  // A source (and point) handed over from another screen, e.g. a scatter point's own record.
  let focus: SourceFocus | null = $state(focusFrom(params));
  const groups = $derived.by(() => {
    const current: HistoryTrend | null = trend;
    return focusGroups(current ? groupHistory(current) : [], focus);
  });
  // Every stored source, so a focused one still reads apart from those it was shown with.
  const shownSources = $derived(trend ? groupHistory(trend).map((group) => group.sourceId) : []);
  const companionGroups = $derived.by(() => companions.flatMap((id) => {
    const read: HistoryTrend | undefined = companionTrends[id];
    return read ? focusGroups(groupHistory(read), focus?{source:focus.source,...("point" in focus?{point:focus.point}:{})}:null).map((group) => ({id, group})) : [];
  }));
  const unitOf = (id: string, group: HistoryGroup): string | null => group.unit ?? channels?.names.get(id)?.unit ?? null;
  // With companions every chart starts at one instant, and like units share one value range.
  const frame = $derived.by((): ChartFrame => {
    const current: HistoryTrend | null = trend;
    if (!current || !companionGroups.length) return {};
    const drawn = [...groups.map((group) => ({group, unit: unitOf(selectedChannel, group)})),
      ...companionGroups.map(({id, group}) => ({group, unit: unitOf(id, group)}))];
    const firsts = drawn.flatMap(({group}) => group.buckets.filter((b) => b.usableCount > 0 && b.mean !== null)
      .slice(0, 1).map((b) => Date.parse(b.bucketStart)));
    const start = Math.max(Date.parse(current.startAt), firsts.length ? Math.min(...firsts) : Date.parse(current.startAt));
    const units = new Set(drawn.map((item) => item.unit));
    const ranges = drawn.map(({group}) => valueRange(group)).filter((range) => range !== null);
    const shared = units.size === 1 && !units.has(null) && ranges.length
      ? {low: Math.min(...ranges.map((range) => range.low)), high: Math.max(...ranges.map((range) => range.high))} : undefined;
    return {start, range: shared};
  });
  const siblings = $derived.by(() => {
    const listed: ChannelList | null = channels;
    return listed ? phaseSiblings(listed.ids, selectedChannel).filter((id) => !companions.includes(id)) : [];
  });

  // 화면의 시각은 분까지. 초는 표의 원본 시각에서만 본다.
  const recorded = (at: string | null) => at ? clockText(at) : "관측 시각 없음";

  async function loadChannels() {
    channelAbort?.abort();
    trendAbort?.abort();
    const request = new AbortController();
    channelAbort = request;
    channels = null;
    trend = null;
    channelState = "loading";
    trendState = "idle";
    error = "";
    try {
      const result = await readChannels(assetId, request.signal);
      if (request.signal.aborted) return;
      channels = result;
      if (!result.ids.length) {
        channelState = "empty";
        return;
      }
      if (!result.ids.includes(selectedChannel)) selectedChannel = await defaultChannel(assetId, result.ids, request.signal);
      if (request.signal.aborted) return;
      companions = companions.filter((id) => result.ids.includes(id) && id !== selectedChannel);
      channelState = "ready";
      rememberChannel();
      await loadTrend();
    } catch (cause: unknown) {
      if (request.signal.aborted) return;
      channelState = "failed";
      error = cause instanceof Error ? cause.message : "저장 신호 목록을 읽을 수 없습니다.";
    }
  }

  function rememberChannel() {
    const url = new URL(location.href);
    url.searchParams.set("monitor_asset", assetId);
    url.searchParams.set("monitor_channel", selectedChannel);
    if (companions.length) url.searchParams.set("monitor_with", companions.join(","));
    else url.searchParams.delete("monitor_with");
    url.searchParams.delete("record_key");
    url.searchParams.set("monitor_range", range);
    url.searchParams.set("monitor_anchor", anchor);
    if (range === "window" && zoom) {
      url.searchParams.set("monitor_from", new Date(zoom.from).toISOString());
      url.searchParams.set("monitor_to", new Date(zoom.to).toISOString());
    } else {url.searchParams.delete("monitor_from"); url.searchParams.delete("monitor_to");}
    url.searchParams.delete("monitor_source"); url.searchParams.delete("monitor_point"); url.searchParams.delete("monitor_interpretation");
    for (const [key, value] of Object.entries(focus ? focusParams(focus) : {})) url.searchParams.set(key, value);
    const selection=picked??pending;
    if(selection)url.searchParams.set("monitor_pick",new Date(selection.from).toISOString()+"~"+new Date(selection.to).toISOString());
    else url.searchParams.delete("monitor_pick");
    history.replaceState(history.state, "", url);
  }

  function changeChannel(value: string) {
    if (!channels?.ids.includes(value)) return;
    selectedChannel = value; if(focus) focus={...focus,interpretation:undefined};
    companions = companions.filter((id) => id !== value);
    rememberChannel();
    void loadTrend();
  }
  function setCompanions(ids: string[]) {
    companions = [...new Set(ids)].filter((id) => id !== selectedChannel && channels?.ids.includes(id)).slice(0, MAX_COMPANIONS);
    rememberChannel();
    void loadTrend();
  }

  async function loadTrend() {
    trendAbort?.abort();
    const request = new AbortController();
    trendAbort = request;
    trend = null;
    error = "";
    trendState = "loading";
    try {
      const chosen = range === "window" && zoom
        ? {from: new Date(zoom.from).toISOString(), to: new Date(zoom.to).toISOString()} : null;
      // The chosen signal and its companions are read together, so all share one window and grid.
      const together = await readTrends(assetId, [selectedChannel, ...companions], chosen ?? (range === "window" ? "all" : range),
        anchor, request.signal, focus?.source ?? null, observationSnapshot(new URLSearchParams(location.search),assetId));
      if (request.signal.aborted) return;
      const result = together.get(selectedChannel)!;
      trend = result;
      companionTrends = Object.fromEntries(companions.flatMap((id) => { const own = together.get(id); return own ? [[id, own]] : []; }));
      trendState = result.buckets.length || result.latest.length ? "ready" : "empty";
      const read = {from: Date.parse(result.startAt), to: Date.parse(result.endAt)};
      const step = result.bucketSeconds ? result.bucketSeconds * 1000 : null;
      if (!changeChecked) {
        changeChecked = true;
        const change = summaryChange(selectedChannel);
        if (change) { changeSpan = snapSpan(change.from, change.to, read.from, read.to, step); if (!pending && !picked) pending = change; }
      }
      if (pending) {
        picked = snapSpan(pending.from, pending.to, read.from, read.to, step);
        pending = null;
      } else if (picked && (picked.to <= read.from || picked.from >= read.to)) {
        // A pick wholly outside the new range (e.g. after switching to the last 15 minutes) is dropped.
        picked = null;
      } else if (picked && covers(read, picked)) {
        // A new window has its own buckets; the shown span stays exactly the buckets summed.
        picked = snapInside(picked, read.from, read.to, step);
      }
      rememberChannel();
    } catch (cause: unknown) {
      if (request.signal.aborted) return;
      trendState = "failed";
      error = cause instanceof Error ? cause.message : "선택한 신호 이력을 읽지 못했습니다.";
    }
  }

  // The read window and its bucket grid: buckets start at the window start and share one width.
  const grid = $derived.by(() => {
    const current: HistoryTrend | null = trend;
    if (!current) return null;
    const from = Date.parse(current.startAt), to = Date.parse(current.endAt);
    const step = current.bucketSeconds ? current.bucketSeconds * 1000 : null;
    return {from, to, step, slots: step ? Math.max(1, Math.round((to - from) / step)) : 0};
  });
  // One bucket picked by a tap reads as a moment; a dragged span reads as a period.
  const single = $derived.by(() => {
    const span: Span | null = picked, step = grid?.step ?? null;
    return span !== null && step !== null && span.to - span.from <= step * 1.001;
  });
  function timeAt(event: PointerEvent, chart: SignalChart): number {
    const box = (event.currentTarget as Element).getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (event.clientX - box.left) / Math.max(box.width, 1)));
    return chart.start + ratio * (chart.end - chart.start);
  }
  function press(event: PointerEvent, key: string, chart: SignalChart) {
    if (event.button !== 0) return;
    (event.currentTarget as Element).setPointerCapture(event.pointerId);
    const at = timeAt(event, chart);
    drag = {key, from: at, to: at, x: event.clientX};
  }
  function slide(event: PointerEvent, chart: SignalChart) {
    if (drag) drag = {...drag, to: timeAt(event, chart)};
  }
  async function release(event: PointerEvent, chart: SignalChart) {
    const current = drag;
    drag = null;
    if (!current || !grid) return;
    if (Math.abs(event.clientX - current.x) > 6) {
      picked = snapSpan(current.from, timeAt(event, chart), grid.from, grid.to, grid.step);
    } else {
      // A tap picks the nearest drawn bucket, so the card always has a value to show.
      const at = timeAt(event, chart);
      const nearest = chart.marks.reduce((best, mark) =>
        Math.abs(Date.parse(mark.bucket.bucketStart) - at) < Math.abs(Date.parse(best.bucket.bucketStart) - at) ? mark : best);
      const start = Date.parse(nearest.bucket.bucketStart);
      picked = snapSpan(start, start, grid.from, grid.to, grid.step);
    }
    await tick();
    cards[current.key]?.scrollIntoView({block: "nearest"});
  }
  // The read window's slots the picked moment or span starts and ends in; without a pick both sit
  // at the last slot, where a single moment slider used to rest.
  const slots = $derived.by(() => {
    const span: Span | null = picked;
    if (!grid?.step) return null;
    const last = grid.slots - 1, step = grid.step;
    if (!span) return {start: 0, end: last};
    const start = Math.min(last, Math.max(0, Math.floor((span.from - grid.from) / step + 1e-6)));
    return {start, end: Math.min(last, Math.max(start, Math.ceil((span.to - grid.from) / step - 1e-6) - 1))};
  });
  /** A moment or span picked with two sliders, for a keyboard or a touch screen where dragging is
   * hard: a moment moves with the start, moving the end past it stretches it to a span, and a
   * span keeps its end while its start moves. */
  function scrubTo(edge: "start" | "end", slot: number) {
    if (!grid?.step || !slots) return;
    const start = edge === "start" ? Math.min(slot,slots.end) : slots.start;
    const end = edge === "end" ? Math.max(slot,slots.start) : slots.end;
    picked={from:grid.from+start*grid.step,to:grid.from+(end+1)*grid.step};
    rememberChannel();
  }

  const slotTime = (slot: number) => grid ? recorded(new Date(grid.from + slot * (grid.step ?? 0)).toISOString()) : "";
  function zoomTo(span: Span) {
    const window = zoomWindow(span);
    if (!window) return;
    zoom = window; range = "window";
    rememberChannel(); void loadTrend();
  }
  function unzoom() {
    zoom = null; range = "all";
    rememberChannel(); void loadTrend();
  }
  function shade(chart: SignalChart, span: Span): {x: number; width: number} | null {
    const from = Math.max(span.from, chart.start), to = Math.min(span.to, chart.end);
    if (to <= from) return null;
    const x = (at: number) => ((at - chart.start) / (chart.end - chart.start)) * chart.width;
    return {x: x(from), width: Math.max(x(to) - x(from), 2)};
  }
  function contextParams():Record<string,string> {
    const window=zoom??(picked?zoomWindow(picked):null);
    return window?windowParams(window,picked):{};
  }
  function linkTo(href: string, extra: Record<string, string>, group?:HistoryGroup): string {
    const url = new URL(href, location.origin);
    const target=group?{source:group.sourceId,point:group.pointId,interpretation:group.interpretationId}:focus;
    for (const [key, value] of Object.entries({...contextParams(),...(target?focusParams(target):{}), ...extra})) url.searchParams.set(key, value);
    return withObservation(url.href,location.href,assetId);
  }
  const spanText = (span: Span) => span.to - span.from < 1000 ? recorded(new Date(span.from).toISOString())
    : recorded(new Date(span.from).toISOString()) + " ~ " + recorded(new Date(span.to).toISOString());
  const finest = $derived.by(() => { const current: HistoryTrend | null = trend; return current ? atFinest(current.buckets) : false; });
  function change(now: number | null, before: number | null, unit: string | null): string {
    if (now === null || before === null) return "";
    const diff = now - before;
    return (diff > 0 ? "+" : diff < 0 ? "−" : "") + measure(Math.abs(diff), unit);
  }

  onMount(() => {
    void loadChannels();
    return () => {
      channelAbort?.abort();
      trendAbort?.abort();
    };
  });

  /** 화면 결론과 AI가 읽는 결론: 고른 구간(없으면 조회 기간)의 평균을 직전 같은 길이 구간과 견준다. */
  const statement = $derived.by(() => {
    const current: HistoryTrend | null = trend, group = groups[0];
    if (!current || !group) return null;
    const whole = {from: Date.parse(current.startAt), to: Date.parse(current.endAt)};
    const span: Span = picked ?? whole;
    // 요약 화면의 링크가 넘긴 구간은 다른 칸 폭으로 맞춰져 한 칸까지 어긋날 수 있다.
    const near = Math.max(EDGE_MS, (grid?.step ?? 0) * 1.001);
    const same = (a: Span | null, b: Span) => !!a && Math.abs(a.from - b.from) <= near && Math.abs(a.to - b.to) <= near;
    const spanName = !picked ? "조회 기간" : same(changeSpan, picked) ? "변화 구간" : single ? "선택 시점" : "선택 구간";
    const earlier = picked && grid && covers(grid, previousSpan(span)) ? previousSpan(span) : null;
    const companions = companionGroups.filter((item) => item.group.sourceId === group.sourceId && item.group.pointId === group.pointId)
      .map((item) => ({name: signalName(channels?.names, item.id), unit: unitOf(item.id, item.group),
        now: summarize(item.group, span), before: earlier ? summarize(item.group, earlier) : null}));
    const told = spanStatement(signalName(channels?.names, selectedChannel), spanName, unitOf(selectedChannel, group),
      summarize(group, span), earlier ? summarize(group, earlier) : null, companions);
    return told && {...told, spanName: picked ? spanName : null};
  });

  exposeAnalysis(() => {
    if (trendState !== "ready" || !trend || !groups.length) return null;
    const span = picked ?? {from: Date.parse(trend.startAt), to: Date.parse(trend.endAt)};
    const read = [...groups.map((group) => ({id: selectedChannel, group})), ...companionGroups];
    return {
      ...(statement ? {"결론": statement.headline} : {}),
      ...(statement?.evidence ? {"함께 본 신호": statement.evidence} : {}),
      "조회 범위": spanText(span),
      ...Object.fromEntries(read.slice(0, 4).map(({id, group}, index) => {
        const value = summarize(group, span);
        const unit = unitOf(id, group);
        const name = signalName(channels?.names, id);
        const source = sourceLabel(sources, group.sourceId, shownSources);
        return [`신호 ${index + 1}`, value?.mean == null ? `${name} · ${source} · 측정 없음`
          : `${name} · ${source}${group.pointId ? " · " + group.pointId : ""} · 평균 ${measure(value.mean, unit)} · 범위 ${measure(value.minimum ?? value.mean, unit)} ~ ${measure(value.maximum ?? value.mean, unit)}`];
      })),
    };
  });
</script>

{#snippet plot(chart: SignalChart, key: string, label: string, unit: string | null)}
  <ValueAxis ticks={chart.ticks} height={chart.height} {unit}>
  <svg viewBox={"0 0 " + chart.width + " " + chart.height} preserveAspectRatio="none" role="img"
    aria-label={label + "의 시간 구간별 평균과 최소~최대. " + recorded(new Date(chart.start).toISOString()) + "부터 " + recorded(new Date(chart.end).toISOString()) + "까지. 빈 곳은 기록이 없는 구간입니다."}>
    {#each chart.ticks as tick (tick.value)}<line x1="0" x2={chart.width} y1={tick.y} y2={tick.y} class="grid" />{/each}
    {#each chart.marks as mark (mark.bucket.bucketStart)}
      <line x1={mark.x} x2={mark.x} y1={mark.min} y2={mark.max} class="range" />
      <line x1={mark.x - 3} x2={mark.x + 3} y1={mark.mean} y2={mark.mean} class="mean" />
    {/each}
    {#if picked}{@const band = shade(chart, picked)}{#if band}<rect x={band.x} y="0" width={band.width} height={chart.height} class="picked" />{/if}{/if}
    {#if drag?.key === key}{@const band = shade(chart, {from: Math.min(drag.from, drag.to), to: Math.max(drag.from, drag.to)})}{#if band}<rect x={band.x} y="0" width={band.width} height={chart.height} class="dragging" />{/if}{/if}
    <path d={chart.path} class="line" />
    {#if picked && single}
      {@const mark = chart.marks.find((item) => Math.abs(Date.parse(item.bucket.bucketStart) - (picked?.from ?? 0)) < EDGE_MS)}
      {#if mark}<line x1={mark.x} x2={mark.x} y1="0" y2={chart.height} class="cursor" />
        <line x1={mark.x} x2={mark.x} y1={mark.mean} y2={mark.mean} class="dot" />{/if}
    {/if}
    <path d={"M0 0 V" + chart.height + " H" + chart.width} class="axis" />
    <rect x="0" y="0" width={chart.width} height={chart.height} class="hit" role="presentation"
      onpointerdown={(event) => press(event, key, chart)} onpointermove={(event) => slide(event, chart)}
      onpointerup={(event) => void release(event, chart)} onpointercancel={() => drag = null} />
  </svg>
  {#snippet footer()}<XAxis lo={chart.start} hi={chart.end} scale={{kind: "clock"}} />
    <p class="plot-key">평균선 · 최소–최대 범위 · 공백: 측정 없음</p>
    {#if grid?.step && grid.slots>1 && slots}<TimeRange slots={grid.slots} start={slots.start} end={slots.end} active={picked!==null} label={slotTime} onChange={scrubTo} onClear={()=>picked=null}/>{/if}
  {/snippet}
  </ValueAxis>
{/snippet}

{#snippet pick(group: HistoryGroup, span: Span, unit: string | null)}
  {@const now = summarize(group, span)}
  {@const before = grid && covers(grid, previousSpan(span)) ? summarize(group, previousSpan(span)) : null}
  {@const periods = periodsBefore(span)}
  <section class="pick" bind:this={cards[group.key]} aria-label={(single ? "선택한 시점" : "선택한 구간") + " · " + sourceLabel(sources, group.sourceId, shownSources)}>
    <div class="pick-head"><h4>{statement?.spanName ?? (single ? "선택 시점" : "선택 구간")}</h4><span>{spanText(span)}</span></div>
    {#if !now || now.mean === null}
      <p>선택한 {single ? "시점" : "구간"}에 쓸 수 있는 측정이 없습니다. 빈 곳을 0으로 채우지 않습니다.</p>
    {:else}
      <p class="pick-value">평균 <strong>{measure(now.mean, unit)}</strong> · 측정 {now.usable.toLocaleString("ko-KR")}개
        {#if now.minimum !== null && now.maximum !== null}<span> · 최소~최대 {measure(now.minimum, null)}~{measure(now.maximum, unit)}</span>{/if}</p>
      {#if before?.mean != null}
        <p>직전 구간 대비 <strong>{change(now.mean, before.mean, unit)}</strong> · 직전 구간 평균 {measure(before.mean, unit)}</p>
      {:else if grid && !covers(grid, previousSpan(span))}
        <p class="context">바로 앞 같은 길이 기간은 지금 그래프 범위 밖입니다. 두 기간 비교에서 확인하세요.</p>
      {:else}
        <p class="context">바로 앞 같은 길이 기간에는 쓸 수 있는 측정이 없습니다.</p>
      {/if}
    {/if}
    {#if companionGroups.length}<div class="with-values"><p>같은 {single?"시점":"구간"}의 관련 신호 평균</p><dl>
      {#each companionGroups as item(item.id+item.group.key)}{@const read=summarize(item.group,span)}
        <div><dt>{signalName(channels?.names,item.id)}</dt><dd>{read?.mean!=null?measure(read.mean,unitOf(item.id,item.group)):"측정 없음"}</dd></div>
      {/each}
    </dl></div>{/if}
    {#if grid && !covers(grid, span)}<p class="context">선택한 {single ? "시점" : "구간"}의 일부가 지금 그래프 범위 밖이라 범위 안의 측정만 합했습니다.</p>{/if}
    {#if now&&(now.missing||now.nonGood||now.conflict)}<p class="context">결측 {now.missing} · 품질 불량 {now.nonGood} · 값 충돌 {now.conflict}</p>{/if}
    <div class="pick-actions">
      {#if periods}
        <a class="ui-button ui-button-primary" href={linkTo(assetTabUrl(assetId, "change", "compare", "history", selectedChannel), periodParams(periods), group)}>바로 앞 기간과 비교하기 →</a>
        {#if (channels?.ids.length ?? 0) > 1}
          <a class="ui-button" href={linkTo(assetTabUrl(assetId, "change", "relation", "history"), {...periodParams(periods), relation_x: selectedChannel}, group)}>다른 신호와 관계 보기 →</a>
        {/if}
      {:else}
        <span class="context">31일 이하로 선택하면 바로 앞 기간과 비교할 수 있습니다.</span>
      {/if}
      {#if zoomWindow(span) && !finest}<button type="button" class="ui-button" onclick={() => zoomTo(span)}>이 {single ? "시점 주변" : "구간"} 확대</button>{/if}
      <button type="button" class="ui-button quiet" onclick={() => picked = null}>선택 해제</button>
    </div>
  </section>
{/snippet}

<section class="explorer ui-panel" aria-labelledby="explorer-title">
  <h2 class="visually-hidden" id="explorer-title">측정 신호</h2>
  {#if channelState === "loading"}
    <StatusNotice message="저장된 신호 목록을 불러오고 있습니다." />
  {:else if channelState === "failed"}
    <StatusNotice kind="failure" title="신호 목록을 불러오지 못했습니다" message={error}
      actionLabel="다시 불러오기" onAction={() => void loadChannels()} />
  {:else if channelState === "empty"}
    <StatusNotice title="저장된 신호가 없습니다"
      message="이 설비에 저장된 신호가 없습니다. 데이터 연결과 수신 상태를 확인하세요."
      actionLabel="데이터 연결 확인하기" actionHref={systemUrl("connections")} />
  {:else if channels}
    <div class="analysis-workspace signal-workspace"><div class="signal-toolbar" aria-label="신호 선택과 구간 조사">

    <div class="controls">
      <label for="history-channel">신호
        <select id="history-channel" value={selectedChannel}
          onchange={(event) => changeChannel(event.currentTarget.value)}>
          {#each channels.ids as id (id)}
            <option value={id}>{signalName(channels.names, id)}</option>
          {/each}
        </select>
      </label>
      <label for="history-range">조회 기간
        <select id="history-range" value={range}
          onchange={(event) => { range = event.currentTarget.value as RangePreset; zoom = null; rememberChannel(); void loadTrend(); }}>
          {#if range === "window"}<option value="window" disabled>그래프에서 선택한 구간</option>{/if}
          <option value="all">저장된 전체 기록</option>
          <option value="15m">최근 15분</option><option value="1h">최근 1시간</option>
          <option value="24h">최근 24시간</option><option value="7d">최근 7일</option>
        </select>
      </label>
      {#if range !== "all" && range !== "window"}<label for="history-anchor">기간 기준
        <select id="history-anchor" value={anchor}
          onchange={(event) => { anchor = event.currentTarget.value as TimeAnchor; rememberChannel(); void loadTrend(); }}>
          <option value="latest">마지막 측정까지</option>
          <option value="now">지금</option>
        </select>
      </label>{/if}
    </div>
    {#if siblings.length}<div class="with-actions phase-actions"><button type="button" class="ui-button" onclick={() => setCompanions([...phaseSiblings(channels?.ids ?? [], selectedChannel), ...companions])}>R·S·T 3상 함께 보기</button></div>{/if}
    {#if channels.truncated}
      <StatusNotice kind="uncertain" message="신호가 많아 일부만 표시합니다." />
    {/if}
      {#if focus}
        <p class="zoomed"><button type="button" class="ui-button" onclick={() => { focus = null; rememberChannel(); void loadTrend(); }}>모든 출처 보기</button></p>
      {/if}
    <AnalysisControls title="함께 볼 신호" action={companions.length?"함께 볼 신호 "+companions.length+"개 변경":"함께 볼 신호 추가"}>
    <div class="with">
      <div class="with-actions">
        {#if companions.length}<button type="button" class="ui-button quiet" onclick={() => setCompanions([])}>모두 빼기</button>{/if}
      </div>
      <div class="choices">
        {#each channels.ids.filter((id) => id !== selectedChannel) as id (id)}
          <label><input type="checkbox" checked={companions.includes(id)}
            disabled={!companions.includes(id) && companions.length >= MAX_COMPANIONS}
            onchange={() => setCompanions(companions.includes(id) ? companions.filter((other) => other !== id) : [...companions, id])} />
            {signalName(channels.names, id)}</label>
        {/each}
      </div>
      <p class="context">최대 {MAX_COMPANIONS}개를 같은 시간축에 함께 그립니다. 그래프에서 선택한 시점·구간과 확대는 모든 신호에 함께 적용됩니다.</p>
    </div>
    </AnalysisControls>



    </div>
    <div class="analysis-body">
    {#if trendState === "loading"}
      <StatusNotice message="선택한 신호의 측정 기록과 품질을 불러오고 있습니다." />
    {:else if trendState === "failed"}
      <StatusNotice kind="failure" title="측정 기록을 불러오지 못했습니다" message={error}
        actionLabel="다시 불러오기" onAction={() => void loadTrend()} />
    {:else if trendState === "empty"}
      <StatusNotice title="이 기간에 표시할 측정이 없습니다"
        message="선택한 기간에 저장된 측정이 없습니다. 다른 기간이나 신호를 선택하세요." />
    {:else if trend}
      <div class="range-heading"><p class="context">
        {recorded(trend.startAt)} ~ {recorded(range === "all" ? recordEnd(trend) ?? trend.endAt : trend.endAt)}
        · {range === "all" ? "저장된 전체 기록" : range === "window" ? "선택 구간 확대" : anchor === "latest" ? "마지막 측정까지" : "지금까지"}
      </p>
      {#if range === "window"}
        <button type="button" class="ui-button" onclick={unzoom}>전체 기록 보기</button>
      {/if}
      </div>
      {#if groups.length === 0}
        <StatusNotice kind="uncertain" message="선택한 기간에 그릴 값은 없지만 아래에 마지막 측정값이 있을 수 있습니다." />
      {:else if statement}
        <div class="signal-statement"><p class="result-statement">{statement.headline}</p>
          {#if statement.evidence}<p class="result-note">{statement.evidence}</p>{/if}</div>
      {/if}
      {#each groups as group, index (group.key)}
        {@const chart = signalChart(group, trend.startAt, trend.endAt, trend.bucketSeconds, frame)}
        {@const shownUnit = group.unit ?? channels?.names.get(selectedChannel)?.unit}
        {@const context = [group.observedProperty ? propertyLabel(group.observedProperty) : null, shownUnit ? "단위 " + shownUnit : null].filter(Boolean)}
        <section class="series" aria-label={"측정 기록 · " + sourceLabel(sources, group.sourceId, shownSources)}>
          {#if groups.length>1}<div class="series-heading"><h3>{sources.get(group.sourceId)&&sources.get(group.sourceId)!==group.sourceId?sources.get(group.sourceId):sourceSummary(group.sourceId,shownSources)}{group.pointId?" · "+group.pointId:""}</h3></div>{/if}
          {#if chart}
            {@const unit = shownUnit ?? null}
            <div class="signal-reading" class:has-selection={!!picked}><div>
            {#if index===0 && companionGroups.some(item=>item.group.sourceId===group.sourceId&&item.group.pointId===group.pointId)}
              <SignalGroupChart series={[{id:selectedChannel,label:signalName(channels?.names,selectedChannel),unit:unit??null,group},...companionGroups.filter(item=>item.group.sourceId===group.sourceId&&item.group.pointId===group.pointId).map(item=>({id:item.id+":"+item.group.key,label:signalName(channels?.names,item.id),unit:unitOf(item.id,item.group),group:item.group}))]} from={trend.startAt} to={trend.endAt} bucketSeconds={trend.bucketSeconds} {picked} onPick={at=>{if(grid){picked=snapSpan(at,at,grid.from,grid.to,grid.step);rememberChannel();}}}/>
              {#if grid?.step && grid.slots>1 && slots}<TimeRange slots={grid.slots} start={slots.start} end={slots.end} active={picked!==null} label={slotTime} onChange={scrubTo} onClear={()=>picked=null}/>{/if}
            {:else}<p class="axis-note">{signalName(channels?.names,selectedChannel)} · 최고 {measure(chart.high, unit)} · 최저 {measure(chart.low, unit)}</p>{@render plot(chart, group.key, signalName(channels?.names, selectedChannel), unit)}{/if}
            </div>{#if picked}<aside class="reading-inspector">{@render pick(group,picked,unit)}</aside>{/if}</div>
          {:else}
            <p class="context">그릴 수 있는 평균값이 없습니다. 빠진 값을 0으로 채우지 않습니다.</p>
          {/if}
          <div class="series-meta"><SourceIdentity id={group.sourceId} name={sources.get(group.sourceId)} pointId={group.pointId} interpretationId={group.interpretationId} among={shownSources}/>
          {#if context.length}<span class="context">{context.join(" · ")}</span>{/if}
</div>
          <details>
            <summary>시간별 값·결측 표</summary>
            {#if group.buckets.length > 120}
              <p class="context">표에는 최근 120개 구간만 표시합니다.</p>
            {/if}
            <div class="table-scroll">
              <table>
                <caption>시간 구간별 집계 · 개별 측정값이 아님</caption>
                <thead><tr><th scope="col">기간 시작 (KST)</th><th scope="col">유효</th>
                  <th scope="col">평균</th><th scope="col">결측</th>
                  <th scope="col">품질 불량</th><th scope="col">충돌</th></tr></thead>
                <tbody>
                  {#each group.buckets.slice(-120) as bucket (bucket.bucketStart)}
                    <tr>
                      <td>{recorded(bucket.bucketStart)}</td><td>{bucket.usableCount}</td>
                      <td>{bucket.mean === null || bucket.usableCount === 0 ? "—" : bucket.mean}</td>
                      <td>{bucket.nullCount}</td><td>{bucket.nonGoodCount}</td><td>{bucket.conflictCount}</td>
                    </tr>
                  {/each}
                </tbody>
              </table>
            </div>
          </details>
        </section>
      {/each}
      {#if trend.latest.length}
        <section class="latest">
          <h3>마지막 측정값</h3>
          <ul>
            {#each trend.latest as item (JSON.stringify([item.sourceId,item.pointId,item.channelId]))}
              {@const unit = latestUnit(trend, item)}
              <li>
                <strong>{item.usable && item.value !== null ? measure(item.value, unit) : "측정값 확인 필요"}</strong>
                · {recorded(item.eventAt)}
                {#if !item.usable}<span class="context"> · {QUALITY[item.quality] ?? "데이터 품질 확인 필요"}</span>{/if}

              </li>
            {/each}
          </ul>
        </section>
      {/if}
    {/if}
    <nav class="continue" aria-label="이 신호로 이어서 보기">
      <span>이 신호로 이어서 보기</span>
      <a href={linkTo(assetTabUrl(assetId, "anomaly", "baseline", null, selectedChannel), {})}>비교 범위 이탈 보기 →</a>
      <a href={linkTo(assetTabUrl(assetId, "change", "compare", "history", selectedChannel), picked&&periodsBefore(picked)?periodParams(periodsBefore(picked)!):{})}>두 기간 비교 →</a>
      <a href={linkTo(assetTabUrl(assetId, "outlook", null, "history", selectedChannel), {})}>전망 →</a>
    </nav>
    </div></div>

  {/if}
</section>

<style>
  .signal-workspace{grid-template-columns:minmax(0,1fr);gap:var(--space-3)}
  .signal-toolbar{grid-column:1;grid-row:1;display:flex;align-items:end;flex-wrap:wrap;gap:var(--space-3);padding-bottom:var(--space-3);border-bottom:1px solid var(--color-border)}
  .signal-toolbar>.controls{flex:1 1 480px}.signal-toolbar .phase-actions{margin:0}
  .signal-toolbar :global(.analysis-controls){flex:none;margin:0}

  .explorer { min-width: 0; }
  .context { color: var(--color-ink-muted); overflow-wrap: anywhere; }
  .continue { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-4); margin-block: var(--space-4); align-items: baseline; }
  .continue span { color: var(--color-ink-muted); font-size: var(--font-small); }
  .controls { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 320px)); gap: var(--space-3); }
  label { display: grid; gap: var(--space-1); font-weight: 650; font-size: var(--font-small); }
  select {
    min-width: 0;
    width: 100%;
    padding:0 var(--space-3);
    color: var(--color-ink);
    background: var(--color-surface);
    border: 1px solid var(--color-border);
    border-radius: var(--radius-control);
  }
  .series { margin-block: var(--space-6); padding-top: var(--space-4); border-top: 1px solid var(--color-border); }
  .range-heading+.series{margin-top:0;padding-top:0;border-top:0}
  h3 { font-size: var(--font-body); overflow-wrap: anywhere; }
  svg { display: block; width: 100%; height: 200px; }
  .grid { stroke: var(--color-border); stroke-width: 1; opacity: 0.7; vector-effect: non-scaling-stroke; }
  svg path, svg line { vector-effect: non-scaling-stroke; }
  .axis { fill: none; stroke: var(--color-border); stroke-width: 2; }
  .line { fill: none; stroke: var(--color-action); stroke-width: 1.5; }
  .range { stroke: var(--color-action); stroke-width: 4; opacity: 0.22; }
  .mean { stroke: var(--color-action); stroke-width: 2; }
  .axis-note { color: var(--color-ink-muted); font-size: var(--font-small); margin: var(--space-3) 0 0; }
  .hit { fill: transparent; cursor: crosshair; touch-action: pan-y; }
  .picked { fill: var(--color-focus); fill-opacity: 0.16; }
  .dragging { fill: var(--color-action); fill-opacity: 0.12; }
  .cursor { stroke: var(--color-focus); stroke-width: 2; stroke-dasharray: 5 4; }
  .dot { stroke: var(--color-focus); stroke-width: 10; stroke-linecap: round; }

  .zoomed { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-4); margin: var(--space-3) 0 0; }
  .pick { display:grid; gap:var(--space-2); }
  .pick p { margin: 0; overflow-wrap: anywhere; }
  .pick-head { display:grid; gap:4px; }
  .pick-head h4 { margin: 0; font-size: var(--font-body); }
  .pick-head span { color: var(--color-ink-muted); font-size: var(--font-small); }
  .pick-value { font-size: var(--font-section); }
  .pick-value span { font-size: var(--font-small); color: var(--color-ink-muted); }
  .pick-actions { display:grid; gap:var(--space-2); margin-top:var(--space-2); }
  .quiet { background: transparent; }
  details { margin-top: var(--space-3); }
  summary { cursor: pointer; color: var(--color-action); font-weight: 650; }
  .table-scroll { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; font-size: var(--font-small); margin-top: var(--space-3); }
  caption { text-align: left; color: var(--color-ink-muted); padding-block: var(--space-2); }
  th, td { border-bottom: 1px solid var(--color-border); padding: var(--space-2); text-align: left; }
  .latest { margin-top: var(--space-6); }
  .latest li { margin-block: var(--space-2); overflow-wrap: anywhere; }
  .with { margin: var(--space-2) 0; }
  .with-actions { display: flex; flex-wrap: wrap; gap: var(--space-2); margin: var(--space-2) 0; }
  .choices { display: grid; grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr)); gap: var(--space-1) var(--space-3); max-height: 16rem; overflow: auto; font-size: var(--font-small); }
  .choices label { display: flex; align-items: center; gap: var(--space-1); }
  .with-values { margin: 0; overflow-wrap: anywhere; }
  .with-values p{font-size:var(--font-label);color:var(--color-ink-muted)}.with-values dl{margin:4px 0 0;display:grid;gap:4px;font-size:var(--font-small)}.with-values dl>div{display:flex;justify-content:space-between;gap:8px}.with-values dd{margin:0;font-weight:650;font-variant-numeric:tabular-nums}

  .range-heading{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:var(--space-2);margin-bottom:var(--space-3)}.range-heading p{margin:0;font-size:var(--font-small)}
  .series-heading{display:flex;align-items:baseline;flex-wrap:wrap;gap:var(--space-2) var(--space-4);margin-bottom:var(--space-2)}.series-heading h3{margin:0;font-size:var(--font-section)}
  .signal-reading{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-5);align-items:start}.signal-reading.has-selection{grid-template-columns:minmax(0,1fr) 290px}.signal-reading>div{min-width:0}
  .reading-inspector{border-left:1px solid var(--color-border);padding-left:var(--space-4);min-width:0}.reading-inspector .pick-value strong{display:block;font-size:var(--font-result)}.reading-inspector .pick-value>span{display:block;font-size:var(--font-small);color:var(--color-ink-muted)}
  .series-meta{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--space-2) var(--space-4);margin-top:var(--space-3);font-size:var(--font-small)}.plot-key{margin:var(--space-1) 0;font-size:var(--font-label);color:var(--color-ink-muted)}
  @media(max-width:1050px){.signal-reading.has-selection{grid-template-columns:minmax(0,1fr)}.reading-inspector{border-left:0;border-top:1px solid var(--color-border);padding:var(--space-3) 0 0}}
</style>
