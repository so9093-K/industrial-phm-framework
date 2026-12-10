<script lang="ts">
  import {untrack} from "svelte";
  import {clockText, dayText, yearText} from "../date-format";
  import {ongoing, pointInBucket, visibleSeries, SERIES_COLORS, type FleetChange, type FleetGroup, type FleetRead, type FleetSeries} from "../fleet-observation";
  import {measure} from "../chart-axis";
  import {lastJump, quantityName, rise, subject, vibrationDirection} from "../change-story";
  import {flowLabel} from "../monitor";
  import {changeRange, shareText, type ChangeActivity, type MonitorChatPoint} from "../monitor-activity";
  import {legendName, levelColors, nameplateText, ratedLine, sharesAt, sharesText} from "../record-findings";
  import {acquisitionAt,cadenceDuration} from "../time-axis";
  import {episodes} from "../asset-timeline";
  import AssetName from "./AssetName.svelte";
  import TrendChart from "./TrendChart.svelte";
  import OperationLane from "./OperationLane.svelte";
  import type {Urgency} from "../monitor-urgency";
  import type {CriterionReach} from "../criterion-reach";
  import {reviewLine} from "../vibration-findings";

  let {name, flow, role = null, read, group, found = [], href, activity, selected, replaying, until, analyzed, readingChanges = false, compared, analysisFailed, lo, hi, height, playing, otherChanges = [], urgency = null, reach = null, onQuestion, onPoint, onPause}: {
    name: string; flow: string; read: FleetRead; group: FleetGroup; href: string; activity: ChangeActivity | null; selected: boolean;
    /** 이 그래프의 신호에서 찾은 변화 전부(재생 중이면 그 위치까지 판정한 것). 대표 변화 밖의 시기도 그래프에 옅게 표시한다. */
    found?: FleetChange[];
    /** 설비가 하는 일(한 줄): '압축공기 공급', '회전축 지지'. 모르면 null. */
    role?: string | null;
    /** 재생 중이면 위치(시각 또는 측정 번호, 기록 시작 전이면 null)와 그 위치까지 판정한 변화. */
    replaying: boolean; until: number | null; analyzed: number | null; readingChanges?: boolean; compared: boolean; analysisFailed: boolean;
    lo: number; hi: number; height: number; playing: boolean;
    otherChanges?: {label: string; href: string}[];
    /** 목록과 같은 판단 줄(교체 권장·기준까지 남은 때). 기준에 다가갈 때만 받는다. */
    urgency?: Urgency | null;
    /** 지금 속도로 기준(정격 전류·교체 검토 기준)에 닿는 때: 요약 화면처럼 기록 끝에서 기준선까지 점선으로 잇는다. */
    reach?: CriterionReach | null;
    onQuestion: (activity: ChangeActivity, point: MonitorChatPoint | null) => void;
    onPoint: (point: MonitorChatPoint | null) => void;
    onPause: () => void} = $props();
  let picked = $state<number | null>(null);
  let hovered = $state<number | null>(null);
  const cursor = $derived(hovered ?? picked);
  $effect(() => {
    if (playing) hovered = null;
    if (picked !== null && (playing || picked < lo || picked > hi)) untrack(() => pick(null));
  });
  const series = $derived(!replaying ? group.series : until === null ? group.series.map(row => ({...row, points: []})) : visibleSeries(group, until));
  const lead = $derived(activity?.change ?? null);
  const judged = $derived(activity?.question?.savedJudgment ?? null);
  // 대표 변화 밖의 다른 시기(같은 그래프의 신호): 그래프에 옅게 칠해 이 기록에서 변화가 몇 번 있었는지 보인다.
  const keys = $derived(new Set(group.series.map(row => row.key)));
  const elsewhere = $derived(found.filter(change => change.kind !== "operation" && keys.has(change.key) && change.from <= (until ?? Infinity)
    && !(lead && (lead.period && change.period ? change.period.from === lead.period.from : change.from <= lead.to && change.to >= lead.from))));
  // 시기마다 이 그래프 신호의 변화가 걸친 구간 하나(시기 전체가 아니라 그려진 신호가 달라진 때).
  const otherPeriods = $derived(episodes(elsewhere, change => change.period ?? change)
    .map(period => ({from: Math.min(...period.members.map(change => change.from)), to: Math.max(...period.members.map(change => change.to))})));
  const rms = $derived(group.axis === "acquisition" && group.series.every(row => row.channel.endsWith(".rms") && vibrationDirection(row.label)));
  const phases = $derived(group.axis === "time" && group.series.every(row => /^[RST]상\s*전압$/u.test(row.channel)));
  // 측정 설명은 펼쳐 볼 때만 보인다. 그래프 제목 곁에 풀어 쓴 설명을 두지 않는다.
  const guide = $derived(rms ? "RMS는 한 번의 측정에서 흔들림의 크기를 하나의 값으로 나타내는 계산 방법입니다."
    + (group.unit === "g" ? " 단위 g는 중력가속도입니다." : "")
    : phases ? "그래프의 R·S·T는 전원의 세 상을 구분하는 이름입니다. 선을 나란히 보면 세 전압이 함께 움직였는지 확인할 수 있습니다."
    : null);
  const plotName = $derived(rms ? "베어링 진동" : phases && group.series.length > 1
    ? new Set(group.series.map(row => row.channel[0])).size === 3 ? "3상 전압" : "상별 전압"
    : group.label);
  const changeName = $derived(lead ? lead.label : null);
  const changedPhase = $derived(phases ? /^([RST])상\s*전압$/u.exec(changeName ?? "")?.[1] : undefined);
  const plotGroup = $derived({...group, label: plotName});
  // 재생 중 세로축은 기록 전체 범위로 고정한다. 그린 값만으로 잡으면 재생 초반의 작은 흔들림(0.57 → 0.76 g)이
  // 급상승처럼 보여 '변화 없음'이라는 카드 글과 어긋났다.
  function valueRange(rows: FleetSeries[]): {low: number; high: number} | null {
    let low = Infinity, high = -Infinity;
    for (const row of rows) for (const point of row.points) { low = Math.min(low, point.value); high = Math.max(high, point.value); }
    return low <= high ? {low, high} : null;
  }
  const frame = $derived(replaying ? valueRange(group.series) : null);
  const plotSeries = $derived(series.map(row => {
    const direction = rms ? vibrationDirection(row.label) : null;
    return {...row, label: direction ? direction + " 진동" : row.label};
  }));
  // 변화 구간이 기록 끝(재생 중이면 판정한 위치)에 닿는지에 따라 강조를 조절한다.
  const judgedUntil = $derived(replaying ? analyzed ?? until ?? group.record.to : group.record.to);
  const continuing = $derived(lead ? ongoing(group, [lead], judgedUntil) : false);
  const findingSubject = $derived(lead?.kind === "operation" ? "부하" : rms ? "진동" : lead ? quantityName(changeName ?? lead.label) : null);
  // 재생 중 판정은 화면 위치보다 늦게 도착한다. 따라오기 전에는 '없음'이라고 하지 않는다.
  const lagging = $derived(replaying && analyzed !== null && until !== null
    && analyzed < until - (group.axis === "time" ? (group.bucketMs ?? 60_000) * 1.5 : 1));
  // Use the synchronized server observation that selected the representative axis.
  const now = $derived(lead?.current ?? null);
  // 부하 변화의 값은 정지와 여러 운전 단계를 섞은 평균이라 기준선으로 긋지 않는다.
  const shownBefore = $derived(lead?.kind === "operation" ? null : now?.reference ?? lead?.before ?? null);
  // 정격 전류: 그래프에 선으로 긋고, 값이 변한 전류는 마지막 값이 정격의 몇 %인지 적는다.
  const rated = $derived(ratedLine(read.nameplate, group.unit, series.flatMap(row => row.points.map(point => point.value)))
    ?? reviewLine(lead?.reviewLimit, group.unit, series.flatMap(row => row.points.map(point => point.value))));
  // 닿는 때가 보이는 기간의 절반 안이면 그때까지 가로축을 늘려 그린다(요약 화면과 같은 규칙). 재생 중에는 그리지 않는다.
  const reachShown = $derived(reach && !replaying && reach.at > hi && reach.at - hi <= (hi - lo) / 2 ? reach : null);
  const shownHi = $derived(reachShown ? reachShown.at + (reachShown.at - lo) * 0.03 : hi);
  const ratedNote = $derived.by(() => {
    const plate = read.nameplate, last = lead && lead.kind !== "operation" ? series.find(row => row.key === lead.key)?.points.at(-1) : undefined;
    // 정격과의 거리는 전류가 오를 때의 일이다. 줄어든 변화에 붙이면 평소로 돌아온 마지막 값을 정격과 견주게 된다.
    if (!plate?.ratedCurrentA || group.unit !== "A" || !last || !lead?.up) return null;
    // 정격 도달 판단이 있으면 배지와 같은 서버의 마지막 값·비율을 쓴다(그래프 구간 평균은 화면마다 폭이 달라
    // 공기압축기 5650이 한 카드에서 '정격의 86%'와 '83%'를 함께 보였다).
    const judged = reach?.kind === "rated" ? reach : null;
    return "마지막 값 " + measure(judged?.lastValue ?? last.value, "A", 3) + " · 정격 전류 약 " + plate.ratedCurrentA + " A의 "
      + (judged?.share ?? Math.round(100 * last.value / plate.ratedCurrentA)) + "%";
  });
  const shownAfter = $derived(now?.value ?? lead?.after ?? null);
  const vibrationChange = $derived.by(() => {
    if (!rms || !lead || lead.kind === "operation") return null;
    const direction = vibrationDirection(lead.label);
    if (!direction) return null;
    const points = series.find(row => row.key === lead.key)?.points ?? [];
    const at = points.findIndex(point => point.x === lead.to);
    const end = points[at], prior = points[at - 1];
    // A sampled trend may skip measurements. Describe a jump only between adjacent measured points.
    const jump = now && end?.value === now.value && prior?.x === end.x - 1
      ? lastJump([{at: prior.x, value: prior.value}, {at: end.x, value: end.value}], lead.up ? "up" : "down") : null;
    const held = jump && now && lead.to - lead.from > 1 && (lead.up ? jump.before > now.reference : jump.before < now.reference);
    return {headline: subject(plotName) + (lead.up ? " 커졌습니다." : " 작아졌습니다."),
      direction, jump, held};
  });
  const lastFocus = $derived(series.find(row => row.key === group.focus)?.points.at(-1));
  const quietStatus = $derived(analysisFailed ? "변화를 확인하지 못했습니다."
    : readingChanges || (replaying && until !== null && (analyzed === null || lagging)) ? "변화를 살펴보는 중입니다."
    : !lastFocus ? read.live ? "최근 측정이 없습니다." : "이 시점까지 볼 수 있는 측정이 없습니다."
    : compared ? "확인한 신호에서 큰 변화가 발견되지 않았습니다."
    : "변화를 확인하려면 비교할 측정이 더 필요합니다.");
  const readAt = $derived(cursor ?? lastFocus?.x ?? null);
  const stamp = $derived(cursor === null && lastFocus && group.axis === "time"
    ? Math.min(until ?? group.record.to, lastFocus.x + (group.bucketMs ?? 0)) : readAt);

  const short = (at: number) => group.axis === "time" ? clockText(at)
    : acquisitionAt(Math.floor(at), group.periodSeconds);
  // 부하 신호(전류): 전압 그래프 바로 아래 같은 시간축에. 모니터링 중이면 같은 시점까지만 그린다.
  // 부하를 알면 전류 평균선 대신 부하 띠를 그린다. 두 수준을 오가는 칸의 평균은 실제로 돌지 않은 값이다.
  const companion = $derived(read.companion);
  const loadFrame = $derived(replaying && companion ? valueRange(companion.series) : null);
  const operation = $derived(read.operation ?? null);
  const operated = $derived(lead?.kind === "operation" ? lead : lead?.during ?? null);
  // 띠 위에 표시하는 운전 방식 변화: 기록 전체를 볼 때는 모두, 재생 중에는 지금 카드의 것만.
  const operationMarks = $derived(replaying ? (operated ? [operated] : [])
    : read.changes.filter(change => change.kind === "operation"));
  const readShares = $derived(operation && readAt !== null ? sharesAt(operation, readAt) : null);
  const load = $derived(!companion ? [] : !replaying ? companion.series : until === null ? companion.series.map(row => ({...row, points: []})) : visibleSeries(companion, until));
  const compact = $derived(lead && !continuing && !replaying && !read.live);
  const plotHeight = $derived(compact ? Math.min(height, 220) : height);
  const mainHeight = $derived(companion ? Math.round(plotHeight * .68) : plotHeight);
  const loadHeight = $derived(companion ? Math.max(42, plotHeight - mainHeight - 20) : 0);
  const loadPoint = $derived(readAt !== null && load[0] ? pointInBucket(load[0].points, readAt, companion?.bucketMs ?? null) : null);
  const distinctLines = $derived(group.axis === "time" && series.length === 3);
  // 부하 띠: 운전 단계가 하나뿐이고 바뀐 날도 평소 멈추는 때도 없으면 띠가 말할 것이 없다(머리의 '부하'로 충분).
  const showLane = $derived(!!operation && (operation.levels.length > 1 || operationMarks.length > 0 || !!operation.usualStops));
  // 기록 끝까지 이어지는 변화는 시작만 말한다. 끝은 그래프의 오른쪽 끝이다.
  const rangeText = $derived(!lead ? "" : continuing && group.axis === "time"
    ? lead.kind === "operation" ? dayText(lead.from, true) + "부터 · " + Math.round((lead.to - lead.from) / 86_400_000) + "일"
      : clockText(lead.from) + "부터"
    : changeRange(lead, group.axis, group.periodSeconds));
  const onsetLink = $derived.by(() => {
    if (!lead || !activity || lead.from < lo || lead.from > hi || !series.some(row => row.points.length)) return undefined;
    // 시작 표시는 언제부터인지 말한다: 진동은 경과 시간, 전력은 날짜('1월 29일부터').
    const text = vibrationChange ? acquisitionAt(lead.from, group.periodSeconds) + "부터"
      : group.axis === "time" ? dayText(lead.from) + "부터" : undefined;
    return {href: activity.href, label: text ? `${text} 변화 조사 · ${name}` : name + " 특이사항 상세",
      title: short(lead.from) + "부터의 특이사항", text, onOpen: onPause};
  });
  function chatPoint(at: number | null): MonitorChatPoint | null {
    if (at === null) return null;
    const label = group.axis === "time" ? clockText(at) : acquisitionAt(Math.floor(at), group.periodSeconds);
    return {point: {at, axis: group.axis, label}, clear: () => { if (picked === at) picked = null; }};
  }
  function pick(at: number | null) {
    picked = at;
    hovered = null;
    if (selected) onPoint(chatPoint(at));
    if (at !== null) onPause();
  }
</script>

<li class="row" class:selected class:compact>
  <div class="card-main">
    <div class="summary">
      <header class="equipment-head">
        <div class="title"><a class="name" href={activity?.href ?? href} onclick={onPause}><AssetName label={name}/></a>
          {#if role || read.live}<span class="kind">{[role, read.live ? flowLabel(flow) : null].filter(Boolean).join(" · ")}</span>{/if}</div>
        {#if read.nameplate}<span class="kind">{nameplateText(read.nameplate)}</span>{/if}
      </header>
      {#if lead}
        <section class="finding" class:ended={!continuing} aria-label="이 그래프의 특이사항">
          <div class="change-copy">
            <!-- 첫 줄은 판단 표시와 현상 문장, 둘째 줄은 수치와 근거. 판단 표시가 늦게 붙어도 카드 높이가 그대로다. -->
            <div class="change-line">
              {#if urgency}<span class="urgency" class:replace={urgency.tone === "replace"}>{urgency.text}</span>{/if}
              {#if vibrationChange}
                <span class="change-head"><strong>{vibrationChange.headline}</strong></span>
              {:else}
                <!-- 끝난 변화는 끝났다고 말한다: 지금도 이어지는 일처럼 읽히지 않게(1306: 9월 27일~10월 7일 부하 감소, 10월 8일부터 원래 운전). -->
                <span class="change-head"><strong>{continuing ? (lead.kind === "operation" ? (lead.up ? "부하가 늘었습니다." : "부하가 줄었습니다.") : subject(quantityName(changeName ?? lead.label)) + " " + rise(changeName ?? lead.label, lead.up) + ".")
                  : (lead.kind === "operation" ? (lead.up ? "부하가 늘었다가, " : "부하가 줄었다가, ") + dayText(lead.to) + "부터 원래 운전으로 돌아왔습니다."
                    : subject(quantityName(changeName ?? lead.label)) + " " + rise(changeName ?? lead.label, lead.up).replace(/습니다$/u, "다가") + ", " + clockText(lead.to) + "부터 원래 수준으로 돌아왔습니다.")}</strong></span>
              {/if}
            </div>
            <div class="change-facts">
              {#if vibrationChange}
                {#if vibrationChange.jump}
                  <span>{vibrationChange.direction} 진동이 {cadenceDuration(group.periodSeconds) ?? (replaying ? "이 시점에" : "마지막 측정에서")} <b>{measure(vibrationChange.jump.before, group.unit)}에서 {measure(vibrationChange.jump.value, group.unit)}까지</b> 크게 {lead.up ? "늘었습니다." : "줄었습니다."}</span>
                {:else if now}
                  <span>{vibrationChange.direction} 진동은 {replaying ? "이 시점에" : "마지막 측정에서"} <b>{measure(now.value, group.unit)}</b>였습니다. 비교 기간 값은 {measure(now.reference, group.unit)}입니다.</span>
                {:else if shownBefore !== null && shownAfter !== null}
                  <span>{vibrationChange.direction} 진동은 <b>{measure(shownBefore, group.unit)} → {measure(shownAfter, group.unit)}</b>로 달라졌습니다.</span>
                {/if}
              {:else}
                <span class="change-values">
                  {#if lead.kind === "operation"}
                    {#if lead.shares?.[0]}<b>{shareText(lead.shares[0])}</b>{/if}
                  {:else if shownBefore !== null && shownAfter !== null}
                    <b>{measure(shownBefore, group.unit, 3)} → {measure(shownAfter, group.unit, 3)}</b>
                  {/if}
                  <small>
                    {changedPhase ? "세 상 중 " + changedPhase + "상에서 잰 전압 · " : lead.kind !== "operation" ? (changeName ?? lead.label) + " · " : ""}{rangeText}
                  </small>
                </span>
                {#if ratedNote}<small class="change-note">{ratedNote}</small>
                {:else if now}<small class="change-note">마지막 값은 비교 기간 값의 약 {now.ratioLabel}입니다.</small>{/if}
              {/if}
              {#if lead.kind === "operation" && lead.shares?.[1]}<small class="change-values">{shareText(lead.shares[1])}</small>
              {:else if lead.during?.shares?.[0]}<small class="change-values">같은 시기 {shareText(lead.during.shares[0])}</small>{/if}
              <!-- 남긴 판단은 돌아왔을 때 이 카드에서 바로 보인다. 다시 열지 않아도 어디까지 봤는지 안다. -->
              {#if judged}<small class="judged">판단 · <b>{judged.label}</b> · {dayText(judged.at)}</small>{/if}
            </div>
          </div>
          <div class="finding-actions">
            <a class="ui-button ui-button-primary investigate" href={activity?.href ?? href} onclick={onPause}
              aria-label={name + " " + findingSubject + " 변화 조사"}>
              {findingSubject} 변화 조사 →
            </a>
            {#if activity?.question}
              <button type="button" class="ui-button ai" onclick={() => onQuestion(activity!, chatPoint(picked))}>
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z"/></svg>AI에게 질문</button>
            {/if}
          </div>
        </section>
      {/if}
      {#if analysisFailed || !lead}<footer class="row-footer">
        <span role="status">{quietStatus}</span>
        {#if !lead && lastFocus}<a class="secondary-action" {href} onclick={onPause}>측정값 보기 →</a>{/if}
      </footer>{/if}
    </div>
    <div class="plot-area">
      <div class="plot-title">
        <h2>{plotName}{group.unit ? " · " + group.unit : ""}</h2>

        {#if guide}<details class="measurement-guide"><summary aria-label={plotName + " 측정 설명"}>측정 설명</summary>
          <p>{guide}</p></details>{/if}
        <div class="reading">
          {#if stamp !== null}
            <span>{group.axis === "time" ? (cursor === null ? "마지막 값" : "선택 시점")
              : (cursor === null ? "마지막 측정" : "선택 측정")}</span>
            <span class="stamp">{!read.live && group.axis === "time" && cursor === null ? yearText(stamp) + " " : ""}{short(stamp)}</span>
          {:else}<span>표시할 측정 없음</span>{/if}
          {#if picked !== null}<button type="button" class="clear-pick" onclick={() => pick(null)}>선택 해제</button>{/if}
        </div>
        {#if (lead && shownBefore !== null) || otherPeriods.length}<span class="reference-key">
          {#if lead && shownBefore !== null}<span><i></i>비교 기간 값</span>{/if}
          {#if otherPeriods.length}<span><i class="other-key"></i>다른 특이사항</span>{/if}</span>{/if}
      </div>
      <div class="chart-readings">
        <dl class="values">
          {#each series as row,index(row.key)}
            {@const point=readAt===null?null:pointInBucket(row.points,readAt,group.bucketMs)}
            <div><dt><i aria-hidden="true" style:--series={SERIES_COLORS[index%SERIES_COLORS.length]}
              class:dashed={distinctLines && index === 1} class:dotted={distinctLines && index === 2}></i>{rms ? vibrationDirection(row.label) ?? plotName : series.length > 1 ? row.short : plotName}</dt>
              <dd title={point?"":"해당 구간에 측정값 없음"}>{point?measure(point.value,group.unit,group.unit==="V"?4:3):"—"}</dd></div>
          {/each}
          {#if operation}<div class="load"><dt>부하</dt><dd title={readShares?"":"해당 구간에 측정값 없음"}>{readShares?sharesText(operation,readShares):"—"}</dd></div>
          {:else if companion}<div class="load"><dt><i aria-hidden="true" style:--series="var(--color-ink-muted)"></i>{companion.label}</dt><dd title={loadPoint?"":"해당 구간에 측정값 없음"}>{loadPoint?measure(loadPoint.value,companion.unit,3):"—"}</dd></div>{/if}
        </dl>
      </div>
      <!-- 그래프에 카드와 같은 특이사항 구간을 표시한다. -->
      <TrendChart weekends limit={rated} ahead={reachShown ? {from: {x: reachShown.last, value: reachShown.lastValue}, to: {x: reachShown.at, value: reachShown.value}, label: reachShown.place + " 도달"} : null}
        group={plotGroup} series={plotSeries} {lo} hi={shownHi} changes={lead ? [lead] : []} others={otherPeriods} selectedRange={selected} reference={shownBefore} {frame} live={replaying && playing}
        height={mainHeight} axis={!companion && !showLane} guide={cursor} guideSamples {distinctLines} {onsetLink} endLabel
        formatValue={short} onHover={at => hovered = at} bind:picked={() => picked, pick}/>
      {#if operation && showLane}
        <p class="load-label lane-label"><span>부하(전류)</span>
          {#each levelColors(operation.levels.length) as color, band (band)}{#if band > 0 || operation.timeline.some(row => row.counts[0] > 0)}<span><i style:background={color}></i>{legendName(operation, band)}</span>{/if}{/each}
          {#if operationMarks.length}<span><i class="mark-key"></i>부하가 비교 기간과 다른 날</span>{/if}</p>
        <OperationLane {operation} {lo} hi={shownHi} until={replaying ? until : null} height={Math.max(28, loadHeight - 14)} guide={cursor} {picked}
          marks={operationMarks} onHover={at => hovered = at} onPick={pick}/>
      {:else if companion}
        <p class="load-label">{companion.label}</p>
        <TrendChart weekends group={companion} series={load} {lo} hi={shownHi} frame={loadFrame} changes={lead ? [{...lead, key: "load:" + lead.key}] : []}
          height={loadHeight} colors={["var(--color-ink-muted)"]} selectedRange={selected} endLabel guide={cursor} guideSamples live={replaying && playing}
          formatValue={short} onHover={at => hovered = at} bind:picked={() => picked, pick}/>
      {/if}
    </div>
  </div>
  {#if otherChanges.length}
    <nav class="other-changes" aria-label="이 설비의 다른 변화">
      <span>다른 변화</span>
      {#each otherChanges as item (item.href)}
        <a href={item.href} onclick={onPause}>{item.label} <span aria-hidden="true">→</span></a>
      {/each}
    </nav>
  {/if}
</li>

<style>
  .urgency{display:inline-block;width:fit-content;margin-bottom:2px;padding:1px 8px;border-radius:999px;background:var(--color-surface);border:1px solid var(--color-failure-ink);color:var(--color-failure-ink);font-size:var(--font-small);font-weight:700}
  .urgency.replace{background:var(--color-failure-ink);color:#fff}
  .row {
    display:grid; gap:12px; min-width:0; list-style:none; padding:14px 20px;
    background:var(--color-surface); border:1px solid var(--color-border); border-radius:10px;
  }
  .row.compact {padding-block:12px}
  .row.selected { border-color:var(--color-action); }
  .card-main,.summary { display:grid; gap:10px; min-width:0; align-content:start; }
  .equipment-head,.title { display:flex; flex-wrap:wrap; align-items:baseline; gap:3px 10px; min-width:0; }
  .name { font-size:1rem; font-weight:700; color:var(--color-ink); text-decoration:none; }
  .name:hover { text-decoration:underline; }
  .kind,.reading { font-size:var(--font-label); color:var(--color-ink-muted); }
  .reading { display:flex; flex-wrap:wrap; gap:4px 8px; align-items:center; }
  .reading .stamp { color:var(--color-ink); font-weight:600; font-variant-numeric:tabular-nums; }
  .clear-pick,.secondary-action {
    font:inherit; font-size:var(--font-label); color:var(--color-action); border:0; background:none;
    padding:0; cursor:pointer; text-decoration:none;
  }
  .clear-pick:hover,.secondary-action:hover { text-decoration:underline; }
  .values { display:flex; flex-wrap:wrap; gap:4px 14px; margin:0; }
  .values > div,.values dt { display:flex; align-items:baseline; gap:5px; }
  .values dt { font-size:var(--font-label); color:var(--color-ink-muted); }
  .values dt i { align-self:center; width:14px; border-top:2px solid var(--series); }
  .values dt i.dashed { border-top-style:dashed; }
  .values dt i.dotted { border-top-style:dotted; }
  .values dd { margin:0; font-size:var(--font-small); font-weight:650; font-variant-numeric:tabular-nums; }
  .chart-readings { margin:0 0 8px 52px; }
  .chart-readings .values { gap:2px 12px; }
  .finding {
    display:flex; align-items:center; flex-wrap:wrap; gap:8px 16px;
    padding:8px 12px; border-left:3px solid var(--color-change-mark);
    background:var(--color-uncertain-surface); border-radius:0 6px 6px 0;
  }
  .finding.ended { border-left-color:var(--color-border); background:var(--color-surface-selected); }
  .change-copy { display:grid; gap:2px; flex:1 1 430px; min-width:0; font-size:var(--font-small); }
  .change-line, .change-facts { display:flex; flex-wrap:wrap; align-items:baseline; gap:2px 12px; min-width:0; }
  .change-line { align-items:center; }
  .change-note { color:var(--color-ink-muted); font-size:var(--font-label); }
  .change-values { display:flex; align-items:baseline; flex-wrap:wrap; gap:2px 10px; }
  .change-values b { font-variant-numeric:tabular-nums; font-size:1rem; }
  /* 사실을 담은 글씨는 13px 아래로 내리지 않는다(한글은 11~12px에서 읽기 힘들다). */
  .change-values small { color:var(--color-ink-muted); font-size:var(--font-label); }
  /* 카드에서 가장 큰 글은 현상 문장이다(설비 이름·숫자보다 크게). 숫자, 근거, 메타 정보 순으로 작아진다. */
  .change-head { display:flex; align-items:baseline; justify-content:space-between; gap:8px; }
  .change-head strong { font-size:var(--font-section); line-height:1.35; }
  .judged { margin-top:4px; color:var(--color-ink-muted); font-size:var(--font-label); }
  .judged b { color:var(--color-ink); font-weight:650; }
  .finding-actions { margin-inline-start:auto; display:flex; align-items:center; flex-wrap:wrap; gap:6px; }
  .finding-actions .ui-button { font-weight:650; white-space:nowrap; }
  .ai { color:var(--color-action); }
  .ai svg { width:14px; height:14px; fill:none; stroke:currentColor; stroke-width:1.5; stroke-linejoin:round; }
  .plot-area { min-width:0; }
  .plot-area :global(.plotted) { grid-template-columns:44px minmax(0,1fr); }
  .plot-title { position:relative; display:flex; flex-wrap:wrap; align-items:baseline; gap:2px 12px; margin:0 0 5px; }
  .plot-title h2 { margin:0; font-size:var(--font-small); }
  .measurement-guide { font-size:var(--font-label); color:var(--color-action); }
  .measurement-guide summary { cursor:pointer; }
  .measurement-guide p { position:absolute; z-index:2; inset-block-start:100%; inset-inline-start:0; box-sizing:border-box; width:min(20rem, 100%); margin:6px 0 0; padding:10px 12px;
    background:var(--color-surface); color:var(--color-ink); border:1px solid var(--color-control-border); border-radius:8px; box-shadow:0 4px 14px rgb(15 35 48 / .12); }
  .reference-key { display:flex; align-items:center; gap:5px; margin-inline-start:auto; font-size:var(--font-label); color:var(--color-ink-muted); }
  .reference-key i { width:14px; border-top:1px dashed var(--color-reference-line); }
  .reference-key > span { display:flex; align-items:center; gap:5px; }
  .reference-key { gap:12px; }
  .reference-key i.other-key { height:9px; border:1px dashed var(--color-change-mark); }
  .load-label { margin:5px 0 4px 52px; font-size:var(--font-label); color:var(--color-ink-muted); }
  .lane-label { display:flex; flex-wrap:wrap; align-items:center; gap:2px 12px; }
  .lane-label span { display:inline-flex; align-items:center; gap:4px; }
  .lane-label span:first-child { color:var(--color-ink); font-weight:600; }
  .lane-label i { display:inline-block; width:10px; height:10px; border-radius:2px; }
  .lane-label i.mark-key { height:4px; background:var(--color-change-mark); }
  .row-footer { display:flex; align-items:center; flex-wrap:wrap; min-height:20px; gap:6px 16px; font-size:var(--font-label); color:var(--color-ink-muted); }
  .other-changes { display:flex; flex-wrap:wrap; align-items:center; gap:5px 12px; padding-top:8px; border-top:1px solid var(--color-border); font-size:var(--font-small); }
  .other-changes>span { color:var(--color-ink-muted); }
  .other-changes a { color:var(--color-action); padding:4px 8px; border-radius:5px; background:var(--color-surface-selected); text-decoration:none; }
  .other-changes a:hover { text-decoration:underline; }
  @media(max-width:650px) { .finding-actions { margin-inline-start:0; } }
  @media(max-width:500px) { .row { padding:14px; } }
</style>
