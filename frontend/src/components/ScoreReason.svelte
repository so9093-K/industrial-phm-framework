<script lang="ts">
  import {measure} from "../chart-axis";
  import {reasonRangeText, type ReasonRow, type ScoreReason} from "../score-reason";

  let {reason, linkTo, onRaw, byLevel = false}: {reason: ScoreReason; linkTo: (row: ReasonRow) => string | null;
    onRaw: (row: ReasonRow) => void; byLevel?: boolean} = $props();
  const id = $props.id();
</script>

<section class="reason" aria-labelledby={id}>
  <header><h4 id={id}>점수를 올린 신호 <small>SHAP 기여도</small></h4>
    {#if byLevel && reason.rows.some(row => row.learned)}<span>같은 전류대에서 학습한 값과 비교</span>{/if}</header>
  <ul class="signals">
    {#each reason.rows as row (row.signal)}
      {@const href = linkTo(row)}
      {@const range = reasonRangeText(row)}
      <li><div class="reading">
        {#if href}<a {href} aria-label={row.name + " 실측 추이 보기"}>{row.name} <span aria-hidden="true">→</span></a>
        {:else}<button type="button" onclick={() => onRaw(row)} aria-label={row.name + " 모델 입력 보기"}>{row.name} <span aria-hidden="true">→</span></button>{/if}
        {#if row.value !== null}<span class="value">{row.statistic} <strong>{measure(row.value, row.unit)}</strong></span>{/if}
      </div>
      <!-- 모델이 낸 SHAP 기여도의 몫: 접어 두면 무엇이 점수를 올렸는지가 보이지 않는다. -->
      <div class="share" aria-label={row.name + " 기여도 " + row.share + "%"}><i style:width={row.share + "%"}></i><b>{row.share}%</b></div>
      {#if range}<span class="range">{range}</span>{/if}</li>
    {/each}
  </ul>
  {#if reason.rest}<p class="rest">나머지 신호 {reason.rest.signals}개 · {reason.rest.share}%</p>{/if}
</section>

<style>
  .reason { display: grid; gap: var(--space-1); min-width: 0; padding-block: var(--space-2); }
  header, .reading { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 2px var(--space-3); }
  h4 { margin: 0; font-size: var(--font-small); font-weight: 700; }
  header span, .range, .rest, h4 small { color: var(--color-ink-muted); font-size: var(--font-label); }
  h4 small { font-weight: 400; margin-left: 4px; }
  .share { display: grid; grid-template-columns: minmax(0, 1fr) 3rem; align-items: center; gap: var(--space-2); }
  .share i { display: block; height: 6px; border-radius: 3px; background: var(--color-action); opacity: .7; }
  .share b { font-size: var(--font-label); text-align: end; font-variant-numeric: tabular-nums; }
  .rest { margin: 0; }
  ul { list-style: none; margin: 0; padding: 0; }
  li { display: grid; gap: 2px; padding-block: var(--space-2); border-bottom: 1px solid var(--color-border); }
  .reading a, .reading button { color: var(--color-action); font: inherit; font-weight: 650; overflow-wrap: anywhere; }
  .reading button { padding: 0; border: 0; background: none; cursor: pointer; text-align: start; text-decoration: underline; }
  .value { font-size: var(--font-small); font-variant-numeric: tabular-nums; }
  .range { overflow-wrap: anywhere; }
</style>
