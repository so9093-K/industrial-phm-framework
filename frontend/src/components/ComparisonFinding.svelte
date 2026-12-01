<script lang="ts">
  import type {ComparisonFinding} from "../change-evidence";

  /** 두 기간 비교의 결과: 현상 한 문장 → 비교 조건 → 중앙값과 변화량 → 근거(초기 범위 밖 측정값 수).
   * 그래프는 이 아래에서 같은 내용을 확인하는 자료다. */
  let {finding, names, a, b}: {finding: ComparisonFinding; names: {a: string; b: string}; a: string; b: string} = $props();
  const share = $derived(finding.evidence && finding.evidence.usable ? finding.evidence.outside / finding.evidence.usable : 0);
</script>

<div class="comparison-finding">
  <p class="result-statement">{finding.headline}</p>
  {#if finding.condition}<p class="condition">{finding.condition}</p>{/if}
  <dl aria-label="중앙값과 변화량">
    <div><dt>{names.a} 중앙값</dt><dd>{a}</dd></div>
    <span class="arrow" aria-hidden="true">→</span>
    <div><dt>{names.b} 중앙값</dt><dd class="after">{b}</dd></div>
    {#if finding.delta}<div class="delta"><dt>변화</dt><dd class="after">{finding.delta}</dd></div>{/if}
  </dl>
  {#if finding.evidence}
    <div class="evidence">
      <p>{finding.evidence.text}</p>
      <div class="bar" aria-hidden="true"><i style:width={share * 100 + "%"}></i></div>
      <p class="bar-label"><span>{names.a} 범위 밖</span>
        <b>{finding.evidence.outside.toLocaleString("ko-KR")} / {finding.evidence.usable.toLocaleString("ko-KR")}개 측정값</b></p>
    </div>
  {/if}
</div>

<style>
  .comparison-finding { display: grid; gap: var(--space-2); }
  .result-statement { margin: 0; }
  .condition { margin: 0; color: var(--color-ink-muted); font-size: var(--font-small); }
  dl { display: flex; flex-wrap: wrap; align-items: end; gap: 8px 28px; margin: var(--space-2) 0 0; }
  dt { color: var(--color-ink-muted); font-size: var(--font-label); }
  dd { margin: 0; font-size: var(--font-result); font-weight: 700; line-height: 1.25; font-variant-numeric: tabular-nums; }
  dd.after { color: var(--color-action); }
  .arrow { align-self: end; padding-bottom: .35em; color: var(--color-ink-muted); }
  .delta { padding-inline-start: 28px; border-left: 1px solid var(--color-border); }
  .evidence { display: grid; gap: 6px; margin-top: var(--space-3); padding-top: var(--space-3); border-top: 1px solid var(--color-border); }
  .evidence p { margin: 0; }
  .bar { height: 8px; border-radius: 4px; background: var(--color-surface-selected); overflow: hidden; }
  .bar i { display: block; height: 100%; border-radius: 4px; background: var(--color-action); }
  .bar-label { display: flex; justify-content: space-between; gap: var(--space-3); font-size: var(--font-small); color: var(--color-ink-muted); }
  .bar-label b { color: var(--color-ink); font-variant-numeric: tabular-nums; }
</style>
