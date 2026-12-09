<script lang="ts">
  import {measure} from "../chart-axis";
  import {forecastApart,type ForecastFit} from "../forecast-fit";
  import type {Backtest} from "../forecast-settings";

  /** The forecast's one caution on the outlook screen: the last measurement against where the
   * forecast starts. How the forecast fared on the past stays in the forecast explanation. */
  let {fit,start,checks=[],unit,lastLabel,href=null,omitted=false}:{fit:ForecastFit|null;
    start:{estimate:number;lower:number|null;upper:number|null}|undefined;checks?:Backtest[];unit:string|null;
    lastLabel:string;href?:string|null;
    /** 그래프가 이 예측을 그리지 않았는지(따라가지 못하는 예측 대신 최근 속도를 그린다). */
    omitted?:boolean}=$props();
  // 마지막 측정이 예측 시작 범위보다 멀고, 과거에도 단순 지속보다 오차가 컸을 때만 '따라가지 못한다'고 말한다.
  // 과거에 단순 지속보다 나았던 예측(전압처럼 오르내리는 값)은 마지막 값을 쫓지 않는 것이 맞다.
  const apart=$derived(forecastApart(fit,start,checks));
</script>
<!-- 그리지 않은 예측의 사정은 말하지 않는다. 그래프에는 최근 속도 선이 대신 그려진다. -->
{#if apart&&fit&&!omitted}
  <p class="forecast-caution" role="status">
    <strong>{lastLabel} {measure(fit.observed,unit)} · 예측 시작 {measure(fit.modeled,unit)}</strong> — 예측이 {lastLabel}보다 {fit.modeled < fit.observed ? "낮은" : "높은"} 데서 시작합니다.
    {#if href}<a href={href}>최근 측정의 변화 보기 →</a>{/if}
  </p>
{/if}
<style>
  .forecast-caution{padding:var(--space-3);border-inline-start:3px solid var(--color-caution-ink);background:var(--color-uncertain-surface);color:var(--color-caution-ink);line-height:1.6;overflow-wrap:anywhere;margin:0}
</style>
