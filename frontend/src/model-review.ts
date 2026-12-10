/** A person's review of one stored model result: whether one is open, and asking for one. */
import type {ModelBinding,ModelRun} from "./model-evidence.ts";
import {object,postReviewWrite,OutcomeUnknown,type ReviewStatus} from "./review-writes.ts";

export type ModelReview={findingId:string|null;status:ReviewStatus|null};

async function read(url:string,signal:AbortSignal,failure:string):Promise<unknown>{
  const response=await fetch(url,{signal,cache:"no-store",credentials:"same-origin"});
  if(!response.ok){
    // A refused read is finished here; an unread body would keep the request open.
    await response.body?.cancel().catch(()=>{});
    throw new Error(failure);
  }
  return await response.json() as unknown;
}
const query=(binding:ModelBinding,run:ModelRun)=>new URLSearchParams(
  {binding_id:binding.bindingId,position:String(run.position)});

export function parseModelReview(raw:unknown):ModelReview{
  const root=object(raw);
  if(!root||(root.finding_id!==null&&typeof root.finding_id!=="string"))
    throw new Error("모델 결과의 검토 상태를 확인할 수 없습니다.");
  if(root.finding_id===null)return {findingId:null,status:null};
  if(!["open","acknowledged","closed"].includes(String(root.status)))
    throw new Error("모델 결과의 검토 상태를 확인할 수 없습니다.");
  return {findingId:root.finding_id as string,status:root.status as ReviewStatus};
}

export async function readModelReview(
  binding:ModelBinding,run:ModelRun,signal:AbortSignal,
):Promise<ModelReview>{
  return parseModelReview(await read("/api/v1/phm/review?"+query(binding,run),signal,
    "검토 상태를 불러오지 못했습니다."));
}

/** Asks for a human review of this exact stored result; the same request is idempotent. */
export async function requestModelReview(binding:ModelBinding,run:ModelRun,signal:AbortSignal):Promise<string>{
  // 모델 결과의 AI 해설은 대화창으로 옮겼다. 검토는 해설 없이 결과 자체에 남긴다.
  const result=await postReviewWrite("/api/v1/phm/reviews/request",
    {binding_id:binding.bindingId,position:run.position,explanation_id:null},signal);
  if(result.analysis_run_id!==run.runId||typeof result.finding_id!=="string")
    throw new OutcomeUnknown("검토 요청 응답의 대상이 요청과 다릅니다. 정비 검토함에서 확인하세요.");
  return result.finding_id;
}
