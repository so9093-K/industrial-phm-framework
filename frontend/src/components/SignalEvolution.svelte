<script lang="ts">
  import type {SignalEvolution} from "../signal-evolution";
  import {measure} from "../chart-axis";
  import {versusStart} from "../change-story";
  import {acquisitionCount} from "../time-axis";
  import {exposeAnalysis} from "../analysis-readout.svelte";
  /** period: 진동 측정 간격(초). 알면 측정 횟수 대신 시간으로('최근 10분', 'g/분') 말한다. */
  let {data,unit,period=null}:{data:SignalEvolution;unit:string|null;period?:number|null}=$props();
  const perMeasure=$derived(data.rateUnit==="acquisition");
  const timed=$derived(perMeasure&&period!==null&&period>0);
  // 시계열은 값의 개수 대신 그 값들이 덮는 기간으로 말한다('최근 200개 값' → '최근 약 4.4일').
  const covered=$derived.by(()=>{
    const from=typeof data.recentFrom==="string"?Date.parse(data.recentFrom):NaN,to=typeof data.recentTo==="string"?Date.parse(data.recentTo):NaN;
    const days=(to-from)/86_400_000;
    return Number.isFinite(days)&&days>0?(days>=1?"약 "+Math.round(days*10)/10+"일":"약 "+Math.max(1,Math.round(days*24))+"시간"):null;
  });
  const span=(count:number)=>perMeasure?acquisitionCount(count,period):count===data.recentPoints&&covered?covered:count+"개 값";
  const rows=$derived([{name:"직전 "+span(data.ratePoints),value:data.earlierRate},{name:"최근 "+span(data.ratePoints),value:data.rate}]);
  // 진동 측정은 마지막 측정이 지금의 상태다. 대표값(중앙값)은 마지막 급상승을 가려 AI·관제 카드와 다른 배수를 낸다.
  const counted=$derived(data.rateUnit==="acquisition"&&data.latest!==null);
  const limit=$derived(Math.max(Math.abs(data.rate),Math.abs(data.earlierRate??0),1e-12));
  // 측정 간격을 알면 '측정 1회당'을 '1분당'으로 바꿔 적는다.
  const suffix=$derived((unit?unit+"/":"/")+(timed?"분":{acquisition:"회",hour:"시간",day:"일"}[data.rateUnit]));
  const per=(v:number)=>timed?v*60/period!:v;
  // 두 속도는 큰 쪽의 세 자리에 맞춘 같은 자릿수로 적는다('+0.008 g/분'과 '+0.381 g/분'). 따로 세 자리면 '+0.00795'처럼 작은 쪽이 더 정밀해 보인다.
  const top=$derived(Math.max(Math.abs(per(data.rate)),Math.abs(per(data.earlierRate??0))));
  const decimals=$derived(top>0&&top<1000?Math.max(0,2-Math.floor(Math.log10(top))):null);
  const rate=(v:number)=>{
    const value=per(v);
    if(decimals===null)return (value>0?"+":"")+measure(value,suffix);
    const shown=Number(value.toFixed(decimals))||0;
    return (shown>0?"+":"")+shown.toLocaleString("ko-KR",{minimumFractionDigits:decimals,maximumFractionDigits:decimals})+" "+suffix;
  };
  const relative=$derived(versusStart(data.recentMedian,data.baselineMedian,unit));
  // AI 질문에 이 칸이 보여 준 속도를 같은 말로 넘긴다.
  exposeAnalysis(()=>({"측정값 변화 속도":rows.map(row=>row.name+" "+(row.value===null?"비교할 기록 부족":rate(row.value))).join(" · ")
    +(counted?" · 마지막 측정 "+measure(data.latest!,unit)
      :" · 최근 "+span(data.recentPoints)+"의 중앙값 "+measure(data.recentMedian,unit)+(relative?" ("+relative+")":"")
        +(data.latest!==null?" · 마지막 값 "+measure(data.latest,unit):""))}));
</script>
<section class="evolution" aria-label="실제로 측정된 값의 변화 속도">
  {#if counted}
    <header><h4>측정값 변화 속도</h4><span>마지막 측정 <b>{measure(data.latest!,unit)}</b></span></header>
  {:else}
    <!-- 대표값(중앙값)과 속도(기울기의 중앙값)는 마지막 급등을 가린다. 마지막 값을 함께 둔다. -->
    <header><h4>측정값 변화 속도</h4><span>최근 {span(data.recentPoints)}의 중앙값 <b>{measure(data.recentMedian,unit)}</b>
      {#if relative} · {relative}{/if}{#if data.latest!==null}{" · 마지막 값 "}<b>{measure(data.latest,unit)}</b>{/if}</span></header>
  {/if}
  <div class="rates">
    {#each rows as row,i(row.name)}
      <div class="rate" class:recent={i===1}><span>{row.name}</span>
        <div class="track"><i class="zero"></i>{#if row.value!==null}<i class="bar" style:left={(row.value<0?50-Math.abs(row.value)/limit*50:50)+"%"} style:width={Math.abs(row.value)/limit*50+"%"}></i>{/if}</div>
        <strong>{row.value===null?"비교할 기록 부족":rate(row.value)}</strong></div>
    {/each}
  </div>
</section>
<style>
  .evolution{display:grid;gap:var(--space-2);margin:var(--space-3) 0;padding:var(--space-3) 0;border-block:1px solid var(--color-border)}
  header{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:var(--space-2)}
  h4{font-size:var(--font-small);margin:0}header span{font-size:var(--font-label);color:var(--color-ink-muted)}
  .rates{display:grid;gap:6px}.rate{display:grid;grid-template-columns:5.5rem minmax(40px,1fr) 8.5rem;gap:var(--space-3);align-items:center;font-size:var(--font-label)}
  strong{font-weight:650;font-variant-numeric:tabular-nums;text-align:right}.track{position:relative;height:14px;background:var(--color-surface-selected)}
  .zero{position:absolute;left:50%;height:100%;border-left:1px solid var(--color-control-border)}.bar{position:absolute;top:3px;height:8px;background:var(--color-ink-muted)}
  .recent .bar{background:var(--color-action)}
</style>
