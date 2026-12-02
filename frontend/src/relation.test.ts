import assert from "node:assert/strict";
import {test} from "node:test";
import {movedAtSameX,parseRelation,sameXRanges} from "./relation.ts";
import {relationMessage, sameXText} from "./analysis-messages.ts";
const good=()=>({
  schema_version:1,asset_id:"motor",kind:"history",x:"current",y:"voltage",
  pairing:"same-source-point-and-timestamp",
  groups:[
    {period:"a",source_id:"src-1",measurement_point_id:"p1",meaning_id:"hash1",
     x_unit:"A",y_unit:"V",x_usable_count:4,y_usable_count:4,pair_count:2,
     pearson:0.8,spearman:0.9,sampled:false,
     points:[["2026-10-01T00:00:00Z",1,2],["2026-10-01T00:01:00Z",2,3]]},
    {period:"a",source_id:"src-2",measurement_point_id:"p2",meaning_id:"hash2",
     x_unit:"A",y_unit:"V",x_usable_count:2,y_usable_count:2,pair_count:1,
     pearson:null,spearman:null,sampled:false,points:[["2026-10-01T00:02:00Z",3,4]]},
  ],
});
test("only exact asset/channels and same-source-point-timestamp pairing",()=>{
  const p=parseRelation(good(),"motor","current","voltage");
  assert.equal(p.groups.length,2);
  assert.notEqual(p.groups[0].id,p.groups[1].id);
  assert.throws(()=>parseRelation(good(),"other","current","voltage"),/맞지 않아/);
  assert.throws(()=>parseRelation({...good(),pairing:"nearest-time"},"motor","current","voltage"),/맞지 않아/);
  assert.throws(()=>parseRelation(good(),"motor","current","current"),/맞지 않아/);
});
test("missing/unreliable correlation stays unavailable and is not zero",()=>{
  const p=parseRelation(good(),"motor","current","voltage");
  assert.equal(p.groups[1].pearson,null);
  assert.equal(p.groups[0].pearson,0.8);
  assert.equal(p.groups[1].points[0].x,3);
});
test("the relation explanation preserves a sub-volt difference at a 225 V level",()=>{
  const compared=sameXText({shown:{low:225.1688,high:225.6334,
    a:{median:224.6225,q1:224.553,q3:224.7175},b:{median:224.4075}},outside:1,total:1},
  {name:"R상전압",unit:"V"},{name:"S상전압",unit:"V"});
  assert.match(compared,/225\.17~225\.63 V/);
  assert.match(compared,/224\.62 → 224\.41 V/);
});
test("reject mixed or invalid pair evidence",()=>{
  const duplicated=good();
  duplicated.groups.push({...duplicated.groups[0]});
  assert.throws(()=>parseRelation(duplicated,"motor","current","voltage"),/중복/);
  const invalid=good();
  invalid.groups[0].pair_count=1;
  assert.throws(()=>parseRelation(invalid,"motor","current","voltage"),/측정 짝 수/);
  const badCoefficient=good();
  badCoefficient.groups[0].pearson=1.4;
  assert.throws(()=>parseRelation(badCoefficient,"motor","current","voltage"),/계수/);
  const badTime=good();
  badTime.groups[0].points[0][0]="2026-10-01";
  assert.throws(()=>parseRelation(badTime,"motor","current","voltage"),/시각/);
});

test("y is compared at the same x, and a shift there is said even when the correlation held",()=>{
  const range=(bin:number,low:number,high:number,pairs:number,median:number,q1:number,q3:number)=>
    ({bin,x_low:low,x_high:high,pair_count:pairs,y_median:median,y_q1:q1,y_q3:q3});
  const body=good();
  const a={...body.groups[0],pair_count:9000,by_x:[range(0,8.1,10.6,985,222,222,223),range(1,10.6,13,350,222,221,223),
    range(4,29.8,32.5,4762,220,219,221),range(5,32.5,35,400,220,219,221)]};
  const b={...a,period:"b",by_x:[range(0,8.1,10.6,270,227,226,228),range(1,10.6,13,116,222.5,222,223),
    range(4,29.8,32.5,581,224,223,225),range(5,32.5,35,15,224,223,225)]};
  const relation=parseRelation({...body,groups:[a,b]},"motor","current","voltage");
  const [ga,gb]=relation.groups;
  // A range with too few pairs on one side is not compared.
  const ranges=sameXRanges(ga,gb);
  assert.deepEqual(ranges.map(item=>[item.low,item.high]),[[8.1,10.6],[10.6,13],[29.8,32.5]]);
  // The best supported of the ranges that moved is quoted, with how many moved.
  const moved=movedAtSameX(ranges)!;
  assert.deepEqual([moved.shown.low,moved.outside,moved.total],[29.8,2,3]);
  // 요약이 약 11 A 운전(1~26 A)에서 찾은 변화라면 그 수준의 범위만 견줘, 요약과 같은 값을 말한다.
  const inBand=movedAtSameX(ranges,{low:1,high:26})!;
  assert.deepEqual([inBand.shown.low,inBand.shown.b.median,inBand.outside,inBand.total],[8.1,227,1,2]);
  // Inside A's middle 50% everywhere is no shift; responses without ranges compare nothing.
  assert.equal(movedAtSameX(ranges.filter(item=>item.low===10.6)),null);
  assert.deepEqual(parseRelation(good(),"motor","current","voltage").groups[0].byX,[]);
  const broken={...body,groups:[{...a,by_x:[range(0,4.2,10.6,400,222,223,221)]}]};
  assert.throws(()=>parseRelation(broken,"motor","current","voltage"),/같은 범위 비교/);
});

test("a relation is said as the tendency it shows, not as the shape of the plot", () => {
  const side = (pearson: number) => ({pearson, spearman: pearson, pairs: 200});
  const labels = {x: "T상전류", y: "R상무효전력"};
  // '높을 때 높고 낮을 때 낮다'에서 한 걸음 나아간 결론: 오르면 같이 오르는 경향.
  const same = relationMessage("x", "y", side(0.95), side(0.96), null, [], null, undefined, labels)!;
  assert.match(same.headline, /^두 기간 모두 T상전류가 오르면 R상무효전력도 같이 오르는 경향이 있습니다\./);
  const opposite = relationMessage("x", "y", side(-0.8), side(-0.82), null, [], null, undefined, labels)!;
  assert.match(opposite.headline, /T상전류가 오르면 R상무효전력은 내려가는 경향이 있습니다/);
});
