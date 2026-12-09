<script lang="ts">
  import {clockText as date, dayText} from "../date-format";
  import {quantityName, subject as named} from "../change-story";
  import {bandName} from "../record-findings";
  import SourceIdentity from "./SourceIdentity.svelte";
  import {focusFrom,focusParams,type SourceFocus} from "../signal-selection";
  import {recordParams} from "../record-context";
  import {readableSourceId} from "../operations-status";
  import {short, type AnalysisMessage as AnalysisMessageText} from "../analysis-messages";
  import {yTicks} from "../chart-axis";
  import ValueAxis from "./ValueAxis.svelte";
  import AnalysisMessage from "./AnalysisMessage.svelte";
  import {elapsedText} from "../time-axis";
  import { onMount } from "svelte";
  import { readChannels, signalName, type ChannelList } from "../history";
  import {defaultChannel} from "../summary-defaults";
  import {
    NoStoredEvidenceError, departureChart, readDepartures,
    type Baseline, type Departures,
  } from "../departures";
  import StatusNotice from "./StatusNotice.svelte";
  import {num} from "../format";
  import XAxis from "./XAxis.svelte";
  import {assetTabUrl, systemUrl} from "../routes";
  import {validatePeriods} from "../comparison";
  import {periodParams, windowParams, zoomWindow, pickFrom, type Span} from "../signal-selection";

  type Props = { assetId: string };
  type LoadState = "loading" | "ready" | "empty" | "unavailable" | "failed";
  let { assetId }: Props = $props();
  let channelState: LoadState = $state("loading");
  let analysisState: LoadState = $state("loading");
  let channels: ChannelList | null = $state(null);
  let result: Departures | null = $state(null);
  let error = $state("");
  let channelError = $state("");
  const params = new URLSearchParams(location.search);
  const investigation=pickFrom(params.get("monitor_pick"));
  let level = $state(params.get("departure_level") ?? "auto");
  let focus:SourceFocus|null=$state(focusFrom(params));
  let selectedRecord = $state(new URLSearchParams(location.search).get("record_key") ?? "");
  let selectedChannel = $state(params.get("monitor_channel") ?? "");
  const requestedBaseline = params.get("departure_baseline");
  let baseline: Baseline = $state(
    requestedBaseline === "first-50" || requestedBaseline === "all"
      ? requestedBaseline : "first-30",
  );
  let channelsRequest: AbortController | null = null;
  let resultRequest: AbortController | null = null;
  const chart = $derived(result ? departureChart(result) : null);

  const bases: Array<{ value: Baseline; label: string }> = [
    { value: "first-30", label: "기록 처음 30%" },
    { value: "first-50", label: "기록 처음 50%" },
    { value: "all", label: "기록 전체 분포" },
  ];

  function rememberSelection() {
    const url = new URL(location.href);
    url.searchParams.set("monitor_asset", assetId);
    url.searchParams.set("monitor_channel", selectedChannel);
    url.searchParams.set("departure_baseline", baseline);
    if(level!=="auto")url.searchParams.set("departure_level",level);else url.searchParams.delete("departure_level");
    if(selectedRecord) url.searchParams.set("record_key",selectedRecord); else url.searchParams.delete("record_key");
    for(const key of ["monitor_source","monitor_point","monitor_interpretation"])url.searchParams.delete(key);
    if(focus)for(const [key,value] of Object.entries(focusParams(focus)))url.searchParams.set(key,value);
    history.replaceState(history.state, "", url);
  }
  function changeChannel(channel: string) {
    if (!channels?.ids.includes(channel)) return;
    level="auto"; selectedChannel = channel; selectedRecord = ""; if(focus)focus={...focus,interpretation:undefined};
    rememberSelection();
    void analyze();
  }
  function changeBaseline(next: Baseline) {
    baseline = next;
    rememberSelection();
    void analyze();
  }

  async function loadChannels() {
    channelsRequest?.abort();
    resultRequest?.abort();
    const request = new AbortController();
    channelsRequest = request;
    channels = null;
    result = null;
    channelState = "loading";
    analysisState = "loading";
    error = "";
    channelError = "";
    try {
      const response = await readChannels(assetId, request.signal);
      if (request.signal.aborted) return;
      channels = response;
      if (!response.ids.length) {
        channelState = "empty";
        return;
      }
      if (!response.ids.includes(selectedChannel)) selectedChannel = await defaultChannel(assetId, response.ids, request.signal);
      if (request.signal.aborted) return;
      channelState = "ready";
      rememberSelection();
      await analyze();
    } catch (cause: unknown) {
      if (request.signal.aborted) return;
      channelState = "failed";
      channelError = cause instanceof Error ? cause.message : "신호 목록 조회 오류";
    }
  }
  async function analyze() {
    resultRequest?.abort();
    const request = new AbortController();
    resultRequest = request;
    result = null;
    analysisState = "loading";
    error = "";
    try {
      const evidence = await readDepartures(assetId, selectedChannel, baseline, request.signal, selectedRecord || undefined, focus, level);
      if (request.signal.aborted) return;
      result = evidence; if(evidence.context)focus={source:evidence.context.sourceId,point:evidence.context.pointId,interpretation:evidence.context.interpretationId}; selectedRecord = evidence.context?.key ?? ""; rememberSelection();
      analysisState = "ready";
    } catch (cause: unknown) {
      if (request.signal.aborted) return;
      if (cause instanceof NoStoredEvidenceError) {
        analysisState = "unavailable";
      } else {
        analysisState = "failed";
        error = cause instanceof Error ? cause.message : "분석 근거 조회 오류";
      }
    }
  }
  /** A found interval opens the comparison against the baseline it was found with, and the
   * signal zoomed around it with the interval already picked. Too long a span offers neither. */
  // The range a departure is judged by, in the signal's own values, named by the chosen baseline.
  const BASELINE_TEXT: Record<string, string> = {"first-30": "기록 처음 30%", "first-50": "기록 처음 50%", all: "기록 전체"};
  const unitOf = (found: Departures) => found.unit ?? channels?.names.get(found.selectedChannel)?.unit ?? null;
  /** 결과는 현상 → 비교 조건 → 수치 순으로 읽는다. 본문과 아래 이어 볼 곳이 같은 결과를 쓰도록 한 곳에서 만든다. */
  function told(found: Departures): AnalysisMessageText & {condition: string; numbers: string | null} {
    const first = found.intervals[0];
    const unit = unitOf(found), label = signalName(channels?.names, found.selectedChannel);
    const links = first ? intervalLinks(found, first.start, first.end) : null;
    const onset = departureChart(found)?.firstExceedance ?? null;
    // 마지막 값이 든 구간: 그 시작부터 기록 끝까지 범위 밖이다. 처음 벗어난 때와 따로 말한다(그 사이에는 드나들었다).
    const last = found.score.at(-1);
    const ending = last && last.distance >= found.threshold
      ? found.intervals.find(row => Date.parse(row.start) <= Date.parse(last.at) && Date.parse(last.at) <= Date.parse(row.end)) ?? null : null;
    const up = (ending ?? first)?.direction !== "down", shaking = /진동/u.test(label);
    const side = shaking ? (up ? "큽니다" : "작습니다") : (up ? "높습니다" : "낮습니다");
    const noun = named(quantityName(label));
    const range = rangeText(found, unit);
    return {
      headline: found.scored.state === "level-change" ? "일정하던 측정값이 달라진 구간이 " + found.intervalCount + "개 있습니다."
        : !found.intervalCount ? "비교 범위를 크게 벗어난 구간이 없습니다."
        : found.baseline.name === "all" || !onset ? "기록 전체 분포에서 크게 벗어난 구간이 " + found.intervalCount + "개 있습니다."
        : ending && dayText(ending.start) === dayText(onset.at) ? noun + " " + dayText(onset.at) + "부터 기록 끝까지 비교 범위보다 " + side + "."
        : ending ? noun + " " + dayText(onset.at) + "에 처음 비교 범위를 벗어났고, " + dayText(ending.start) + "부터는 기록 끝까지 범위보다 " + side + "."
        : noun + " " + dayText(onset.at) + "에 처음 비교 범위를 벗어났고, 크게 벗어난 구간이 " + found.intervalCount + "개 있습니다. 마지막 측정은 범위 안입니다.",
      condition: label + " · " + (BASELINE_TEXT[found.baseline.name] ?? "비교 기간") + (found.baseline.name === "all" ? "" : "와 비교")
        + (found.operation && found.operatingLevel != null ? " · " + bandName(found.operation, found.operatingLevel) + " 중" : ""),
      numbers: first ? (range ? "비교 범위 " + range + " → " : "") + "가장 " + (up ? "높을" : "낮을") + " 때 " + short(first.value) + (unit ? " " + unit : "")
        + " (" + dayText(first.start) + (dayText(first.start) === dayText(first.end) ? "" : " ~ " + dayText(first.end)) + ")" : null,
      meaning: "", certainty: "",
      next: links ? [
        ...(links.signal ? [{label: "가장 크게 벗어난 구간의 신호 보기", href: links.signal}] : []),
        ...(links.compare ? [{label: "기간 비교에서 이 구간 보기", href: links.compare}] : []),
      ] : [],
    };
  }
  function rangeText(found: Departures, unit: string | null): string | null {
    const {median, spread} = found.scored;
    if (median === null || spread === null) return null;
    return short(median - found.threshold * spread) + "~" + short(median + found.threshold * spread) + (unit ? " " + unit : "");
  }
  function usualRange(found: Departures, unit: string | null): string {
    const range = rangeText(found, unit);
    return (BASELINE_TEXT[found.baseline.name] ?? "비교 기간") + "의 비교 범위" + (range ? "(" + range + ")" : "");
  }
  function intervalLinks(found: Departures, start: string, end: string): {compare: string | null; signal: string | null} {
    const step = (found.bucketSeconds ?? 0) * 1000;
    const span: Span = {from: Date.parse(start), to: Math.max(Date.parse(end), Date.parse(start) + Math.max(step, 1000))};
    const link = (href: string, params: Record<string, string>) => {
      const url = new URL(href, location.origin);
      for (const [key, value] of Object.entries({...recordParams(found.context), ...(found.operatingLevel!=null && "compare_a" in params?{compare_level:String(found.operatingLevel)}:{}), ...params})) url.searchParams.set(key, value);
      return url.pathname + url.search;
    };
    const periods = {a: {from: found.baseline.from, to: found.baseline.to},
      b: {from: new Date(span.from).toISOString(), to: new Date(span.to).toISOString()}};
    let compare: string | null = null;
    try {
      validatePeriods(periods);
      compare = link(assetTabUrl(assetId, "change", "compare", "history", found.selectedChannel), periodParams(periods, "departure"));
    } catch { compare = null; }
    const window = zoomWindow(span);
    const signal = window ? link(assetTabUrl(assetId, "signals", null, null, found.selectedChannel), windowParams(window, span)) : null;
    return {compare, signal};
  }
  onMount(() => {
    void loadChannels();
    return () => { channelsRequest?.abort(); resultRequest?.abort(); };
  });
</script>

<section class="ui-panel departures" aria-labelledby="departures-title">
  <h2 class="visually-hidden" id="departures-title">기록 변화 찾기</h2>
  {#if investigation}<p class="context">이어서 조사하는 구간 · {date(new Date(investigation.from).toISOString())} ~ {date(new Date(investigation.to).toISOString())}. 선택한 기록 전체를 비교 기간과 견줍니다.</p>{/if}

  {#if channelState === "loading"}
    <StatusNotice message="저장된 신호 목록을 불러오고 있습니다." />
  {:else if channelState === "failed"}
    <StatusNotice kind="failure" title="신호 목록을 불러오지 못했습니다" message={channelError}
      actionLabel="다시 불러오기" onAction={() => void loadChannels()} />
  {:else if channelState === "empty"}
    <StatusNotice title="이 설비에 저장된 신호가 없습니다"
      message="데이터 연결과 수신 상태를 먼저 확인하세요."
      actionLabel="데이터 연결 확인하기" actionHref={systemUrl("connections")} />
  {:else if channels}
    <div class="analysis-workspace departure-workspace"><div class="departure-controls" aria-label="기록 변화 비교 조건">


    <div class="controls">
      <label for="departure-channel">신호
        <select id="departure-channel" value={selectedChannel}
          onchange={(event) => changeChannel(event.currentTarget.value)}>
          {#each channels.ids as id (id)}<option value={id}>{signalName(channels.names, id)}</option>{/each}
        </select>
      </label>
      <label for="departure-baseline">비교 기간
        <select id="departure-baseline" value={baseline}
          onchange={(event) => changeBaseline(event.currentTarget.value as Baseline)}>
          {#each bases as option (option.value)}
            <option value={option.value}>{option.label}</option>
          {/each}
        </select>
      </label>
      {#if result?.operation}{@const operating=result.operation}
      <label>비교할 운전 상태
        <select aria-label="비교할 부하" value={level==="auto"?String(result.operatingLevel??"all"):level} onchange={event=>{level=event.currentTarget.value;rememberSelection();void analyze();}}>
          <option value="all">모든 운전 상태</option>
          {#each operating.levels as _,i(i)}<option value={String(i+1)}>{bandName(operating,i+1)} 중</option>{/each}
        </select>
      </label>{/if}
    </div>
    {#if baseline === "all"}<p class="baseline-purpose">기록 전체의 분포에서 유독 다른 구간을 찾습니다. 이전과 이후의 비교는 아닙니다.</p>{/if}
    {#if channels.truncated}
      <StatusNotice kind="uncertain" message="신호가 많아 일부만 고를 수 있습니다." />
    {/if}
    </div>
    <div class="analysis-body">
    {#if analysisState === "loading"}
      <StatusNotice message="선택한 신호에서 달라진 구간을 찾고 있습니다." />
    {:else if analysisState === "failed"}
      <StatusNotice kind="failure" title="달라진 구간을 확인하지 못했습니다" message={error}
        actionLabel="같은 조건으로 다시 불러오기" onAction={() => void analyze()} />
      {#if selectedRecord||focus}<button type="button" class="ui-button" onclick={()=>{selectedRecord="";focus=null;rememberSelection();void analyze();}}>이 신호의 다른 기록 보기</button>{/if}
    {:else if analysisState === "unavailable"}
      <StatusNotice kind="uncertain" title="비교할 저장 기록이 없습니다"
        message="저장 기록을 신호 화면에서 확인하세요."
        actionLabel="신호 보기"
        actionHref={assetTabUrl(assetId, "signals")} />
    {:else if result}
      {#if result.context}<SourceIdentity id={result.context.sourceId} pointId={result.context.pointId} interpretationId={result.context.interpretationId} among={result.records.map(row=>row.sourceId)}/>{/if}
      {#if result.records.length > 1}<label>분석할 기록 <select value={selectedRecord} onchange={(event) => {selectedRecord=event.currentTarget.value;focus=null;rememberSelection();void analyze();}}>
        {#each result.records as record (record.key)}<option value={record.key}>{readableSourceId(record.sourceId)} · {record.pointId ?? "위치 미지정"} · {date(record.record.from)} ~ {date(record.record.to)} · {record.meaningLabel ?? "측정 항목 미지정"}{record.unit?" · "+record.unit:""}</option>{/each}
      </select></label>{/if}
      {#if result.scored.state === "short-baseline"}
        <StatusNotice kind="uncertain" title="비교 기간의 기록이 부족합니다"
          message="이 신호는 선택한 비교 기간의 기록이 적어 달라진 정도를 계산할 수 없습니다." />
      {:else if result.scored.state === "constant"}
        <StatusNotice kind="uncertain" title="비교 기간의 값이 변하지 않았습니다"
          message="비교 기간과 이후 기록에서 같은 값이 유지됩니다." />
      {:else}
        {@const said = told(result)}
        <p class="result-statement">{said.headline}</p>
        <p class="result-note">{said.condition}</p>
        {#if said.numbers}<p class="result-numbers">{said.numbers}</p>{/if}
        {#if chart}
          <p class="axis-note">세로축 · 비교 기간 변동 폭의 몇 배만큼 벗어났는지 (최고 {num(Number(chart.peak.toFixed(1)))}배)</p>
          <ValueAxis ticks={yTicks(0, chart.max, 8, 192, 4)} height={chart.height} unit="배">
          <svg viewBox={"0 0 " + chart.width + " " + chart.height} preserveAspectRatio="none" role="img"
            aria-label={"시간 순서대로 비교 기간에서 벗어난 정도. " + date(chart.first) + "부터 " + date(chart.last) + "까지. 기록이 없는 구간은 잇지 않습니다. 정확한 값은 아래 표에 있습니다."}>
            {#each yTicks(0, chart.max, 8, 192, 4) as tick (tick.value)}<line x1="0" x2={chart.width} y1={tick.y} y2={tick.y} class="grid" />{/each}
            <rect x={chart.baseline.x} y="0" width={chart.baseline.width} height={chart.height} class="baseline" />
            {#each chart.intervals as band, i (i)}
              <rect x={band.x} y="0" width={band.width} height={chart.height} class="found" />
            {/each}
            <line x1="0" x2={chart.width} y1={chart.thresholdY} y2={chart.thresholdY} class="threshold" />
            <path d={chart.path} class="line" />
            {#if chart.firstExceedance}
              <line x1={chart.firstExceedance.x} x2={chart.firstExceedance.x} y1="0" y2={chart.height} class="onset-line">
                <title>처음 크게 벗어남 · {date(chart.firstExceedance.at)}</title>
              </line>
              <circle cx={chart.firstExceedance.x} cy={chart.firstExceedance.y} r="4" class="onset-dot" />
            {/if}
            <path d={"M0 0 V" + chart.height + " H" + chart.width} class="axis" />
          </svg>
          {#snippet footer()}<XAxis lo={Date.parse(chart.first)} hi={Math.max(Date.parse(chart.last), Date.parse(chart.first) + 1)} scale={{kind: "clock"}} />{/snippet}
          </ValueAxis>
          <p class="legend"><span class="key baseline"></span>비교 기간
            {#if chart.intervals.length}<span class="key found"></span>크게 벗어난 구간{/if}
            <span class="key limit"></span>{result.threshold}배 (넘으면 크게 벗어남)
            {#if chart.firstExceedance}<span class="key onset"></span>처음 크게 벗어남 · {date(chart.firstExceedance.at)}{/if}</p>
          <details>
            <summary>시간별 벗어난 정도 표 ({result.score.length}개)</summary>
            <div class="table-scroll">
              <table>
                <caption>비교 기간 변동 폭의 몇 배만큼 벗어났는지</caption>
                <thead><tr><th scope="col">구간 시각</th><th scope="col">벗어난 정도</th></tr></thead>
                <tbody>
                  {#each result.score as point, i (point.at + i)}
                    <tr><td>{date(point.at)}</td><td>{point.distance.toFixed(2)}배</td></tr>
                  {/each}
                </tbody>
              </table>
            </div>
          </details>
        {/if}
      {/if}
      {#if told(result).next.length}<AnalysisMessage showHeadline={false} message={told(result)} />{/if}
      <details><summary>크게 벗어난 구간 {result.intervalCount}개</summary>
        {#if result.intervalCount === 0}
          <p class="context">선택한 기록에서 비교 범위를 크게 벗어난 구간이 없습니다.</p>
        {:else}
          <ol class="intervals">
            {#each result.intervals as interval, i (interval.start + interval.end + i)}
              {@const links = intervalLinks(result, interval.start, interval.end)}
              {@const unit = result.unit ?? channels?.names.get(result.selectedChannel)?.unit ?? null}
              {@const down = interval.direction !== "up"}
              <li>
                <strong>{date(interval.start)} ~ {date(interval.end)} · {elapsedText((Date.parse(interval.end)-Date.parse(interval.start))/1000)}</strong>
                <span>{usualRange(result, unit)}보다 {down ? "낮음" : "높음"}
                  · 가장 {down ? "낮을" : "높을"} 때 {short(interval.value)}{unit ? " " + unit : ""}</span>
                <span class="next">{#if links.compare}<a href={links.compare}>기간 비교에서 보기 →</a>{/if}
                  {#if links.signal}<a href={links.signal}>신호에서 이 구간 보기 →</a>{/if}</span>
              </li>
            {/each}
          </ol>
          <p class="context">가장 크게 벗어난 구간부터 최대 50개를 보여 줍니다.</p>
        {/if}
      </details>
      <details>
        <summary>기술 상세</summary>
        <p class="context">신호 {signalName(channels?.names, result.selectedChannel)} · 단위 {result.unit ?? channels?.names.get(result.selectedChannel)?.unit ?? "미확인"}
          · 비교 기간 {date(result.baseline.from)} ~ {date(result.baseline.to)}
          · 크게 벗어남 {result.threshold}배 이상 · 집계 간격 {elapsedText(result.bucketSeconds)} 평균</p>
        <p class="context">벗어난 정도 = 비교 기간 중앙값과의 차이 ÷ 비교 기간 변동 폭(MAD 기반).
          <a href={assetTabUrl(assetId, "signals", null, null, selectedChannel)}>신호 탭에서 출처와 품질 확인 →</a></p>
      </details>
    {/if}    </div></div>

  {/if}
</section>

<style>
  .departure-controls{grid-column:1;grid-row:1;border-bottom:1px solid var(--color-border);padding-bottom:var(--space-3)}
  .departure-controls .controls{max-width:960px}.departure-controls .baseline-purpose{font-size:var(--font-small);margin:var(--space-2) 0 0;color:var(--color-ink-muted)}

  .departures { min-width: 0; }
  .context { color: var(--color-ink-muted); overflow-wrap: anywhere; }
  .controls { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: var(--space-4); }
  label { display: grid; gap: var(--space-1); font-weight: 650; font-size: var(--font-small); }
  select { min-width: 0; width: 100%; padding: 0 var(--space-3); color: var(--color-ink);
    background: var(--color-surface); border: 1px solid var(--color-border);
    border-radius: var(--radius-control); }
  .intervals { padding-inline-start: var(--space-5); }
  .intervals li { padding-block: var(--space-3); border-bottom: 1px solid var(--color-border); }
  .intervals span { display: block; color: var(--color-ink-muted); overflow-wrap: anywhere; }
  .intervals .next { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-4); margin-top: var(--space-1); }
  svg { width: 100%; height: 200px; display: block; margin-top: var(--space-2); }
  svg path, svg line { vector-effect: non-scaling-stroke; }
  .axis { fill: none; stroke: var(--color-border); stroke-width: 2; }
  .grid { stroke: var(--color-border); stroke-width: 1; opacity: .7; }
  .line { fill: none; stroke: var(--color-action); stroke-width: 1.5; }
  .threshold { stroke: var(--color-failure-ink); stroke-dasharray: 5 4; }
  .baseline { fill: var(--color-border); opacity: 0.45; }
  .found { fill: var(--color-failure-ink); opacity: 0.14; }
  .onset-line { stroke: var(--color-caution-ink); stroke-width: 2; stroke-dasharray: 3 3; }
  .onset-dot { fill: var(--color-caution-ink); stroke: var(--color-surface); stroke-width: 2; }
  .axis-note, .legend { color: var(--color-ink-muted); font-size: var(--font-small); margin: var(--space-2) 0 0; }
  .axis-note { margin-top: var(--space-4); }
  .result-numbers { margin: var(--space-1) 0 0; font-weight: 650; font-variant-numeric: tabular-nums; }
  .legend { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-1) var(--space-2); }
  .key { display: inline-block; width: 14px; height: 10px; border-radius: 2px; }
  .key.baseline { background: var(--color-border); }
  .key.found { background: var(--color-failure-ink); opacity: 0.3; margin-inline-start: var(--space-2); }
  .key.limit { height: 0; border-top: 2px dashed var(--color-failure-ink); border-radius: 0; margin-inline-start: var(--space-2); }
  .key.onset { width: 0; height: 12px; border-left: 2px dashed var(--color-caution-ink); border-radius: 0; margin-inline-start: var(--space-2); }
  summary { color: var(--color-action); font-weight: 650; cursor: pointer; padding-block: var(--space-2); }
  .table-scroll { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; margin-top: var(--space-2); font-size: var(--font-small); }
  th, td { padding: var(--space-2); border-bottom: 1px solid var(--color-border); text-align: left; }
  caption { padding-block: var(--space-2); color: var(--color-ink-muted); text-align: left; }
</style>
