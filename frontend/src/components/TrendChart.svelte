<script lang="ts">
  import {measure, yTicks} from "../chart-axis";
  import {tracePath} from "../asset-overview";
  import {pointInBucket, SERIES_COLORS, type FleetChange, type FleetGroup, type FleetSeries} from "../fleet-observation";
  import {measurementScale} from "../time-axis";
  import {weekendSpans} from "../date-format";
  import {nearestPosition} from "../plot-selection";
  import ValueAxis from "./ValueAxis.svelte";
  import XAxis from "./XAxis.svelte";
  import PlotCursor from "./PlotCursor.svelte";
  /** 추이 그래프의 공통 규칙: 같은 단위의 신호 묶음을 한 눈금에 겹치고, 찾은 변화는 옅은 구간과 시작선으로,
   * 처음 수준은 회색 점선으로 표시한다. 오른쪽 끝은 마지막 측정(모니터링 중이면 모니터링 시점)이다.
   * 포인터를 올린 자리(cursor)는 부모가 값 줄에 읽어 쓴다. 공유 가로축을 위에 따로 그릴 때는 axis=false.
   * 조사 화면은 처음 범위(band: 변화로 판단하지 않는 범위)와 같은 부하의 값(marks)을 더 그린다.
   * spread는 첫 계열의 칸마다 최저~최고: 두 수준을 오가는 값은 평균선만으로는 실제로 없던 값처럼 보인다. */
  let {group, series, lo, hi, changes, reference = null, band = null, marks = [], spread = [], live = false, height = 150, axis = true,
    colors = SERIES_COLORS, guide = null, endLabel = false, selectedRange = false, halves = null, picked = $bindable(null), cursor = $bindable(null),
    guideSamples = false, distinctLines = false, onsetLink, formatValue, others = [], weekends = false, limit = null, ahead = null, frame = null, onPick, onHover}: {
    group: FleetGroup; series: FleetSeries[]; lo: number; hi: number; changes: FleetChange[]; reference?: number | null;
    band?: {low: number; high: number} | null; marks?: {x: number; value: number}[]; colors?: string[];
    spread?: {x: number; low: number; high: number; join: boolean}[];
    live?: boolean; height?: number; axis?: boolean; picked?: number | null; cursor?: number | null; onPick?: (at: number) => void; onHover?: (at: number | null) => void;
    /** 같은 시간축의 다른 그래프에서 가리킨 자리(그 세로선을 여기에도 그린다). */
    guide?: number | null;
    guideSamples?: boolean;
    distinctLines?: boolean;
    onsetLink?: {href: string; label: string; title: string; text?: string; onOpen: () => void};
    /** 넘으면 안 되는 값(정격 전류 같은). 붉은 점선과 이름으로 긋고 눈금에 넣는다. */
    limit?: {value: number; label: string} | null;
    /** 기록 끝에서 기준에 닿는 때까지: 점선으로 잇고 닿는 자리에 때를 적는다. 그래프 범위(lo~hi)가 그 때를 품어야 한다. */
    ahead?: {from: {x: number; value: number}; to: {x: number; value: number}; label: string} | null;
    /** 세로축이 늘 품을 값의 범위. 재생 중에는 기록 전체의 최저~최고를 준다: 그린 값만으로 축을 잡으면
     * 재생 초반의 작은 흔들림이 급상승처럼 커 보이고, 재생하는 동안 축이 계속 바뀐다. */
    frame?: {low: number; high: number} | null;
    /** 시간축에서 주말(토·일)을 옅게 칠한다. 평일과 주말에 달리 도는 설비가 많다. */
    weekends?: boolean;
    /** 고른 변화 밖의 다른 변화 시기: 옅게만 칠한다(시작선·표시 없음). */
    others?: {from: number; to: number}[];
    formatValue?: (at: number) => string;
    endLabel?: boolean;
    selectedRange?: boolean;
    /** 변화 구간 앞 절반·뒤 절반에 움직인 양. 가운데 점선과 각 절반 위의 값으로 빨라지는지 보인다. */
    halves?: {from: number; to: number; change: number}[] | null} = $props();
  const W = 1000;
  let hover: number | null = $state(null);
  let plotWidth = $state(0);
  // 한계선 이름이 차지하는 왼쪽 폭(px). 글자 수로 어림한다. 이 안에는 '주말' 글자를 두지 않는다.
  const limitLabelEnd = $derived(limit ? 6 + limit.label.length * 11 + 12 : 0);
  const values = $derived(series.flatMap(row => row.points.map(point => point.value)));
  // 처음 범위와 같은 부하의 값도 같은 눈금 안에 들어와야 한다.
  const extra = $derived([...(reference === null ? [] : [reference]), ...(frame ? [frame.low, frame.high] : []), ...(limit ? [limit.value] : []), ...(ahead ? [ahead.to.value] : []), ...(band ? [band.low, band.high] : []), ...marks.map(point => point.value),
    ...spread.flatMap(point => [point.low, point.high])]);
  // 최저~최고 띠: 이어진 칸끼리 한 덩어리로(측정이 끊긴 곳에서는 띠도 끊는다).
  const spreadPath = $derived.by(() => {
    const runs: (typeof spread)[] = [];
    for (const point of spread) if (point.join && runs.length) runs.at(-1)!.push(point); else runs.push([point]);
    return runs.map(run => "M" + run.map(point => x(point.x).toFixed(1) + " " + y(point.high).toFixed(1)).join("L")
      + "L" + [...run].reverse().map(point => x(point.x).toFixed(1) + " " + y(point.low).toFixed(1)).join("L") + "Z").join(" ");
  });
  const low = $derived(values.length ? Math.min(...values, ...extra) : 0);
  const high = $derived(values.length ? Math.max(...values, ...extra) : 1);
  const pad = $derived(high > low ? (high - low) * 0.1 : Math.max(Math.abs(low) * 0.02, 0.5));
  const span = $derived(Math.max(hi - lo, group.axis === "time" ? 1000 : 1));
  const x = (n: number) => (n - lo) / span * W;
  const y = (n: number) => height - 4 - (n - low + pad) / (high - low + 2 * pad) * (height - 8);
  const ticks = $derived(values.length ? yTicks(low - pad, high + pad, 4, height - 4, 3) : []);
  const positions = $derived(series.find(row => row.key === group.focus)?.points.map(point => point.x) ?? series[0]?.points.map(point => point.x) ?? []);
  const scale = $derived(group.axis === "acquisition" ? measurementScale(group.periodSeconds) : {kind: "clock" as const});
  const shown = $derived(changes.filter(change => change.from <= lo + span && change.to >= lo));
  // 하루보다 좁으면 주말인지가 읽을 거리가 아니고, 석 달보다 넓으면 칠한 띠가 그래프를 덮는다.
  const weekendRanges = $derived(weekends && group.axis === "time" && span >= 86_400_000 && span <= 92 * 86_400_000
    ? weekendSpans(lo, lo + span) : []);
  $effect(() => { cursor = hover ?? picked; });
  function move(event: PointerEvent) {
    if (event.buttons) return;
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const at = lo + Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)) * span;
    hover = guideSamples && group.axis === "time" ? at : nearestPosition(positions, at);
    onHover?.(hover);
  }
  function leave() { hover = null; onHover?.(null); }
  const at = $derived.by(() => {
    const position = guideSamples ? guide ?? hover ?? picked : hover ?? guide ?? picked;
    return position !== null && position >= lo && position <= lo + span ? position : null;
  });
  const last = $derived(series.map((row, index) => ({row, index, point: row.points.at(-1)})).filter(item => item.point));
  const samples = $derived(!guideSamples || at === null ? [] : series.flatMap((row, index) => {
    const point = pointInBucket(row.points, at!, group.bucketMs);
    return point ? [{row, index, point}] : [];
  }));
  // 처음 수준 점선은 그 설비의 기록이 있는 곳까지만(공유 축에서 짧은 기록 뒤로 이어지지 않게).
  const end = $derived(Math.max(...series.map(row => row.points.at(-1)?.x ?? lo)));
  const pct = (n: number) => Math.max(0, Math.min(100, x(n) / W * 100));
  const onset = $derived(onsetLink ? shown.find(change => change.from >= lo) ?? null : null);
  // 두 절반이 모두 그래프 폭의 6% 넘게 보일 때만 적는다. 좁으면 값이 서로 겹쳐 읽히지 않는다.
  const paced = $derived(halves && halves.every(half => pct(half.to) - pct(half.from) >= 6) ? halves : null);
</script>

{#if values.length}
  <div class:annotated={onset !== null}>
  <ValueAxis {ticks} {height} unit={group.unit}>
    <div class="plot" role="presentation" bind:clientWidth={plotWidth} onpointermove={move} onpointerleave={leave}>
      <PlotCursor {positions} value={picked} {lo} hi={lo + span} label={group.label + " 측정 시점 선택"} {formatValue} onSelect={value => { picked = value; onPick?.(value); }}>
        <svg viewBox={"0 0 " + W + " " + height} preserveAspectRatio="none" role="img" style:height={height + "px"}
          aria-label={series.map(row => row.label).join(" · ") + " 실측 추이" + (shown.length ? " · 특이사항 " + shown.length + "곳" : "")}>
          {#each weekendRanges as weekend (weekend.from)}<rect class="weekend" x={x(weekend.from)} width={x(weekend.to) - x(weekend.from)} {height}/>{/each}
          {#each ticks as tick (tick.value)}<line x1="0" x2={W} y1={tick.y} y2={tick.y} class="grid"/>{/each}
          {#each others.filter(other => other.from <= lo + span && other.to >= lo) as other (other.from + ":" + other.to)}
            {@const start = Math.max(0, x(other.from))}
            <rect class="change other" x={start} width={Math.max(3, Math.min(W, x(other.to)) - start)} {height}/>
          {/each}
          {#each shown as change (change.key + change.from)}
            {@const start = Math.max(0, x(change.from))}
            <rect class="change" class:pinned={selectedRange} x={start} width={Math.max(3, Math.min(W, x(change.to)) - start)} {height}/>
          {/each}
          {#if band}<rect class="band" x="0" width={Math.min(W, x(end))} y={y(band.high)} height={Math.max(1, y(band.low) - y(band.high))}/>{/if}
          {#if reference !== null}<line class="reference" x1="0" x2={Math.min(W, x(end))} y1={y(reference)} y2={y(reference)}/>{/if}
          {#if limit}<line class="limit" x1="0" x2={W} y1={y(limit.value)} y2={y(limit.value)}/>{/if}
          {#if ahead}<rect class="ahead-zone" x={x(ahead.from.x)} width={Math.max(0, W - x(ahead.from.x))} {height}/>
            <line class="ahead" x1={x(ahead.from.x)} y1={y(ahead.from.value)} x2={x(ahead.to.x)} y2={y(ahead.to.value)}/>{/if}
          {#if spread.length}<path class="spread" d={spreadPath} style:fill={colors[0]}/>{/if}
          {#each series as row, index (row.key)}
            <path d={tracePath(row.points.map(point => ({x: x(point.x), y: y(point.value), join: point.join})))} stroke={colors[index % colors.length]}
              class:dashed={distinctLines && index === 1} class:dotted={distinctLines && index === 2}/>
          {/each}
          <!-- 늘어나는 그림에서도 둥근 점이 되도록 길이 0의 선에 둥근 끝을 쓴다. -->
          {#if marks.length}<path class="marks" stroke={colors[0]} d={marks.filter(point => point.x >= lo && point.x <= lo + span).map(point => "M" + x(point.x).toFixed(1) + " " + y(point.value).toFixed(1) + "h0").join(" ")}/>{/if}
          {#each shown as change (change.key + change.from)}{#if change.from >= lo}<line class="onset" x1={x(change.from)} x2={x(change.from)} y1="0" y2={height}/>{/if}{/each}
          {#if paced}<line class="half" x1={x(paced[1].from)} x2={x(paced[1].from)} y1="0" y2={height}/>{/if}
          {#if at !== null}<line class="cursor" x1={x(at)} x2={x(at)} y1="0" y2={height}/>{/if}
        </svg>
      </PlotCursor>
      {#if onset && onsetLink}
        <a class="onset-link" class:align-end={pct(onset.from) > 50} style:left={pct(onset.from) + "%"}
          href={onsetLink.href} aria-label={onsetLink.label} title={onsetLink.title} onclick={onsetLink.onOpen}>{onsetLink.text ?? "특이사항 상세"} →</a>
      {/if}
      {#each shown as change (change.key + change.from)}{#if change.from >= lo}<span class="mark" style:left={pct(change.from) + "%"}></span>{/if}{/each}
      {#if limit}<span class="limit-label" style:top={y(limit.value) / height * 100 + "%"}>{limit.label}</span>{/if}
      {#if ahead}<span class="ahead-dot" style:left={pct(ahead.to.x) + "%"} style:top={y(ahead.to.value) / height * 100 + "%"}></span>
        <span class="ahead-label" style:top={y(ahead.to.value) / height * 100 + "%"} style:right={(100 - pct(ahead.to.x)) + "%"}>{ahead.label}</span>{/if}
      <!-- 낮은 보조 그래프에는 이름을 적지 않는다. 같은 시간축의 주 그래프가 적는다. -->
      {#if height >= 120}{#each weekendRanges as weekend (weekend.from)}{#if pct(weekend.to) - pct(weekend.from) >= 4
        && !shown.some(change => change.from >= lo && Math.abs(pct(change.from) - (pct(weekend.from) + pct(weekend.to)) / 2) < 3)
        && (pct(weekend.from) + pct(weekend.to)) / 2 / 100 * plotWidth - 16 > limitLabelEnd}
        <span class="weekend-label" style:left={(pct(weekend.from) + pct(weekend.to)) / 2 + "%"}>주말</span>{/if}{/each}{/if}
      <!-- 변화 구간 앞·뒤 절반의 변화량은 띠 위쪽에 적는다. 기준 도달 표시가 위쪽에 있으면 겹치지 않게 띠 아래쪽에 적는다. -->
      {#if paced}{#each paced as half, index (half.from)}
        <span class="half-label" class:low={ahead !== null && y(ahead.to.value) < 48} style:left={(pct(half.from) + pct(half.to)) / 2 + "%"}>
          {(index ? "뒤 절반 " : "앞 절반 ") + (half.change > 0 ? "+" : "") + measure(half.change, group.unit, 3)}</span>{/each}{/if}
      {#each last as item (item.row.key)}
        <span class="dot" class:live style:left={pct(item.point!.x) + "%"} style:top={y(item.point!.value) / height * 100 + "%"}
          style:--dot={colors[item.index % colors.length]}></span>
        {#if endLabel && !live && item.row.key === group.focus && (guideSamples ? at === null : hover === null)}
          <span class="end-label" class:at-start={pct(item.point!.x) < 33}
            style:left={pct(item.point!.x) + "%"} style:top={y(item.point!.value) / height * 100 + "%"}
            style:--dot={colors[item.index % colors.length]}>{measure(item.point!.value, group.unit, group.unit === "V" ? 4 : 3)}</span>
        {/if}
      {/each}
      {#each samples as item (item.row.key)}
        <span class="dot sample" aria-hidden="true" style:left={pct(item.point.x) + "%"} style:top={y(item.point.value) / height * 100 + "%"}
          style:--dot={colors[item.index % colors.length]}></span>
      {/each}
    </div>
    {#snippet footer()}{#if axis}<XAxis {lo} hi={lo + span} {scale}/>{/if}{/snippet}
  </ValueAxis>
  </div>
{:else}<div class="empty" style:height={height + "px"}>{live ? "이 시점까지 끝난 측정 구간이 아직 없습니다" : "표시할 측정이 없습니다"}</div>{/if}

<style>
  .plot{position:relative}
  .annotated{padding-block-start:28px}
  .onset-link{position:absolute;top:-28px;z-index:1;padding:1px 6px;border:1px solid var(--color-change-mark);border-radius:4px;background:var(--color-uncertain-surface);color:var(--color-caution-ink);font-size:var(--font-label);font-weight:650;text-decoration:none;white-space:nowrap}
  .onset-link.align-end{translate:-100% 0}
  .onset-link:hover{text-decoration:underline}
  svg{display:block;width:100%;overflow:hidden}
  .grid{stroke:#e3eaee;stroke-width:1}
  .weekend{fill:#eef2f7}
  .limit{stroke:var(--color-failure-ink);stroke-width:1.5;stroke-dasharray:6 4;vector-effect:non-scaling-stroke}
  .ahead-zone{fill:var(--color-ink-muted);opacity:.06}
  .ahead{stroke:var(--color-failure-ink);stroke-width:2;stroke-dasharray:2 4;stroke-linecap:round;vector-effect:non-scaling-stroke}
  .ahead-dot{position:absolute;width:9px;height:9px;margin:-4.5px 0 0 -4.5px;border-radius:50%;background:var(--color-failure-ink);pointer-events:none}
  .ahead-label{position:absolute;transform:translate(-6px,calc(-100% - 6px));padding:1px 5px;border-radius:3px;background:var(--color-surface);color:var(--color-failure-ink);font-size:var(--font-label);font-weight:650;white-space:nowrap;pointer-events:none}
  .limit-label{position:absolute;left:6px;transform:translateY(-120%);padding:0 4px;border-radius:3px;background:var(--color-surface);color:var(--color-failure-ink);font-size:var(--font-label);font-weight:650;white-space:nowrap;pointer-events:none}
  .weekend-label{position:absolute;top:2px;transform:translateX(-50%);padding:0 3px;background:#eef2f7;white-space:nowrap;color:var(--color-ink-muted);font-size:var(--font-label);pointer-events:none}
  .change{fill:var(--color-change-fill)}
  .change.other{fill:none;stroke:var(--color-change-mark);stroke-width:1;stroke-dasharray:3 2;vector-effect:non-scaling-stroke}
  .change.pinned{stroke:var(--color-change-line);stroke-width:1.5;vector-effect:non-scaling-stroke;fill:color-mix(in srgb,var(--color-change-fill) 86%,var(--color-change-line))}
  .onset{stroke:var(--color-change-line);stroke-width:1.5}
  .reference{stroke:var(--color-reference-line);stroke-width:1;stroke-dasharray:5 4}
  .band{fill:var(--color-reference-line);opacity:.1}
  .spread{stroke:none;opacity:.22}
  .marks{fill:none;stroke-width:6;stroke-linecap:round;opacity:.55}
  path{fill:none;stroke-width:1.6;stroke-linejoin:round}
  path.dashed{stroke-dasharray:6 3}
  path.dotted{stroke-dasharray:2 3}
  line,path{vector-effect:non-scaling-stroke}
  .cursor{stroke:var(--color-ink);stroke-dasharray:3 3;stroke-width:1}
  .half{stroke:var(--color-change-line);stroke-dasharray:2 3;stroke-width:1.5}
  .half-label.low{top:auto;bottom:6px}
  .half-label{position:absolute;top:6px;transform:translateX(-50%);padding:1px 5px;border-radius:3px;background:var(--color-surface);color:var(--color-ink);font-size:var(--font-label);font-weight:650;font-variant-numeric:tabular-nums;white-space:nowrap;pointer-events:none}
  .mark{position:absolute;top:-6px;width:0;height:0;margin-left:-5px;border:5px solid transparent;border-top:6px solid var(--color-change-mark);pointer-events:none}
  .dot{position:absolute;width:8px;height:8px;margin:-4px 0 0 -4px;border-radius:50%;background:var(--dot);box-shadow:0 0 0 2px var(--color-surface);pointer-events:none}
  .dot.sample{z-index:1;background:var(--color-surface);border:2px solid var(--dot)}
  .end-label{position:absolute;transform:translate(calc(-100% - 8px),-100%);padding:1px 4px;border-radius:3px;background:var(--color-surface);color:var(--color-ink);border-bottom:2px solid var(--dot);white-space:nowrap;font-size:var(--font-label);font-weight:650;pointer-events:none}
  .end-label.at-start{transform:translate(8px,-100%)}
  .dot.live::after{content:"";position:absolute;inset:-4px;border-radius:50%;border:2px solid var(--dot);animation:pulse 1.4s ease-out infinite}
  @keyframes pulse{from{transform:scale(.6);opacity:.9}to{transform:scale(1.8);opacity:0}}
  @media (prefers-reduced-motion:reduce){.dot.live::after{animation:none}}
  .empty{display:grid;place-items:center;font-size:var(--font-label);color:var(--color-ink-muted);background:repeating-linear-gradient(0deg,transparent 0 24px,#eef2f4 24px 25px)}
</style>
