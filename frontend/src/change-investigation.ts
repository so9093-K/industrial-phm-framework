import {scopeParams, type PlaybackScope} from "./record-playback.ts";
import type {AnalysisReadout} from "./analysis-readout.svelte.ts";
import {object,postWrite} from "./writes.ts";
import {parseProfile,type Periods,type ProfileSeries} from "./comparison.ts";
import {bandName} from "./record-findings.ts";
import type {ScreenJudgement} from "./criterion-reach.ts";
/** AI의 답: 사람에게 말하듯 쓴 몇 문장. */
export type ChangeAnswer={summary:string};
/** 추천 질문은 표시된 문장 그대로 전송한다. 사람이 이 특이사항에서 정할 일 순서다: 결론 → 함께 달라진 신호 → 점검. */
export const CHANGE_QUESTION="함께 달라진 신호를 알려 주세요.";
export const STARTERS=["이 변화가 계속되면 어떤 문제가 생길 수 있나요?",CHANGE_QUESTION,"우선 점검 대상을 알려 주세요."];
/** 화면이 판단을 보여 주면 첫 추천 질문은 그 판단을 묻는다(지금 교체해야 하나요? · 계속 운전해도 되나요?). */
export function startersFor(judgement:ScreenJudgement|null):string[]{
  return judgement?[judgement.question,...STARTERS.slice(1)]:STARTERS;
}
export const LOAD_QUESTION="같은 전류 범위에서 전압을 비교해 주세요.";
/** 분석 화면마다 그 분석이 답하는 물음. '이 화면의 결과를 정리해 주세요' 하나만 두었더니,
 * 주파수·이상 점수·전망에서 무엇을 알게 되고 그래서 어떻게 할지로 이어지지 않았다. */
const VIEW_QUESTIONS:Record<string,string>={
  signals:"언제부터 어떻게 달라졌나요?",
  compare:"평소와 얼마나 다른가요?",
  relation:"두 신호가 함께 움직이는 건 무슨 뜻인가요?",
  spectrum:"원인이 무엇인가요?",
  electrical:"세 상이 고르게 움직이나요?",
  anomaly:"모델도 이상으로 보나요?",
};
/** 분석 화면의 추천 질문: 그 분석의 물음, 이어 요약이 보여 준 판단을 묻는 질문(지금 교체해야 하나요? 등). */
export function viewStarters(view:string,judgement:ScreenJudgement|null):string[]{
  const own=VIEW_QUESTIONS[view]??(view==="outlook"?(judgement?"언제 기준을 넘나요?":"앞으로 어떻게 될까요?"):"이 화면의 결과를 정리해 주세요.");
  return judgement&&judgement.question!==own?[own,judgement.question]:[own];
}
export type LoadComparison={status:"unavailable"|"failed"}|{
  /** 견준 부하를 기간 비교 화면·관제 카드와 같은 말로('약 11 A 운전'). */
  status:"ready"; series:ProfileSeries; periods:Periods; condition:string;
  level:number; snapshot:number; until:string|null;
};
/** 한 문답: 물은 말, 그래프에서 짚고 물은 곳(pointed), 답, 대화 안에서 실행한 비교, AI가 함께 연 분석 화면(analysis). */
export type ChangeDiscussion={id:string;question:string;pointed:string|null;status:"pending"|"complete"|"failed";answer:ChangeAnswer|null;
  comparison:LoadComparison|null;analysis:string|null;answerView:string|null;answerScope:string|null};

function loadComparison(raw:unknown,asset:string):LoadComparison|null {
  if(raw==null)return null;
  const row=object(raw);
  if(row?.status==="unavailable"||row?.status==="failed")return {status:row.status};
  const profile=object(row?.profile), spans=object(profile?.periods);
  const a=object(spans?.a), b=object(spans?.b), snapshot=profile?.snapshot_id;
  if(row?.status!=="ready"||typeof row.channel!=="string"||typeof snapshot!=="number"||!Number.isSafeInteger(snapshot)
    ||typeof a?.from!=="string"||typeof a.to!=="string"||typeof b?.from!=="string"||typeof b.to!=="string"
    ||!(row.until===null||typeof row.until==="string"))throw new Error("전압 비교 결과를 읽지 못했습니다.");
  const result=parseProfile(profile,asset,row.channel,{a:{from:a.from,to:a.to},b:{from:b.from,to:b.to}});
  const series=result.series[0], level=result.level;
  const names=result.operation?.names;
  if(!names||level===null||level<1||level>names.levels.length||result.series.length!==1||!series.periods.a.quantiles||!series.periods.b.quantiles)
    throw new Error("같은 전류 범위의 비교 결과를 읽지 못했습니다.");
  return {status:"ready",series,periods:result.periods,condition:bandName(names,level),level,snapshot,until:row.until};
}
export function newChangeConversation():string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2,"0")).join("");
}
export async function readChangeDiscussion(asset:string,key:string,conversation:string,signal:AbortSignal,scope:PlaybackScope|null=null):Promise<ChangeDiscussion[]> {
  const response=await fetch("/api/v1/phm/change-explanations?"+new URLSearchParams({asset_id:asset,change_id:key,conversation_id:conversation,...scopeParams(scope)}),{signal,cache:"no-store",credentials:"same-origin"});
  if(!response.ok){await response.body?.cancel().catch(()=>{});throw new Error("선택한 변화의 조사 내용을 불러오지 못했습니다.");}
  const root=object(await response.json());
  if(root?.schema_version!==1||root.asset_id!==asset||root.change_id!==key||root.conversation_id!==conversation||!Array.isArray(root.explanations)||root.explanations.length>10)
    throw new Error("다른 변화의 조사 내용은 보여 드릴 수 없습니다.");
  return root.explanations.map((raw:unknown)=>{
    const row=object(raw),context=object(row?.context),answer=object(row?.answer);
    if(!row||context?.asset_id!==asset||context.change_id!==key||context.conversation_id!==conversation||typeof row.id!=="string"||typeof context.question!=="string"
      ||!["pending","complete","failed"].includes(String(row.status)))throw new Error("조사 내용의 대상을 확인하지 못했습니다.");
    if(row.status==="complete"&&typeof answer?.summary!=="string")throw new Error("답을 읽지 못했습니다.");
    return {id:row.id,question:context.question,pointed:typeof context.pointed==="string"?context.pointed:null,status:row.status as ChangeDiscussion["status"],
      answer:typeof answer?.summary==="string"?{summary:answer.summary}:null,comparison:loadComparison(answer?.load_comparison,asset),
      analysis:typeof answer?.analysis==="string"?answer.analysis:null,
      answerView:typeof context.answer_view==="string"?context.answer_view:null,
      answerScope:typeof context.analysis_scope==="string"?context.analysis_scope:null};
  });
}
/** 질문 하나를 보낸다. parent는 이어 묻는 앞 답: AI는 그 대화를 이어 읽는다. */
/** 그래프에서 짚은 곳: 전력은 시각(ms), 진동은 측정 번호. 서버에는 시각을 ISO로, 측정 번호를 정수로 보낸다. */
export type Pointed={at:number;axis:"time"|"acquisition";label:string};
/** 대화가 이어지는 분석 화면 링크: 그 화면에서도 같은 대화를 잇는다(주소의 chat). */
export function withConversation(href:string,conversation:string):string{
  const url=new URL(href,"http://local");url.searchParams.set("chat",conversation);
  return url.pathname+url.search+url.hash;
}
/** 주소에 실린 대화(분석 화면으로 이어 온 것). 없으면 새 대화를 연다. */
export function carriedConversation(search:string):string|null{
  const value=new URLSearchParams(search).get("chat");
  return value&&/^[0-9a-f]{32}$/.test(value)?value:null;
}
function compactReadout(readout:AnalysisReadout):string {
  const bounded:AnalysisReadout={};
  const encoder=new TextEncoder();
  for(const [label,value] of Object.entries(readout).slice(0,8)){
    const key=label.slice(0,100);
    bounded[key]=value.slice(0,180);
    if(encoder.encode(JSON.stringify(bounded)).length>1550){delete bounded[key];break;}
  }
  return JSON.stringify(bounded);
}
// 요약이 보여 준 판단을 특이사항마다 기억한다. 분석 탭에는 그 판단을 다시 셀 자료(기록 전체 추이)가 없어,
// 따로 세면 요약과 다른 판단이 될 수 있다. 새로 고쳐도 남게 이 탭의 세션에 둔다.
const SHOWN_JUDGEMENT="shown-judgement";
const judgementName=(asset:string,key:string,scope:PlaybackScope|null)=>JSON.stringify([SHOWN_JUDGEMENT,asset,key,scope]);
/** 요약이 지금 보여 주는 판단(없으면 null)을 그 특이사항의 판단으로 남긴다. */
export function rememberJudgement(asset:string,key:string,scope:PlaybackScope|null,judgement:ScreenJudgement|null):void{
  try{
    if(judgement)sessionStorage.setItem(judgementName(asset,key,scope),JSON.stringify(judgement));
    else sessionStorage.removeItem(judgementName(asset,key,scope));
  }catch{/* 저장할 수 없는 브라우저에서는 분석 탭의 AI가 판단 없이 답한다. */}
}
/** 그 특이사항에 대해 요약이 보여 준 판단. */
export function shownJudgement(asset:string,key:string,scope:PlaybackScope|null):ScreenJudgement|null{
  try{
    const raw:unknown=JSON.parse(sessionStorage.getItem(judgementName(asset,key,scope))??"null");
    if(raw===null||typeof raw!=="object")return null;
    const {values,question}=raw as {values?:unknown;question?:unknown};
    if(typeof question!=="string"||values===null||typeof values!=="object"||Array.isArray(values))return null;
    const entries=Object.entries(values);
    return entries.every(([,value])=>typeof value==="string")?{values:Object.fromEntries(entries) as Record<string,string>,question}:null;
  }catch{return null;}
}
/** judgement: 요약·모니터링이 보여 준 판단. 넘기지 않으면(분석 탭) 요약이 보여 준 판단을 함께 보낸다.
 * 분석 화면(view)에서 물을 때는 그 화면의 결과(readout)도 보낸다. */
export async function askChange(asset:string,key:string,conversation:string,question:string,parent:string|null,signal:AbortSignal,scope:PlaybackScope|null=null,compareLoad=false,pointed:Pointed|null=null,view:string|null=null,readout:AnalysisReadout|null=null,judgement:ScreenJudgement|null=null):Promise<void> {
  const at=pointed?(pointed.axis==="time"?new Date(pointed.at).toISOString():String(Math.round(pointed.at))):null;
  const shown=judgement??shownJudgement(asset,key,scope);
  const reply=await postWrite("/api/v1/phm/explanations/request",{asset_id:asset,change_id:key,conversation_id:conversation,question,...scopeParams(scope),...(parent?{parent_id:parent}:{}),...(compareLoad?{analysis:"same_load"}:{}),...(at?{at}:{}),...(view&&readout?{view,view_snapshot:compactReadout(readout)}:{}),...(shown?{judgement:compactReadout(shown.values)}:{})},signal);
  if(typeof reply.explanation_id!=="string"||reply.status!=="pending"||reply.change_id!==key)throw new Error("질문 접수 결과를 확인하지 못했습니다. 다시 불러오세요.");
}
