<script lang="ts">
  import XAxis from "./XAxis.svelte";
  import {frequencyText} from "../spectrum";
  import {bandShares,frequencyCells,frequencyLabel,type FrequencyRange} from "../frequency-view";
  import {GRADIENT,shade,type Waterfall,type WaterfallChannel} from "../waterfall";
  let {data,channel,domain,band=null,periods=null,selected,onSelect,place,height=150}:{
    data:Waterfall;channel:WaterfallChannel;domain:FrequencyRange;band?:FrequencyRange|null;
    /** 비교한 두 기간(측정 순번)과 그 이름. 지도에 뒤 기간의 시작을 긋고, 옆 띠에 앞 기간의 가장 높은 비중을 표시한다. */
    periods?:{a:FrequencyRange;b:FrequencyRange;names:{a:string;b:string}}|null;
    selected:number|null;onSelect:(ordinal:number)=>void;place:(at:number)=>string;height?:number;
  }=$props();
  let picked:{row:number;bin:number;left:number;top:number}|null=$state(null);
  const selectedRow=$derived(selected===null?-1:data.acquisitions.indexOf(selected));
  const cells=$derived(frequencyCells(data.frequencies,domain));
  // 고른 대역이 측정마다 차지한 비중: 어느 측정부터 그 대역이 커졌는지가 옆 띠에서 바로 보인다.
  const shares=$derived(band?bandShares(data.frequencies,channel.decibels,band):null);
  const inA=(at:number)=>!!periods&&at>=periods.a.from&&at<=periods.a.to;
  const inB=(at:number)=>!!periods&&at>=periods.b.from&&at<=periods.b.to;
  const highestA=$derived.by(()=>{
    const own=shares?.filter((_,row)=>inA(data.acquisitions[row]))??[];
    // 지도는 기록 전체에서 고르게 뽑은 측정이라, 앞 기간의 측정이 지도에 없으면 표시하지 않는다.
    return own.length?Math.max(...own):null;
  });
  const startB=$derived(periods&&periods.b.from>periods.a.to?data.acquisitions.findIndex(at=>at>=periods.b.from):-1);
  const ticks=$derived([...new Set([0,...(startB>0?[]:[Math.floor((data.acquisitions.length-1)/2)]),data.acquisitions.length-1])]);
  $effect(()=>{domain;channel;picked=null;});
  function paint(canvas:HTMLCanvasElement,input:{data:Waterfall;channel:WaterfallChannel;cells:typeof cells}) {
    let current=input;
    const draw=()=>{
      canvas.width=Math.max(1,Math.round(canvas.clientWidth*Math.min(devicePixelRatio||1,2)));
      canvas.height=current.data.acquisitions.length;
      const ctx=canvas.getContext("2d");if(!ctx)return;
      current.channel.decibels.forEach((values,row)=>current.cells.forEach(cell=>{
        ctx.fillStyle="rgb("+shade(values[cell.index],current.data.floorDb).join(",")+")";
        ctx.fillRect(cell.left*canvas.width,row,cell.width*canvas.width+.5,1);
      }));
    };
    const resize=new ResizeObserver(draw);resize.observe(canvas);draw();
    return {update:(next:typeof input)=>{current=next;draw();},destroy:()=>resize.disconnect()};
  }
  function position(event:MouseEvent|PointerEvent) {
    const box=(event.currentTarget as HTMLElement).getBoundingClientRect();
    const x=Math.max(0,Math.min(1,(event.clientX-box.left)/box.width));
    const row=Math.max(0,Math.min(data.acquisitions.length-1,Math.floor((event.clientY-box.top)/box.height*data.acquisitions.length)));
    const cell=cells.find(cell=>cell.left<=x&&x<=cell.left+cell.width);
    return {row,bin:cell?.index??cells[0]?.index??0,left:Math.min(60,x*100),top:event.clientY-box.top};
  }
  function keyRow(event:KeyboardEvent) {
    if(!["ArrowUp","ArrowDown","Home","End","Enter"," "].includes(event.key))return;
    event.preventDefault();
    const row=Math.max(0,selectedRow),index=event.key==="Home"?0:event.key==="End"?data.acquisitions.length-1
      :Math.max(0,Math.min(data.acquisitions.length-1,row+(event.key==="ArrowDown"?1:event.key==="ArrowUp"?-1:0)));
    onSelect(data.acquisitions[index]);
  }
</script>

<section class="waterfall" aria-label="측정별 주파수 지도">
  <h3>측정별 주파수 지도</h3>
  <div class="frequency-map" class:with-share={!!shares} data-hz-from={domain.from} data-hz-to={domain.to}>
    <div class="rows" style:height={height+"px"} aria-hidden="true">
      {#each ticks as row(row)}<span style:top={(100*(row+.5)/data.acquisitions.length)+"%"}>{place(data.acquisitions[row]).replace(/^기록 시작 후 /,"")}</span>{/each}
      {#if startB>0 && periods}<span class="start-tick" style:top={(100*startB/data.acquisitions.length)+"%"}>{place(periods.b.from).replace(/^기록 시작 후 /,"")}</span>{/if}
    </div>
    <div class="map">
      <canvas use:paint={{data,channel,cells}} style:height={height+"px"}
        onpointermove={event=>picked=position(event)} onpointerleave={()=>picked=null}
        role="button" tabindex="0" onclick={event=>onSelect(data.acquisitions[position(event).row])} onkeydown={keyRow}
        aria-label={channel.label+" 측정별 주파수 세기 · 위아래 방향키로 측정 선택"}></canvas>
      {#if selectedRow>=0}<span class="selected-row" aria-hidden="true" style:top={(height*(selectedRow+.5)/data.acquisitions.length)+"px"}></span>{/if}
      {#if startB>0}<span class="change-start" aria-hidden="true" style:top={(height*startB/data.acquisitions.length)+"px"}></span>{/if}
      {#if band}{#each [...new Set([band.from,band.to])] as edge(edge)}
        {#if edge>=domain.from&&edge<=domain.to}<span class="band-edge" style:left={(100*(edge-domain.from)/(domain.to-domain.from))+"%"} style:height={height+"px"}></span>{/if}
      {/each}{/if}
      {#if picked}<div class="tip" style:left={"min("+picked.left+"%,max(0px,calc(100% - 240px)))"} style:top={Math.min(height-50,picked.top+8)+"px"}>
        <strong>{place(data.acquisitions[picked.row])}</strong><span>{frequencyText(data.frequencies[picked.bin])} Hz · {channel.decibels[picked.row][picked.bin].toFixed(1)} dB</span>
      </div>{/if}
      <XAxis lo={domain.from} hi={domain.to} scale={{kind:"value"}} suffix="Hz"/>
    </div>
    {#if shares&&band}<figure class="share" aria-label={frequencyLabel(band.from)+"–"+frequencyLabel(band.to)+" Hz 대역이 측정마다 차지한 에너지 비중"}>
      <figcaption>{frequencyLabel(band.from)}–{frequencyLabel(band.to)} Hz 비중</figcaption>
      <div class="bars" style:height={height+"px"}>
        {#each shares as share,row(data.acquisitions[row])}<i class:a={inA(data.acquisitions[row])} class:b={inB(data.acquisitions[row])}
          style:top={(100*row/shares.length)+"%"} style:height={(100/shares.length)+"%"} style:width={(100*share)+"%"}></i>{/each}
        {#if highestA!==null}<span class="highest" style:left={(100*highestA)+"%"}></span>{/if}
        {#if startB>0}<span class="change-start" style:top={(height*startB/data.acquisitions.length)+"px"}></span>{/if}
      </div>
      <div class="share-axis" aria-hidden="true"><span>0</span><span>50</span><span>100%</span></div>
    </figure>{/if}
  </div>
  <div class="legend"><span>위에서 아래로 시간 순서 · 측정 {data.acquisitions.length}회{#if startB>0 && periods}<span class="key"><i class="start-key"></i>{periods.names.b} 시작</span>{/if}{#if highestA!==null && periods}<span class="key"><i class="highest-key"></i>{periods.names.a}의 가장 높은 비중 {Math.round(highestA*100)}%</span>{/if}</span><span>{data.floorDb} dB 이하<i style:background={GRADIENT}></i>0 dB</span></div>
</section>
<style>
  .waterfall{min-width:0}h3{margin:0 0 var(--space-2);font-size:var(--font-small);font-weight:650}
  .frequency-map{display:grid;grid-template-columns:var(--frequency-gutter,4.25rem) minmax(0,1fr);gap:var(--space-2);padding-top:var(--space-5)}
  .frequency-map.with-share{grid-template-columns:var(--frequency-gutter,4.25rem) minmax(0,1fr) 120px;column-gap:var(--space-3)}
  .start-tick{color:var(--color-change-line);font-weight:650;transform:translateY(-50%)}
  .change-start{position:absolute;left:0;right:0;border-top:1.5px solid var(--color-change-line);pointer-events:none}
  .share{position:relative;margin:0;min-width:0}.share figcaption{position:absolute;bottom:100%;left:0;padding-bottom:4px;font-size:var(--font-label);font-weight:650;white-space:nowrap}
  .bars{position:relative;background:var(--color-surface-muted,#f3f6f8);border-left:1px solid var(--color-border)}
  .bars i{position:absolute;left:0;background:var(--color-ink-muted);opacity:.35}.bars i.a{background:var(--color-reference-line);opacity:.6}.bars i.b{background:var(--color-action);opacity:.85}
  .highest{position:absolute;top:0;bottom:0;border-left:1.5px dashed var(--color-ink);pointer-events:none}
  .share-axis{display:flex;justify-content:space-between;padding-top:4px;font-size:var(--font-label);color:var(--color-ink-muted);font-variant-numeric:tabular-nums}
  .legend .key{display:inline-flex;align-items:center;gap:4px;margin-left:12px}.legend i.start-key{width:14px;height:0;border-top:1.5px solid var(--color-change-line)}.legend i.highest-key{width:0;height:10px;border-left:1.5px dashed var(--color-ink)}
  .rows{position:relative;font-size:var(--font-label);color:var(--color-ink-muted);text-align:right;font-variant-numeric:tabular-nums}
  .rows>span{position:absolute;right:0;transform:translateY(-50%);white-space:nowrap}.map{position:relative;min-width:0}
  canvas{display:block;width:100%;image-rendering:pixelated;cursor:crosshair}canvas:focus-visible{outline:3px solid var(--color-focus);outline-offset:3px}
  .selected-row{position:absolute;left:0;right:0;border-top:2px solid var(--color-ink);pointer-events:none}
  .band-edge{position:absolute;top:0;border-left:1px dashed var(--color-caution-ink);pointer-events:none}
  .tip{position:absolute;z-index:1;display:grid;padding:var(--space-2);background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius-control);font-size:12px;pointer-events:none;width:max-content;max-width:min(240px,100%);overflow-wrap:anywhere;box-shadow:0 2px 8px #0002}
  .legend{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:var(--space-1) var(--space-3);font-size:var(--font-label);color:var(--color-ink-muted)}
  .legend>span:last-child{display:flex;align-items:center;gap:var(--space-2)}.legend i{width:70px;height:8px;display:inline-block}
</style>
