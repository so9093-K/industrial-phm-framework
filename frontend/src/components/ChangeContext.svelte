<script lang="ts">
  import {acquisitionAt} from "../time-axis";
  import type {EvidenceFocus} from "../change-evidence";
  import {readSpectrum, type Acquisition, type Spectrum, type Spans} from "../spectrum";
  import {aroundBand, comparisonBand, relativePower} from "../frequency-view";
  import {measure} from "../chart-axis";
  import FrequencyPlot from "./FrequencyPlot.svelte";

  // part: 오른쪽 칸의 수치(facts) 또는 그래프 아래에 넓게 그리는 주파수 스펙트럼(spectrum). 좁은 칸에 스펙트럼을
  // 쌓으면 오른쪽만 길어져 왼쪽 그래프 아래가 비고, 110 px 높이의 선과 눈금은 빽빽했다.
  let {focus, assetId, selected = null, onClear, part = "facts"}: {focus: EvidenceFocus; assetId: string; selected?: number | null;
    onClear?: () => void; part?: "facts" | "spectrum"} = $props();
  const rows = $derived(focus.kind === "history" ? focus.item.related : focus.change.related);
  const condition = $derived(focus.kind === "history" ? focus.condition : null);
  const input = $derived.by((): {source: Acquisition; spans: Spans; channel: string; asset: string} | null => {
    if (part !== "spectrum") return null;
    if (focus.kind !== "vibration" || !focus.record.sourceId || !focus.record.bindingId) return null;
    const first = focus.record.first ?? 1, last = focus.record.last ?? focus.change.to;
    return {
      asset: assetId,
      source: {source: focus.record.sourceId, binding: focus.record.bindingId, first, last, count: last - first + 1},
      spans: {a: focus.change.baseline, b: {from: focus.change.from, to: focus.change.to}},
      channel: focus.change.feature.slice(8, focus.change.feature.lastIndexOf(".")),
    };
  });
  let average = $state<Spectrum | null>(null);
  let measurement = $state<Spectrum | null>(null);
  let averageFailed = $state(false);
  let measurementFailed = $state(false);
  $effect(() => {
    const current = input;
    average = null;
    averageFailed = false;
    if (!current) return;
    const request = new AbortController();
    void readSpectrum(current.asset, current.source, current.spans, request.signal)
      .then(result => { if (!request.signal.aborted) average = result; })
      .catch(() => { if (!request.signal.aborted) averageFailed = true; });
    return () => request.abort();
  });
  $effect(() => {
    const current = input, ordinal = selected;
    measurement = null;
    measurementFailed = false;
    if (!current || ordinal === null || ordinal < current.source.first || ordinal > current.source.last) return;
    const request = new AbortController();
    const timer = setTimeout(() => {
      void readSpectrum(current.asset, current.source, {a: current.spans.a, b: {from: ordinal, to: ordinal}}, request.signal)
        .then(result => { if (!request.signal.aborted) measurement = result; })
        .catch(() => { if (!request.signal.aborted) measurementFailed = true; });
    }, 160);
    return () => { clearTimeout(timer); request.abort(); };
  });
  const averageChannel = $derived(average?.channels.find(row => row.id === input?.channel));
  const changedBand = $derived(averageChannel ? comparisonBand(averageChannel) : null);
  const bandNote = $derived.by(() => {
    if (selected !== null || !changedBand) return null;
    const before = measure(changedBand.a * 100, "%", 3);
    const after = measure(changedBand.b * 100, "%", 3);
    if (before === after) return null;
    return {
      text: changedBand.b > changedBand.a ? "이 대역의 진동 에너지 비중이 커졌습니다" : "이 대역의 진동 에너지 비중이 줄었습니다",
      values: before + " → " + after,
    };
  });
  const shown = $derived(selected === null ? average : measurement);
  const spectrum = $derived(shown?.channels.find(row => row.id === input?.channel));
  const domain = $derived(shown ? changedBand ? aroundBand(changedBand, shown.samplingRate / 2) : {from: 0, to: shown.samplingRate / 2} : null);
  const series = $derived.by(() => {
    if (!spectrum) return [];
    const reference = Math.max(...spectrum.a, ...spectrum.b);
    return [
      {label: "비교 기간 평균", values: relativePower(spectrum.a, reference)},
      {label: selected === null ? "변화 구간 평균" : acquisitionAt(selected, focus.kind === "vibration" ? focus.record.periodSeconds : null), values: relativePower(spectrum.b, reference), comparison: true},
    ];
  });
  const label = (row: typeof rows[number]) => row.label;
  // 기록 끝까지 이어지는 진동 변화는 위에서 '지금' 값으로 말한다. 함께 달라진 특징도 같은 때의 값을
  // 보인다. 구간 대표값을 두면 수평이 지금 7.27 g인데 '3.23 g'로 읽혔다.
  const ongoing = $derived(focus.kind === "vibration" && focus.record.last !== null && focus.change.to >= focus.record.last);
  const after = (row: typeof rows[number]) => ongoing && "latest" in row && row.latest !== null ? row.latest : row.current;
</script>
{#if part === "facts"}
<aside class="context" aria-label="특이사항과 함께 본 값">
  <h3>함께 달라진 신호</h3>
  {#if condition}<p class="condition">{condition} 값끼리 비교</p>{/if}
  {#if rows.length}
    <!-- 한 줄에 이름과 비교 구간 → 변화 구간. 그림은 왼쪽 그래프가 맡는다. -->
    <dl>{#each rows.slice(0, focus.kind==="vibration"?1:5) as row(label(row))}<div class="fact">
      <dt>{row.label}</dt><dd><span>{measure(row.reference,row.unit,3)}</span><i aria-hidden="true">→</i><strong>{measure(after(row),row.unit,3)}</strong></dd>
    </div>{/each}</dl>
  {:else}<p>함께 비교할 신호가 이 기록에 없습니다.</p>{/if}
</aside>
{:else if focus.kind === "vibration" && input}
    <section class="spectrum-preview" aria-label="선택한 진동의 주파수">
      <header>
        <h3>{selected === null ? "주파수 스펙트럼 · 비교 기간 대비" : "주파수 스펙트럼 · " + acquisitionAt(selected, focus.kind === "vibration" ? focus.record.periodSeconds : null)}</h3>
        {#if selected !== null && onClear}<button type="button" onclick={onClear}>구간 평균 보기</button>{/if}
      </header>
      {#if shown && domain && series.length}
        <FrequencyPlot frequencies={shown.frequencies} {series} {domain} band={changedBand} {bandNote} height={170}
          label={"비교 기간 평균과 " + series[1].label + "의 주파수 비교"}/>
        <p class="spectrum-key"><span><i></i>{series[0].label}</span><span><i class="comparison"></i>{series[1].label}</span></p>
      {:else}
        <div class="spectrum-status" role="status" aria-busy={!(selected === null ? averageFailed || !!average : measurementFailed || !!measurement)}>
          {selected === null
            ? averageFailed || average ? "이 구간의 주파수를 표시할 수 없습니다." : "두 구간의 주파수를 비교하고 있습니다."
            : measurementFailed || measurement ? "선택한 측정의 주파수를 표시할 수 없습니다." : "선택한 측정의 주파수를 불러오고 있습니다."}
        </div>
      {/if}
    </section>
{/if}
<style>
  .context { min-width:0; display:grid; align-content:start; gap:8px; }
  h3 { margin:0; font-size:var(--font-small); }
  p { margin:0; color:var(--color-ink-muted); font-size:var(--font-small); }
  .condition { font-size:var(--font-label); }
  dl { display:grid; gap:6px; margin:0; }
  .fact { display:flex; align-items:baseline; justify-content:space-between; gap:8px; }
  dt { font-size:var(--font-small); }
  dd { display:flex; align-items:baseline; gap:6px; margin:0; font-size:var(--font-small); font-variant-numeric:tabular-nums; white-space:nowrap; }
  dd > span,dd > i { color:var(--color-ink-muted); font-style:normal; }
  .spectrum-preview { display:grid; gap:7px; margin-top:14px; border-top:1px solid var(--color-border); padding-top:12px; --frequency-gutter:44px; }
  .spectrum-preview h3 { font-size:var(--font-body); }
  .spectrum-preview header { display:flex; align-items:baseline; justify-content:space-between; flex-wrap:wrap; gap:4px 8px; }
  .spectrum-preview button { border:0; background:none; padding:0; font:inherit; font-size:var(--font-label); color:var(--color-action); cursor:pointer; }
  .spectrum-preview button:hover { text-decoration:underline; }
  .spectrum-key { display:flex; flex-wrap:wrap; gap:4px 10px; font-size:var(--font-label); }
  .spectrum-key span { display:inline-flex; align-items:center; gap:5px; }
  /* 그래프의 선과 같게: 비교 기간은 실선, 변화 구간은 점선(5 3). 12 px 점선은 실선처럼 보여 길게 그린다. */
  .spectrum-key i { width:22px; height:0; border-top:2px solid var(--color-ink-muted); }
  .spectrum-key i.comparison { border:0; height:2px; background:repeating-linear-gradient(90deg, var(--color-action) 0 5px, transparent 5px 8px); }
  .spectrum-status { display:grid; place-items:center; min-height:155px; color:var(--color-ink-muted); font-size:var(--font-label); }
</style>
