<script lang="ts">
  import {dateTimeRange, kstInput} from "../date-format";
  import {exposeAnalysis} from "../analysis-readout.svelte";
  import AnalysisControls from "./AnalysisControls.svelte";
  import {readableSourceId} from "../operations-status";
  import {onMount, tick} from "svelte";
  import {yTicks} from "../chart-axis";
  import {systemUrl} from "../routes";
  import {
    EXCLUDED_TEXT, METRICS, STATE_TEXT, conditionStatement, firstChecks, insights, patternCounts, shiftedPeriod, kstTime, measured, readCondition, segments,
    type Condition, type ConditionPeriod, type ConditionSource, type Metric, type PeriodSummary, type TimelinePoint,
  } from "../electrical-condition";
  import StatusNotice from "./StatusNotice.svelte";
  import ValueAxis from "./ValueAxis.svelte";
  import XAxis from "./XAxis.svelte";
  import {pickFrom} from "../signal-selection";
  import {elapsedText} from "../time-axis";

  /** 3-phase load, unbalance and the reference-pattern score of a recent period against an
   * earlier one. A failed or mismatched read clears the earlier result instead of keeping it. */
  type Props = {assetId: string};
  let {assetId}: Props = $props();
  type Analyzed = Extract<Condition, {analyzed: true}>;
  const PERIODS: Record<ConditionPeriod, string> = {"1h": "최근 기록 1시간", "6h": "최근 기록 6시간", "24h": "최근 기록 24시간"};
  // The plot stretches to its box, so every label is page text rather than scaled SVG text.
  const W = 800, H = 200, LEFT = 0, RIGHT = 800, TOP = 6, BOTTOM = 194;
  const query=new URLSearchParams(location.search),selection=pickFrom(query.get("monitor_pick"));
  const baseline=pickFrom(query.get("compare_a"));
  const inputTime = (at: number) => kstInput(at, "second");
  const picked=selection&&inputTime(selection.from)!==inputTime(selection.to)?selection:null;
  const day=24*3_600_000;
  const pickedStart=picked?Math.max(picked.from,picked.to-day):null;
  const handedStart=pickedStart!==null?inputTime(pickedStart):"";
  const handedEnd=selection?inputTime(selection.to):"";
  // 비교 기준은 넘겨받은 비교 기간(하루보다 길면 그 마지막 24시간)이다. 바로 앞 24시간은 변화 구간 안일 수 있어
  // 변화를 변화끼리 견주게 된다(공기압축기 5650: 2월 2일과 2월 3일 모두 변화 구간).
  const reusableBaseline=baseline&&pickedStart!==null&&baseline.to<=pickedStart
    ?{from:Math.max(baseline.from,baseline.to-day),to:baseline.to}:null;
  const handedSource=query.has("monitor_source")?{sourceId:query.get("monitor_source")!,pointId:query.get("monitor_point")||null}:null;
  const handedKey=handedSource?JSON.stringify([handedSource.sourceId,handedSource.pointId]):"";
  let period: ConditionPeriod | "custom" = $state(picked?"custom":selection?"1h":"24h");
  let sources: ConditionSource[] = $state([]);
  let sourceKey = $state(handedKey);
  let referenceMode: "previous" | "fixed" = $state(reusableBaseline?"fixed":"previous");
  let custom = $state({start:handedStart,end:handedEnd,referenceStart:reusableBaseline?inputTime(reusableBaseline.from):"",referenceEnd:reusableBaseline?inputTime(reusableBaseline.to):""});
  let condition: Condition | null = $state(null);
  let loadState: "loading" | "ready" | "failed" = $state("loading");
  let error = $state("");
  let metric: Metric = $state("currentMean");
  // 3-phase current over time reads as three lines; the mean alone hides which phase moved.
  let byPhase = $state(true);
  const PHASES = ["R", "S", "T"] as const;
  let selectedAt: string | null = $state(null);
  let wholePeriod=$state(false);
  let windowAt=$state<string|null>(null);
  let detail: HTMLElement | null = $state(null);
  let request: AbortController | null = null;
  const keyOf = (source: ConditionSource) => JSON.stringify([source.sourceId, source.pointId]);

  const analyzed = $derived.by((): Analyzed | null => {
    const current: Condition | null = condition;
    return current && current.analyzed ? current : null;
  });
  const lastDayOfChange=$derived(analyzed&&picked&&pickedStart!==picked.from
    &&inputTime(Date.parse(analyzed.targetStart))===handedStart&&inputTime(Date.parse(analyzed.targetEnd))===handedEnd);
  const precedingReference=$derived(analyzed&&analyzed.referenceEnd===analyzed.targetStart
    &&Date.parse(analyzed.referenceEnd)-Date.parse(analyzed.referenceStart)===Date.parse(analyzed.targetEnd)-Date.parse(analyzed.targetStart));
  const coverage = $derived(analyzed ? patternCounts(analyzed.pattern) : null);
  // 결론: 전류가 어떻게 달라졌고 그동안 세 상이 고르게 움직였는지. 패턴 비교는 그 아래 근거다.
  const statement = $derived(analyzed ? conditionStatement(analyzed) : null);
  /** 같은 운전 상태끼리 견준 3상 패턴 결과를 시간으로 말한다: 한 시점이 덮는 길이 = 분석 기간 ÷ 시점 수. */
  const patternLine = $derived.by(() => {
    const current: Analyzed | null = analyzed;
    if (!current?.pattern.scored || !coverage) return null;
    const windowSeconds = (Date.parse(current.targetEnd) - Date.parse(current.targetStart)) / 1000;
    const pointSeconds = windowSeconds / Math.max(1, current.pattern.scoredSamples + coverage.unscored);
    const whole = windowSeconds < 2 * 86_400 ? Math.round(windowSeconds / 3600) + "시간" : elapsedText(windowSeconds);
    const share = current.pattern.percent === null ? "" : " (" + (current.pattern.percent >= 1 ? Math.round(current.pattern.percent) + "%" : measured(current.pattern.percent, "%")) + ")";
    const same = current.pattern.byLevel ? "같은 운전 상태끼리 견주면 " : "";
    return coverage.different
      ? same + "3상 전류·전압 패턴이 비교 기간과 다른 때는 " + whole + " 중 약 " + elapsedText(Math.max(pointSeconds, coverage.different * pointSeconds)) + share + "입니다."
      : same + "3상 전류·전압 패턴은 " + whole + " 내내 비교 기간 범위 안에 있었습니다.";
  });
  const coverageRows = $derived(coverage ? [
    {label:"전류·전압 패턴이 다름", count:coverage.different},
    {label:"비교 기간 범위 안", count:coverage.within},
    {label:"비교 불가", count:coverage.unscored},
  ] : []);
  const visibleTimeline=$derived.by(()=>{
    const current:Analyzed|null=analyzed;if(!current)return [];
    if(wholePeriod||!windowAt)return current.timeline;
    const middle=Date.parse(windowAt),halfHour=30*60*1000;
    const nearby=current.timeline.filter(point=>Math.abs(Date.parse(point.at)-middle)<=halfHour);
    return nearby.length>=3?nearby:current.timeline;
  });
  const phased = $derived(metric === "currentMean" && byPhase);
  // One run list per line: the chosen value, or each phase's current read in its place.
  const lines = $derived.by((): TimelinePoint[][][] => {
    const current: Analyzed | null = analyzed;
    if (!current) return [];
    if (!phased) return [segments(visibleTimeline, metric)];
    return PHASES.map((_, index) => segments(visibleTimeline.map((point) =>
      ({...point, currentMean: point.current ? point.current[index] : null})), "currentMean"));
  });
  const runs = $derived(lines.flat());
  const threshold = $derived.by((): number | null => {
    const current: Analyzed | null = analyzed;
    return metric === "patternScore" && current?.pattern.scored ? current.pattern.threshold : null;
  });
  const scale = $derived.by(() => {
    const values = runs.flat().map((point) => point[metric] as number);
    if (threshold !== null) values.push(threshold);
    const high = values.length ? Math.max(...values) : 1, low = values.length ? Math.min(...values) : 0;
    // A flat line (e.g. 0 A all day) gets a whole unit around it, not ticks a hundredth apart.
    const pad = high > low ? Math.max((high - low) * 0.1, 0.01) : Math.max(Math.abs(high) * 0.1, 1);
    const min = Math.max(0, low - pad), max = high + pad;
    // The plot spans the observations themselves; a few minutes of a 24-hour window fill it.
    const first = visibleTimeline[0]?.at, last = visibleTimeline.at(-1)?.at;
    const start = first ? Date.parse(first) : 0, end = last && Date.parse(last) > start ? Date.parse(last) : start + 1;
    return {high, low, start, end, ticks: yTicks(min, max, TOP, BOTTOM),
      x: (at: string) => LEFT + ((Date.parse(at) - start) / Math.max(1, end - start)) * (RIGHT - LEFT),
      y: (value: number) => BOTTOM - ((value - min) / (max - min || 1)) * (BOTTOM - TOP)};
  });
  const selectedIndex = $derived(analyzed && selectedAt ? analyzed.timeline.findIndex((point) => point.at === selectedAt) : -1);
  const selected = $derived(analyzed && selectedIndex >= 0 ? analyzed.timeline[selectedIndex] : null);
  const path = (run: TimelinePoint[]) =>
    run.map((point, index) => (index ? "L" : "M") + scale.x(point.at).toFixed(1) + " " + scale.y(point[metric] as number).toFixed(1)).join(" ");

  async function analyze() {
    request?.abort();
    const pending = new AbortController(); request = pending;
    const source = sources.find((item) => keyOf(item) === sourceKey) ?? (sourceKey===handedKey?handedSource:null);
    loadState = "loading"; condition = null; selectedAt = null; error = "";
    try {
      const target = {...custom,start:period==="custom"?custom.start:""};
      const value = await readCondition(assetId, period==="custom"?"24h":period, source, referenceMode === "fixed" ? target
        : {...target, referenceStart:"", referenceEnd:""}, pending.signal);
      if (pending.signal.aborted) return;
      // Keep the chosen source by identity even when a new one changes the list order.
      sources = value.sources;
      if (!value.sources.some((item) => keyOf(item) === sourceKey)) sourceKey = "";
      condition = value; loadState = "ready";
      if(value.analyzed){
        const check=firstChecks(value)[0];
        selectedAt=value.timeline.find(point=>point.at===check?.at)?.at??value.timeline[0]?.at??null;
        windowAt=selectedAt;
        if(check)metric=check.metric;
        else if(value.target.currentMean===null)metric="voltageUnbalance";
      }
    } catch (failure) {
      if (pending.signal.aborted) return;
      condition = null; loadState = "failed";
      error = failure instanceof Error ? failure.message : "분석할 데이터를 읽지 못했습니다.";
    }
  }
  function choosePeriod(next: ConditionPeriod | "custom") {
    period=next;
    if(next==="custom") {
      if(analyzed)custom={...custom,start:inputTime(Date.parse(analyzed.targetStart)),end:inputTime(Date.parse(analyzed.targetEnd))};
    } else void analyze();
  }
  function shift(current: Analyzed, direction: -1 | 1) {
    custom = {...custom,...shiftedPeriod(current, direction, {...custom,start:period==="custom"?custom.start:""})};
    return analyze();
  }
  async function choose(at: string, nextMetric: Metric | null = null, focus = true, recenter = false) {
    if (nextMetric) metric = nextMetric;
    selectedAt = at;
    if(recenter)windowAt=at;
    await tick();
    if (focus) detail?.focus({preventScroll: true});
  }
  function scrub(index: number) {
    const point = visibleTimeline[index];
    if (point) void choose(point.at, null, false);
  }
  function pick(event: MouseEvent) {
    const current: Analyzed | null = analyzed;
    if (!current?.timeline.length) return;
    const box = (event.currentTarget as SVGElement).getBoundingClientRect();
    const at = scale.start + (((event.clientX - box.left) / box.width * W - LEFT) / (RIGHT - LEFT)) * (scale.end - scale.start);
    const closest = current.timeline.reduce((best, point) =>
      Math.abs(Date.parse(point.at) - at) < Math.abs(Date.parse(best.at) - at) ? point : best);
    void choose(closest.at);
  }
  function excluded(counts: Record<string, number>): string {
    const parts = Object.entries(counts).map(([reason, count]) => (EXCLUDED_TEXT[reason] ?? reason) + " " + count + "개");
    return parts.length ? parts.join(" · ") : "없음";
  }
  onMount(() => { void analyze(); return () => request?.abort(); });

  const phaseText = (values: number[], unit: string) => PHASES.map((phase, index) => phase + "상 " + measured(values[index] ?? null, unit)).join(" · ");
  exposeAnalysis(() => {
    if (loadState !== "ready" || !analyzed) return null;
    const signal = METRICS[metric];
    return {
      // 화면 제목과 같은 문장: AI가 '이 화면의 결과'를 이 문장으로 말한다.
      ...(statement ? {"결론": statement.headline} : {}),
      ...(statement?.balance ? {"세 상의 차이": statement.balance} : {}),
      ...(patternLine ? {"3상 패턴": patternLine} : {}),
      "조회 범위": "분석 " + dateTimeRange(analyzed.targetStart, analyzed.targetEnd, "minute")
        + " · 비교 기간 " + dateTimeRange(analyzed.referenceStart, analyzed.referenceEnd, "minute"),
      ...(analyzed.pattern.scored ? {"3상 비교": coverageRows.map(row=>row.label+" "+row.count+"개").join(" · ")} : {}),
      "표시 신호": phased ? "R·S·T 상별 전류" : signal.label,
      ...(selected ? {"선택한 측정": kstTime(selected.at) + " · " + signal.label + " " + measured(selected[metric], signal.unit)} : {}),
      // 상끼리의 차이는 이 화면의 카드와 선택 시점의 상별 값이 보여 준다. 그 값을 같은 말로 넘긴다.
      "전압 불평형 · 최고": measured(analyzed.target.voltageUnbalanceMax, "%") + " (비교 기간 " + measured(analyzed.reference.voltageUnbalanceMax, "%") + ")",
      "전류 불평형 · 높은 쪽 5% 시작값": measured(analyzed.target.currentUnbalanceP95, "%") + " (비교 기간 " + measured(analyzed.reference.currentUnbalanceP95, "%") + ")",
      ...(selected?.voltage ? {"선택 시점의 상별 전압": phaseText(selected.voltage, " V")} : {}),
      ...(selected?.current ? {"선택 시점의 상별 전류": phaseText(selected.current, " A")} : {}),
      ...Object.fromEntries(insights(analyzed).slice(0, selected ? 1 : 2).map((line, index) => [`비교 결과 ${index + 1}`, line])),
    };
  });
</script>

{#snippet card(title: string, target: number | null, reference: number | null, unit: string)}
  <article class="card"><span>{title}</span><strong>{measured(target, unit)}</strong><small>비교 기간 {measured(reference, unit)}</small></article>
{/snippet}
{#snippet summaryCards(target: PeriodSummary, reference: PeriodSummary)}
  <div class="cards" role="group" aria-label="비교 기간과 비교한 값">
    {@render card("관측 평균 전류", target.currentMean, reference.currentMean, " A")}
    {@render card("전류가 흐른 시간 · 관측 기준", target.currentAboveFloorHours, reference.currentAboveFloorHours, " h")}
    {@render card("전압 불평형 · 최고", target.voltageUnbalanceMax, reference.voltageUnbalanceMax, "%")}
    {@render card("전류 불평형 · 높은 쪽 5% 시작값", target.currentUnbalanceP95, reference.currentUnbalanceP95, "%")}
  </div>
{/snippet}

{#snippet settingsPanel()}
<AnalysisControls title="분석·비교 기간">{#snippet children(close)}
  <p class="purpose">3상 전류·전압과 불평형을 앞선 기간과 비교합니다. 전류 수준은 기계적 부하의 측정값이 아닙니다.</p>
  <form class="controls" onsubmit={(event) => { event.preventDefault(); close(); void analyze(); }}>
    <label>분석 기간
      <select value={period} onchange={(event) => choosePeriod(event.currentTarget.value as typeof period)}>
        {#each Object.entries(PERIODS) as [value, label] (value)}<option {value}>{label}</option>{/each}
        <option value="custom">직접 지정</option>
      </select>
    </label>
    {#if sources.length > 1}
      <label>데이터 출처 · 측정 위치
        <select value={sourceKey} onchange={(event) => { sourceKey = event.currentTarget.value; void analyze(); }}>
          <option value="">데이터 출처 고르기</option>
          {#each sources as source (keyOf(source))}
            <option value={keyOf(source)}>{readableSourceId(source.sourceId, sources.map((item) => item.sourceId))} · {source.pointId ?? "측정 위치 지정 없음"}</option>
          {/each}
        </select>
      </label>
    {/if}
    <details class="custom" open={period==="custom"}>
      <summary>분석·비교 기간 직접 지정</summary>
      <div class="times">
        {#if period==="custom"}<label>분석 시작 시각 (KST)<input type="datetime-local" step="1" bind:value={custom.start} /></label>{/if}
        <label>분석 끝 시각 (KST)<input type="datetime-local" step="1" bind:value={custom.end} /></label>
        <label>비교 기간<select bind:value={referenceMode}>
          <option value="previous">분석 앞의 같은 길이</option><option value="fixed">직접 지정한 기간 유지</option>
        </select></label>
        <label>비교 기간 시작 (KST)<input type="datetime-local" step="1" bind:value={custom.referenceStart} disabled={referenceMode !== "fixed"} /></label>
        <label>비교 기간 끝 (KST)<input type="datetime-local" step="1" bind:value={custom.referenceEnd} disabled={referenceMode !== "fixed"} /></label>
      </div>
      <p class="context">분석 기간은 최대 24시간입니다. {period==="custom"?"시작과 끝을 입력하세요.":"끝 시각을 비우면 마지막 저장 기록까지 봅니다."} 직접 정한 비교 기간은 분석 기간을 옮겨도 유지합니다.</p>
    </details>
    <button class="ui-button ui-button-primary" type="submit" disabled={loadState === "loading" || period==="custom"&&(!custom.start||!custom.end)}>분석하기</button>
  </form>
  {/snippet}</AnalysisControls>
{/snippet}

<section class="ui-panel condition" aria-labelledby="condition-title">
  <h2 class="visually-hidden" id="condition-title">3상 전력</h2>
  <div class="analysis-workspace">
    <div class="analysis-body stack">
    {#if !analyzed}{@render settingsPanel()}{/if}
  {#if loadState === "loading"}
    <StatusNotice message="선택한 기간의 3상 측정값을 분석하고 있습니다." />
  {:else if loadState === "failed"}
    <StatusNotice kind="failure" title="3상 전력을 분석하지 못했습니다" message={error}
      actionLabel="같은 조건으로 다시 분석하기" onAction={() => void analyze()} />
  {:else if condition && !condition.analyzed}
    <StatusNotice kind="uncertain" message={STATE_TEXT[condition.state] ?? "분석할 수 있는 관측이 없습니다."}
      actionLabel={condition.state === "no-history" || condition.state === "unsupported-signals" ? "데이터 연결 확인하기" : undefined}
      actionHref={condition.state === "no-history" || condition.state === "unsupported-signals" ? systemUrl("connections") : undefined} />
  {:else if analyzed}
    <div class="range-row"><p class="range">{lastDayOfChange?"변화 마지막 24시간":"분석 기간"} {dateTimeRange(analyzed.targetStart,analyzed.targetEnd,"minute")}
      <span>{precedingReference?"직전 비교 기간":"비교 기간"} {dateTimeRange(analyzed.referenceStart,analyzed.referenceEnd,"minute")}</span></p>
    <div class="shift">
      {@render settingsPanel()}
      <button type="button" class="ui-button" onclick={() => void shift(analyzed!, -1)}>← 이전 기간</button>
      <button type="button" class="ui-button" disabled={!analyzed.nextPeriodAvailable} onclick={() => void shift(analyzed!, 1)}>다음 기간 →</button>
    </div></div>
    {#if statement || analyzed.pattern.scored && coverage}
      {@const unscored = insights(analyzed).find(line => line.includes("비교하지 않은 관측"))}
      <section class="coverage" aria-label="3상 비교 결과">
        <!-- 현상 한 문장(가장 크게) → 세 상의 차이 수치 → 같은 운전 상태끼리 견준 패턴. -->
        {#if statement}<p class="result-statement">{statement.headline}</p>
          {#if statement.balance}<p class="evidence">{statement.balance}</p>{/if}{/if}
        {#if patternLine}<p class={statement ? "evidence" : "result-statement"}>{patternLine}</p>{/if}
        {#if coverage && coverage.unscored > 0}
          <p class="context">{unscored ?? `비교할 수 없었던 시점 ${coverage.unscored.toLocaleString("ko-KR")}개`}</p>
        {/if}
        {#if !analyzed.pattern.scored}<p class="context">{insights(analyzed).find(line=>line.includes("패턴을 비교하지"))}</p>{/if}
      </section>
    {:else}
      <p class="result-statement">{insights(analyzed).find(line=>line.includes("패턴을 비교하지")) ?? insights(analyzed)[0]}</p>
    {/if}
    <div class="electrical-investigation"><div>
    <section class="block" aria-labelledby="condition-chart">
      <div class="chart-head">
        <h3 id="condition-chart">{phased ? "상별 전류" : METRICS[metric].label} 추이</h3>
        <div class="graph-controls"><div class="window-choice" role="group" aria-label="3상 추이 표시 범위"><button type="button" class="ui-button" aria-pressed={!wholePeriod} onclick={()=>{windowAt=selectedAt;wholePeriod=false;}}>선택 시점 주변</button><button type="button" class="ui-button" aria-pressed={wholePeriod} onclick={()=>wholePeriod=true}>전체 기간</button></div><label>
          <select bind:value={metric} aria-label="그래프 값">
            {#each Object.entries(METRICS) as [value, info] (value)}<option {value}>{info.label}{info.unit.trim() ? " (" + info.unit.trim() + ")" : ""}</option>{/each}
          </select>
        </label>
        {#if metric === "currentMean"}
          <label class="toggle"><input type="checkbox" bind:checked={byPhase} /> R·S·T 상별로 보기</label>
        {/if}</div>
      </div>
      {#if metric === "patternScore"}<p class="context">비교 기간과 견준 전력 패턴의 차이입니다. 이상 점수와는 다른 척도입니다.</p>{/if}
      {#if !runs.length}
        <p class="context">이 값으로 그릴 관측이 없습니다. 전류가 1A 미만인 관측의 불평형은 계산하지 않습니다.</p>
      {:else}
        <p class="axis-note">최고 {measured(scale.high, METRICS[metric].unit)} · 최저 {measured(scale.low, METRICS[metric].unit)}{#if threshold !== null}<span class="dash"> · 점선: {analyzed.pattern.byLevel ? "같은 운전 상태의 비교 기간 점수 99% (점수는 이 기준선의 배수)" : "비교 기간 점수 99% " + measured(threshold)}</span>{/if}</p>
        <ValueAxis ticks={scale.ticks} height={H} unit={METRICS[metric].unit.trim() || null}>
        <svg viewBox={"0 0 " + W + " " + H} preserveAspectRatio="none" role="img"
          aria-label={(phased ? "R·S·T 상별 전류" : METRICS[metric].label) + " · " + kstTime(new Date(scale.start).toISOString()) + "부터 " + kstTime(new Date(scale.end).toISOString()) + "까지. 빠진 값과 시간 공백은 잇지 않습니다."}>
          {#each scale.ticks as mark (mark.value)}<line x1={LEFT} x2={RIGHT} y1={mark.y} y2={mark.y} class="gridline" />{/each}
          <path d={"M" + LEFT + " " + TOP + " V" + BOTTOM + " H" + RIGHT} class="axis" />
          {#each lines as phaseRuns, index (index)}
            {#each phaseRuns as run (run[0].at)}<path d={path(run)} class={phased ? "line phase-" + PHASES[index] : "line"} />{/each}
          {/each}
          {#if threshold !== null}
            <line x1={LEFT} x2={RIGHT} y1={scale.y(threshold)} y2={scale.y(threshold)} class="threshold" />
          {/if}
          {#if selected}<line x1={scale.x(selected.at)} x2={scale.x(selected.at)} y1={TOP} y2={BOTTOM} class="chosen" />{/if}
          <rect x={LEFT} y={TOP} width={RIGHT - LEFT} height={BOTTOM - TOP} class="hit" onclick={pick} role="presentation" />
        </svg>
        {#snippet footer()}<XAxis lo={scale.start} hi={scale.end} scale={{kind: "clock"}} />{/snippet}
        </ValueAxis>
        {#if phased}
          <p class="legend">{#each PHASES as phase (phase)}<span><i class={"key phase-" + phase}></i>{phase}상 전류</span>{/each}</p>
        {/if}
        <label class="scrub">시각 고르기
          <input type="range" min="0" max={visibleTimeline.length - 1} value={Math.max(0,visibleTimeline.findIndex(point=>point.at===selectedAt))}
            oninput={(event) => scrub(Number(event.currentTarget.value))} />
        </label>
      {/if}
    </section>

    </div><div class="electrical-inspector"><section class="block" aria-labelledby="condition-first">
      <h3 id="condition-first">우선 확인 시점</h3>
      {#if !(analyzed.pattern.scored && analyzed.pattern.notable.length)}
        <p class="context">{analyzed.pattern.scored ? "세 상의 균형이 비교 기간과 다른 시점 없음" : "비교 기간 데이터 부족으로 비교하지 않음"}
          가장 큰 관측값의 시각을 확인할 수 있습니다.</p>
      {/if}
      <label>시점<select value={firstChecks(analyzed).findIndex(check=>check.at===selectedAt)} onchange={event=>{const check=firstChecks(analyzed!)[Number(event.currentTarget.value)];if(check)void choose(check.at,check.metric,true,true);}}>
        <option value={-1}>그래프에서 시점 선택</option>
        {#each firstChecks(analyzed) as check,index(check.at+check.label)}<option value={index}>{check.label}</option>{/each}
      </select></label>
    </section>

    {#if selected}
      {@const phaseValues=metric==="voltageUnbalance"?selected.voltage:selected.current}
      {@const notable=analyzed.pattern.scored?analyzed.pattern.notable.find(point=>Date.parse(point.at)===Date.parse(selected.at)):null}
      <section class="block selected" bind:this={detail} tabindex="-1" aria-labelledby="condition-selected">
        <h3 id="condition-selected">{kstTime(selected.at)}</h3>
        {#if notable&&notable.value!==null&&notable.low!==null&&notable.high!==null}
          <p class="selected-value"><span>{notable.channel}</span><strong>{measured(notable.value," "+notable.unit)}</strong></p>
          <p class="selected-comparison">비교 범위 {measured(notable.low)}–{measured(notable.high," "+notable.unit)} · {METRICS[metric].label} {measured(selected[metric],METRICS[metric].unit)}</p>
        {:else}<p class="selected-value"><span>{METRICS[metric].label}</span><strong>{measured(selected[metric],METRICS[metric].unit)}</strong></p>{/if}
        {#if phaseValues}
          <!-- 불평형은 세 상이 평균에서 얼마나 벗어났는지다. 0부터 그린 막대는 207 V와 208 V가 같아 보였다. -->
          {@const known=phaseValues.filter((value):value is number=>value!==null)}
          {@const mean=known.length?known.reduce((sum,value)=>sum+value,0)/known.length:0}
          <!-- 막대 끝은 평균의 ±5%(전압 ±2%)다. 가장 큰 편차를 끝까지 그리면 26 A 중 0.3 A 차이도 막대 절반을 채워 크게 보였다. -->
          {@const scaleShare=metric==="voltageUnbalance"?0.02:0.05}
          {@const spread=Math.max(1e-9,Math.abs(mean)*scaleShare,...known.map(value=>Math.abs(value-mean)))}
          <div class="phase-values" aria-label={metric==="voltageUnbalance"?"선택 시점의 상별 전압":"선택 시점의 상별 전류"}>
            {#each PHASES as phase,index(phase)}{@const off=phaseValues[index]===null?0:(phaseValues[index]!-mean)/spread}<div><span>{phase}상</span><div class="phase-track" aria-hidden="true"><i style:left={(off<0?50+off*50:50)+"%"} style:width={Math.abs(off)*50+"%"}></i></div><strong>{measured(phaseValues[index],metric==="voltageUnbalance"?" V":" A")}</strong></div>{/each}
            <p class="context">막대 · 3상 평균({measured(mean,metric==="voltageUnbalance"?" V":" A")}) 대비 편차 · 막대 끝 ±{Math.round(scaleShare*100)}%</p>
          </div>
        {/if}
        <details><summary>비교 조건·다른 측정값</summary>
          {#if firstChecks(analyzed).find(check=>check.at===selectedAt)?.detail}<p class="context">{firstChecks(analyzed).find(check=>check.at===selectedAt)?.detail}</p>{/if}
        <dl>
          {#each Object.entries(METRICS) as [key, info] (key)}
            <div><dt>{info.label}</dt><dd>{measured(selected[key as Metric], info.unit)}</dd></div>
          {/each}
          {#if selected.voltage}<div><dt>전압 R / S / T</dt><dd>{selected.voltage.map((value) => measured(value, " V")).join(" / ")}</dd></div>{/if}
          {#if selected.current}<div><dt>전류 R / S / T</dt><dd>{selected.current.map((value) => measured(value, " A")).join(" / ")}</dd></div>{/if}
        </dl>
        <p class="next">이 시각에 운전 일정이나 부하가 바뀌었는지와 상별 값을 확인하세요. 전압이 평소 범위에서 크게 벗어났다면 원본 값·단위·센서 상태를 먼저 점검하세요.</p>
        </details>
      </section>
    {/if}
    </div></div>
    <details><summary>기간 전체의 수치·운전 시간 비교</summary>
      {@render summaryCards(analyzed.target, analyzed.reference)}
      <ul>{#each insights(analyzed) as line(line)}<li>{line}</li>{/each}</ul>
    </details>

    <details class="tech">
      <summary>기술 상세</summary>
      <dl>
        <div><dt>데이터 출처</dt><dd>{analyzed.sourceId}</dd></div>
        <div><dt>측정 위치</dt><dd>{analyzed.pointId ?? "지정 없음"}</dd></div>
        <div><dt>마지막 관측</dt><dd>{kstTime(analyzed.lastObservedAt)}</dd></div>
        <div><dt>관측 수 · 비교 기간</dt><dd>{measured(analyzed.target.samples)} · {measured(analyzed.reference.samples)}</dd></div>
        <div><dt>전류 관측 시간</dt><dd>{measured(analyzed.target.currentObservedHours, " h")}</dd></div>
        <div><dt>전류가 작아 불평형을 계산하지 않은 관측</dt><dd>{measured(analyzed.target.lowCurrentSamples)}</dd></div>
        <div><dt>제외한 관측</dt><dd>분석 기간 {excluded(analyzed.details.excluded.target)} · 비교 기간 {excluded(analyzed.details.excluded.reference)}</dd></div>
        <div><dt>시각 근거</dt><dd>{analyzed.details.timeEvidence.join(" · ") || "입력의 관측 시각을 그대로 사용 · 장비 시계가 맞는지는 확인하지 않음"}</dd></div>
        <div><dt>센서 품질</dt><dd>{analyzed.details.fileQuality ? "원본 기록에 품질 판정이 없음" : "관측별 원본 상태를 사용"}</dd></div>
        <div><dt>패턴 비교 모델</dt><dd>{analyzed.pattern.scored ? (analyzed.pattern.model ?? "기록 없음") + " · 학습 관측 " + measured(analyzed.pattern.fitSamples) : "비교 기간 데이터 부족으로 실행하지 않음"}</dd></div>
        <div><dt>비교 방법</dt><dd>비교 기간의 측정값으로 패턴을 학습하고, 그 기간과 다른 정도를 점수로 셉니다.{#if analyzed.pattern.byLevel} 운전 상태(3상 평균 전류 수준)마다 따로 학습해, 같은 상태의 관측끼리 견줍니다.{/if}</dd></div>
        <div><dt>불평형 계산</dt><dd>세 상 값의 평균에서 가장 먼 값까지의 차이 ÷ 평균 × 100 · 전압 50V 미만, 전류 1A 미만은 제외</dd></div>
        <div><dt>저장 시점</dt><dd>{analyzed.details.snapshotId ?? "기록 없음"}</dd></div>
      </dl>
    </details>
  {/if}
  </div></div>
</section>

<style>
  .electrical-investigation{display:grid;grid-template-columns:minmax(0,1.9fr) minmax(290px,1fr);gap:var(--space-5);align-items:start}
  .electrical-investigation>div{min-width:0}.electrical-inspector{display:grid;gap:var(--space-3)}
  .electrical-inspector label{display:grid;gap:var(--space-2);font-size:var(--font-small)}.electrical-inspector select{min-width:0;max-width:100%;padding:0 var(--space-2);font:inherit;font-size:var(--font-small);border:1px solid var(--color-control-border);border-radius:var(--radius-control);background:var(--color-surface);color:var(--color-ink)}
  @container (max-width:780px){.electrical-investigation{grid-template-columns:minmax(0,1fr)}}
  .condition { min-width: 0; container-type:inline-size; }
  .stack { display: grid; gap: var(--space-4); align-content: start; }
  .range-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2) var(--space-4); }
  .shift .ui-button { padding: var(--space-2) var(--space-3); font-size: var(--font-small); }
  h2, h3 { margin: 0; }
  h3 { font-size: var(--font-section); overflow-wrap: anywhere; }
  p { margin: 0; overflow-wrap: anywhere; }
  .context { color: var(--color-ink-muted); font-size: var(--font-small); }
  .coverage { display:grid;gap:var(--space-2); }
  .controls { display: grid; gap: var(--space-3); grid-template-columns: minmax(0, 1fr); align-items: end; }
  .controls > details, .controls > button { grid-column: 1 / -1; justify-self: start; }
  .controls > details { justify-self: stretch; }
  label { display: grid; gap: var(--space-2); font-weight: 600; min-width: 0; }
  select, input:not([type="range"]) { min-width: 0; width: 100%; max-width: 100%; padding: 0 var(--space-3); color: var(--color-ink);
    background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-control); }
  summary { cursor: pointer; font-weight: 650; color: var(--color-action); padding-block: var(--space-2); }
  .times { display: grid; gap: var(--space-3); grid-template-columns: minmax(0, 1fr); margin-block: var(--space-2); }
  .range { font-weight: 650; display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-4); }
  .range span { font-weight: 400; color: var(--color-ink-muted); }
  .cards { display: grid; gap: var(--space-3); grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); }
  .card { border: 1px solid var(--color-border); border-radius: var(--radius-control); padding: var(--space-3) var(--space-4);
    display: grid; gap: var(--space-1); min-width: 0; }
  .card span, .card small { color: var(--color-ink-muted); font-size: var(--font-small); overflow-wrap: anywhere; }
  .card strong { font-size: var(--font-section); }
  .block { display: grid; gap: var(--space-2); min-width: 0; }
  .chart-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: end; gap: var(--space-2) var(--space-4); }
  .chart-head label { font-weight: 400; font-size: var(--font-small); }
  svg { width: 100%; height: 200px; display: block; }
  svg :global(path), svg line { vector-effect: non-scaling-stroke; }
  .axis { fill: none; stroke: var(--color-border); }
  .gridline { stroke: var(--color-border); stroke-width: 1; opacity: 0.7; vector-effect: non-scaling-stroke; }
  .line { fill: none; stroke: var(--color-action); stroke-width: 1.5; }
  /* Three phases differ by line pattern as well as color, so they read without color too. */
  .phase-R { stroke: var(--color-series-1); }
  .phase-S { stroke: var(--color-series-2); stroke-dasharray: 6 3; }
  .phase-T { stroke: var(--color-series-3); stroke-dasharray: 2 3; }
  .legend { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-4); margin: 0; color: var(--color-ink-muted); font-size: var(--font-small); }
  .legend span { display: inline-flex; align-items: center; gap: var(--space-1); }
  .key { display: inline-block; width: 22px; height: 0; border-top: 2px solid; }
  .key.phase-R { border-color: var(--color-series-1); }
  .key.phase-S { border-color: var(--color-series-2); border-top-style: dashed; }
  .key.phase-T { border-color: var(--color-series-3); border-top-style: dotted; }
  .toggle { display: inline-flex; gap: var(--space-1); align-items: center; font-weight: 400; white-space: nowrap; }
  .graph-controls { display: flex; flex-wrap: wrap; align-items: end; gap: var(--space-2) var(--space-3); }
  .shift { display: flex; gap: var(--space-2); margin: 0; }
  .threshold { stroke: var(--color-failure-ink); stroke-dasharray: 5 4; }
  .chosen { stroke: var(--color-ink); stroke-width: 1.5; }
  .hit { fill: transparent; cursor: crosshair; }
  .axis-note { color: var(--color-ink-muted); font-size: var(--font-small); }
  .dash { color: var(--color-failure-ink); }
  .scrub { font-weight: 400; font-size: var(--font-small); }
  .scrub input { width: 100%; }
  .selected { border: 1px solid var(--color-border); border-radius: var(--radius-control); padding: var(--space-3) var(--space-4); }
  .selected:focus { outline: 2px solid var(--color-action); outline-offset: 2px; }
  dl { margin: 0; display: grid; gap: var(--space-2); }
  dl div { display: grid; grid-template-columns: minmax(0, 14rem) minmax(0, 1fr); gap: var(--space-3); }
  dt { color: var(--color-ink-muted); font-size: var(--font-small); overflow-wrap: anywhere; }
  dd { margin: 0; overflow-wrap: anywhere; }
  .next { font-size: var(--font-small); }
  @media (max-width: 640px) { dl div { grid-template-columns: minmax(0, 1fr); gap: 0; } }

  .shift{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2);margin:0}
  .window-choice{display:flex;gap:0}.window-choice button{border-radius:0}.window-choice button:first-child{border-radius:var(--radius-control) 0 0 var(--radius-control)}.window-choice button+button{border-left:0;border-radius:0 var(--radius-control) var(--radius-control) 0}

  .coverage .evidence{margin:0 0 var(--space-2)}.selected-value{display:grid;gap:4px;margin:0}.selected-value span{font-size:var(--font-small);color:var(--color-ink-muted)}.selected-value strong{font-size:1.25rem;font-variant-numeric:tabular-nums}
  .phase-values{display:grid;gap:var(--space-3);padding-block:var(--space-2)}.phase-values>div{display:grid;grid-template-columns:26px minmax(0,1fr) auto;align-items:center;gap:var(--space-2);font-size:var(--font-small)}.phase-values strong{font-variant-numeric:tabular-nums;font-weight:650}
  .phase-track{position:relative;height:7px;background:var(--color-surface-selected)}.phase-track::after{content:"";position:absolute;left:50%;top:-3px;bottom:-3px;border-left:1px solid var(--color-ink-muted)}
  .phase-track i{position:absolute;top:0;height:100%;background:var(--color-action)}.phase-values>p{grid-column:1/-1;margin:0}
  .selected-comparison{font-size:var(--font-small);color:var(--color-ink-muted);line-height:1.5}
</style>
