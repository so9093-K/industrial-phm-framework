<script lang="ts">
  import {findingLinks,relatedSignalHref} from "../record-findings";
  import {vibrationLinks} from "../vibration-findings";
  import {lastJump} from "../change-story";
  import {tabSelectionUrl} from "../routes";
  import type {EvidenceFocus} from "../change-evidence";
  import type {TimelinePoint} from "../asset-timeline";
  let {assetId, focus, trace, onInvestigate}: {assetId: string; focus: EvidenceFocus; trace?: TimelinePoint[]; onInvestigate?:()=>void} = $props();
  const links = $derived.by(() => {
    if (focus.kind === "history") {
      const own = findingLinks(assetId, focus.item, focus.record.baseline, focus.record.bucketSeconds, focus.record.record);
      return {compare: own.compare ?? own.previous, signal: own.signal?relatedSignalHref(own.signal,focus.item,focus.record.signals):null, spectrum: null, adjacentSpectrum: null,
        // 운전 방식 변화는 전류의 추세가 아니라 부하별 비율이 달라진 것이다. 추세 전망으로 잇지 않는다.
        outlook: focus.item.kind === "operation" ? null : own.outlook};
    }
    const {change, record} = focus;
    const own = vibrationLinks(assetId, change);
    const points = trace ? trace.slice(-2).map(point => ({at: point.x, value: point.value})) : change.trace.slice(-2);
    const [previous, last] = points;
    const jump = last && previous && last.at === record.last && last.at === change.to && previous.at === last.at - 1
      ? lastJump([previous, last], change.direction) : null;
    if (!jump) return {...own, adjacentSpectrum: null};
    const spectrum = new URL(own.spectrum, "http://local");
    for (const bound of ["from", "to"]) {
      spectrum.searchParams.set("spectrum_a_" + bound, String(jump.at - 1));
      spectrum.searchParams.set("spectrum_b_" + bound, String(jump.at));
    }
    return {...own, adjacentSpectrum: spectrum.pathname + spectrum.search};
  });
  const voltage = $derived(focus.kind === "history" && focus.item.unit === "V" && /^[RST]상\s*전압$/u.test(focus.item.channel));
  const otherPhases = $derived(voltage && links.signal !== null && new URL(links.signal, "http://local")
    .searchParams.get("monitor_with")?.split(",").some(channel => /^[RST]상\s*전압$/u.test(channel)));
  const compareLabel = $derived.by(() => {
    if (focus.kind !== "history") return "";
    if (focus.item.kind === "operation") return "운전 단계별 비중 비교";
    if (voltage && focus.item.band != null) return "비슷한 전류에서 전압 비교";
    const phase = /^([RST])상\s*전류$/u.exec(focus.item.channel);
    return phase ? phase[1] + "상 전류 비교" : "두 기간의 측정값 비교";
  });
  const rows = $derived(focus.kind==="history"?[
    {label:compareLabel,note:"기간 비교",href:links.compare},
    {label:otherPhases ? "다른 상의 전압도 살펴보기" : "변화 구간의 실제 측정 보기",note:"실측 신호",href:links.signal},
    {label:"전망",note:"기준 도달",href:links.outlook},
  ]:[
    {label:"변화 구간의 주파수 비교",note:"주파수",href:links.spectrum},
    {label:"급변 전후 두 측정 비교",note:"주파수",href:links.adjacentSpectrum},
    {label:"변화 구간의 진동 크기 비교",note:"기간 비교",href:links.compare},
    {label:"전망",note:"기준 도달",href:links.outlook},
  ]);
</script>
<!-- 다른 화면에서 이어 볼 분석: 같은 폭·같은 높이의 줄로. 판단은 이 아래 따로 둔다. -->
<nav aria-label="관련 분석">
  <h3>관련 분석</h3>
  <ul>
    {#each rows as row(row.label)}{#if row.href}<li><a href={row.href}
      onclick={event=>{onInvestigate?.();event.currentTarget.href=tabSelectionUrl(event.currentTarget.href,location.href);}}><span>{row.label}<small>{row.note}</small></span><i aria-hidden="true">→</i></a></li>{/if}{/each}
  </ul>
</nav>
<style>
  nav{display:grid;gap:6px}
  h3{margin:0;font-size:var(--font-label);font-weight:650;color:var(--color-ink-muted)}
  ul{display:grid;margin:0;padding:0;list-style:none;border:1px solid var(--color-border);border-radius:8px;overflow:hidden}
  li+li{border-top:1px solid var(--color-border)}
  a{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:38px;padding:0 12px;font-size:var(--font-small);font-weight:650;color:var(--color-action);text-decoration:none;background:var(--color-surface)}
  a:hover{background:var(--color-surface-selected)}
  a:focus-visible{outline:2px solid var(--color-action);outline-offset:-2px}
  i{font-style:normal;color:var(--color-ink-muted)}
  small{margin-left:8px;font-weight:400;color:var(--color-ink-muted)}
</style>
