import {object} from "./writes.ts";
export type ForecastFit={observed:number;modeled:number;gap:number;points:number|null;bucketSeconds:number|null;intervalWidth:number|null;recentLow:number|null;recentHigh:number|null};
/** Values come from one forecast response; no offset is applied to the forecast or its interval. */
export function parseForecastFit(raw:unknown):ForecastFit|null {
  const root=object(raw),model=object(root?.model);
  if(!root||!Array.isArray(root.history)||!Array.isArray(root.forecast)||!root.history.length||!root.forecast.length)return null;
  const observed=root.history.filter((row:unknown)=>Array.isArray(row)&&typeof row[1]==="number"&&Number.isFinite(row[1])).at(-1)?.[1],modeled=root.forecast[0]?.[1];
  if(observed===undefined)return null;
  if(typeof observed!=="number"||!Number.isFinite(observed)||typeof modeled!=="number"||!Number.isFinite(modeled))throw new Error("예측 시작값과 마지막 구간 평균을 확인할 수 없습니다.");
  const history=root.history.filter((row:unknown)=>Array.isArray(row)&&typeof row[1]==="number"&&Number.isFinite(row[1]));
  const coordinate=(value:unknown)=>typeof value==="string"?Date.parse(value):typeof value==="number"?value:NaN;
  const from=coordinate(root.forecast[0]?.[0]),to=coordinate(root.forecast.at(-1)?.[0]);
  const window=history.filter((row:unknown[])=>coordinate(row[0])>=from-2*(to-from)&&coordinate(row[0])<=from).map((row:unknown[])=>row[1] as number);
  return {recentLow:window.length?Math.min(...window):null,recentHigh:window.length?Math.max(...window):null,observed,modeled,gap:modeled-observed,points:typeof model?.points==="number"?model.points:null,
    bucketSeconds:typeof root.bucket_seconds==="number"?root.bucket_seconds:null,
    intervalWidth:typeof model?.interval_width==="number"?model.interval_width:null};
}

/** Compare errors with a numerical tolerance; a round-off residual does not defeat a zero-error baseline. */
export function worseThanPersistence(check:{error:number;naive:number}|undefined):boolean {
  return !!check && check.error-check.naive > 1e-9*Math.max(1,check.error,check.naive);
}

/** Whether the last measurement sits farther from the forecast's start than the whole range the
 * forecast gives there: the forecast then begins from a level the record has already left. */
export function apartFromStart(observed:number,start:{estimate:number;lower:number|null;upper:number|null}|undefined):boolean {
  if(!start||start.lower===null||start.upper===null)return false;
  return Math.abs(observed-start.estimate)>start.upper-start.lower;
}

/** The forecast cannot follow the record: it did worse than repeating the last value on the past,
 * and its start lies farther from the last measurement than its own range there. */
export function forecastApart(fit:ForecastFit|null,start:{estimate:number;lower:number|null;upper:number|null}|undefined,
  checks:{error:number;naive:number}[]=[]):boolean {
  return worseThanPersistence(checks[0])&&fit!==null&&apartFromStart(fit.observed,start);
}

/** This is a visible-range comparison, not a claim about future prediction error. */
export function outsideRecentRange(fit:ForecastFit):boolean {
  const tolerance=1e-9*Math.max(1,Math.abs(fit.observed),Math.abs(fit.modeled));
  return fit.recentLow!==null&&fit.recentHigh!==null&&(fit.modeled<fit.recentLow-tolerance||fit.modeled>fit.recentHigh+tolerance);
}

/** Compare the two halves of the forecast line so temporary peaks do not decide its direction. */
export function forecastMovement(values: readonly number[]): {low: number; high: number; direction: "up" | "down" | "level"} | null {
  if (!values.length) return null;
  const low = Math.min(...values), high = Math.max(...values);
  const half = Math.floor(values.length / 2);
  const mean = (points: readonly number[]) => points.reduce((sum, value) => sum + value, 0) / points.length;
  const difference = half ? mean(values.slice(-half)) - mean(values.slice(0, half)) : 0;
  // A shift smaller than the fluctuations of the line should read as up-and-down movement.
  const tolerance = Math.max((high - low) / 2, 1e-9 * Math.max(1, Math.abs(low), Math.abs(high)));
  const direction = Math.abs(difference) <= tolerance ? "level" : difference > 0 ? "up" : "down";
  return {low, high, direction};
}
