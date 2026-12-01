<script lang="ts">
  import {onMount} from "svelte";
  import {bandName, bandRange, percent} from "../record-findings";
  import {readModelOperation, unlearnedText, type ModelOperation} from "../model-operation";
  /** Excesses of a time-window model per operating level, beside its reference period's mix. */
  /** byLevel: the model learned and judges each level apart (ADR-0034), so no excess comes from
   * a level its reference lacked; the per-level counts below still read as they are. */
  let {bindingId, levels = null}: {bindingId: string; levels?: string | null} = $props();
  let operation: ModelOperation | null = $state(null);
  onMount(() => {
    const request = new AbortController();
    void readModelOperation(bindingId, request.signal).then(value => { operation = value; }).catch(() => { operation = null; });
    return () => request.abort();
  });
  const told = $derived(levels ? "부하별로 학습한 모델 · " + levels : operation ? unlearnedText(operation) : null);
</script>

{#if operation && operation.windows.length}
  {@const shown = operation}
  <section class="operation" aria-labelledby={"model-operation-" + bindingId}>
    {#if told}<p class="told">{told}</p>{/if}
    <details><summary id={"model-operation-" + bindingId}>운전 상태별 이상 판정 기준 초과 · {shown.label}</summary>
    <div class="table"><table>
      <thead><tr><th scope="col">상태</th><th scope="col">전류</th><th scope="col">학습 기간</th><th scope="col">분석한 구간</th><th scope="col">이상 판정 기준 초과</th></tr></thead>
      <tbody>{#each shown.windows as row (row.band)}
        <tr><th scope="row">{bandName(shown.names, row.band)}</th><td>{bandRange(shown.names, row.band)}</td>
          <td>{shown.reference?.shares ? percent(shown.reference.shares[row.band]) : "기록 없음"}</td>
          <td>{row.count.toLocaleString("ko-KR")}</td><td>{row.exceeded.toLocaleString("ko-KR")} ({percent(row.exceeded / row.count)})</td></tr>
      {/each}</tbody>
    </table></div>
    <p class="note">구간마다 가장 오래 머문 운전 상태로 나눴습니다.{#if shown.unplaced} 전류 측정이 없어 나누지 못한 구간 {shown.unplaced.toLocaleString("ko-KR")}개는 표에 없습니다.{/if}</p>
    </details>
  </section>
{/if}

<style>
  .operation { display: grid; gap: var(--space-2); margin: var(--space-3) 0; padding: var(--space-3) var(--space-4); border: 1px solid var(--color-border); border-radius: var(--radius-control); }
  summary { cursor:pointer; font-size:var(--font-small); color:var(--color-action); font-weight:650; }
  .told { margin: 0; overflow-wrap: anywhere; }
  .table { overflow-x: auto; }
  table { border-collapse: collapse; font-size: var(--font-small); font-variant-numeric: tabular-nums; }
  th, td { padding: var(--space-1) var(--space-2) var(--space-1) 0; text-align: right; white-space: nowrap; }
  th:first-child, td:nth-child(2) { text-align: left; }
  thead th { color: var(--color-ink-muted); font-weight: 400; }
  .note { margin: 0; color: var(--color-ink-muted); font-size: var(--font-small); }
</style>
