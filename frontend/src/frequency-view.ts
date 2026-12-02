import type {BandShare, SpectrumChannel} from "./spectrum.ts";
import {subject} from "./change-story.ts";
export type FrequencyRange = {from:number;to:number};
export const frequencyLabel=(value:number)=>value.toLocaleString("ko-KR",{maximumSignificantDigits:4});


/** A band's energy share is a different quantity from the total energy ratio. */
export function comparisonBand(channel:SpectrumChannel,from:number|null=null):BandShare|null {
  return channel.shares.find(band=>band.from===from)
    ?? [...channel.shares].sort((a,b)=>Math.abs(b.b-b.a)-Math.abs(a.b-a.a))[0] ?? null;
}
export function aroundBand(band:FrequencyRange,nyquist:number):FrequencyRange {
  const padding=Math.max(band.to-band.from,nyquist/200);
  return {from:Math.max(0,band.from-padding),to:Math.min(nyquist,band.to+padding)};
}
/** Keep this reference over the FULL A/B arrays when the frequency axis is zoomed. */
export function relativePower(values:number[],reference:number,floor=-60):number[] {
  return values.map(value=>reference>0?Math.max(floor,10*Math.log10(Math.max(value,1e-300)/reference)):floor);
}
/** Binned display frequencies are not perfectly equidistant. Preserve their extents in a
 * shared domain rather than stretching selected array indices to fit the chart. */
export function frequencyCells(frequencies:number[],domain:FrequencyRange):{index:number;left:number;width:number}[] {
  if(domain.to<=domain.from)return [];
  return frequencies.flatMap((value,index)=>{
    const previous=frequencies[index-1],next=frequencies[index+1];
    const from=previous===undefined?0:(previous+value)/2,to=next===undefined?Infinity:(value+next)/2;
    const left=Math.max(domain.from,from),right=Math.min(domain.to,to);
    return right>left?[{index,left:(left-domain.from)/(domain.to-domain.from),width:(right-left)/(domain.to-domain.from)}]:[];
  });
}

/** 측정마다 한 대역이 차지한 에너지 비중(0~1). 지도의 dB는 행마다 같은 기준이라, 거듭제곱으로 되돌려 행 안에서 나눈다. */
export function bandShares(frequencies:number[],rows:number[][],band:FrequencyRange):number[] {
  return rows.map(row=>{
    let inside=0,all=0;
    row.forEach((decibels,index)=>{const power=10**(decibels/10);all+=power;if(frequencies[index]>=band.from&&frequencies[index]<band.to)inside+=power;});
    return all>0?inside/all:0;
  });
}

/** 주파수 비교의 현상 문장. 진동이 커지면서 한 대역이 절반을 넘게 되면, 그 대역이 커진 진동의 출처라고 바로 말한다. */
export function bandHeadline(label:string,band:BandShare,energyRatio:number|null):string {
  // 전체 에너지 비의 제곱근이 진폭 비다. 1.5배 이상이면 진동이 커진 것이다.
  const grew=energyRatio!==null&&Math.sqrt(energyRatio)>=1.5;
  const range=frequencyLabel(band.from)+"–"+frequencyLabel(band.to)+" Hz";
  if(band.b<band.a)return range+" 대역의 "+label+" 에너지 비중이 줄었습니다.";
  return grew&&band.b>=.5?subject(label)+" 커지면서, 그 절반 이상이 "+range+" 대역에서 나옵니다.":label+" 에너지가 "+range+" 대역에 몰렸습니다.";
}

/** 뒤 기간이 기록 끝까지 이어지고, 마지막 측정에서 그 대역의 세기가 뒤 기간 다른 측정(셋 이상)의 중앙값보다 1.5배 넘게 크면
 * 그 대역의 진동은 아직 커지는 중이다. 지도의 dB는 모든 행이 같은 기준이라 행끼리 세기를 견줄 수 있다. */
export function bandStillRising(frequencies:number[],rows:number[][],acquisitions:number[],band:FrequencyRange,span:FrequencyRange,last:number):boolean {
  if(span.to<last||acquisitions.at(-1)!==last)return false;
  const power=rows.map(row=>row.reduce((sum,decibels,index)=>frequencies[index]>=band.from&&frequencies[index]<band.to?sum+10**(decibels/10):sum,0));
  const before=power.filter((_,row)=>acquisitions[row]>=span.from&&acquisitions[row]<last).sort((x,y)=>x-y);
  if(before.length<3)return false;
  const middle=before.length%2?before[(before.length-1)/2]:(before[before.length/2-1]+before[before.length/2])/2;
  return power.at(-1)!>=1.5*middle;
}
