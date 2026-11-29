<script lang="ts">
  import {bandName, bandRange, levelColors, percent, type Operation} from "../record-findings";
  let {operation}: {operation: Operation} = $props();
  const colors = $derived(levelColors(operation.levels.length));
  const shown = $derived(([["record", "기록 전체"], ["baseline", "처음 30%"], ["after", "이후"]] as const)
    .filter(([key]) => operation.shares[key]));
</script>

<section class="operation" aria-labelledby={"operation-" + operation.key}>
  <h3 id={"operation-" + operation.key}>운전 상태 <small>{operation.label} 기준</small></h3>
  <div class="table">
  <table>
    <thead><tr><th scope="col">상태</th><th scope="col">전류</th>{#each shown as [, name] (name)}<th scope="col">{name}</th>{/each}</tr></thead>
    <tbody>
      {#each colors as color, band (band)}
        <tr><th scope="row"><span class="swatch" style={"background:" + color}></span>{bandName(operation, band)}</th>
          <td>{bandRange(operation, band)}</td>
          {#each shown as [key] (key)}<td>{percent(operation.shares[key]![band])}</td>{/each}</tr>
      {/each}
    </tbody>
  </table>
  </div>
  {#if operation.excluded}<p class="note">정지해 있던 동안의 값은 신호 변화 판단에서 뺐습니다.</p>{/if}
  <details class="note"><summary>운전 상태를 나눈 방식</summary>
    <p>{operation.label}이 {bandRange(operation, 0)}이면 정지로 봅니다. 운전 중 값은 이 기록에서 전류가 자주 머문 값을 찾아 나누었고, 각 상태의 전류 값은 그 범위의 중앙값입니다.
      주요 변화는 측정 시각마다 이 상태를 붙여, 같은 운전 상태의 값끼리 견줍니다.</p>
  </details>
</section>

<style>
  .operation { display: grid; gap: var(--space-2); margin-bottom: var(--space-3); padding: var(--space-3) var(--space-4); border: 1px solid var(--color-border); border-radius: var(--radius-control); }
  h3 { margin: 0; font-size: var(--font-body); }
  h3 small { font-weight: 400; color: var(--color-ink-muted); font-size: var(--font-small); }
  .table { overflow-x: auto; min-width: 0; }
  table { border-collapse: collapse; font-size: var(--font-small); font-variant-numeric: tabular-nums; width: max-content; }
  th, td { padding: var(--space-1) var(--space-2) var(--space-1) 0; text-align: right; white-space: nowrap; }
  th:first-child, td:nth-child(2) { text-align: left; }
  thead th { color: var(--color-ink-muted); font-weight: 400; }
  tbody th { font-weight: 650; }
  .swatch { display: inline-block; width: 10px; height: 10px; margin-right: var(--space-1); border-radius: 2px; vertical-align: baseline; }
  .note { margin: 0; color: var(--color-ink-muted); font-size: var(--font-small); }
  summary { cursor: pointer; }
</style>
