<script lang="ts">
  import type {Snippet} from "svelte";
  /** 부하(전류) 한 칸: 평균과 그 시간의 최저~최고. */
  type LoadPoint={x:number;value:number;join:boolean;low:number;high:number};
  import XAxis from "./XAxis.svelte";
  import RecordNavigator from "./RecordNavigator.svelte";
  import MeasurementSchematic from "./MeasurementSchematic.svelte";
  // 판단 표시에 마우스를 올리면 그 판단이 붙는 때를 말한다(서버 criterion_reach의 규칙과 같다).
  const VERDICT_BASIS: Record<string, string> = {
    "교체 권장": "교체 검토 기준을 넘었거나, 최근 속도로 다음 10회 측정 안에 넘을 때",
    "부하 점검 권장": "정격 전류를 넘었거나, 지금 속도로 7일 안에 넘을 때",
  };
  import TrendChart from "./TrendChart.svelte";
  import {measure} from "../chart-axis";
  import {acquisitionAt, acquisitionSpan, measurementScale} from "../time-axis";
  import {legendName, levelColors, nameplateText, ratedLine, type Nameplate, type Operation} from "../record-findings";
  import {reviewLine,type ReviewLimit} from "../vibration-findings";
  import type {CriterionReach} from "../criterion-reach";
  import OperationLane from "./OperationLane.svelte";
  import {dayText} from "../date-format";
  import {changeSentence, quantityName, rise, subject, vibrationDirection} from "../change-story";
  import {shareText} from "../monitor-activity";
  import {SERIES_COLORS, type FleetChange, type FleetGroup} from "../fleet-observation";
  import {focusWindow, startsZoomed, valueAt, visiblePoints, type Span, type TimelineLane} from "../asset-timeline";
  import {clockText, spanText} from "../date-format";
  /** 고른 변화를 관제 화면과 같은 그래프 규칙으로 크게 본다. 같은 시기에 함께 변한 신호 중 단위가 같은 것은
   * 한 그래프에 겹치고(R·S·T상은 관제 화면과 같은 색), 단위가 다른 것은 같은 시간축의 작은 그래프로 아래에 둔다.
   * 처음 범위(변화로 판단하지 않는 범위)·처음 수준·같은 부하의 값은 고른 신호에만 그린다. */
  let {axis,record,episode,ongoing,episodes=[],lanes,operation=null,nameplate=null,reviewLimit=null,ahead=null,load=null,finding=null,periodSeconds=null,selected=null,onSelect,onFocus,actions,context,below,assistant,decisionAction,measurementMap=null}:{
    axis:"time"|"acquisition";record:Span;episode:Span;ongoing:boolean;
    episodes?:{label:string;selected:boolean;onPick:()=>void}[];lanes:TimelineLane[];operation?:Operation|null;
    /** 설비 정보(제조사·연식·정격): 오른쪽 칸 위에 적고, 전류 그래프에 정격 전류선을 긋는다. */
    nameplate?:Nameplate|null;
    /** 진동 크기의 교체 검토 기준(예시): 오른쪽 칸 값 아래에 적고, 진동 그래프에 기준선을 긋는다. */
    reviewLimit?:ReviewLimit|null;
    /** 지금 속도로 기준(정격 전류·교체 검토 기준)에 닿는 때: 첫 그래프에 기록 끝부터 그 자리까지 점선으로 잇는다. */
    ahead?:CriterionReach|null;
    /** 부하 신호(전류): 보이는 구간의 실제 추이를 읽어 그래프 아래에 그린다. 없으면 부하 띠를 그린다. */
    load?:{label:string;unit:string|null;read:(from:number,to:number,signal:AbortSignal)=>Promise<LoadPoint[]>}|null;
    finding?:{headline:string;detail:string|null;consequence:string|null;verdict?:string|null}|null;
    actions?:Snippet;context?:Snippet;decisionAction?:Snippet;
    /** 그래프 아래 넓은 자리에 그리는 보조 그림. */
    below?:Snippet;
    measurementMap?:{kind:"bearing"|"compressor";signal:string}|null;
    periodSeconds?:number|null;selected?:number|null;onSelect?:(at:number)=>void;onFocus?:(key:string)=>void;
    /** 오른쪽 칸의 AI 조사. colorOf·labelOf로 고른 특이사항을 그래프와 같은 색·이름으로 보인다. */
    assistant?:Snippet<[{colorOf:(reviewKey:string)=>string|null;labelOf:(reviewKey:string)=>string|null;close:()=>void}]>}=$props();
  let zoomed=$state(false),cursor:number|null=$state(null);
  let centeredAt = $state<number | null>(null);
  let rail=$state<"context"|"assistant">("context");
  const chatting=$derived(rail==="assistant"&&!!assistant);
  const focused=$derived(lanes.find(lane=>lane.focus)??lanes[0]);
  const focusFrom = $derived(focused?.interval.from ?? episode.from);
  const focusTo = $derived(focused?.interval.to ?? episode.to);
  const window = $derived.by(() => {
    const span = focusWindow(record, {from: focusFrom, to: focusTo});
    return axis === "acquisition" ? {from: Math.floor(span.from), to: Math.ceil(span.to)} : span;
  });
  const canZoom = $derived(window.from > record.from || window.to < record.to);
  // 마지막까지 변화가 관찰된 경우 관제 카드와 같은 마지막 측정값을 쓴다.
  const now=$derived(axis==="acquisition"&&ongoing ? focused?.values?.latest ?? null : null);
  $effect(() => {
    zoomed = canZoom && startsZoomed(record, {from: focusFrom, to: focusTo});
    centeredAt = null;
  });
  const range = $derived.by(() => {
    if (!zoomed || !canZoom) return record;
    if (centeredAt === null) return window;
    const width = window.to - window.from;
    const start = centeredAt - width / 2;
    const from = Math.max(record.from, Math.min(record.to - width, axis === "acquisition" ? Math.round(start) : start));
    return {from, to: from + width};
  });
  function moveWindow(at: number) {
    centeredAt = at;
    zoomed = true;
  }
  // 닿는 때가 보이는 기간의 절반 안이면 그 때까지 가로축을 늘려 그린다. 더 멀면 그래프가 눌리므로 문장으로만 말한다.
  const aheadShown=$derived(ahead&&range.to>=record.to&&ahead.at>range.to&&ahead.at-range.to<=(range.to-range.from)/2?ahead:null);
  const lo=$derived(range.from),hi=$derived(Math.max(range.to,range.from+1,aheadShown?aheadShown.at+(aheadShown.at-range.from)*0.03:0));
  const place=(at:number)=>axis==="time"?clockText(at):acquisitionAt(at,periodSeconds);
  const span=(r:Span)=>axis==="time"?spanText(r.from,r.to):acquisitionSpan(r.from,r.to,periodSeconds);
  // 운전 방식은 하루씩 견주었으므로 날짜와 날 수로 적는다.
  const days=(r:Span)=>dayText(r.from,true)+" ~ "+dayText(r.to-1,true)+" · "+Math.round((r.to-r.from)/86_400_000)+"일";
  const scale=$derived(axis==="time"?{kind:"clock" as const}:measurementScale(periodSeconds));
  // 'R상전압' → 'R상': 같은 그래프에 상이 여럿일 때만 줄여 쓴다.
  const short=(lane:TimelineLane,many:boolean)=>many&&/^[RST]상/.test(lane.label)?lane.label.slice(0,2):lane.label;
  /** 단위가 같은 줄끼리 한 그래프. 고른 신호의 그래프가 맨 위, 상은 R·S·T 순서(색이 관제 화면과 같다). */
  const panels=$derived.by(()=>{
    const groups=new Map<string,TimelineLane[]>();
    for(const lane of lanes){const key=lane.unit?"unit:"+lane.unit:"lane:"+lane.key;groups.set(key,[...(groups.get(key)??[]),lane]);}
    return [...groups.values()].map(members=>[...members].sort((a,b)=>
      axis==="acquisition"?a.key.localeCompare(b.key):a.label.localeCompare(b.label,"ko")))
      .sort((a,b)=>Number(b.includes(focused))-Number(a.includes(focused)));
  });
  function chartOf(members:TimelineLane[]){
    const main=members.includes(focused)?focused:members[0],many=members.length>1;
    const phases=many&&axis==="time"&&members.every(lane=>/^[RST]상/.test(lane.label));
    const label=phases?members.map(lane=>short(lane,true).replace(/상$/,"")).join("·")+"상 "+main.label.replace(/^[RST]상/,"")
      :many&&axis==="acquisition"?main.label.replace(/^(수평|수직)\s+/,""):main.label;
    const group:FleetGroup={label,
      unit:main.unit,axis,focus:main.key,record,bucketMs:null,periodSeconds,
      series:members.map(lane=>({key:lane.key,channel:lane.key,label:lane.label,short:short(lane,many),
        points:visiblePoints(lane,range,zoomed).map(point=>({x:point.x,value:point.value,join:point.join===true}))}))};
    // 조사하는 특이사항만 띠로 그린다. 같은 단위의 다른 신호 특이사항까지 겹치면 띠가 여러 겹이 되고
    // 제목의 시작·기간과 다른 선이 생겼다. 다른 신호의 특이사항은 '조사할 신호'에서 고른다.
    // 다른 단위의 그래프에도 같은 구간을 표시해, 같은 때를 견주게 한다.
    const changes:FleetChange[]=[{key:main.key+":"+focused.key,channel:focused.key,label:focused.label,from:focused.interval.from,to:focused.interval.to,
      up:focused.up,before:focused.values?.before??null,after:focused.values?.after??null}];
    return {group,changes,main,many};
  }
  const charts=$derived(panels.map(chartOf));
  /** 근거 줄의 색 표시: 그 변화가 그래프에서 쓰는 색. */
  function colorOf(reviewKey:string):string|null{
    const lane=lanes.find(row=>row.reviewKey===reviewKey);
    for(const chart of charts){const index=chart.group.series.findIndex(row=>row.key===lane?.key);if(index>=0)return SERIES_COLORS[index%SERIES_COLORS.length];}
    return null;
  }
  /** 근거 줄의 이름: 그 변화가 그래프에서 쓰는 이름. */
  const labelOf=(reviewKey:string)=>lanes.find(row=>row.reviewKey===reviewKey)?.label??null;
  // 값 읽기는 가장 가까운 점이 점 간격의 1.5배 안에 있을 때만(공백의 다른 측정으로 대신하지 않는다).
  const reach=$derived.by(()=>{
    const points=charts[0]?.group.series[0]?.points??[];
    const gaps=points.slice(1).map((p,i)=>p.x-points[i].x).sort((a,b)=>a-b);
    return Math.max(gaps[Math.floor(gaps.length/2)]??1,axis==="time"?1000:1)*1.5;
  });
  const focusPoints=$derived(charts[0]?.group.series.find(row=>row.key===focused?.key)?.points??[]);
  const shownLast=$derived(focusPoints.at(-1)?.x??null);
  const changePoint=$derived(zoomed && focused
    ? focusPoints.filter(point=>point.x>=focused.interval.from && point.x<=focused.interval.to).at(-1)?.x??null
    : null);
  // 보이는 범위 밖의 자리(재생으로 범위가 바뀐 뒤의 이전 선택 등)는 읽지 않는다.
  const inside=(at:number|null)=>at!==null&&at>=lo&&at<=hi?at:null;
  const readAt=$derived(inside(cursor)??inside(selected)??changePoint??shownLast);
  // 보이는 구간(기록 전체·확대)이 바뀔 때마다 그 구간의 부하 추이를 다시 읽는다.
  // 부하 띠는 전류 추이를 읽지 못했을 때 표시한다.
  // 기록 끝 뒤(기준 도달까지 늘린 가로축)에는 측정이 없으므로 기록 안의 구간만 읽는다. 다시 읽는 동안에는
  // 같은 신호의 이전 추이를 그대로 두어 그래프가 사라졌다 나타나지 않게 한다.
  let loadPoints:LoadPoint[]|null=$state(null),loadFailed=$state(false),loadOf:string|null=null;
  $effect(()=>{
    const source=load,from=range.from,to=range.to;
    if(!source||axis!=="time"){loadPoints=null;loadFailed=false;loadOf=null;return;}
    if(loadOf!==source.label){loadPoints=null;loadOf=source.label;}
    loadFailed=false;
    const request=new AbortController();
    void source.read(from,to,request.signal).then(points=>{if(!request.signal.aborted)loadPoints=points;}).catch(()=>{if(!request.signal.aborted){loadPoints=null;loadFailed=true;}});
    return()=>request.abort();
  });
  // 부하 값 읽기도 자기 점 간격의 1.5배 안에서만(보이는 구간을 120칸으로 읽어 전압 칸과 간격이 다르다).
  const loadReach=$derived.by(()=>{const points=loadPoints??[];const gaps=points.slice(1).map((p,i)=>p.x-points[i].x).sort((a,b)=>a-b);
    return Math.max(gaps[Math.floor(gaps.length/2)]??1,1000)*1.5;});
  const loadGroup=$derived.by(():FleetGroup|null=>!load||!loadPoints?.length?null:{label:load.label,unit:load.unit,axis,focus:"load",record,bucketMs:null,periodSeconds,
    series:[{key:"load",channel:"load",label:load.label,short:load.label,points:loadPoints}]});
</script>
{#if focused}
<section class="timeline" aria-label="특이사항">
  <header class="headline"><div><h2>{#if finding}{finding.headline}{:else if focused.shares?.length}{ongoing?(focused.up?"부하가 늘었습니다.":"부하가 줄었습니다."):(focused.up?"부하가 늘었다가, ":"부하가 줄었다가, ")+dayText(focused.interval.to)+"부터 원래 운전으로 돌아왔습니다."}{:else if now?.ratioLabel}{subject(quantityName(focused.label))} {rise(focused.label, focused.up)}.{:else if focused.values&&focused.values.after!==null}{changeSentence(focused.label,focused.values.after,focused.values.before,focused.unit,focused.up)}{:else}{subject(quantityName(focused.label))} {rise(focused.label, focused.up)}.{/if}</h2>
    {#if finding?.detail}<p class="finding-detail">{finding.detail}</p>{/if}
    {#if finding?.consequence}<p class="finding-detail">{#if finding.verdict}<b class="verdict" title={VERDICT_BASIS[finding.verdict] ?? null}>{finding.verdict}</b>{/if}{finding.consequence}</p>{/if}
    <!-- 기록 끝까지 이어지는 변화는 시작만 적는다(모니터링 카드와 같은 표기). 끝은 그래프의 오른쪽 끝이다. -->
    <p>{focused.shares?"":focused.label+" · "}{focused.shares?(ongoing?dayText(focused.interval.from,true)+"부터 · "+Math.round((focused.interval.to-focused.interval.from)/86_400_000)+"일":days(focused.interval))+(focused.shares[0]?" · "+shareText(focused.shares[0]):""):ongoing?place(focused.interval.from)+"부터":span(focused.interval)}{focused.condition?" · "+focused.condition:""}</p></div>
    <!-- 머리 오른쪽에는 이 변화로 할 일(AI 질문·판단 남기기)만 둔다. 무엇을 그릴지 고르는 것은 그래프 도구줄에 있다. -->
    {#if assistant||decisionAction}<div class="head-actions">
      {#if assistant}<button type="button" class="ui-button ai-toggle" aria-pressed={chatting} onclick={()=>rail=chatting?"context":"assistant"}>
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z"/></svg>AI에게 질문</button>{/if}
      {#if decisionAction}{@render decisionAction()}{/if}
    </div>{/if}
  </header>
  {#if !focused.values}<p class="numbers">{focused.numbers}</p>{/if}
  <div class="toolbar">{#if canZoom}<div class="choices" role="group" aria-label="그래프 범위"><button type="button" aria-pressed={!zoomed} onclick={() => { zoomed = false; centeredAt = null; }}>전체 기록</button><button type="button" aria-pressed={zoomed && range.from === window.from && range.to === window.to} onclick={() => { zoomed = true; centeredAt = null; }}>변화 구간</button></div>{/if}
    <!-- 조사할 변화가 여럿이면 신호와 같은 선택 상자로 고른다(칩으로 늘어놓으면 7개에서 두 줄로 넘쳤다). -->
    {#if episodes.length>1}<label class="signal-choice"><span>변화</span><select value={String(Math.max(0,episodes.findIndex(item=>item.selected)))} onchange={e=>episodes[Number(e.currentTarget.value)]?.onPick()}>{#each episodes as item,i(i)}<option value={String(i)}>{item.label}</option>{/each}</select></label>{/if}
    {#if lanes.length>1}<label class="signal-choice"><span>신호</span><select value={focused.key} onchange={e=>onFocus?.(e.currentTarget.value)}>{#each lanes as lane(lane.key)}<option value={lane.key}>{lane.shares?"부하 ("+lane.label+")":lane.label}</option>{/each}</select></label>{/if}
    <!-- 개념도는 판단에 쓰이지 않아 필요할 때 펼쳐 본다. -->
    {#if measurementMap}<details class="schematic"><summary>측정 위치</summary>
      <div class="schematic-pop"><MeasurementSchematic {...measurementMap} color={focused.reviewKey ? colorOf(focused.reviewKey) ?? SERIES_COLORS[0] : SERIES_COLORS[0]}/></div></details>{/if}
    <!-- 부하 변화의 값은 정지와 여러 운전 단계를 섞은 평균이라, 한 값의 기준선과 범위는 가리키는 것이 없다. -->
    <ul class="legend" aria-label="그래프 읽는 법">
      {#if !focused.shares}<li><i class="band-key"></i>비교 범위</li><li><i class="dash"></i>비교 기간 값</li>{/if}<li><i class="change-key"></i>변화 구간</li>
      {#if focused.halves}<li><i class="half-key"></i>변화 구간 앞·뒤 절반의 변화량</li>{/if}
      {#if focused.condition && focused.matched?.length}<li><i class="dot" style:background={SERIES_COLORS[0]}></i>{focused.condition} 값</li>{/if}
    </ul>
  </div>
  <div class="reading-layout"><div class="plots">
    {#each charts as chart,index(chart.group.focus)}
      <div class="lane-heading" class:main={index===0}>
        <strong>{chart.group.label}</strong>
        {#if readAt!==null}<span class="readout">{#each chart.group.series as row,i(row.key)}{@const point=valueAt(row.points,readAt,reach)}<span><i style:background={SERIES_COLORS[i%SERIES_COLORS.length]}></i>{chart.many?(vibrationDirection(row.label)??row.short)+" ":""}<b>{point?measure(point.value,chart.group.unit):"—"}</b></span>{/each}{#if index===0}<small>{place(readAt)}{readAt===shownLast&&inside(cursor)===null?(zoomed&&shownLast!==null&&hi<record.to?"":" · 마지막"):""}</small>{/if}</span>{/if}
      </div>
      <TrendChart weekends limit={index===0?ratedLine(nameplate,chart.group.unit,chart.group.series.flatMap(row=>row.points.map(point=>point.value)))
        ?? reviewLine(reviewLimit,chart.group.unit,chart.group.series.flatMap(row=>row.points.map(point=>point.value))):null}
        ahead={index===0&&aheadShown?{from:{x:aheadShown.last,value:aheadShown.lastValue},to:{x:aheadShown.at,value:aheadShown.value},label:aheadShown.place+" 도달"}:null} group={chart.group} series={chart.group.series} {lo} {hi} changes={chart.changes} axis={false}
        reference={chart.main===focused&&!focused.shares?focused.values?.before??null:null} band={chart.main===focused&&!focused.shares?focused.usual:null}
        marks={chart.main===focused?(focused.matched??[]):[]} height={index===0?(charts.length>2?190:280):76}
        halves={index===0&&chart.main===focused?focused.halves??null:null}
        guide={cursor ?? (selected === null ? changePoint : null)} picked={selected} onPick={at=>onSelect?.(at)} onHover={at => cursor = at}/>
    {/each}
    {#if load&&loadGroup}
      <div class="lane-heading"><strong>{load.label}</strong><span class="levels"><span><i class="mean-key"></i>평균</span><span><i class="spread-key"></i>최저~최고</span></span>
        {#if readAt!==null}{@const point=valueAt(loadPoints??[],readAt,loadReach)}<span class="readout"><span><i style:background="var(--color-ink-muted)"></i><b>{point?measure(point.value,load.unit,3):"—"}</b>{#if point&&point.high>point.low}<small>{measure(point.low,load.unit,3)}~{measure(point.high,load.unit,3)}</small>{/if}</span></span>{/if}</div>
      <!-- 부하 띠 대신 실제 전류 추이: 전압이 오른 동안 부하가 어땠는지 같은 시간축에서 읽힌다. -->
      <div class="load-chart">
        <TrendChart weekends group={loadGroup} series={loadGroup.series} spread={loadPoints??[]} {lo} {hi} axis={false} height={84} colors={["var(--color-ink-muted)"]}
          changes={[{key:"focus",channel:"focus",label:focused.label,from:focused.interval.from,to:focused.interval.to,up:focused.up,before:null,after:null}]}
          guide={cursor} picked={selected} onPick={at=>onSelect?.(at)} onHover={at => cursor = at}/>
      </div>
    {:else if load&&axis==="time"&&loadPoints===null&&!loadFailed}
      <p class="load-pending" role="status">{load.label} 추이 불러오는 중</p>
    {:else if operation}
      <!-- 관제 화면과 같은 부하 띠: 칸마다 수준별 측정 비율. 운전 방식 변화를 선택하면 그 날들을 띠 위에 표시한다. -->
      <div class="lane-heading"><strong>부하(전류)</strong><span class="levels">{#each levelColors(operation.levels.length) as color,band(band)}{#if band>0||operation.timeline.some(row=>row.counts[0]>0)}<span><i class="level-key" style:background={color}></i>{legendName(operation,band)}</span>{/if}{/each}</span></div>
      <OperationLane {operation} {lo} {hi} height={28} axis={false} guide={cursor} picked={selected}
        marks={focused.shares?[focused.interval]:[]} onHover={at=>cursor=at} onPick={at=>onSelect?.(at)}/>
    {:else if load&&axis==="time"}
      <p class="load-pending">{loadFailed ? load.label+" 추이를 읽지 못했습니다." : "선택한 기간에 "+load.label+" 측정값이 없습니다."}</p>
    {/if}
    <div class="strip"><span></span><XAxis {lo} {hi} {scale}/></div>
    {#if zoomed && canZoom}<RecordNavigator points={focused.points} {record} view={range} change={focused.interval} {scale} {place} onMove={moveWindow}/>{/if}
    <!-- 그래프 아래에 넓게 그리는 보조 그림(진동의 주파수 스펙트럼). 오른쪽 칸은 수치와 이어 볼 분석만 둔다. -->
    {#if below}{@render below()}{/if}
  </div>
  {#if chatting && assistant}
    <aside class="dock" aria-label="특이사항의 값과 AI 질문">
      {@render assistant({colorOf,labelOf,close:()=>rail="context"})}
    </aside>
  {:else}
    <div class="related-context">
      {#if nameplate}<div class="nameplate"><span class="name">설비 정보</span><span>{nameplateText(nameplate)}</span>
        {#if nameplate.ratedCurrentA}<span class="rated" title={nameplate.basis ?? ""}>정격 전류 약 {nameplate.ratedCurrentA} A(어림){focused.unit==="A"&&focused.up&&focused.values?.latest&&focused.values.latest.value>0?" · 마지막 "+measure(focused.values.latest.value,"A")+"(정격의 "+Math.round(100*focused.values.latest.value/nameplate.ratedCurrentA)+"%)":""}</span>{/if}</div>{/if}
      {#if focused.shares?.length}<div class="focus-values" aria-label="두 기간의 운전 단계별 비율">
        <span class="name">운전 단계별 비율 · 비교 기간 → 변화 구간</span>
        {#if focused.referencePeriod}<span class="reference-period">비교 기간 {span(focused.referencePeriod)}</span>{/if}
        <ul class="shares">{#each focused.shares as row(row.name)}<li><span>{row.name}</span><b>{Math.round(row.before*100)}% → {Math.round(row.after*100)}%</b></li>{/each}</ul>
      </div>
      {:else if focused.values}<div class="focus-values" aria-label={"선택한 신호의 비교 기간 값과 "+(now!==null?"마지막 측정":"변화 구간 값")}>
        <span class="name">{focused.label}</span>
        <div class="pair"><span><small>비교 기간 값</small>{focused.values.before===null?"—":measure(focused.values.before,focused.unit)}</span><b aria-hidden="true">→</b><span><small>{now!==null?"마지막 측정":"변화 구간"}</small><strong>{now!==null?measure(now.value,focused.unit):focused.values.after===null?"—":measure(focused.values.after,focused.unit)}</strong></span></div>
        {#if focused.referencePeriod}<span class="reference-period">비교 기간 {span(focused.referencePeriod)}</span>{/if}
        {#if reviewLimit}<span class="rated">교체 검토 기준 {measure(reviewLimit.value,focused.unit)}{now!==null?" · 마지막 측정은 기준의 "+Math.round(100*now.value/reviewLimit.value)+"%":""}</span>
          <span class="reference-period">비교 기간 최대 {measure(reviewLimit.highest,focused.unit)}의 {reviewLimit.multiple}배 · 예시 기준</span>{/if}
      </div>{/if}
      {#if context}{@render context()}{/if}
      {#if actions}<div class="actions">{@render actions()}</div>{/if}
      {#if focused.decision}<p class="decision">남긴 판단 · {focused.decision}</p>{/if}
    </div>
  {/if}
  </div>
</section>
{/if}
<style>
  .timeline{display:grid;gap:var(--space-3);min-width:0}
  .dock{position:sticky;top:16px;display:flex;min-width:0;height:540px}.dock :global(.chat){flex:1}
  /* 할 일 두 개는 같은 높이·같은 글자로 제목 첫 줄 높이에 맞춘다. 결론 글은 왼쪽 칸 안에서 줄을 바꾼다. */
  .head-actions{display:flex;align-items:center;gap:8px;flex:0 0 auto}
  .headline>div:first-child{flex:1 1 520px;min-width:0}
  .schematic{position:relative;font-size:var(--font-small)}
  .schematic summary{display:inline-flex;align-items:center;height:var(--control-height);padding:0 var(--space-3);border:1px solid var(--color-control-border);border-radius:var(--radius-control);color:var(--color-ink);cursor:pointer}
  .schematic[open] summary{border-color:var(--color-action);color:var(--color-action)}
  .schematic-pop{position:absolute;left:0;top:calc(100% + 6px);z-index:5;padding:var(--space-3);background:var(--color-surface);border:1px solid var(--color-border);border-radius:8px;box-shadow:0 6px 20px rgb(0 0 0 / .12);color:var(--color-ink)}
  .ai-toggle{gap:6px;color:var(--color-action);font-size:var(--font-small);font-weight:650}
  .ai-toggle svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linejoin:round}
  /* 눌린 상태는 다른 눌림 버튼과 같다(옅은 바탕·파란 테두리). */
  .headline{display:flex;align-items:start;justify-content:space-between;flex-wrap:wrap;gap:var(--space-3)}h2{margin:0;font-size:var(--font-workspace-title);line-height:1.3;text-wrap:pretty}.headline p{margin:4px 0 0;font-size:var(--font-small);color:var(--color-ink-muted)}.headline .finding-detail{font-weight:650;color:var(--color-ink)}
  .verdict{display:inline-block;margin-right:8px;padding:1px 8px;border-radius:999px;background:var(--color-failure-ink);color:#fff;font-size:var(--font-label);font-weight:700;vertical-align:1px}
  .signal-choice{display:inline-flex;align-items:center;gap:8px;font-size:var(--font-small);color:var(--color-ink-muted)}.signal-choice select{min-width:200px;color:var(--color-ink)}.numbers{margin:0;font-size:var(--font-section);font-weight:650}
  .toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2) var(--space-3)}.choices{display:inline-flex;border:1px solid var(--color-control-border);border-radius:var(--radius-control);overflow:hidden}button{cursor:pointer;font:inherit}.choices button{height:calc(var(--control-height) - 2px);padding:0 var(--space-3);font-size:var(--font-small);border:0;background:var(--color-surface);color:var(--color-ink)}.choices button+button{border-left:1px solid var(--color-border)}.choices button[aria-pressed="true"]{background:var(--color-surface-selected);color:var(--color-action);font-weight:650}
  .legend{display:flex;flex-wrap:wrap;align-items:center;gap:4px 14px;margin:0 0 0 auto;padding:0;list-style:none;font-size:var(--font-label);color:var(--color-ink-muted)}.legend li{display:flex;align-items:center;gap:6px}
  .band-key{display:inline-block;width:14px;height:10px;background:var(--color-reference-line);opacity:.2}.dash{display:inline-block;width:18px;border-top:1.5px dashed var(--color-reference-line)}.change-key{display:inline-block;width:14px;height:12px;background:var(--color-change-fill);border-left:1.5px solid var(--color-change-line)}.half-key{display:inline-block;width:0;height:12px;border-left:1.5px dotted var(--color-change-line)}.dot{display:inline-block;width:7px;height:7px;border-radius:50%;opacity:.6}
  .reading-layout{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:24px;align-items:start}.plots{min-width:0;display:grid;gap:4px}
  /* 그래프·부하·가로축의 왼쪽 눈금 칸을 같은 폭으로 맞춘다. */
  .plots :global(.plotted){grid-template-columns:56px minmax(0,1fr)}.strip{display:grid;grid-template-columns:56px minmax(0,1fr);gap:var(--space-2)}
  .mean-key{display:inline-block;width:12px;height:2px;border-radius:1px;background:var(--color-ink-muted)}.spread-key{display:inline-block;width:12px;height:10px;background:var(--color-ink-muted);opacity:.25}
  .levels{display:inline-flex;flex-wrap:wrap;gap:4px 12px}.levels span{display:inline-flex;align-items:center;gap:5px}.level-key{display:inline-block;width:12px;height:10px;border-radius:2px}
  .lane-heading{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:4px 12px;margin-top:8px;padding-left:64px;font-size:var(--font-small)}.lane-heading.main{margin-top:0}.lane-heading .levels{color:var(--color-ink-muted);font-size:var(--font-label)}
  .readout{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 14px;font-variant-numeric:tabular-nums}.readout span{display:inline-flex;align-items:center;gap:5px;color:var(--color-ink-muted)}.readout i{display:inline-block;width:12px;height:3px;border-radius:2px}.readout b{color:var(--color-ink);font-weight:650}.readout small{color:var(--color-ink-muted);font-size:var(--font-label)}
  .nameplate{display:grid;gap:2px;padding-bottom:12px;border-bottom:1px solid var(--color-border);font-size:var(--font-small)}
  .nameplate .name{font-weight:650;font-size:var(--font-body)}
  .nameplate .rated{color:var(--color-failure-ink)}.focus-values .rated{color:var(--color-failure-ink);font-size:var(--font-small);font-weight:650}
  .related-context{display:grid;gap:14px;align-content:start;border-left:1px solid var(--color-border);padding-left:20px;min-width:0}
  .load-pending{display:grid;align-content:center;min-height:112px;margin:0 0 0 64px;font-size:var(--font-small);color:var(--color-ink-muted)}
  .focus-values{display:grid;gap:4px;padding-bottom:12px;border-bottom:1px solid var(--color-border)}.focus-values .name{font-size:var(--font-small);font-weight:650}
  .reference-period{color:var(--color-ink-muted);font-size:var(--font-label);overflow-wrap:anywhere}
  .pair{display:flex;align-items:end;gap:14px;font-variant-numeric:tabular-nums}.pair span{display:grid;gap:2px;font-size:1.35rem;font-weight:650;color:var(--color-ink-muted)}.pair small{font-size:var(--font-label);font-weight:400}.pair strong{color:var(--color-ink)}.pair b{padding-bottom:4px;color:var(--color-ink-muted);font-weight:400}.actions{border-top:1px solid var(--color-border);padding-top:12px}
  .decision{margin:0;font-size:var(--font-small);color:var(--color-action)}
  .shares{display:grid;gap:4px;margin:0;padding:0;list-style:none;font-variant-numeric:tabular-nums}.shares li{display:flex;justify-content:space-between;gap:12px;font-size:var(--font-small)}.shares b{font-weight:650}
  @media(max-width:1000px){.reading-layout{grid-template-columns:1fr}.dock{position:static}.related-context{border-left:0;padding-left:0;border-top:1px solid var(--color-border);padding-top:12px}}
</style>
