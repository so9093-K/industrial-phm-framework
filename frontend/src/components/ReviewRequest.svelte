<script lang="ts">
  import {onMount} from "svelte";
  import {OutlookEvidenceChanged, type OutlookProjection} from "../outlook-version";
  import {readPermission} from "../session";
  import {captureUrl, confirmCapture, readCaptures, readProjectionCapture, matchesProjection, recordReview, CaptureRejected, type Capture} from "../outlook-captures";
  import StatusNotice from "./StatusNotice.svelte";
  import {OutcomeUnknown} from "../review-writes";
  import ReviewActions from "./ReviewActions.svelte";
  import {routeUrl} from "../routes";

  /** Restore the shown result's durable review before offering actions. New captures are
   * recomputed by the supervisor; the browser only names the current selection. */
  type Props = {projection: OutlookProjection; onEvidenceChanged: (message: string) => void};
  let {projection, onEvidenceChanged}: Props = $props();
  let writable = $state(false);
  let saving = $state(false);
  let message = $state("");
  let kind: "information" | "uncertain" | "failure" = $state("information");
  let savedId: string | null = $state(null);
  let capture: Capture | null = $state(null);
  let readState: "loading" | "ready" | "failed" = $state("loading");
  let request: AbortController | null = null;
  const queueUrl = $derived(routeUrl({page: "maintenance", assetId: projection.assetId, tab: "summary",
    method: null, data: null}));

  async function loadExisting() {
    request?.abort();
    const pending = new AbortController(); request = pending;
    readState = "loading"; message = ""; capture = null; savedId = null;
    try {
      const found = await readProjectionCapture(projection, pending.signal);
      if (pending.signal.aborted) return;
      capture = found; savedId = found?.id ?? null; readState = "ready";
    } catch (cause) {
      if (pending.signal.aborted) return;
      readState = "failed";
      message = cause instanceof Error ? cause.message : "저장된 검토 기록을 불러오지 못했습니다.";
    }
  }

  async function reload(signal: AbortSignal): Promise<boolean> {
    if (!savedId) return false;
    try {
      const found = await readCaptures(projection.assetId, {captureId: savedId}, signal);
      if (signal.aborted || found.captures.length !== 1 || !matchesProjection(found.captures[0].outlook, projection)) return false;
      capture = found.captures[0]; return true;
    } catch { return false; }
  }
  async function ensureCapture(signal: AbortSignal): Promise<Capture> {
    if (!savedId) savedId = await confirmCapture(projection, signal);
    if (!capture && !await reload(signal)) throw new Error("저장한 검토 기록을 불러오지 못했습니다.");
    return capture!;
  }
  async function submit() {
    if (!writable || saving || readState !== "ready") return;
    request?.abort();
    const pending = new AbortController(); request = pending;
    saving = true; kind = "information";
    message = "결과를 저장하기 전에 최신 기록을 확인하고 있습니다.";
    try {
      savedId = await confirmCapture(projection, pending.signal);
      if (pending.signal.aborted) return;
      message = "결과를 검토함에 저장했습니다.";
      await reload(pending.signal);
    } catch (cause: unknown) {
      if (pending.signal.aborted) return;
      if (cause instanceof OutlookEvidenceChanged || cause instanceof CaptureRejected) {
        onEvidenceChanged(cause instanceof CaptureRejected ? cause.message
          : "저장하는 사이 데이터나 계산 조건이 바뀌어 결과를 저장하지 못했습니다. 다시 계산하세요.");
        return;
      }
      kind = cause instanceof OutcomeUnknown ? "uncertain" : "failure";
      message = cause instanceof OutcomeUnknown
        ? "저장 결과를 확인하지 못했습니다. 검토함에서 확인하거나 다시 저장하세요. 다시 시도해도 기록이 겹치지 않습니다."
        : cause instanceof Error ? cause.message : "결과를 저장하지 못했습니다.";
    } finally {
      if (request === pending) saving = false;
    }
  }
  onMount(() => {
    const permission = new AbortController();
    void readPermission(permission.signal).then((allowed) => {
      if (!permission.signal.aborted) writable = allowed;
    }).catch(() => {});
    void loadExisting();
    return () => { permission.abort(); request?.abort(); };
  });
</script>

<div class="review-request">
  {#if readState === "loading"}
    <StatusNotice message="이 전망의 저장된 검토 기록을 확인하고 있습니다." />
  {:else if readState === "failed"}
    <StatusNotice kind="failure" title="저장된 검토 기록을 확인하지 못했습니다" message={message}
      actionLabel="검토 기록 다시 확인" onAction={() => void loadExisting()} />
  {:else}
  <ReviewActions id={projection.measurementVersion} status={capture?.review.status ?? "open"}
    events={capture?.review.events ?? []} writable={writable && !saving} confirmLabel="판단 저장"
    closeQuestion="검토를 종료할까요? 종료하면 이 전망에 기록을 더 남길 수 없습니다."
    submit={async (action, note, eventId, signal, decision) => {
      try {
        const saved = await ensureCapture(signal);
        return await recordReview(saved, action, note, eventId, signal, decision);
      } catch (cause) {
        if (cause instanceof OutlookEvidenceChanged || cause instanceof CaptureRejected)
          onEvidenceChanged(cause.message);
        throw cause;
      }
    }} {reload} />
  {#if !capture}
  <div class="row">
    <span class="context">{writable ? "판단을 나중에 남기려면 현재 결과와 조건만 검토함에 보관할 수 있습니다."
      : "보기 전용이라 결과를 저장할 수 없습니다."}</span>
    <button type="button" class="ui-button" disabled={!writable || saving}
      onclick={() => void submit()}>결과만 저장</button>
  </div>
  {/if}
  {#if capture}<p><a href={captureUrl(projection.assetId,capture.id)}>정비 검토함에서 보기 →</a></p>{/if}
  {#if message}
    <p class="message" class:uncertain={kind === "uncertain"} class:failure={kind === "failure"}
      role={kind === "failure" ? "alert" : "status"}>{message}
      {#if savedId && !capture}<a href={captureUrl(projection.assetId, savedId)}>정비 검토함에서 보기 →</a>
      {:else if kind === "uncertain"}<a href={queueUrl}>정비 검토함 열기 →</a>{/if}</p>
  {/if}
  {/if}
</div>

<style>
  .review-request { margin-top: var(--space-4); }
  .row { display: flex; flex-wrap: wrap; gap: var(--space-3); align-items: center; }
  .context { color: var(--color-ink-muted); font-size: var(--font-small); }
  .message { margin-top: var(--space-3); overflow-wrap: anywhere; }
  .message a { margin-inline-start: var(--space-2); }
  .uncertain { background: var(--color-uncertain-surface); padding: var(--space-2) var(--space-3); border-radius: var(--radius-control); }
  .failure { background: var(--color-failure-surface); color: var(--color-failure-ink); padding: var(--space-2) var(--space-3); border-radius: var(--radius-control); }
</style>
