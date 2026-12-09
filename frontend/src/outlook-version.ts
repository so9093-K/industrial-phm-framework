import {currentPlayback, scopeParams} from "./record-playback.ts";
/** 전망 결과가 서버의 지금 계산과 같은지: 판단·메모와 저장한 전망은 화면이 계산한 그 결과에만 붙는다. */
import {parseOutlookSettings,type Projection} from "./projections.ts";
import type {AcquisitionProjection} from "./acquisition-outlook.ts";
export type OutlookProjection=Projection|AcquisitionProjection;
const isAcquisition=(p:OutlookProjection):p is AcquisitionProjection=>"featureId" in p;
export class OutlookEvidenceChanged extends Error {}

function object(raw:unknown):Record<string,unknown>|null{
  return raw!==null&&typeof raw==="object"&&!Array.isArray(raw)?raw as Record<string,unknown>:null;
}

/** Python urlencode(sorted(selection.items())) is the authoritative identity. */
export function outlookSelection(projection:OutlookProjection):string{
  if(!/^[a-f0-9]{64}$/.test(projection.dataVersion)
    ||!projection.outlookSettings||!projection.assetId
    ||!(isAcquisition(projection)?projection.featureId:projection.channel)
    ||!["upper","lower"].includes(projection.conditions.direction))
    throw new Error("전망 결과의 계산 조건을 확인할 수 없습니다.");
  const entries:Record<string,string>={
    asset_id:projection.assetId,
    kind:isAcquisition(projection)?"acquisition":"history",
    series:isAcquisition(projection)?projection.featureId:projection.channel,
    direction:projection.conditions.direction,data_version:projection.dataVersion,
    changepoint_prior_scale:String(projection.outlookSettings.changepointPriorScale),
    changepoint_range:String(projection.outlookSettings.changepointRange),
    seasonality:projection.outlookSettings.seasonality,
  };
  Object.assign(entries,scopeParams(currentPlayback()));
  if(!isAcquisition(projection)&&projection.recordKey)entries.record_key=projection.recordKey;
  if(isAcquisition(projection)){
    entries.source_id=projection.sourceId;
    entries.binding_id=projection.bindingId;
    entries.measurement_version=projection.measurementVersion;
    entries.time_basis=projection.timeBasis;
    if(projection.recordedPeriod!==null)
      entries.recorded_period_seconds=String(projection.recordedPeriod);
    if(projection.assumedPeriod!==null)
      entries.assumed_period_seconds=String(projection.assumedPeriod);
  }
  if(projection.outlookSettings.trainingPoints!==null)
    entries.training_points=String(projection.outlookSettings.trainingPoints);
  if(projection.conditions.management!==null)
    entries.management_limit=String(projection.conditions.management);
  if(projection.conditions.end!==null)
    entries.end_limit=String(projection.conditions.end);
  const query=new URLSearchParams();
  for(const key of Object.keys(entries).sort())query.set(key,entries[key]);
  return query.toString();
}
function requestArgs(projection:OutlookProjection):Record<string,string>{
  return Object.fromEntries(new URLSearchParams(outlookSelection(projection)));
}

/** The outlook is recomputed by the server; a changed data version invalidates the
 * cached measurement projection even when the original last timestamp did not move. */
export function verifyOutlookVersion(raw:unknown,projection:OutlookProjection):void{
  const root=object(raw),conditions=object(root?.conditions);
  const actualSettings=parseOutlookSettings(root?.settings);
  const expectedSettings=projection.outlookSettings;
  const acquisition=isAcquisition(projection);
  const stream=acquisition?projection.featureId:projection.channel;
  const expectedKind=acquisition?"acquisition":"history";
  const expectedAxis=acquisition?"acquisition":"time";
  const acquireMatches=!acquisition||(
    root?.binding_id===projection.bindingId
    &&root?.time_basis===projection.timeBasis
    &&root?.recorded_period_seconds===projection.recordedPeriod
    &&root?.assumed_period_seconds===projection.assumedPeriod
    &&root?.period_seconds===projection.effectivePeriod
    &&object(root?.record)?.first===projection.record.first
    &&object(root?.record)?.last===projection.record.last
    &&object(root?.record)?.points===projection.record.points
    &&object(root?.search)?.acquisitions===projection.searchCount
    &&object(root?.search)?.until===projection.searchUntil
  );
  if(!root||root.schema_version!==1||root.asset_id!==projection.assetId
    ||root.kind!==expectedKind||root.series!==stream||root.axis!==expectedAxis
    ||(!acquisition&&(root.record_key??undefined)!==projection.recordKey)
    ||root.source_id!==projection.sourceId
    ||(root.measurement_point_id??null)!==(acquisition?null:projection.pointId)
    ||!acquireMatches
    ||root.measurement_version!==projection.measurementVersion
    ||root.data_version!==projection.dataVersion
    ||!actualSettings||!expectedSettings
    ||actualSettings.changepointPriorScale!==expectedSettings.changepointPriorScale
    ||actualSettings.changepointRange!==expectedSettings.changepointRange
    ||actualSettings.trainingPoints!==expectedSettings.trainingPoints
    ||actualSettings.seasonality!==expectedSettings.seasonality
    ||!conditions||conditions.direction!==projection.conditions.direction
    ||conditions.management!==projection.conditions.management
    ||conditions.end!==projection.conditions.end)
    throw new OutlookEvidenceChanged(
      "계산 후 데이터나 계산 조건이 바뀌어 이전 결과를 숨겼습니다. 다시 계산하세요."
    );
}

async function fetchJson(url:string,signal:AbortSignal):Promise<unknown>{
  const response=await fetch(url,{signal,cache:"no-store",credentials:"same-origin"});
  if(!response.ok)throw new Error(response.status===404||response.status===422
    ?"이 전망 결과를 찾을 수 없습니다.":"전망 결과를 다시 확인하지 못했습니다.");
  return await response.json() as unknown;
}
export async function assertCurrentVersion(projection:OutlookProjection,signal:AbortSignal):Promise<void>{
  const query=new URLSearchParams(requestArgs(projection));
  for(const key of ["data_version","source_id","binding_id","measurement_version",
    "time_basis","recorded_period_seconds"])query.delete(key);
  const body=await fetchJson("/api/v1/outlook?"+query,signal);
  verifyOutlookVersion(body,projection);
}
