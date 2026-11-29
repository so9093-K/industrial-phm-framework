<script lang="ts">
  import {clockText} from "../date-format";
  import {bandName, levelColors, type Operation} from "../record-findings";
  import PlotCursor from "./PlotCursor.svelte";
  import ValueAxis from "./ValueAxis.svelte";
  import XAxis from "./XAxis.svelte";

  /** 관제 그래프 아래, 같은 시간축의 운전 수준 띠. 칸마다 수준별 측정 비율을 쌓아, 연속 운전·오가는 운전·
   * 쉬는 기간이 한눈에 보이게 한다. 운전 방식이 초기와 달랐던 날들은 띠 위에 표시한다. */
  let {operation, lo, hi, until = null, height = 40, axis = true, guide = null, picked = null, marks = [], onHover, onPick}: {
    operation: Operation; lo: number; hi: number;
    /** 재생 중이면 그 위치까지 다 지난 칸만 그린다. */
    until?: number | null; height?: number;
    /** 띠 아래에 시간축을 그리는지(그래프 묶음이 따로 그리면 false). */
    axis?: boolean;
    /** 같은 시간축의 다른 그래프에서 가리킨 자리. */
    guide?: number | null;
    /** 고른 시점(같은 시간축의 그래프와 함께 고른다). */
    picked?: number | null;
    /** 운전 방식이 초기와 달랐던 날들. */
    marks?: {from: number; to: number}[];
    onHover?: (at: number | null) => void; onPick?: (at: number) => void} = $props();
  const W = 1000, BAR = 5;
  const colors = $derived(levelColors(operation.levels.length));
  const span = $derived(Math.max(1, hi - lo));
  const x = (at: number) => (at - lo) / span * W;
  // 칸이 많으면 화면 폭에 맞게 모은다(최대 240칸). 각 칸은 그 안에서 시작한 시간 칸의 측정을 더한다.
  const columns = $derived.by(() => {
    const width = operation.bucketSeconds * 1000, count = 240;
    const merged = new Map<number, number[]>();
    for (const bucket of operation.timeline) {
      const start = Date.parse(bucket.at);
      if (start + width <= lo || start >= hi || (until !== null && start + width > until)) continue;
      const index = Math.max(0, Math.min(count - 1, Math.floor((start - lo) / span * count)));
      const sum = merged.get(index) ?? new Array<number>(bucket.counts.length).fill(0);
      bucket.counts.forEach((value, band) => { sum[band] += value; });
      merged.set(index, sum);
    }
    return [...merged].map(([index, counts]) => ({from: lo + span * index / count, to: lo + span * (index + 1) / count,
      counts, total: counts.reduce((a, b) => a + b, 0)})).filter(column => column.total > 0);
  });
  // 키보드로 고를 수 있는 시점: 보이는 범위(재생 중이면 다 지난 칸까지)의 시간 칸 시작.
  const positions = $derived(operation.timeline.map(row => Date.parse(row.at))
    .filter(start => start >= lo && start <= hi && (until === null || start + operation.bucketSeconds * 1000 <= until)));
  const shown = $derived(marks.filter(mark => mark.to > lo && mark.from < hi && (until === null || mark.from <= until)));
  function at(event: PointerEvent): number {
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    return lo + Math.max(0, Math.min(1, (event.clientX - rect.left) / Math.max(1, rect.width))) * span;
  }
</script>

<div class="lane">
  <ValueAxis ticks={[]} height={height + BAR + 2} unit={null}>
    <div class="plot" role="presentation" onpointermove={event => { if (!event.buttons) onHover?.(at(event)); }} onpointerleave={() => onHover?.(null)}>
    <PlotCursor {positions} value={picked} {lo} {hi} label="운전 수준 시점 선택" formatValue={clockText} onSelect={value => onPick?.(value)}>
    <svg viewBox={"0 0 " + W + " " + (height + BAR + 2)} preserveAspectRatio="none" role="img" style:height={height + BAR + 2 + "px"}
      aria-label={"운전 수준 · " + operation.levels.map((_, index) => bandName(operation, index + 1)).join(" · ")}>
      {#each shown as mark (mark.from)}
        <rect class="mark" x={Math.max(0, x(mark.from))} width={Math.max(2, Math.min(W, x(until === null ? mark.to : Math.min(mark.to, until))) - Math.max(0, x(mark.from)))} y="0" height={BAR}/>
      {/each}
      {#each columns as column (column.from)}
        {@const left = x(column.from)}
        {@const width = Math.max(0.6, x(column.to) - left)}
        {#each column.counts as count, band (band)}
          {@const below = column.counts.slice(0, band).reduce((a, b) => a + b, 0)}
          {#if count}<rect x={left} width={width + 0.4} y={BAR + 2 + height - (below + count) / column.total * height}
            height={count / column.total * height} fill={colors[band]}/>{/if}
        {/each}
      {/each}
      {#if guide !== null && guide >= lo && guide <= hi}<line class="cursor" x1={x(guide)} x2={x(guide)} y1="0" y2={height + BAR + 2}/>{/if}
    </svg>
    </PlotCursor>
    </div>
    {#snippet footer()}{#if axis}<XAxis {lo} {hi} scale={{kind: "clock"}}/>{/if}{/snippet}
  </ValueAxis>
</div>

<style>
  .lane { min-width: 0; }
  svg { display: block; width: 100%; background: var(--color-surface-selected); cursor: crosshair; }
  .mark { fill: var(--color-change-mark); }
  .cursor { stroke: var(--color-ink); stroke-dasharray: 3 3; stroke-width: 1; vector-effect: non-scaling-stroke; }
</style>
