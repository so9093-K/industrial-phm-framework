<script lang="ts">
  import {dateTime as asTime, kstInput as localTime, kstInstant as selectedPeriod, spanText} from "../date-format";
  import {exposeAnalysis} from "../analysis-readout.svelte";
  import {observationSnapshot,withObservation} from "../observation-context";
  import AnalysisControls from "./AnalysisControls.svelte";
  import {onMount} from "svelte";
  import {readSourceNames, sourceLabel} from "../operations-status";
  import {readSignalNames,signalName,type SignalNames} from "../history";
  import {defaultPeriods,readSources,validatePeriods,NoHistoryError,type Periods,type SourceHistory} from "../comparison";
  import {readRelation,RelationUnavailable,type PairedGroup,type Relation} from "../relation";
  import RelationPlot from "./RelationPlot.svelte";
  import AnalysisMessage from "./AnalysisMessage.svelte";
  import {relationMessage,sameXText,relationValue,relationRange} from "../analysis-messages";
  import {measure} from "../chart-axis";
  import {subject, topic} from "../change-story";
  import {ORIGIN_TEXT,focusFrom,focusParams,momentWindow,periodOrigin,windowParams,type PeriodOrigin,periodNames} from "../signal-selection";
  import StatusNotice from "./StatusNotice.svelte";
  import {movedAtSameX,sameXRanges} from "../relation";
  import {assetTabUrl} from "../routes";
  import {readSummary,relationPair} from "../summary-defaults";
  import {relationCompanion} from "../record-findings";
  let {assetId}:{assetId:string}=$props();
  let sourceNames: Map<string, string> = $state(new Map());
  $effect(() => { void readSourceNames().then((value) => sourceNames = value); });
  let names: SignalNames = $state(new Map());
  $effect(() => { const asset = assetId; void readSignalNames(asset).then((value) => { if (asset === assetId) names = value; }); });
  type State="loading"|"ready"|"empty"|"unavailable"|"failed";
  let listState:State=$state("loading");
  let resultState:State=$state("empty");
  let available:SourceHistory|null=$state(null);
  let relation:Relation|null=$state(null);
  let error=$state("");
  let focus=$state(focusFrom(new URLSearchParams(location.search)));
  let x=$state(new URLSearchParams(location.search).get("relation_x")??"");
  let y=$state(new URLSearchParams(location.search).get("relation_y")??"");
  let periods:Periods|null=$state(null);
  // Periods handed over from a span picked on the signal chart; said on screen until edited.
  let handedOver:PeriodOrigin|null=$state(periodOrigin(location.search));
  // 넘어온 기간이면 다른 화면과 같은 이름('초기'·'특이사항 구간' 등), 직접 고치면 '기간 A'·'기간 B'.
  // 요약이 고른 기간(기록 처음 30%와 변화 구간)을 그대로 열었으면 요약과 같은 이름으로 부른다. 기간을 고치면 A·B다.
  let fromSummary=$state(false);
  const spanNames=$derived(periodNames(handedOver??(fromSummary?"summary":null)));
  // Why the screen opened on its pair when the summary chose it; said until anything is edited.
  let summaryNote=$state("");
  // 요약의 대표 변화가 판단된 부하. 결론 문장을 같은 수준에서 말해 요약과 숫자가 어긋나지 않게 한다.
  let summaryBand:{low:number;high:number|null}|null=$state(null);
  // Each source, point and meaning shows both periods side by side on one shared axis range.
  type Pair={key:string;source:string;point:string|null;xMeaning?:string|null;yMeaning?:string|null;a:PairedGroup|null;b:PairedGroup|null};
  const pairs=$derived.by(():Pair[]=>{
    const current:Relation|null=relation;
    if(!current)return [];
    const found=new Map<string,Pair>();
    for(const group of current.groups){
      if(focus && (group.source!==focus.source || (focus.point!==undefined && group.point!==focus.point))) continue;
      if(focus?.interpretation && group.xMeaning !== focus.interpretation) continue;
      const key=JSON.stringify([group.source,group.point,group.meaning]);
      const pair=found.get(key)??{key,source:group.source,point:group.point,xMeaning:group.xMeaning,yMeaning:group.yMeaning,a:null,b:null};
      pair[group.period]=group;found.set(key,pair);
    }
    return [...found.values()];
  });
  let chosen:{key:string;period:"a"|"b";index:number}|null=$state(null);
  function bounds(pair:Pair){
    const all=[...(pair.a?.points??[]),...(pair.b?.points??[])];
    if(!all.length)return null;
    const xs=all.map(p=>p.x),ys=all.map(p=>p.y);
    return {xmin:Math.min(...xs),xmax:Math.max(...xs),ymin:Math.min(...ys),ymax:Math.max(...ys)};
  }
  /** The signals screen for the point's own source and point, narrowly around its time. */
  function around(at:string,channel:string,period:"a"|"b",pair:Pair):string{
    const middle=Date.parse(at);
    const length=periods?Date.parse(periods[period].to)-Date.parse(periods[period].from):0;
    const url=new URL(assetTabUrl(assetId,"signals",null,null,channel),location.origin);
    const params={...windowParams(momentWindow(middle,length),{from:middle,to:middle}),
      ...focusParams({source:pair.source,point:pair.point,interpretation:(channel===x?pair.xMeaning:pair.yMeaning)??undefined})};
    for(const [key,value] of Object.entries(params))url.searchParams.set(key,value);
    return withObservation(url.href,location.href,assetId);
  }
  let sourceAbort:AbortController|null=null;
  let relationAbort:AbortController|null=null;
  const periodText=(n:"a"|"b")=>periods?asTime(periods[n].from)+" ~ "+asTime(periods[n].to):"";
  const concisePeriod=(n:"a"|"b")=>periods?spanText(Date.parse(periods[n].from),Date.parse(periods[n].to)):"";
  // A registered name already carries its unit; otherwise the unit comes with the measurements.
  const axisName=(id:string,unit:string|null)=>signalName(names,id)+(unit&&!names.get(id)?.unit?" ("+unit+")":"");
  function initialPeriods(fallback:Periods):Periods{
    const args=new URLSearchParams(location.search);
    const decode=(key:string)=>{
      const parts=args.get(key)?.split("~");
      return parts?.length===2?{from:parts[0],to:parts[1]}:null;
    };
    const a=decode("compare_a"),b=decode("compare_b");
    if(!a||!b){handedOver=null;return fallback;}
    try{validatePeriods({a,b});return {a,b};}catch{handedOver=null;return fallback;}
  }
  function remember(){
    if(!periods)return;
    const url=new URL(location.href);
    url.searchParams.delete("record_key");
    url.searchParams.set("monitor_range","window");
    url.searchParams.set("monitor_from",periods.b.from);
    url.searchParams.set("monitor_to",periods.b.to);
    url.searchParams.set("monitor_pick",periods.b.from+"~"+periods.b.to);
    url.searchParams.set("monitor_asset",assetId);
    for(const key of ["monitor_source","monitor_point","monitor_interpretation"])url.searchParams.delete(key);
    if(focus)for(const[key,value]of Object.entries(focusParams(focus)))url.searchParams.set(key,value);
    url.searchParams.set("monitor_channel",x);
    url.searchParams.set("relation_x",x);
    url.searchParams.set("relation_y",y);
    url.searchParams.set("compare_a",periods.a.from+"~"+periods.a.to);
    url.searchParams.set("compare_b",periods.b.from+"~"+periods.b.to);
    if(!handedOver)url.searchParams.delete("compare_origin");
    history.replaceState(history.state,"",url);
  }
  async function sourceList(){
    sourceAbort?.abort();relationAbort?.abort();
    const req=new AbortController();sourceAbort=req;
    listState="loading";resultState="empty";relation=null;available=null;error="";
    try{
      const src=await readSources(assetId,req.signal);
      if(req.signal.aborted)return;
      available=src;
      if(src.channels.length<2){listState="empty";return;}
      let fallback=defaultPeriods(src.from,src.to),summaryPeriods:Periods|null=null;
      if(!src.channels.includes(x)){
        // Nothing chosen: the pair and periods the asset's summary leads with.
        const found=await readSummary(assetId,req.signal);
        if(req.signal.aborted)return;
        const pair=found?relationPair(found,src.channels):null;
        const inFocus=pair&&(!focus||(focus.source===pair.focus?.source&&(focus.point===undefined||focus.point===pair.focus?.point)));
        if(pair&&inFocus){
          x=pair.x;y=pair.y;summaryNote=pair.note;summaryBand=pair.band;
          if(!focus)focus=pair.focus;
          if(pair.periods)fallback=summaryPeriods=pair.periods;
        }else x=src.channels[0];
      }
      // 넘겨받은 신호만 있으면 함께 볼 신호를 같은 규칙으로 고른다(전류면 같은 상의 유효전력·전압). 다른 상 전류는 고르지 않는다.
      const unitOf=(channel:string)=>/전류(?!고조파)/u.test(channel)?"A":null;
      if(!src.channels.includes(y)||x===y)y=relationCompanion({channel:x,unit:unitOf(x)},src.channels.filter(c=>c!==x).map(channel=>({channel,unit:unitOf(channel)})))?.channel
        ??src.channels.find(c=>c!==x)??"";
      periods=initialPeriods(fallback);
      const same=(a:{from:string;to:string},b:{from:string;to:string})=>Date.parse(a.from)===Date.parse(b.from)&&Date.parse(a.to)===Date.parse(b.to);
      fromSummary=!!summaryPeriods&&same(periods.a,summaryPeriods.a)&&same(periods.b,summaryPeriods.b);
      if(handedOver){summaryNote="";summaryBand=null;}
      listState="ready";
      remember();await compare();
    }catch(cause:unknown){
      if(req.signal.aborted)return;
      listState=cause instanceof NoHistoryError?"unavailable":"failed";
      error=cause instanceof Error?cause.message:"저장 측정 목록을 조회할 수 없습니다.";
    }
  }
  function switchChannel(which:"x"|"y",value:string){
    if(!available?.channels.includes(value))return;
    if(which==="x"){x=value;if(focus)focus={...focus,interpretation:undefined};}else y=value;
    relationAbort?.abort();relation=null;resultState="empty";summaryNote="";summaryBand=null;remember();
  }
  function editPeriod(n:"a"|"b",edge:"from"|"to",value:string){
    if(!periods)return;
        let at = "";
    try { at = selectedPeriod(value); } catch { /* An incomplete input is checked when comparing. */ }
    periods={...periods,[n]:{...periods[n],[edge]:at}};
    relationAbort?.abort();relation=null;resultState="empty";handedOver=null;fromSummary=false;summaryNote="";summaryBand=null;
  }
  async function compare(){
    relationAbort?.abort();
    const req=new AbortController();relationAbort=req;
    relation=null;chosen=null;resultState="loading";error="";
    try{
      if(!periods)throw new Error("비교 기간을 선택하세요.");
      const frozen:Periods={a:{...periods.a},b:{...periods.b}};
      validatePeriods(frozen);
      const response=await readRelation(assetId,x,y,frozen,req.signal,observationSnapshot(new URLSearchParams(location.search),assetId));
      if(req.signal.aborted)return;
      relation=response;resultState=pairs.length?"ready":"empty";
      remember();
    }catch(cause:unknown){
      if(req.signal.aborted)return;
      error=cause instanceof Error?cause.message:"저장 측정 관계를 계산할 수 없습니다.";
      resultState=cause instanceof RelationUnavailable?"unavailable":"failed";
    }
  }
  onMount(()=>{void sourceList();return()=>{sourceAbort?.abort();relationAbort?.abort();};});

  exposeAnalysis(() => {
    const pair = pairs.find((item) => item.key === chosen?.key) ?? pairs[0];
    if (resultState !== "ready" || !pair || !periods) return null;
    const xUnit = pair.a?.xUnit ?? pair.b?.xUnit ?? null, yUnit = pair.a?.yUnit ?? pair.b?.yUnit ?? null;
    const xName = signalName(names, x), yName = signalName(names, y);
    const moved = movedAtSameX(sameXRanges(pair.a, pair.b), summaryBand);
    const point = chosen ? pair[chosen.period]?.points[chosen.index] : null;
    const stats = (group: PairedGroup | null) => group ? `${group.pairCount}쌍 · 상관계수 ${group.pearson?.toFixed(2) ?? "계산 안 됨"}` : "측정 짝 없음";
    const side = (group: PairedGroup | null) => ({pearson: group?.pearson ?? null, spearman: group?.spearman ?? null, pairs: group?.pairCount ?? 0});
    // 화면 제목과 같은 문장: AI가 '이 화면의 결과'를 이 문장으로 말한다.
    const told = relation ? relationMessage(relation.x, relation.y, side(pair.a), side(pair.b), null, [], null, spanNames,
      {x: signalName(names, relation.x), y: signalName(names, relation.y)}) : null;
    return {
      ...(told ? {"결론": told.headline} : {}),
      "조회 범위": spanNames.a + " " + concisePeriod("a") + " · " + spanNames.b + " " + concisePeriod("b"),
      "비교 신호": xName + " × " + yName,
      "비교한 기록": sourceLabel(sourceNames, pair.source, pairs.map((item) => item.source)) + (pair.point ? " · " + pair.point : ""),
      [spanNames.a]: periodText("a") + " · " + stats(pair.a),
      [spanNames.b]: periodText("b") + " · " + stats(pair.b),
      "같은 범위에서 비교": moved ? sameXText(moved, {name:xName, unit:xUnit}, {name:yName, unit:yUnit}, spanNames) : "같은 범위의 중앙값 차이가 표시되지 않음",
      ...(point ? {"선택한 측정": `${asTime(point.at)} · ${axisName(x,xUnit)} ${relationValue(point.x)} · ${axisName(y,yUnit)} ${relationValue(point.y)}`} : {}),
    };
  });
</script>
{#snippet conditions(close:()=>void)}
  {#if available&&periods}
    <section class="conditions">

    <div class="controls">
      <label for="relation-x">가로축 신호
        <select id="relation-x" value={x} onchange={e=>switchChannel("x",e.currentTarget.value)}>
          {#each available.channels as id(id)}<option value={id}>{signalName(names,id)}</option>{/each}
        </select>
      </label>
      <label for="relation-y">세로축 신호
        <select id="relation-y" value={y} onchange={e=>switchChannel("y",e.currentTarget.value)}>
          {#each available.channels as id(id)}<option value={id}>{signalName(names,id)}</option>{/each}
        </select>
      </label>
    </div>
    <div class="periods">
      {#each ["a","b"] as name(name)}
        {@const n=name as "a"|"b"}
        <fieldset><legend>기간 {n.toUpperCase()} (KST)</legend>
          <label>시작 <input type="datetime-local" value={localTime(periods[n].from)}
            onchange={e=>editPeriod(n,"from",e.currentTarget.value)}/></label>
          <label>끝 <input type="datetime-local" value={localTime(periods[n].to)}
            onchange={e=>editPeriod(n,"to",e.currentTarget.value)}/></label>
        </fieldset>
      {/each}
    </div>
    <button type="button" class="ui-button ui-button-primary" onclick={()=>{close();void compare();}}>
      관계 계산하기
    </button>
    </section>
  {/if}
{/snippet}

<section class="ui-panel relation" aria-labelledby="relation-title">
  <h2 class="visually-hidden" id="relation-title">신호 관계</h2>
  {#if listState==="loading"}
    <StatusNotice message="신호 목록을 불러오고 있습니다."/>
  {:else if listState==="failed"}
    <StatusNotice kind="failure" title="신호 목록을 불러오지 못했습니다" message={error} actionLabel="다시 불러오기" onAction={()=>void sourceList()}/>
  {:else if listState==="empty"||listState==="unavailable"}
    <StatusNotice kind="uncertain" title="비교할 신호가 부족합니다"
      message="같은 출처·시각에 함께 기록된 서로 다른 신호가 두 개 이상 있어야 합니다."
      actionLabel="신호 보기" actionHref={assetTabUrl(assetId, "signals")}/>
  {:else if available&&periods}
    <div class="analysis-workspace"><header class="analysis-result-head"><div><h3>{signalName(names,x)} × {signalName(names,y)}</h3><p>{spanNames.a} {concisePeriod("a")} · {spanNames.b} {concisePeriod("b")}</p></div><AnalysisControls title="비교 대상·기간">{#snippet children(close)}{#if available && periods}

    <div class="period-summary" role="group" aria-label="현재 관계 비교 기간">
      <p><strong>{spanNames.a} · 비교 기준</strong><span>{periodText("a")}</span></p>
      <p><strong>{spanNames.b} · 살펴볼 구간</strong><span>{periodText("b")}</span></p>
    </div>
    {#if focus}<p class="context">선택한 출처 {sourceLabel(sourceNames,focus.source)}{focus.point?" · "+focus.point:""}의 기록을 보고 있습니다.</p>
      {#if resultState!=="empty" || !relation}<button type="button" class="ui-button" onclick={()=>{focus=null;remember();close();void compare();}}>다른 출처의 기록 보기</button>{/if}{/if}
    {#if handedOver}<p class="handed">{ORIGIN_TEXT[handedOver]}</p>{:else if summaryNote}<p class="handed">{summaryNote}</p>{/if}

    {@render conditions(close)}
    {/if}{/snippet}</AnalysisControls></header>
    <div class="analysis-body">
    {#if resultState==="loading"}
      <StatusNotice message="같은 시각에 기록된 측정 짝을 찾고 있습니다."/>
    {:else if resultState==="failed"}
      <StatusNotice kind="failure" title="신호 관계를 불러오지 못했습니다" message={error}
        actionLabel="같은 조건으로 다시 불러오기" onAction={()=>void compare()}/>
    {:else if resultState==="unavailable"}
      <StatusNotice kind="uncertain" title="비교할 기록이 없습니다" message={error}/>
    {:else if resultState==="empty"}
      <StatusNotice title={!relation?"선택한 조건으로 관계를 계산하세요":focus?"선택한 출처에서는 함께 기록된 신호가 없습니다":"조건에 맞는 측정 짝이 없습니다"}
        message={!relation?"신호나 기간을 바꿨습니다. 관계 계산하기를 눌러 확인하세요.":focus?"선택한 신호·기간에서 같은 시각의 측정 짝을 찾지 못했습니다. 신호·기간을 바꾸거나 다른 출처의 기록을 확인하세요.":"시각이나 출처가 다른 측정은 짝짓지 않습니다. 기간이나 신호를 바꿔 보세요."}/>
      {#if focus && relation}<button type="button" class="ui-button" onclick={()=>{focus=null;remember();void compare();}}>다른 출처의 기록 보기</button>{/if}
    {:else if relation}
      {#each pairs as pair(pair.key)}
        {@const axes=bounds(pair)}
        {@const side=(group:PairedGroup|null)=>({pearson:group?.pearson??null,spearman:group?.spearman??null,pairs:group?.pairCount??0})}
        {@const ranges=sameXRanges(pair.a,pair.b)}
        {@const common=ranges.reduce<typeof ranges[number] | null>((best, range) =>
          !best || Math.min(range.a.pairs, range.b.pairs) > Math.min(best.a.pairs, best.b.pairs) ? range : best, null)}
        {@const xUnit=pair.a?.xUnit??pair.b?.xUnit??null}
        {@const yUnit=pair.a?.yUnit??pair.b?.yUnit??null}
        {@const moved=movedAtSameX(ranges,summaryBand)}
        {@const matched=moved?.shown??common}
        {@const conditionName=signalName(names,x)==="전류평균"?"평균 전류":signalName(names,x)}
        {@const sameX=moved?sameXText(moved,{name:signalName(names,x),unit:xUnit},{name:signalName(names,y),unit:yUnit},spanNames):null}
        {@const message=relation?relationMessage(relation.x,relation.y,side(pair.a),side(pair.b),null,[],
          null,spanNames,{x:signalName(names,relation.x),y:signalName(names,relation.y)}):null}
        {@const explained=sameX&&moved?{...(message??{meaning:null,next:[]}),headline:sameX,
          certainty:"이 범위에서 비교한 측정 수는 "+spanNames.a+" "+moved.shown.a.pairs+"개 · "+spanNames.b+" "+moved.shown.b.pairs+"개입니다."}:message}
        <section class="group">
          {#if pairs.length>1}<p class="record-label">{sourceLabel(sourceNames,pair.source,pairs.map(each=>each.source))}{#if pair.point}{" · "+pair.point}{/if}</p>{/if}
          {#if explained}
            {#if message}<p class="relationship-summary">{message.headline}</p>{/if}
            {#if matched}
              {@const delta=matched.b.median-matched.a.median}
              {@const kilo=!!yUnit&&["W","var","VA","Wh"].includes(yUnit)&&Math.abs(matched.a.median)>=1000}
              {@const share=matched.a.median?Math.abs(delta/matched.a.median)*100:null}
              <div class="same-range-result">
                <div>
                  <p class="context">{#if moved}{subject(conditionName)} 비슷한 측정끼리 비교했을 때, {topic(signalName(names,y))} 약 {kilo?measure(Math.abs(delta)/1000,"k"+yUnit,3):measure(Math.abs(delta),yUnit,3)}{share!==null?"("+(share<1?share.toFixed(1):Math.round(share))+"%)":""} {delta<0?"낮아졌습니다":"높아졌습니다"}.{:else}{signalName(names,y)} · {subject(conditionName)} 비슷한 측정끼리 비교{/if}</p>
                  <p class="context">비교에 사용한 {conditionName} 범위 {measure(matched.low,null)}~{measure(matched.high,xUnit)} · 오른쪽 값은 각 기간의 중앙값</p>
                </div>
                <dl class="matched-values">
                  <div><dt>{spanNames.a} · {matched.a.pairs}개</dt><dd>{measure(matched.a.median,yUnit,4)}</dd></div>
                  <div><dt>{spanNames.b} · {matched.b.pairs}개</dt><dd>{measure(matched.b.median,yUnit,4)}</dd></div>
                </dl>
              </div>
            {/if}
          {:else}<StatusNotice kind="uncertain" title="관계를 해석할 측정값이 부족합니다"
            message="값의 변동이나 같은 시각의 측정 짝이 부족해 계산할 수 없습니다." />{/if}
          {#if axes}<RelationPlot bounds={axes}
            groups={[pair.a,pair.b].filter((group):group is PairedGroup=>group!==null).map(group=>({period:group.period,label:spanNames[group.period],points:group.points.map(point=>({x:point.x,y:point.y,at:Date.parse(point.at),label:asTime(point.at)}))}))}
            xLabel={axisName(x,xUnit)} yLabel={axisName(y,yUnit)} timeScale={{kind:"clock"}} band={matched}
            picked={chosen?.key===pair.key?{period:chosen.period,index:chosen.index}:null} onPick={(period,index)=>chosen={key:pair.key,period,index}}/>{/if}
          {#if chosen?.key===pair.key}
            {@const point=pair[chosen.period]?.points[chosen.index]}
            {@const shown=pair[chosen.period]}
            {#if point}
              <div class="chosen" aria-live="polite">
                <p><strong>선택한 점 · {spanNames[chosen.period]} · {asTime(point.at)}</strong></p>
                <p>{signalName(names,x)} {relationValue(point.x)}{shown?.xUnit?" "+shown.xUnit:""} · {signalName(names,y)} {relationValue(point.y)}{shown?.yUnit?" "+shown.yUnit:""}</p>
                <p class="links"><a href={around(point.at,x,chosen.period,pair)}>{signalName(names,x)} 신호에서 이 시각 보기 →</a>
                  <a href={around(point.at,y,chosen.period,pair)}>{signalName(names,y)} 신호에서 이 시각 보기 →</a></p>
              </div>
            {/if}
          {/if}
          <details class="coefficients"><summary>상관계수와 비교 해석</summary>
            {#each [pair.a,pair.b] as group,i(i)}{#if group}<dl><div><dt>{spanNames[group.period]}</dt><dd>{group.pairCount.toLocaleString("ko-KR")}개 측정</dd></div>
              <div><dt>상관계수</dt><dd>{group.pearson===null?"계산 안 됨":group.pearson.toFixed(2)}</dd></div></dl>
              {#if group.sampled}<p class="context">그래프에는 {spanNames[group.period]}의 측정 일부를 표시합니다.</p>{/if}{/if}{/each}
            {#if explained}<AnalysisMessage message={explained} showHeadline={false}
              boundary="두 값이 함께 변했다는 사실만으로 원인을 정하지 않습니다." />{/if}
          </details>
          {#if ranges.length}
            {@const unit=(value:string,of:string|null)=>value+(of?" "+of:"")}
            <details class="same-x">
              <summary>같은 {signalName(names,x)}에서 {signalName(names,y)} 비교</summary>
              <p class="context">{sameX}</p>
              <div class="table-scroll"><table>
                <caption>두 기간이 함께 지난 {signalName(names,x)} 범위를 같은 폭으로 나눠, 양쪽에 짝이 20개 이상인 범위만 견줍니다. 모든 짝으로 계산합니다.</caption>
                <thead><tr><th scope="col">{signalName(names,x)} 범위</th><th scope="col">{spanNames.a} 중앙값 (가운데 절반)</th><th scope="col">{spanNames.b} 중앙값</th><th scope="col">짝 수</th></tr></thead>
                <tbody>{#each ranges as range (range.a.bin)}
                  <tr class:moved={range.b.median<range.a.q1||range.b.median>range.a.q3}>
                    <td>{unit(relationRange(range.low,range.high),xUnit)}</td>
                    <td>{unit(relationValue(range.a.median),yUnit)} ({relationRange(range.a.q1,range.a.q3)})</td>
                    <td>{unit(relationValue(range.b.median),yUnit)}{range.b.median<range.a.q1||range.b.median>range.a.q3?" · "+spanNames.a+" 값의 가운데 절반 밖":""}</td>
                    <td>{range.a.pairs.toLocaleString("ko-KR")} · {range.b.pairs.toLocaleString("ko-KR")}</td>
                  </tr>
                {/each}</tbody>
              </table></div>
            </details>
          {/if}
          {#each [pair.a,pair.b] as group,i(i)}
            {#if group}
              <details>
                <summary>{spanNames[group.period]} 측정값 표 ({group.points.length}개)</summary>
                <div class="table-scroll"><table>
                  <caption>각 행은 같은 출처·측정 위치·시각에 저장된 실제 측정 짝입니다</caption>
                  <thead><tr><th scope="col">시각 (KST)</th><th scope="col">{signalName(names,x)}</th><th scope="col">{signalName(names,y)}</th></tr></thead>
                  <tbody>{#each group.points.slice(0,100) as item,i (i)}
                    <tr><td>{asTime(item.at)}</td><td>{relationValue(item.x)}</td><td>{relationValue(item.y)}</td></tr>
                  {/each}</tbody>
                </table></div>
                {#if group.points.length>100}<p class="context">표에 최대 100개 짝만 표시합니다.</p>{/if}
              </details>
            {/if}
          {/each}
        </section>
      {/each}
    {/if}
    </div></div>

  {/if}
</section>
<style>
  .period-summary{font-size:var(--font-small)}.period-summary p{margin:0}.period-summary span{display:block}
  .record-label{font-size:var(--font-small);color:var(--color-ink-muted);margin:0 0 var(--space-2)}
  .conditions{margin-block:var(--space-3);padding:var(--space-3);border:1px solid var(--color-border);border-radius:var(--radius-control)}
  .coefficients summary{cursor:pointer;font-weight:650;overflow-wrap:anywhere}
  .period-summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:var(--space-3);margin-block:var(--space-3)}
  .period-summary p{display:grid;gap:var(--space-1);margin:0;overflow-wrap:anywhere}.period-summary span{color:var(--color-ink-muted);font-size:var(--font-small)}
  .relation{min-width:0}.context{color:var(--color-ink-muted);overflow-wrap:anywhere}
  .controls,.periods{display:grid;gap:var(--space-3);grid-template-columns:repeat(auto-fit,minmax(175px,1fr));margin-block:var(--space-4)}
  label{display:grid;gap:var(--space-2);font-weight:650}
  select,input{min-width:0;width:100%;padding:0 var(--space-3);color:var(--color-ink);background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius-control)}
  fieldset{min-width:0;display:grid;gap:var(--space-2);border:1px solid var(--color-border);border-radius:var(--radius-panel)}
  .group{min-width:0}.group+.group{border-top:1px solid var(--color-border);margin-top:24px;padding-top:20px}
  dl{display:flex;flex-wrap:wrap;gap:var(--space-4)}dt{color:var(--color-ink-muted);font-size:var(--font-small)}dd{margin:0;font-weight:700}
  .table-scroll{overflow-x:auto}table{width:100%;border-collapse:collapse}th,td{text-align:left;border-bottom:1px solid var(--color-border);padding:var(--space-2)}
  caption{text-align:left;color:var(--color-ink-muted);font-size:var(--font-small)}
  .relationship-summary{font-size:var(--font-section);font-weight:700;margin:0 0 4px;line-height:1.35;text-wrap:pretty}
  .same-range-result{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:var(--space-2) var(--space-6);margin-bottom:var(--space-3)}
  .same-range-result .context{margin:0;font-size:var(--font-small)}
  .matched-values{margin:0;gap:var(--space-4);font-variant-numeric:tabular-nums}
  .matched-values>div+div{border-inline-start:1px solid var(--color-border);padding-inline-start:var(--space-4)}
  .matched-values dd{font-size:var(--font-section);line-height:1.3}
  .chosen{margin-top:var(--space-3);padding:var(--space-3) var(--space-4);border:1px solid var(--color-border);
    border-left:4px solid var(--color-focus);border-radius:var(--radius-control);display:grid;gap:var(--space-1)}
  .chosen p{margin:0;overflow-wrap:anywhere}.links{display:flex;flex-wrap:wrap;gap:var(--space-2) var(--space-4)}
  .same-x{margin-top:var(--space-3)}.same-x summary{cursor:pointer;font-weight:650}tr.moved td{font-weight:650}
  .handed{margin:var(--space-4) 0 0;padding:var(--space-3);border-left:4px solid var(--color-focus);background:var(--color-surface-selected);overflow-wrap:anywhere}
</style>
