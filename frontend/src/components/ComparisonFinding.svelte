<script lang="ts">
  import type {ComparisonFinding} from "../change-evidence";

  let {finding, names}: {finding: ComparisonFinding; names: {a: string; b: string}} = $props();
</script>

<div class="comparison-finding">
  <p class="result-statement">{finding.headline}</p>
  {#if finding.condition}<p class="condition">{finding.condition}</p>{/if}
  <dl aria-label="기간별 중앙값">
    <div><dt>{names.a} 중앙값</dt><dd>{finding.a}</dd></div>
    <span class="arrow" aria-hidden="true">→</span>
    <div><dt>{names.b} 중앙값</dt><dd class="after">{finding.b}</dd></div>
  </dl>
  {#if finding.evidence}<p class="evidence">{finding.evidence}</p>{/if}
</div>

<style>
  .comparison-finding { display: grid; gap: var(--space-2); }
  .result-statement { margin: 0; }
  .condition { margin: 0; color: var(--color-ink-muted); font-size: var(--font-small); }
  dl { display: flex; flex-wrap: wrap; align-items: end; gap: 8px 28px; margin: var(--space-2) 0 0; }
  dt { color: var(--color-ink-muted); font-size: var(--font-label); }
  /* 숫자는 현상 문장보다 작게: 문장이 먼저 읽히고 숫자는 그 근거다. */
  dd { margin: 0; font-size: 1.25rem; font-weight: 700; line-height: 1.3; font-variant-numeric: tabular-nums; }
  dd.after { color: var(--color-action); }
  .arrow { align-self: end; padding-bottom: .35em; color: var(--color-ink-muted); }
  .evidence { margin: var(--space-2) 0 0; }
</style>
