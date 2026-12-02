<script lang="ts">
  import type {Snippet} from "svelte";
  import type {ComparisonFinding} from "../change-evidence";

  let {finding, names, showEvidence = true, conditionAsContext = false, periods, consequence = null}: {finding: ComparisonFinding; names: {a: string; b: string}; showEvidence?: boolean; conditionAsContext?: boolean; periods?: Snippet;
    /** 결과가 뜻하는 것(예: 진동이 아직 커지고 있으면 그 사실과 이어질 수 있는 일). 근거 바로 아래에 둔다. */
    consequence?: string | null} = $props();
</script>

<div class="comparison-finding" class:wide={!!periods}>
  <p class="result-statement">{finding.condition && !conditionAsContext ? finding.condition.replace(/에서 비교$/, "에서 비교하면") + " " : ""}{finding.headline}</p>
  <dl aria-label="기간별 중앙값">
    <div><dt>{names.a} 중앙값</dt><dd>{finding.a}</dd></div>
    <span class="arrow" aria-hidden="true">→</span>
    <div><dt>{names.b} 중앙값</dt><dd class="after">{finding.b}</dd></div>
  </dl>
  {#if periods || conditionAsContext && finding.condition}
    <div class="context-line">
      {#if conditionAsContext && finding.condition}<span>{finding.condition}</span>{/if}
      {#if periods}{@render periods()}{/if}
    </div>
  {/if}
  {#if showEvidence && finding.evidence}<p class="evidence">{finding.evidence}</p>{/if}
  {#if consequence}<p class="consequence">{consequence}</p>{/if}
</div>

<style>
  .comparison-finding { display: grid; gap: var(--space-2); }
  .result-statement { margin: 0; }
  .context-line { display:flex; flex-wrap:wrap; gap:3px 14px; font-size:var(--font-small); color:var(--color-ink-muted); }
  .wide { display:flex; align-items:center; flex-wrap:wrap; gap:6px 24px; }
  .wide .result-statement { flex:0 1 auto; min-width:0; }
  .wide dl { margin:0; gap:8px 16px; }
  .wide .context-line,.wide .evidence { flex-basis:100%; }
  dl { display: flex; flex-wrap: wrap; align-items: end; gap: 8px 28px; margin: var(--space-2) 0 0; }
  dt { color: var(--color-ink-muted); font-size: var(--font-label); }
  /* 숫자는 현상 문장보다 작게: 문장이 먼저 읽히고 숫자는 그 근거다. */
  dd { margin: 0; font-size: 1.25rem; font-weight: 700; line-height: 1.3; font-variant-numeric: tabular-nums; }
  dd.after { color: var(--color-action); }
  .arrow { align-self: end; padding-bottom: .35em; color: var(--color-ink-muted); }
  .evidence { margin: var(--space-2) 0 0; }
  .consequence { margin: 0; font-weight: 650; }
  .wide .consequence { flex-basis: 100%; }
</style>
