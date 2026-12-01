<script lang="ts">
  import {dateTime as clock, kstInstant} from "../date-format";
  import type {HistoryStream} from "../history";
  import {onMount} from "svelte";
  import {explainWrite} from "../connections";
  import {readSignalNames, signalName, type SignalNames} from "../history";
  import {OutcomeUnknown, WriteForbidden, WriteRejected} from "../writes";
  import {
    buildHistoryModel, levelsText, MAX_SIGNALS, readHistoryStreams, referencePeriod, signalsForReference, streamLabel, WINDOW_CHOICES,
    type ReferenceChoice,
  } from "../history-model";
  import StatusNotice from "./StatusNotice.svelte";

  /** Build an Isolation Forest from a period of this asset's own stored record and bind it
   * (ADR-0032). Shown only for assets with stored history; nothing happens without the press. */
  type Props = {assetId: string; writable: boolean; hasModel: boolean; onBuilt: (bindingId: string, notice: string) => void};
  let {assetId, writable, hasModel, onBuilt}: Props = $props();
  let load: "loading" | "failed" | "ready" = $state("loading");
  let streams: HistoryStream[] = $state([]);
  let names: SignalNames | null = $state(null);
  let chosen: string[] = $state([]);
  let streamIndex = $state(0);
  const stream = $derived(streams[streamIndex] ?? null);
  let choice: ReferenceChoice = $state("first-30");
  let from = $state(""), to = $state("");
  let manualSelection = $state(false);
  const period = $derived.by(() => {
    if (!stream) return null;
    try { return referencePeriod(choice, stream, choice === "custom" ? {from: from && kstInstant(from), to: to && kstInstant(to)} : null); }
    catch { return null; }
  });
  const eligible = $derived(period && stream ? new Set(signalsForReference(stream, period.to)) : null);
  const selectedUnavailable = $derived(eligible !== null && chosen.some(channel => !eligible!.has(channel)));
  const requestedChannel = new URLSearchParams(location.search).get("monitor_channel");
  $effect(() => {
    if (manualSelection || !eligible) return;
    const channels = [...eligible];
    chosen = requestedChannel && eligible.has(requestedChannel) ? [requestedChannel] : channels.slice(0, 4);
  });
  let windowSeconds = $state(600);
  let busy = $state(false);
  let message = $state("");
  let failed = $state(false);


  let request: AbortController | null = null;
  function readStreams() {
    request?.abort();
    const current = request = new AbortController();
    load = "loading";
    void readHistoryStreams(assetId, current.signal).then((value) => {
      if (current.signal.aborted) return;
      streams = value; load = "ready"; pick(0);
      // 신호 이름은 고를 신호에 붙이는 이름이다. 시계열 기록이 없는 설비(진동만 있는 설비)에는
      // 고를 신호가 없으므로 이름도 읽지 않는다.
      if (value.length && !names) void readSignalNames(assetId).then((read) => { if (!current.signal.aborted) names = read; }).catch(() => {});
    }).catch(() => { if (!current.signal.aborted) load = "failed"; });
  }
  onMount(() => {
    readStreams();
    return () => request?.abort();
  });
  /** A stream offers only its own signals and period. */
  function pick(index: number) {
    streamIndex = index;
    manualSelection = false;
    chosen = [];
  }

  function toggle(channel: string, on: boolean) {
    manualSelection = true;
    chosen = on ? [...chosen, channel].slice(0, MAX_SIGNALS) : chosen.filter((item) => item !== channel);
  }
  async function build() {
    if (!stream || !period || !writable || busy || !chosen.length || selectedUnavailable) return;
    busy = true; failed = false; message = "학습 기간의 기록을 읽고 모델을 학습하고 있습니다.";
    try {
      const result = await buildHistoryModel({assetId, stream, channels: chosen,
        from: period.from, to: period.to, windowSeconds}, new AbortController().signal);
      if (!result.built) { failed = true; message = result.reason; return; }
      message = result.reused
        ? "같은 신호·학습 기간·구간 길이로 만든 모델이 이미 있어 그 모델을 연결했습니다 · 학습 구간 "
          + result.referenceWindows + "개로 학습한 모델입니다."
        : "모델을 만들어 연결했습니다 · 학습 구간 " + result.referenceWindows + "개로 학습"
          + (result.skippedWindows ? " (값이 부족한 구간 " + result.skippedWindows + "개 제외)" : "")
          + (result.levels ? " · 운전 수준별로 " + levelsText(result.levels) : "")
          + ". 분석 서비스가 기록을 구간마다 채점하면 점수가 나타납니다.";
      onBuilt(result.bindingId, message);
    } catch (cause: unknown) {
      failed = true;
      message = cause instanceof WriteRejected || cause instanceof WriteForbidden || cause instanceof OutcomeUnknown
        ? explainWrite(cause) : cause instanceof Error ? cause.message : "모델을 만들지 못했습니다.";
    } finally {
      busy = false;
    }
  }
</script>

{#if load === "failed"}
  <StatusNotice kind="failure" title="모델 만들기에 쓸 기록 정보를 읽지 못했습니다"
    message="저장된 기록의 신호와 기간을 불러오지 못해 모델 만들기를 보여 줄 수 없습니다."
    actionLabel="다시 불러오기" onAction={readStreams} />
{:else if stream}
  <details class="build" open={!hasModel}>
    <summary>{hasModel ? "이 설비 데이터로 다른 모델 만들기" : "이 설비 데이터로 모델 만들기"}</summary>
    <p class="context">평소 운전이 담긴 기간과 신호를 선택하세요. 이후 측정이 그때와 얼마나 다른지 점수로 볼 수 있습니다.</p>
    {#if streams.length > 1}
      <label class="field">데이터 출처<select value={streamIndex} disabled={busy}
        onchange={(event) => pick(Number(event.currentTarget.value))}>
        {#each streams as item, index (index)}<option value={index}>{streamLabel(item)}</option>{/each}</select></label>
    {/if}
    <fieldset>
      <legend>학습 기간 · 기록 {clock(stream.startAt)} ~ {clock(stream.endAt)}</legend>
      <label class="check"><input type="radio" bind:group={choice} value="first-30" disabled={busy} /> 기록 처음 30%</label>
      <label class="check"><input type="radio" bind:group={choice} value="first-50" disabled={busy} /> 기록 처음 50%</label>
      <label class="check"><input type="radio" bind:group={choice} value="custom" disabled={busy} /> 직접 지정 (KST)</label>
      {#if choice === "custom"}
        <div class="period">
          <label class="field">시작<input type="datetime-local" bind:value={from} disabled={busy} /></label>
          <label class="field">끝<input type="datetime-local" bind:value={to} disabled={busy} /></label>
        </div>
      {/if}
    </fieldset>
    <fieldset>
      <legend>신호 (최대 {MAX_SIGNALS}개)</legend>
      {#each stream.channels as channel (channel)}
        {@const unavailable = eligible !== null && !eligible.has(channel)}
        {#if !unavailable || chosen.includes(channel)}
          <label class="check"><input type="checkbox" checked={chosen.includes(channel)} disabled={busy}
            onchange={(event) => toggle(channel, event.currentTarget.checked)} /> {signalName(names, channel)}{#if unavailable}<small> · 학습 기간에 값 없음</small>{/if}</label>
        {/if}
      {/each}
    </fieldset>
    {#if eligible && eligible.size < stream.channels.length}
      <details>
        <summary>이 기간에 값이 없는 신호 {stream.channels.length - eligible.size}개</summary>
        <p class="context">{stream.channels.filter(channel=>!eligible!.has(channel)).map(channel=>signalName(names,channel)).join(", ")}</p>
      </details>
    {/if}
    <label class="field">구간 길이<select bind:value={windowSeconds} disabled={busy}>
      {#each WINDOW_CHOICES as item (item.seconds)}<option value={item.seconds}>{item.label}</option>{/each}</select></label>
    {#if selectedUnavailable}<p role="status">학습 기간에 값이 없는 신호의 선택을 풀거나 기간을 바꾸세요.</p>
    {:else if choice === "custom" && !period}<p role="status">학습 기간의 시작과 끝을 확인하세요.</p>{/if}
    {#if writable}
      <button type="button" class="ui-button ui-button-primary" disabled={busy || !period || !chosen.length || selectedUnavailable} onclick={() => void build()}>
        {busy ? "만드는 중" : "이 기간으로 모델 만들기"}</button>
    {:else}
      <p class="context">보기 전용이라 모델을 만들 수 없습니다.</p>
    {/if}
    {#if message}<p class="message" class:failed role={failed ? "alert" : "status"}>{message}</p>{/if}
  </details>
{/if}

<style>
  .build { display: grid; gap: var(--space-3); margin-top: var(--space-4); padding: var(--space-3) var(--space-4);
    border: 1px solid var(--color-border); border-radius: var(--radius-panel); min-width: 0; }
  summary { cursor: pointer; font-weight: 650; color: var(--color-action); }
  fieldset { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-4); border: 0; padding: 0; margin: 0; min-width: 0; }
  legend { font-weight: 650; margin-bottom: var(--space-2); overflow-wrap: anywhere; }
  .check { display: inline-flex; gap: var(--space-1); align-items: center; }
  .field { display: grid; gap: var(--space-1); }
  .period { display: flex; flex-wrap: wrap; gap: var(--space-3); flex-basis: 100%; }
  .context { margin: 0; color: var(--color-ink-muted); overflow-wrap: anywhere; }
  .message { margin: 0; overflow-wrap: anywhere; }
  .failed { color: var(--color-failure-ink); }
  button { justify-self: start; }
</style>
