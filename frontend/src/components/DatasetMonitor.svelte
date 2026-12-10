<script lang="ts">
  import {equipmentRole} from "../equipment-roles";
  import {onDestroy, onMount, tick, untrack} from "svelte";
  import {assetOptionLabel, type Snapshot} from "../monitor";
  import {attention, focusChannel, investigationHref, monitorDatasets, readFleet, readFleetChanges, sharedSpan, groupChanges, untilAt,
    type FleetChange, type FleetGroup, type FleetRead, type MonitorDataset} from "../fleet-observation";
  import {ongoing, visibleSeries} from "../fleet-observation";
  import {criterionReach, type ScreenJudgement} from "../criterion-reach";
  import {monitorUrgency, type ReachFact, type Urgency} from "../monitor-urgency";
  import {quantityName} from "../change-story";
  import {clockText, dayText, yearText} from "../date-format";
  import {acquisitionAt, elapsedText} from "../time-axis";
  import {readPublicDatasets, type PublicDatasets} from "../public-datasets";
  import AssetName from "./AssetName.svelte";
  import MonitorRow from "./MonitorRow.svelte";
  import MonitorActivityPanel from "./MonitorActivityPanel.svelte";
  import {caughtUp, changeActivity, monitorActivities, monitorLead, type ChangeActivity, type MonitorChatPoint} from "../monitor-activity";
  import TaskDialog from "./TaskDialog.svelte";
  import {systemUrl} from "../routes";

  let {snapshot, cycle, checkedAt, writable, onRefresh}: {snapshot: Snapshot; cycle: number; checkedAt: string; writable: boolean; onRefresh: () => void} = $props();
  const assets = $derived(snapshot.assets);

  let publicData: PublicDatasets | null = $state(null), publicRead = $state(false);
  onMount(() => {
    const request = new AbortController();
    void readPublicDatasets(request.signal).then(data => { if (!request.signal.aborted) publicData = data; })
      .catch(() => {}).finally(() => { if (!request.signal.aborted) publicRead = true; });
    return () => request.abort();
  });
  const datasets = $derived(publicRead ? monitorDatasets(assets, publicData) : []);
  const all = $derived({key:"all",title:"전체 설비",assetIds:assets.map(asset=>asset.assetId),detail:Object.assign({},...datasets.map(row=>row.detail))} satisfies MonitorDataset);
  const filters=$derived([all,...datasets]);
  const filterLabel=(row:MonitorDataset)=>({all:"전체 설비","aihub-239":"전력·운전","xjtu-sy":"베어링 진동",connected:"연결한 설비"}[row.key]??row.title);
  let guideOpen=$state(false);
  // The selected interval also fixes the scope of the next question.
  let selected = $state.raw<ChangeActivity | null>(null);
  let chatPoint = $state.raw<MonitorChatPoint | null>(null);
  // 알림과 대화는 그래프 아래에서 열어 그래프 폭을 유지한다.
  let panelOpen = $state(false);
  let panel: HTMLElement | undefined = $state(), panelToggle: HTMLButtonElement | undefined = $state();
  let focusRequest = $state(0), focusSequence = 0;
  function clearSelection() {
    chatPoint?.clear();
    chatPoint = null;
    selected = null;
    focusRequest = 0;
  }
  async function selectActivity(item: ChangeActivity, point: MonitorChatPoint | null = null, question = false) {
    playing = false;
    if (!point) chatPoint?.clear();
    selected = item;
    if (dataset) rememberAsset(dataset.key, item.assetId);
    chatPoint = point;
    panelOpen = true;
    focusRequest = question ? ++focusSequence : 0;
    await tick();
    if (!question && selected === item) panel?.focus();
  }
  async function setPanel(open: boolean) {
    panelOpen = open;
    await tick();
    if (open) panel?.focus();
    else panelToggle?.focus();
  }
  // 조사 화면에 다녀오면 보던 데이터셋으로 돌아온다(주소에 없으면 이 탭에서 마지막으로 본 것).
  const LAST = "phm.monitor.view.v2";
  function lastDataset():string|null {try{return sessionStorage.getItem(LAST);}catch{return null;}}
  let chosen = $state(new URLSearchParams(location.search).get("dataset") ?? lastDataset() ?? "all");
  const dataset: MonitorDataset | undefined = $derived(filters.find(row => row.key === chosen) ?? all);
  const datasetKey = $derived(dataset?.key);
  const ASSET_SELECTION = "phm.monitor.asset";
  function restoredAssets(): Record<string, string> {
    try { return JSON.parse(sessionStorage.getItem(ASSET_SELECTION) ?? "{}") ?? {}; }
    catch { return {}; }
  }
  let assetSelection = $state(restoredAssets());
  function rememberAsset(key: string, id: string) {
    assetSelection = {...assetSelection, [key]: id};
    try { sessionStorage.setItem(ASSET_SELECTION, JSON.stringify(assetSelection)); }
    catch { /* Selection still works within this page. */ }
  }
  function pickAsset(id: string) {
    if (!dataset || assetSelection[dataset.key] === id) return;
    clearSelection();
    rememberAsset(dataset.key, id);
  }

  $effect(() => { const key = dataset?.key; if (key) try { sessionStorage.setItem(LAST, key); } catch { /* 기억하지 못해도 첫 데이터셋을 연다. */ } });
  function choose(key: string) {
    playing = false;
    if (key !== datasetKey) clearSelection();
    chosen = key;
    const url = new URL(location.href);
    url.searchParams.set("dataset", key);
    history.replaceState(history.state, "", url);
  }

  type Card = {read: FleetRead | null; error: boolean; busy: boolean; found: FleetChange[]; compared?: boolean; analyzed: number | null; failedAt: number | null;
    /** 이 읽기에 요청한 신호 이름(null이면 설비 자신의 첫 변화 묶음). */
    like: string | null};
  /** 설비마다 처음 읽은 묶음(자신의 첫 변화). 데이터셋의 '보는 신호' 선택지가 된다. */
  let defaults: Record<string, {like: string; label: string}> = $state({});
  // 데이터셋마다 보는 신호는 하나. 정하지 않았으면 가장 먼저 볼 설비(첫 줄)의 묶음을 따른다.
  let signals: Record<string, string> = $state(Object.fromEntries([...new URLSearchParams(location.search)].filter(([key]) => key === "signal")
    .map(([, value]) => [new URLSearchParams(location.search).get("dataset") ?? "", value])));
  function pickSignal(like: string) {
    if (!dataset) return;
    playing = false;
    if (like !== signal) clearSelection();
    signals = {...signals, [dataset.key]: like};
    const url = new URL(location.href);
    url.searchParams.set("dataset", dataset.key);
    url.searchParams.set("signal", like);
    history.replaceState(history.state, "", url);
  }
  let cards: Record<string, Card> = $state({});
  const blank = (): Card => ({read: null, error: false, busy: true, found: [], analyzed: null, failedAt: null, like: null});

  // 재생 위치(비율)는 데이터셋마다 따로, 조사 화면에 다녀와도 이어 보도록 탭에 남긴다.
  const STORE = "phm.monitor.replay";
  function restored(): Record<string, number> {
    try { return JSON.parse(sessionStorage.getItem(STORE) ?? "{}") as Record<string, number>; } catch { return {}; }
  }
  let replays: Record<string, number> = $state(restored()), playing = $state(false), seconds = $state(20);
  // 재생은 비교 기간(기록 처음 30%)이 끝난 자리에서 시작한다. 10%에서 시작했더니 견줄 측정이 모자라
  // 카드는 '비교할 측정이 더 필요합니다'만 말하고, 그래프는 그 짧은 구간의 흔들림을 크게 그렸다.
  const REPLAY_START = 0.3;
  const fraction = $derived.by(() => {
    const value = dataset ? replays[dataset.key] : undefined;
    return value !== undefined && value < 1 ? value : null;
  });
  $effect(() => {
    const value = JSON.stringify(replays);
    try { sessionStorage.setItem(STORE, value); } catch { /* 저장하지 못해도 모니터링은 된다. */ }
  });

  // 읽기: 고른 데이터셋의 설비만, 목록이 바뀌거나 수신 중인 출처의 관측 주기가 바뀔 때만 다시 읽는다.
  const wanted = new Map<string, string>(), queue = new Set<string>(), loading = new Map<string, AbortController>(), desired = new Map<string, string | null>();
  let disposed = false;
  const members = $derived(dataset ? assets.filter(asset => dataset.assetIds.includes(asset.assetId)) : []);
  // 줄 순서는 기록 전체의 결과로 한 번 정하고 재생 중에는 바꾸지 않는다(재생 중 줄이 움직이면 읽을 수 없다).
  const rows = $derived.by(() => {
    const list = members.map(asset => ({asset, card: cards[asset.assetId]}));
    return list.sort((a, b) => {
      const [x1, x2] = attention(a.card?.read ?? null), [y1, y2] = attention(b.card?.read ?? null);
      return x1 - y1 || Number(!!b.card?.read?.live) - Number(!!a.card?.read?.live)
        || x2 - y2 || a.asset.assetId.localeCompare(b.asset.assetId, "ko");
    });
  });
  // 보는 신호: 고른 것, 아니면 모든 줄의 첫 읽기가 끝난 뒤 첫 줄의 묶음. 그 전에는 설비 자신의 묶음으로 읽는다.
  const firstRead = $derived(members.length > 0 && members.every(a => !cards[a.assetId]?.busy && (cards[a.assetId]?.read || cards[a.assetId]?.error)));

  // 기준(정격 전류·교체 검토 기준)이 있는 설비만 지금 속도로 언제 닿는지 묻는다(전망과 같은 계산). 재생 중에는 묻지 않는다.
  // done: 답을 받았거나(도달 없음 포함) 실패함. waited: 2초가 지나 더 기다리지 않음.
  let facts = $state<Record<string, {key: string; fact: ReachFact | null; done: boolean; waited: boolean}>>({});
  function reachAsk(assetId: string) {
    const card = cards[assetId], read = card?.read, group = read?.group;
    const lead = changes.get(assetId)?.change;
    if (!card || !read || !group || !lead || !lead.up || replay(card) || !ongoing(group, [lead])) return null;
    if (group.axis === "acquisition" && lead.reviewLimit)
      return {key: assetId + ":" + lead.channel + ":" + lead.to, kind: "review" as const, series: lead.channel, record: null,
        limit: lead.reviewLimit.value, basis: {highest: lead.reviewLimit.highest, multiple: lead.reviewLimit.multiple}, period: group.periodSeconds};
    const rated = read.nameplate?.ratedCurrentA;
    return group.axis === "time" && group.unit === "A" && rated && lead.kind !== "operation"
      ? {key: assetId + ":" + lead.channel + ":" + lead.to, kind: "rated" as const, series: lead.channel, record: null, limit: rated, period: null} : null;
  }
  $effect(() => {
    for (const asset of members) {
      const ask = reachAsk(asset.assetId);
      if (!ask || untrack(() => facts[asset.assetId]?.key) === ask.key) continue;
      facts[asset.assetId] = {key: ask.key, fact: null, done: false, waited: false};
      const request = new AbortController();
      const read = criterionReach(asset.assetId, ask, request.signal);
      setTimeout(() => { if (facts[asset.assetId]?.key === ask.key) facts[asset.assetId].waited = true; }, 2000);
      void read.then(reach => {
        if (facts[asset.assetId]?.key === ask.key) facts[asset.assetId] = {...facts[asset.assetId], done: true,
          fact: reach ? {reach, periodSeconds: ask.period} : null};
      }).catch(() => { if (facts[asset.assetId]?.key === ask.key) facts[asset.assetId].done = true; });
    }
  });
  /** AI에게 질문과 함께 넘기는 판단: 카드가 보여 준 기준 도달과 교체 권장(요약과 같은 말). */
  function judgementOf(assetId: string): ScreenJudgement | null {
    const ask = reachAsk(assetId), held = facts[assetId];
    const fact = ask && held?.key === ask.key ? held.fact : null;
    const urgency = urgencies.get(assetId);
    // 이어지는 변화가 없는 설비는 카드의 한 줄 그대로(이어지는 변화 없음 · 정격의 49%).
    if (!fact) return urgency?.tone === "calm" ? {values: {"판단": urgency.text}, question: "지금도 문제가 있나요?"} : null;
    return fact.reach.judgement;
  }
  /** 그 설비의 기준 도달 시점을 아직 기다리는 중인지(답이 오지 않았고 2초가 지나지 않음). */
  function awaitingReach(assetId: string): boolean {
    const ask = reachAsk(assetId), held = facts[assetId];
    return !!ask && (!held || held.key !== ask.key || (!held.done && !held.waited));
  }
  const urgencies = $derived.by(() => {
    const out = new Map<string, Urgency>();
    for (const asset of members) {
      const card = cards[asset.assetId], read = card?.read, group = read?.group ?? null;
      if (!read || card?.error) continue;
      const ask = reachAsk(asset.assetId), held = facts[asset.assetId];
      // 재생 중에는 '변화 없음' 판정과 같은 시점(재생 위치)의 값으로 정격과 견준다.
      const until = group && replay(card) ? untilOf(card!) : null;
      const series = group && until !== null ? visibleSeries(group, until) : group?.series;
      const focus = series?.find(row => row.key === group!.focus) ?? series?.[0];
      out.set(asset.assetId, monitorUrgency({group, lead: changes.get(asset.assetId)?.change ?? null, all: replay(card!) ? [] : read.allChanges ?? read.changes,
        fact: ask && held?.key === ask.key ? held.fact : null, rated: read.nameplate?.ratedCurrentA ?? null,
        last: focus?.points.at(-1)?.value ?? null, name: shortChange, until}));
    }
    return out;
  });
  // 목록은 모든 설비를 처음 읽고 기준 도달 시점까지 받은 뒤 한 번에 보인다(화면을 연 지 3초가 지나면 더 기다리지
  // 않는다). 읽는 대로 보이면 판단 표시가 붙을 때마다 줄 순서와 높이가 바뀌어 목록이 출렁였다.
  let patienceOver = $state(false);
  onMount(() => { const timer = setTimeout(() => patienceOver = true, 3000); return () => clearTimeout(timer); });
  const rosterReady = $derived(firstRead && (patienceOver || !members.some(asset => awaitingReach(asset.assetId))));
  /** 줄 순서를 정하는 순위. 도달 시점을 기다리는 설비는 받게 될 순위 쪽에 미리 둔다(교체 검토 기준과 정격 모두
   * 판단(교체 권장·부하 점검 권장)과 기준 접근 사이). 답이 늦게 와도 줄이 자리를 바꾸지 않는다. */
  function rankOf(assetId: string): number {
    const rank = urgencies.get(assetId)?.rank ?? 9;
    if (!awaitingReach(assetId)) return rank;
    return Math.min(rank, reachAsk(assetId) ? 0.5 : 1);
  }
  // 판단이 급한 설비부터: 판단(교체 권장·부하 점검 권장) → 기준 접근(먼저 닿는 것부터) → 변화 이어짐 → 변화 끝남 → 변화 없음.
  const roster = $derived([...members].sort((a,b) => {
    const x = urgencies.get(a.assetId), y = urgencies.get(b.assetId);
    return rankOf(a.assetId) - rankOf(b.assetId) || (x?.seconds ?? Infinity) - (y?.seconds ?? Infinity)
      || a.assetId.localeCompare(b.assetId,"ko",{numeric:true});
  }));
  const shown = $derived.by(() => {
    const id = dataset && assetSelection[dataset.key];
    const asset = roster.find(item => item.assetId === id);
    return asset ? {asset, card: cards[asset.assetId]}
      : roster[0] ? {asset: roster[0], card: cards[roster[0].assetId]} : undefined;
  });
  $effect(() => {
    const key = dataset?.key, id = shown?.asset.assetId;
    if (rosterReady && key && id && assetSelection[key] !== id) untrack(() => rememberAsset(key,id));
  });
  // 가운데 그래프는 처음 그릴 때 그 설비의 판단(목록 순서 첫 설비, 기준 도달 시점)이 정해진 뒤 한 번에 그린다.
  // 한 번 그린 설비는 다시 기다리지 않는다.
  const drawn = new Set<string>();
  const shownReady = $derived.by(() => {
    if (!shown) return false;
    const id = shown.asset.assetId;
    if (drawn.has(id)) return true;
    const chosen = !!dataset && assetSelection[dataset.key] === id;
    // 기다리는 설비는 받게 될 순위 쪽에 미리 두므로, 모든 설비를 읽으면 첫 줄은 더 바뀌지 않는다.
    return (chosen || firstRead) && !awaitingReach(id);
  });
  $effect(() => { if (shownReady && shown?.card?.read?.group) drawn.add(shown.asset.assetId); });
  const signal = $derived(dataset ? signals[dataset.key] ?? null : null);
  // 기본 신호는 모든 줄을 처음 읽은 순간 한 번만 정한다. 다시 읽어 줄 순서가 바뀌어도 따라 바뀌지 않는다.
  $effect(() => {
    if (!dataset || dataset.key === "all" || !firstRead || signals[dataset.key]) return;
    const first = rows.map(row => defaults[row.asset.assetId]?.like).find(Boolean);
    if (first) untrack(() => signals = {...signals, [dataset.key]: first});
  });
  const options = $derived.by(() => {
    if(dataset?.key==="all")return [];
    const out = new Map<string, string>();
    for (const asset of members) { const row = defaults[asset.assetId]; if (row && ![...out.values()].includes(row.label)) out.set(row.like, row.label); }
    return [...out].map(([like, label]) => ({like, label}));
  });
  const revisions = $derived(JSON.stringify(members.map(a => {
    const read = cards[a.assetId]?.read;
    // 이미 같은 신호 묶음을 그리고 있으면 다시 읽지 않는다.
    const like = dataset?.key === "all" ? null : signal && read?.group && !read.live && focusChannel(read.group) !== signal ? signal : cards[a.assetId]?.like ?? null;
    return [a.assetId, (a.overviewRevision ?? JSON.stringify([a.lastObservedAt, a.lastReceivedAt, a.lastPosition])) + ":" + a.flow + ":" + (a.flow === "stored-history" ? 0 : cycle) + "|" + (like ?? ""), like];
  })));
  function drain() {
    while (loading.size < 2 && queue.size && !disposed) {
      const id = [...queue][0];
      queue.delete(id);
      const revision = wanted.get(id), asset = assets.find(a => a.assetId === id);
      if (!asset) continue;
      const request = new AbortController(), like = desired.get(id) ?? null;
      loading.set(id, request);
      cards[id] = {...(cards[id] ?? blank()), busy: true, error: false};
      void readFleet(asset, request.signal, like, read => {
        if (request.signal.aborted || wanted.get(id) !== revision || (cards[id]?.read && cards[id].like === like)) return;
        cards[id] = {...cards[id], read, like, found: [], analyzed: null, failedAt: null};
      }).then(read => {
        if (request.signal.aborted || wanted.get(id) !== revision) return;
        // 묶음이 바뀌었을 수 있으니 재생 판정은 새 묶음으로 다시 한다.
        cards[id] = {...cards[id], read, like, busy: false, error: false, found: [], analyzed: null, failedAt: null};
        requested.delete(id);
        if (like === null && read.group && !read.live) defaults[id] = {like: focusChannel(read.group), label: read.group.label};
        analyze();
      }).catch(() => {
        if (!request.signal.aborted && wanted.get(id) === revision) cards[id] = {...cards[id], busy: false, error: true};
      }).finally(() => { loading.delete(id); drain(); });
    }
  }
  $effect(() => {
    const current = new Map<string, string>((JSON.parse(revisions) as [string, string, string | null][]).map(([id, version, like]) => {
      desired.set(id, like);
      return [id, version];
    }));
    untrack(() => {
      for (const [id, version] of current) {
        const stored = cards[id]?.read && !cards[id]?.read?.live;
        // 재생 중인 저장 기록은 다시 읽지 않는다. 보는 신호를 바꾼 경우만 예외다.
        if (wanted.get(id) === version || (fraction !== null && stored && cards[id]?.like === desired.get(id))) continue;
        wanted.set(id, version); queue.add(id);
      }
      drain();
    });
  });
  function reload(id: string) { wanted.set(id, (wanted.get(id) ?? "") + ":retry"); queue.add(id); drain(); }

  const stored = $derived(rows.flatMap(row => row.card?.read?.group && !row.card.read.live ? [row.card.read.group] : []));
  const shared = $derived(sharedSpan(stored));
  // 재생 위치가 그 설비 기록의 끝에 닿으면 전체 기록과 같은 화면이다. 끝에서도 재생 중의 판정(그 카드
  // 신호만 다시 본 결과)을 쓰면 공기압축기 1306이 '부하가 줄었습니다' 대신 일요일 10시간의 전류로 시작했다.
  const replay = (card: Card | undefined) => {
    const group = card?.read?.group;
    if (fraction === null || !group || card.read!.live) return false;
    const until = untilAt(group, fraction, shared);
    return until === null || until < group.record.to;
  };
  function untilOf(card: Card): number | null {
    const group = card.read!.group!;
    return replay(card) ? untilAt(group, fraction!, shared) : group.record.to;
  }
  const clock = $derived(shared && fraction !== null ? shared.from + (shared.to - shared.from) * fraction : null);

  const changes = $derived.by(() => {
    const found = new Map<string, ChangeActivity>();
    for (const {asset, card} of rows) {
      const group = card?.read?.group;
      if (!card?.read || !group || card.error || (card.busy && card.like !== (desired.get(asset.assetId) ?? null))) continue;
      const replaying = replay(card);
      const picked = monitorLead(replaying ? card.found : card.read.changes, untilOf(card));
      const lead = picked && replaying ? caughtUp(picked, group, untilOf(card)!, card.analyzed) : picked;
      if (!lead) continue;
      const scope = replaying && card.analyzed !== null
        ? {kind: group.axis === "time" ? "history" as const : "vibration" as const, until: card.analyzed} : null;
      found.set(asset.assetId, changeActivity(asset.assetId, assetOptionLabel(assets, asset.assetId), card.read, group, lead, scope, location.origin));
    }
    return found;
  });
  const otherChanges = $derived.by(() => {
    const card = shown?.card;
    if (!shown || !card?.read?.group || card.read.live || replay(card)) return [];
    const lead = changes.get(shown.asset.assetId)?.change;
    const choices = new Map<string, FleetChange>();
    for (const item of card.read.allChanges ?? []) {
      const label = shortChange(item);
      if (item !== lead && (!lead || label !== shortChange(lead)) && !choices.has(label)) choices.set(label,item);
    }
    return [...choices.values()].slice(0,3).map(item => ({
      label: shortChange(item) + " · " + dayText(item.from),
      href: investigationHref(shown.asset.assetId,card.read!.group,null,item),
    }));
  });
  const activities = $derived(monitorActivities(snapshot, members, [], fraction !== null));
  function shortChange(change: FleetChange) {
    if (change.kind === "operation") return change.up ? "부하 증가" : "부하 감소";
    const noun = quantityName(change.label);
    return noun + (noun === "진동" ? (change.up ? " 증가" : " 감소") : (change.up ? " 상승" : " 하락"));
  }

  // 변화 판정: 설비마다 한 번에 하나, 끝나면 그때의 재생 위치로 다시. 가장 최근 판정만 표시한다.
  const judging = new Map<string, AbortController>(), requested = new Map<string, number>(), started = new Map<string, number>();
  let analysisTimer: ReturnType<typeof setTimeout> | null = null;
  function cancelAnalysisTimer() {
    if (analysisTimer !== null) clearTimeout(analysisTimer);
    analysisTimer = null;
  }
  function analyze() {
    cancelAnalysisTimer();
    if (fraction === null || disposed || !dataset) return;
    let retryIn = Infinity;
    for (const id of dataset.assetIds) {
      const card = cards[id], group = card?.read?.group;
      if (!card || !group || card.read?.live || judging.has(id)) continue;
      const until = untilOf(card);
      if (until === null || requested.get(id) === until) continue;
      const wait = 500 - (Date.now() - (started.get(id) ?? 0));
      if (wait > 0) {
        retryIn = Math.min(retryIn, wait);
        continue;
      }
      requested.set(id, until); started.set(id, Date.now());
      const request = new AbortController();
      judging.set(id, request);
      card.failedAt = null;
      void readFleetChanges(id, group, until, request.signal).then(found => {
        const now = cards[id] ? untilOf(cards[id]) : null;
        if (request.signal.aborted || cards[id]?.read?.group !== group || fraction === null || now === null || now < until) return;
        cards[id].found = groupChanges(group, found.changes);
        cards[id].compared = found.compared;
        cards[id].analyzed = until;
      }).catch(() => {
        if (!request.signal.aborted && cards[id]?.read?.group === group) cards[id].failedAt = until;
      }).finally(() => {
        if (judging.get(id) !== request) return;
        judging.delete(id);
        analyze();
      });
    }
    // A user can seek and pause during the cooldown. Always read that last requested position.
    if (Number.isFinite(retryIn)) analysisTimer = setTimeout(analyze, retryIn);
  }
  function resetJudgement() {
    cancelAnalysisTimer();
    for (const request of judging.values()) request.abort();
    judging.clear(); requested.clear(); started.clear();
    for (const card of Object.values(cards)) { card.found = []; card.compared = false; card.analyzed = null; card.failedAt = null; }
  }
  function setFraction(value: number | null) {
    if (!dataset) return;
    if (value === null) { const {[dataset.key]: _gone, ...rest} = replays; replays = rest; }
    else replays = {...replays, [dataset.key]: Math.max(0.01, Math.min(1, value))};
  }
  $effect(() => {
    if (!playing) return;
    const id = setInterval(() => {
      const next = Math.min(1, (fraction ?? REPLAY_START) + 0.1 / seconds);
      if (next >= 1) stop();
      else { setFraction(next); analyze(); }
    }, 100);
    return () => clearInterval(id);
  });
  function play() {
    if (fraction === null) { clearSelection(); resetJudgement(); setFraction(REPLAY_START); }
    playing = true;
    analyze();
  }
  let playButton: HTMLButtonElement | undefined = $state();
  function seek(value: number) {
    if (value >= 1) { stop(); return; }
    playing = false;
    if (fraction !== null && value < fraction) { clearSelection(); resetJudgement(); }
    setFraction(value);
    analyze();
  }
  function stop() {
    if (document.activeElement?.closest(".transport")) playButton?.focus();
    playing = false;
    clearSelection();
    resetJudgement();
    setFraction(null);
  }
  $effect(() => { datasetKey; untrack(() => { resetJudgement(); analyze(); }); });
  onDestroy(() => { disposed = true; cancelAnalysisTimer(); for (const request of [...loading.values(), ...judging.values()]) request.abort(); });

  const chartHeight=280;
  const legend = $derived(rows.find(row => row.card?.read?.group)?.card?.read?.group ?? null);
  const counts = $derived({
    stored: rows.filter(row => row.card?.read && !row.card.read.live).length,
    live: rows.filter(row => row.card?.read?.live).length,
  });
  const position = (group: FleetGroup | null, at: number) => !group ? "" : group.axis === "time" ? clockText(at)
    : "시험 시작 후 " + elapsedText((at - 1) * (group.periodSeconds ?? 60));
</script>

<section class="monitor" aria-label="설비 모니터링">
  <header class="bar">
    <h1>설비 모니터링 <span>{assets.length}대</span></h1>
    <div class="status"><span>갱신 {checkedAt}</span><button type="button" class="ui-button quiet" onclick={onRefresh}>새로고침</button>
      <a class="ui-button quiet" href={systemUrl("connections")}>데이터 추가</a></div>
  </header>

  {#if dataset}
    <div class="toolbar">
      <nav class="datasets" aria-label="설비 종류">
        {#each filters as row (row.key)}
          <button type="button" aria-pressed={row.key === dataset.key} onclick={() => choose(row.key)}>
            {filterLabel(row)} <span>{row.assetIds.length}</span>
          </button>
        {/each}
      </nav>
      {#if counts.stored}
        <div class="transport" class:with-progress={fraction !== null} aria-label="저장 기록 모니터링">
          <button type="button" class="ui-button play" class:on={playing} bind:this={playButton} onclick={() => playing ? playing = false : play()}>
            <span aria-hidden="true">{playing ? "❚❚" : "▶"}</span>{playing ? "일시정지" : fraction !== null && fraction < 1 ? "이어서 재생" : "기록 재생"}</button>
          {#if fraction !== null}
            <select bind:value={seconds} aria-label="재생 시간"><option value={20}>20초 동안</option><option value={60}>1분 동안</option><option value={120}>2분 동안</option></select>
            <input type="range" aria-label="재생 시점" min="0.01" max="1" step="0.001" value={fraction} oninput={event => seek(Number(event.currentTarget.value))}/>
            {#if clock !== null}<output>{position(legend, clock)}</output>{/if}
            <button type="button" class="ui-button quiet" onclick={stop}>전체 기록</button>
          {/if}
        </div>
      {/if}
      {#if options.length > 1}
        <div class="signals" role="radiogroup" aria-label="보는 신호">
          {#each options as option (option.like)}
            <button type="button" role="radio" aria-checked={legend !== null && focusChannel(legend) === option.like || signal === option.like}
              onclick={() => pickSignal(option.like)}>{option.label}</button>
          {/each}
        </div>
      {/if}
      <button type="button" class="guide" onclick={()=>guideOpen=true}>설비·데이터 안내</button>
      {#if !panelOpen}<button type="button" class="ui-button quiet" bind:this={panelToggle} onclick={() => void setPanel(true)}>알림·AI 질문 열기</button>{/if}
    </div>

    <div class="board">
    {#if roster.length > 1}
    <nav class="asset-roster" aria-label="모니터링 설비" aria-busy={!rosterReady}>
      {#if !rosterReady}{#each roster as asset (asset.assetId)}<span class="roster-pending" aria-hidden="true"></span>{/each}
      {:else}
      {#each roster as asset (asset.assetId)}
        {@const change = changes.get(asset.assetId)?.change}
        {@const urgency = urgencies.get(asset.assetId)}
        {@const card = cards[asset.assetId]}
        {@const at = card?.read?.group && replay(card) ? untilOf(card) : null}
        {@const period = card?.read?.group?.periodSeconds ?? null}
        <button type="button" aria-pressed={shown?.asset.assetId === asset.assetId} onclick={() => pickAsset(asset.assetId)}>
          <span class="asset-title"><AssetName label={assetOptionLabel(assets,asset.assetId)}/></span>
          <span class="asset-change">{#if urgency}<i class={urgency.tone}></i>{urgency.short ?? urgency.text}{#if urgency.detail}<span class="asset-detail">{urgency.detail}</span>{/if}{:else if change}<i></i>{shortChange(change)}{:else if card?.error}측정 읽기 실패{:else if card?.busy !== false}측정 확인 중{:else}측정 추이 보기{/if}</span>
          {#if at !== null && card?.read?.group}<small>{card.read.group.axis === "time" ? yearText(at) + " " + clockText(at) : "마지막 측정 " + (period ? acquisitionAt(at, period) : at + "번째")}</small>
          {:else if asset.lastObservedAt}<small>{asset.flow === "stored-history" ? yearText(Date.parse(asset.lastObservedAt)) + " " : ""}{clockText(Date.parse(asset.lastObservedAt))}</small>
          {:else if asset.lastPosition}<small>마지막 측정 {period ? acquisitionAt(asset.lastPosition, period) : asset.lastPosition + "번째"}</small>{/if}
        </button>
      {/each}
      {/if}
    </nav>
    {/if}
    <ol class="rows">
      {#if shown}{@const {asset, card} = shown}{#key asset.assetId}
        {@const name = assetOptionLabel(assets, asset.assetId)}
        {@const home = datasets.find(row => row.assetIds.includes(asset.assetId))}
        {@const switching = !!card?.busy && card.like !== (desired.get(asset.assetId) ?? null)}
        {#if card?.read?.group && !switching && shownReady}
          {@const group = card.read.group}
          {@const until = untilOf(card)}
          {@const pinned = selected?.assetId === asset.assetId && until !== null && selected.change.to <= until && selected.change.to >= group.record.from ? selected : null}
          <MonitorRow {name} flow={asset.flow} read={card.read} {group} found={replay(card) ? card.found : card.read.changes}
            href={card.read.live ? card.read.href : investigationHref(asset.assetId, group, replay(card) ? until : null)}
            activity={pinned ?? changes.get(asset.assetId) ?? null} selected={pinned !== null}
            urgency={["replace","limit"].includes(urgencies.get(asset.assetId)?.tone ?? "") ? urgencies.get(asset.assetId) : null}
            reach={facts[asset.assetId]?.key === reachAsk(asset.assetId)?.key ? facts[asset.assetId]?.fact?.reach ?? null : null}
            replaying={replay(card)} {until} analyzed={card.analyzed} readingChanges={card.busy}
            compared={replay(card) ? card.analyzed !== null && card.compared === true : card.read.compared === true}
            analysisFailed={card.error || card.failedAt !== null && card.failedAt === until}
            lo={shared?.from ?? group.record.from} hi={shared ? (clock ?? shared.to) : (until ?? group.record.from)}
            role={equipmentRole(home?.key, home?.detail[asset.assetId])?.short ?? null}
            height={chartHeight} {playing} {otherChanges}
            onQuestion={(item, point) => void selectActivity(item, point, true)} onPoint={point => chatPoint = point}
            onPause={() => playing = false}/>
        {:else}
          <!-- 읽는 동안에도 다 읽은 줄과 비슷한 높이로 두어, 아래 줄이 출렁이지 않게 한다. -->
          <li class="row" style:min-height={chartHeight + 250 + "px"}>
            <div class="who">
              <span class="name"><AssetName label={name}/></span>
              {#if asset.lastObservedAt}<span class="detail">마지막 측정 {clockText(Date.parse(asset.lastObservedAt))}</span>
              {:else if asset.lastPosition}<span class="detail">마지막 측정 {asset.lastPosition}번째</span>
              {:else}<span class="detail">{dataset.detail[asset.assetId] ?? ""}</span>{/if}
            </div>
            <div class="chart pending" style:height={chartHeight + "px"}>
              {#if card?.error}<span>측정을 읽지 못했습니다</span><button type="button" class="ui-button quiet" onclick={() => reload(asset.assetId)}>다시 읽기</button>
              {:else if card?.read?.group && !switching}<span role="status">변화와 기준 도달 시점을 확인하고 있습니다</span>
              {:else if card?.read && !switching && card.like}<span>이 설비에는 '{options.find(row => row.like === card.like)?.label ?? card.like}' 기록이 없습니다</span>
              {:else if card?.read && !switching}<span>상태를 살펴볼 측정이 없습니다</span>
              {:else}<span role="status">{switching ? "보는 신호로 다시 읽고 있습니다" : "측정 추이를 읽고 있습니다"}</span>{/if}
            </div>
          </li>
        {/if}
      {/key}{/if}
    </ol>
    <aside class="activity-rail" aria-label="알림·AI 질문" tabindex="-1" bind:this={panel} hidden={!panelOpen}>
      <MonitorActivityPanel {activities} chosen={selected} {judgementOf} point={chatPoint} reading={!firstRead || fraction !== null && rows.some(row => row.card?.read?.group && replay(row.card) && row.card.analyzed === null)}
        {focusRequest} {writable} onChoose={item => void selectActivity(item)} onCollapse={() => void setPanel(false)}
        onPause={() => playing = false} onUnpoint={() => { chatPoint?.clear(); chatPoint = null; }}/>
    </aside>
    </div>
  {/if}
  <TaskDialog title="설비와 측정 데이터" bind:open={guideOpen}>
    <div class="data-guide">{#each datasets.filter(row=>dataset?.key==="all"||row.key===dataset?.key) as row(row.key)}
      {@const equipment = new Set(Object.values(row.detail))}
      {@const role = equipmentRole(row.key, equipment.size === 1 ? [...equipment][0] : null)}
      <section><h2>{row.title}</h2>
        {#if role}<p>{role.role} {role.purpose}</p>{/if}
        {#if row.key === "xjtu-sy"}<p>수평·수직 진동 · 1분마다 1.28초 측정</p>
        {:else if row.key === "aihub-239"}<p>전압·전류 등 전력 시계열 · 약 1분 간격</p>{/if}
      </section>
    {/each}</div>
  </TaskDialog>
</section>

<style>
  .monitor{display:grid;gap:12px;min-width:0}
  .bar{display:flex;justify-content:space-between;align-items:center;gap:10px}
  h1{margin:0;font-size:var(--font-workspace-title);line-height:1.25}h1 span{font-size:var(--font-small);font-weight:500;color:var(--color-ink-muted);margin-left:8px}
  .datasets{display:flex;flex-wrap:wrap;gap:4px}
  .datasets button{height:var(--control-height);border:0;border-radius:6px;background:transparent;font:inherit;font-size:var(--font-small);color:var(--color-ink-muted);padding:0 10px;cursor:pointer}
  .datasets button[aria-pressed="true"]{background:var(--color-sidebar);color:white;font-weight:650}.datasets button span{margin-left:4px;opacity:.75}
  .status{display:flex;align-items:center;flex-wrap:wrap;justify-content:end;gap:8px;font-size:var(--font-label);color:var(--color-ink-muted)}
  .status>span{text-align:right}.status a{text-decoration:none}
  /* 맨 위 조작은 모두 같은 높이(--control-height): 새로고침·데이터 추가·모니터링·속도·전체 기록. */
  .quiet{white-space:nowrap}
  .toolbar{display:flex;align-items:center;gap:6px 18px;flex-wrap:wrap;min-height:36px}
  .transport{display:flex;align-items:center;gap:8px;min-width:0}
  .transport.with-progress{flex:1 1 410px;max-width:545px}
  .transport select{padding:0 8px}
  .transport input{flex:1;min-width:90px;accent-color:var(--color-action)}
  .transport output{font-size:var(--font-label);font-variant-numeric:tabular-nums;white-space:nowrap}
  .play{gap:8px}.play span{font-size:.75em}
  .play.on{color:var(--color-action);border-color:var(--color-action)}
  .signals{display:flex;gap:2px;flex-wrap:wrap}.signals button{border:0;background:none;padding:5px 10px;border-radius:6px;font:inherit;font-size:var(--font-label);color:var(--color-ink-muted);cursor:pointer}
  .signals button[aria-checked="true"]{background:var(--color-surface-selected);color:var(--color-action);font-weight:650}
  .guide{margin-left:auto;height:var(--control-height);border:0;background:none;color:var(--color-action);font:inherit;font-size:var(--font-small);cursor:pointer;padding:0 6px}
  .board{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;min-width:0}
  .board:has(.asset-roster){grid-template-columns:220px minmax(0,1fr)}
  .asset-roster{display:grid;gap:5px;align-self:start;min-width:0}
  .asset-roster button{display:grid;gap:3px;min-width:0;padding:10px 12px;text-align:left;border:1px solid var(--color-border);border-radius:8px;background:var(--color-surface);color:var(--color-ink);font:inherit;cursor:pointer}
  .asset-roster button[aria-pressed="true"]{border-color:var(--color-action);background:var(--color-surface-selected)}
  .roster-pending{display:block;height:90px;border:1px solid var(--color-border);border-radius:8px;background:var(--color-surface-selected);opacity:.6}
  .asset-title{font-size:var(--font-small);font-weight:700}
  .asset-change,.asset-roster small{font-size:var(--font-label);color:var(--color-ink-muted)}
  .asset-change i{display:inline-block;width:7px;height:7px;margin-right:5px;border-radius:50%;background:var(--color-change-mark)}
  .asset-change i.replace,.asset-change i.limit{background:var(--color-failure-ink)}.asset-change i.calm{background:var(--color-success-ink,#2e7d4f)}.asset-change i.quiet{background:var(--color-border)}
  .asset-change:has(i.replace){color:var(--color-failure-ink);font-weight:650}
  .asset-detail{display:block;margin-left:12px;font-weight:400}
  .activity-rail{grid-column:-2/-1}
  .rows{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;margin:0;padding:0;list-style:none;min-width:0;align-content:start}
  .activity-rail{min-width:0}
  .activity-rail[hidden]{display:none}
  .row{list-style:none;padding:20px;background:var(--color-surface);border:1px solid var(--color-border);border-radius:10px;min-width:0}
  .who{display:flex;justify-content:space-between;gap:8px}.name{font-weight:650}.detail{font-size:var(--font-label);color:var(--color-ink-muted)}
  .chart.pending{display:flex;align-items:center;justify-content:center;gap:12px;min-height:240px;font-size:var(--font-label);color:var(--color-ink-muted)}
  .data-guide{display:grid;gap:16px}.data-guide p{margin:4px 0 0;font-size:var(--font-small)}.data-guide h2{margin:0;font-size:var(--font-body)}
  @media(max-width:800px){
    .board:has(.asset-roster){grid-template-columns:minmax(0,1fr)}
    .asset-roster{grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr))}
  }
  @media(max-width:650px){
    .bar{align-items:flex-start;flex-wrap:wrap}.status{justify-content:start}
    .status>span{order:1;flex-basis:100%;text-align:left}
    .toolbar{gap:6px 8px}.datasets{flex-basis:100%}
    .transport{flex-wrap:wrap}.transport input{flex-basis:100%}
  }
</style>
