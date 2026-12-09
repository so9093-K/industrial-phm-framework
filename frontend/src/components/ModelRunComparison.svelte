<script lang="ts">
  import {onMount} from "svelte";
  import type {ModelBinding, ModelRun} from "../model-evidence";
  import ModelComparison from "./ModelComparison.svelte";

  /** 저장된 모델 결과 하나를 앞선 측정과 견준다. 이 결과를 묻는 것은 화면의 'AI에게 질문' 대화창이 맡는다.
   * `suggested`는 이 결과가 든 모델 기준선 초과 구간 바로 앞의 측정이다. */
  type Props = {
    binding: ModelBinding; run: ModelRun; earlier: number[]; suggested?: number | null;
    place: (position: number) => string; onInteract?: () => void;
  };
  let {binding, run, earlier, suggested = null, place, onInteract}: Props = $props();
  let compare: number | null = $state(null);
  // 사람이 비교할 측정을 고르면 늦게 온 '초과 직전 측정'이 그 선택을 바꾸지 않는다.
  let chosen = false;

  $effect(() => { if (compare === null && earlier.length) compare = earlier[0]; });
  $effect(() => {
    const before = suggested;
    if (before === null || chosen || compare === before) return;
    compare = before;
  });
  function choose(value: string) {
    chosen = true;
    onInteract?.();
    compare = value === "" ? null : Number(value);
    const url = new URL(location.href);
    if (compare !== null) url.searchParams.set("model_compare", String(compare));
    else url.searchParams.delete("model_compare");
    history.replaceState(history.state, "", url);
  }
  onMount(() => {
    const saved = Number(new URLSearchParams(location.search).get("model_compare"));
    chosen = Number.isSafeInteger(saved) && saved > 0 && saved < run.position;
    compare = chosen ? saved : suggested ?? earlier[0] ?? null;
  });
</script>

<section class="comparison" aria-labelledby={"model-compare-" + run.runId}>
  <div class="head">
    <h3 id={"model-compare-" + run.runId}>측정 변화 분석</h3>
    {#if earlier.length}
      <label class="compare">비교할 이전 측정
        <select value={compare === null ? "" : String(compare)} onchange={(event) => choose(event.currentTarget.value)}>
          {#if compare !== null && !earlier.includes(compare)}<option value={String(compare)}>{place(compare)}{compare === suggested ? " · 모델 기준선 초과 직전" : ""}</option>{/if}
          {#each earlier as position (position)}
            <option value={String(position)}>{place(position)}{position === suggested ? " · 모델 기준선 초과 직전" : position === earlier[0] ? " · 바로 이전" : ""}</option>
          {/each}
        </select>
      </label>
    {/if}
  </div>
  <ModelComparison {binding} {run} {compare} {place}/>
</section>

<style>
  .comparison { display: flex; flex-direction: column; gap: var(--space-3); margin-top: var(--space-5); min-width: 0; }
  .head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--space-2) var(--space-4); align-items: center; }
  h3 { margin: 0; font-size: var(--font-section); }
  /* 비교할 측정은 제목 줄에서 고른다. 넓은 화면에서 한 줄을 통째로 쓰지 않는다. */
  .compare { display: flex; align-items: center; gap: var(--space-3); font-weight: 650; font-size: var(--font-small); }
  .compare select { width: auto; min-width: 16rem; max-width: 24rem; border: 1px solid var(--color-border); border-radius: var(--radius-control);
    padding: 0 var(--space-3); background: var(--color-surface); color: var(--color-ink); font: inherit; font-size: var(--font-small); font-weight: 400; }
</style>
