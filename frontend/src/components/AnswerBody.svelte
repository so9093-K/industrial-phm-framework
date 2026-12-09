<script lang="ts">
  /** AI 답: 첫 줄(질문에 대한 답)을 앞세우고, 근거는 목록으로, 수치는 굵게 그린다. */
  import {answerBlocks, type AnswerPart} from "../answer-text";
  let {text}: {text: string} = $props();
  const blocks = $derived(answerBlocks(text));
</script>

{#snippet line(parts: AnswerPart[])}{#each parts as part, at (at)}{#if part.emphasis}<b>{part.text}</b>{:else}{part.text}{/if}{/each}{/snippet}
<div class="answer-body">
  {#each blocks as block, at (at)}
    {#if block.kind === "list"}
      <ul>{#each block.lines as item, index (index)}<li>{@render line(item)}</li>{/each}</ul>
    {:else}
      <p class:lead={block.kind === "lead"}>{@render line(block.lines[0])}</p>
    {/if}
  {/each}
</div>

<style>
  .answer-body { display: grid; gap: var(--space-2); line-height: 1.7; color: var(--color-ink); }
  p, ul { margin: 0; }
  .lead { font-weight: 600; }
  ul { padding-left: 1.15em; display: grid; gap: var(--space-1); }
  li::marker { color: var(--color-ink-muted); }
  b { font-weight: 700; font-variant-numeric: tabular-nums; }
</style>
