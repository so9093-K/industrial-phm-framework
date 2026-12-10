<script lang="ts">
  import {exposeAnalysis} from "../analysis-readout.svelte";
  import {onMount,untrack} from "svelte";
  import {preferredFeature} from "../acquisition-profile";
  import {measure} from "../chart-axis";
  import ValueAxis from "./ValueAxis.svelte";
  import XAxis from "./XAxis.svelte";
  import {acquisitionAt, acquisitionSpan, elapsedText, measurementLabel, measurementScale} from "../time-axis";
  import {loadAcquisitionOptions, type AcquisitionOptions} from "../acquisition-outlook";
  import {readAcquisitionTrend, trendChart, trendStatement, vibrationTrendReadout, type AcquisitionTrend} from "../acquisition-trend";
  import {readVibrationSummary} from "../summary-defaults";
  import type {VibrationFindings} from "../vibration-findings";
  import {investigatedChange} from "../outlook-view";
  import StatusNotice from "./StatusNotice.svelte";
  import {measurementLinks} from "../measurement-links";

  /** A vibration asset's measurements: one feature of each stored waveform, in acquisition order.
   * The raw waveform of one measurement opens from the anomaly tab. */
  let {assetId,selectedPosition=null,onPosition}: {assetId: string;selectedPosition?:number|null;onPosition?:(at:number)=>void} = $props();
  let options: AcquisitionOptions | null = $state(null);
  let trend: AcquisitionTrend | null = $state(null);
  let listState: "loading" | "ready" | "empty" | "failed" = $state("loading");
  let trendState: "loading" | "ready" | "failed" = $state("loading");
  let feature = $state(new URLSearchParams(location.search).get("vibration_feature") ?? "");
  // One measurement picked on the chart (or handed over from another screen) stays chosen across features.
  const handed = Number(new URLSearchParams(location.search).get("vibration_at"));
  let chosen: number | null = $state(Number.isSafeInteger(handed) && handed > 0 ? handed : null);
  $effect(()=>{
    const at=selectedPosition,data=trend;
    if(at===null||!data?.points.some(point=>point.ordinal===at))return;
    untrack(()=>{if(chosen!==at)choose(at);});
  });
  let request: AbortController | null = null;
  // 상태 요약이 찾은 변화: 이 특징의 변화 구간과 비교 기간(기록 처음 30%)을 그래프와 결론에 쓴다.
  let findings: VibrationFindings | null = $state(null);
  const statement = $derived.by(() => {
    const current: AcquisitionTrend | null = trend, found: VibrationFindings | null = findings;
    if (!current) return null;
    const same = found && (!current.bindingId || !found.bindingId || found.bindingId === current.bindingId) ? found : null;
    const own = same?.intervals.find((item) => item.feature === current.feature) ?? null;
    // 요약이 없으면 같은 규칙(기록 처음 30%)으로 비교 기간을 정한다.
    const first = current.points[0]?.ordinal, last = current.points.at(-1)?.ordinal;
    const fallback = same?.intervals[0]?.baseline ?? (first !== undefined && last !== undefined
      ? {from: first, to: first + Math.max(0, Math.floor((last - first + 1) * 0.3) - 1)} : null);
    return trendStatement(current, own, fallback);
  });
  const chart = $derived.by(() => { const current: AcquisitionTrend | null = trend; return current ? trendChart(current) : null; });
  const latest = $derived.by(() => { const current: AcquisitionTrend | null = trend; return current?.points.at(-1) ?? null; });
  const chosenPoint = $derived.by(() => {
    const current: AcquisitionTrend | null = trend, ordinal: number | null = chosen;
    return current && ordinal !== null ? current.points.find((point) => point.ordinal === ordinal) ?? null : null;
  });
  const chosenMark = $derived(chart && chosen !== null ? chart.marks.find((mark) => mark.ordinal === chosen) ?? null : null);
  function pick(event: MouseEvent) {
    if (!chart?.marks.length) return;
    const box = (event.currentTarget as Element).getBoundingClientRect();
    const x = (event.clientX - box.left) / Math.max(box.width, 1) * chart.width;
    choose(chart.marks.reduce((best, mark) => Math.abs(mark.x - x) < Math.abs(best.x - x) ? mark : best).ordinal);
  }
  function choose(ordinal: number) {
    chosen = ordinal;
    onPosition?.(ordinal);
    const url = new URL(location.href);
    url.searchParams.set("vibration_at", String(ordinal));
    history.replaceState(history.state, "", url);
  }

  async function load() {
    request?.abort();
    const pending = new AbortController(); request = pending;
    trendState = "loading"; trend = null;
    const url = new URL(location.href);
    url.searchParams.set("vibration_feature", feature);
    history.replaceState(history.state, "", url);
    try {
      const value = await readAcquisitionTrend(assetId, feature, pending.signal);
      if (!pending.signal.aborted) {
        trend = value; trendState = "ready";
        if(chosen===null){const at=selectedPosition??value.points.at(-1)?.ordinal;if(at!=null&&options&&at>=options.first&&at<=options.last)choose(at);}
        const current=new URL(location.href);
        if(value.bindingId)current.searchParams.set("acquisition_binding",value.bindingId);
        history.replaceState(history.state,"",current);
      }
    } catch { if (!pending.signal.aborted) trendState = "failed"; }
  }
  onMount(() => {
    const pending = new AbortController();
    void readVibrationSummary(assetId, pending.signal).then((value) => { if (!pending.signal.aborted) findings = value; });
    void loadAcquisitionOptions(assetId, pending.signal).then((value) => {
      if (pending.signal.aborted) return;
      if (!value || !value.features.length) { listState = "empty"; return; }
      options = value;
      if (!value.features.some((item) => item.id === feature))
        feature = preferredFeature(value.features)!.id;
      listState = "ready";
      void load();
    }).catch(() => { if (!pending.signal.aborted) listState = "failed"; });
    return () => { pending.abort(); request?.abort(); };
  });

  exposeAnalysis(() => {
    if (trendState !== "ready" || !trend) return null;
    const read = vibrationTrendReadout(trend, chosen, investigatedChange(location.search, "vibration", trend.feature));
    return read && statement ? {"결론": statement.headline, "비교 기간 값": measure(statement.reference, trend.unit)
      + " (" + acquisitionSpan(statement.baseline.from, statement.baseline.to, trend.periodSeconds) + ")", ...read} : read;
  });
</script>

<section class="ui-panel" aria-labelledby="vibration-signals-title">
  <h2 class="visually-hidden" id="vibration-signals-title">진동 측정</h2>
  {#if listState === "loading"}
    <StatusNotice message="진동 측정 기록을 확인하고 있습니다." />
  {:else if listState === "failed"}
    <StatusNotice kind="failure" title="진동 측정 기록을 불러오지 못했습니다" message="잠시 후 다시 열어 주세요." />
  {:else if listState === "empty" || !options}
    <StatusNotice kind="uncertain" message="아직 분석된 진동 측정이 없습니다. 측정이 들어오고 분석되면 여기에 보입니다." />
  {:else}
    <div class="analysis-workspace signal-workspace"><div class="signal-toolbar" aria-label="특징 선택과 이어서 보기">

    <label class="field">진동 신호
      <select value={feature} onchange={(event) => { feature = event.currentTarget.value; void load(); }}>
        {#each options.features as item (item.id)}<option value={item.id}>{item.label}</option>{/each}
      </select>
    </label>
    <p class="context">{options.recordedPeriod === null ? "측정 " + options.count + "회" : "기록 " + elapsedText((options.last - 1) * options.recordedPeriod) + " · " + elapsedText(options.recordedPeriod) + "마다 측정"}</p>
    </div>
    <div class="analysis-body">
    {#if trendState === "loading"}
      <StatusNotice message="선택한 특징의 기록을 불러오고 있습니다." />
    {:else if trendState === "failed" || !trend}
      <StatusNotice kind="uncertain" message="선택한 특징의 기록을 불러오지 못했습니다. 다른 특징을 선택하거나 다시 열어 주세요." />
    {:else}
      {#if statement}<p class="result-statement">{statement.headline}</p>
        <dl class="trend-numbers" aria-label="비교 기간 값과 마지막 측정">
          <div><dt>비교 기간 값 · {acquisitionSpan(statement.baseline.from, statement.baseline.to, trend.periodSeconds)}</dt><dd>{measure(statement.reference, trend.unit)}</dd></div>
          <span aria-hidden="true">→</span>
          <div><dt>마지막 측정 · {acquisitionAt(trend.points.at(-1)!.ordinal, trend.periodSeconds)}</dt><dd class="after">{measure(statement.latest, trend.unit)}</dd></div>
        </dl>{/if}
      <h3 class="series-title">{trend.label}</h3>
      {#if chart}
        {@const period = trend.periodSeconds}
        {@const axisNote = period ? "기록 시작 후 경과 시간" : chart.first + "~" + chart.last + "번째 측정"}
        <div class="signal-reading" class:has-selection={chosen!==null}><div>
        <figure class="chart">
          <p class="axis-note">최고 {measure(chart.high, trend.unit)} · 최저 {measure(chart.low, trend.unit)}{trend.sampled ? " · 측정이 많아 고르게 " + trend.points.length + "개를 그림" : ""}</p>
          <ValueAxis ticks={chart.ticks} height={chart.height} unit={trend.unit}>
          <svg viewBox={"0 0 " + chart.width + " " + chart.height} preserveAspectRatio="none" role="img"
            aria-label={trend.label + " · " + chart.first + "번째부터 " + chart.last + "번째 측정까지"}>
            {#each chart.ticks as tick (tick.value)}<line x1="0" x2={chart.width} y1={tick.y} y2={tick.y} class="grid" />{/each}
            {#if statement?.window}{@const from = chart.x(Math.max(chart.first, statement.window.from))}{@const to = chart.x(Math.min(chart.last, statement.window.to))}
              <rect x={from} y="0" width={Math.max(2, to - from)} height={chart.height} class="window" />{/if}
            {#if statement?.usual}{@const top = chart.y(statement.usual.high)}{@const bottom = chart.y(statement.usual.low)}
              <rect x="0" y={top} width={chart.width} height={Math.max(1, bottom - top)} class="usual" />{/if}
            {#if statement}<line x1="0" x2={chart.width} y1={chart.y(statement.reference)} y2={chart.y(statement.reference)} class="reference" />{/if}
            <path d={chart.line} class="line" />
            {#each chart.marks as mark (mark.ordinal)}
              <circle cx={mark.x} cy={mark.y} r="3" class="point">
                <title>{measurementLabel(mark.ordinal, period)} · {measure(mark.value, trend.unit)}</title>
              </circle>
            {/each}
            {#if chosenMark}<line x1={chosenMark.x} x2={chosenMark.x} y1="0" y2={chart.height} class="cursor" />
              <line x1={chosenMark.x} x2={chosenMark.x} y1={chosenMark.y} y2={chosenMark.y} class="dot" />{/if}
            <path d={"M0 0 V" + chart.height + " H" + chart.width} class="axis" />
            <rect x="0" y="0" width={chart.width} height={chart.height} class="hit" onclick={pick} role="presentation" />
          </svg>
          {#snippet footer()}<XAxis lo={chart.first} hi={chart.last} scale={measurementScale(period)} note={axisNote} />
            {#if statement}<p class="chart-key">{#if statement.usual}<span><i class="key usual"></i>비교 범위</span>{/if}<span><i class="key reference"></i>비교 기간 값</span>{#if statement.window}<span><i class="key window"></i>변화 구간 {acquisitionSpan(statement.window.from, statement.window.to, period)}</span>{/if}</p>{/if}
          {/snippet}
          </ValueAxis>
        </figure>
        <label class="scrub">측정 고르기
          <input type="range" min="0" max={chart.marks.length - 1}
            value={Math.max(0, chart.marks.findIndex((mark) => mark.ordinal === chosen))}
            oninput={(event) => choose(chart.marks[Number(event.currentTarget.value)].ordinal)} />
        </label>
        </div>
        {#if chosen !== null && options}
          <aside class="reading-inspector"><section class="pick" aria-label="선택한 측정">
            <h3>{measurementLabel(chosen,period)}</h3>
            <p class="reading-value">{chosenPoint ? measure(chosenPoint.value, trend.unit) : "값은 원본에서 확인"}</p>
            {#if latest && latest.ordinal !== chosen}<p class="context">마지막 측정 · {acquisitionAt(latest.ordinal,period)} · {measure(latest.value,trend.unit)}</p>{/if}
            <p class="pick-links">
              {#each measurementLinks(assetId, chosen, {first: options.first, last: options.last, feature, bindingId: trend.bindingId, period}, "trend") as item (item.key)}
                <a href={item.href}>{item.label} →</a>
              {/each}
            </p>
          </section></aside>
        {/if}
        </div>
      {/if}
    {/if}
    </div></div>
  {/if}
</section>

<style>
  .signal-workspace{grid-template-columns:minmax(0,1fr);gap:var(--space-3)}
  .signal-toolbar{grid-column:1;grid-row:1;display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-3) var(--space-5)}
  .signal-toolbar .field{min-width:240px;margin:0}
  .signal-toolbar>.context{font-size:var(--font-small);margin:0}

  .context { color: var(--color-ink-muted); overflow-wrap: anywhere; }
  .field { display: grid; gap: var(--space-2); font-weight: 650; font-size: var(--font-small); margin-block: 0 var(--space-3); }
  .series-title { margin: 0; font-size: var(--font-section); }
  select { width: 100%; min-width: 0; padding:0 var(--space-3); border: 1px solid var(--color-border);
    border-radius: var(--radius-control); background: var(--color-surface); color: var(--color-ink); }
  .chart { margin: var(--space-3) 0 0; min-width: 0; }
  .chart svg { display: block; width: 100%; height: 220px;  }
  .chart path { vector-effect: non-scaling-stroke; }
  .chart .axis { fill: none; stroke: var(--color-border); stroke-width: 2; }
  .chart .line { fill: none; stroke: var(--color-action); stroke-width: 1.75; }
  .point { fill: var(--color-action); }
  .axis-note { color: var(--color-ink-muted); font-size: var(--font-small); margin: 0; }
  .grid{stroke:var(--color-border);stroke-width:1;opacity:.7;vector-effect:non-scaling-stroke}
  /* 상태 요약 그래프와 같은 표시: 회색 띠는 비교 범위, 점선은 비교 기간 값, 노란 띠는 변화 구간. */
  .window{fill:#f4e3a6;fill-opacity:.45}.usual{fill:var(--color-ink-muted);fill-opacity:.12}
  .reference{stroke:var(--color-ink-muted);stroke-width:1.5;stroke-dasharray:5 4;vector-effect:non-scaling-stroke}
  .chart-key{display:flex;flex-wrap:wrap;gap:var(--space-1) var(--space-4);margin:var(--space-2) 0 0;font-size:var(--font-small);color:var(--color-ink-muted)}
  .chart-key span{display:inline-flex;align-items:center;gap:6px}.key{display:inline-block;width:14px;height:10px}
  .key.usual{background:color-mix(in srgb,var(--color-ink-muted) 18%,transparent)}.key.window{background:#f4e3a6}
  .key.reference{height:0;border-top:2px dashed var(--color-ink-muted)}
  .trend-numbers{display:flex;align-items:end;flex-wrap:wrap;gap:var(--space-2) var(--space-5);margin:0 0 var(--space-4)}
  .trend-numbers dt{font-size:var(--font-small);color:var(--color-ink-muted)}.trend-numbers dd{margin:0;font-size:1.25rem;font-weight:700;font-variant-numeric:tabular-nums}
  .trend-numbers dd.after{color:var(--color-action)}.trend-numbers>span{color:var(--color-ink-muted);padding-bottom:.3em}
  .hit { fill: transparent; cursor: crosshair; }
  .cursor { stroke: var(--color-focus); stroke-width: 2; stroke-dasharray: 5 4; vector-effect: non-scaling-stroke; }
  .dot { stroke: var(--color-focus); stroke-width: 10; stroke-linecap: round; vector-effect: non-scaling-stroke; }
  .scrub { display: grid; gap: var(--space-1); font-size: var(--font-small); margin-top: var(--space-3); }
  .scrub input { width: 100%; }
  .pick { display:grid; gap:var(--space-2); }
  .pick h3 { margin: 0; font-size: var(--font-body); }
  .pick p { margin: 0; overflow-wrap: anywhere; }
  .pick-links { display:grid; gap:var(--space-3); font-size:var(--font-small); }

  .signal-reading{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--space-5);align-items:start}.signal-reading.has-selection{grid-template-columns:minmax(0,1fr) 260px}.signal-reading>div{min-width:0}
  .reading-inspector{border-left:1px solid var(--color-border);padding-left:var(--space-4);min-width:0}.reading-value{font-size:var(--font-result);font-weight:700}
  @media(max-width:1000px){.signal-reading.has-selection{grid-template-columns:minmax(0,1fr)}.reading-inspector{border-left:0;border-top:1px solid var(--color-border);padding:var(--space-3) 0 0}}
</style>
