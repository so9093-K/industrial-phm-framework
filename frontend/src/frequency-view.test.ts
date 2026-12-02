import assert from "node:assert/strict";
import {test} from "node:test";
import {aroundBand,bandHeadline,bandShares,bandStillRising,comparisonBand,frequencyCells,relativePower} from "./frequency-view.ts";
import type {SpectrumChannel} from "./spectrum.ts";

test("A/B uses one reference even when zooming to a much quieter band",()=>{
  const a=[100,1,.01],b=[10,10,0];
  const reference=Math.max(...a,...b);
  assert.deepEqual(relativePower(a,reference),[0,-20,-40]);
  assert.deepEqual(relativePower(b,reference),[-10,-10,-60]);
  assert.equal(relativePower(a,reference)[2],relativePower(a.slice(2),reference)[0]);
  assert.deepEqual(relativePower([0,0],0),[-60,-60]);
});

test("display bins fill a shared frequency domain without false gaps or axis stretching",()=>{
  const cells=frequencyCells([28.125,90.625,156.25],{from:60,to:170});
  assert.equal(cells[0].index,1);
  assert.equal(cells[0].left,0);
  assert.equal(cells.at(-1)!.left+cells.at(-1)!.width,1);
  assert.equal(cells[0].left+cells[0].width,cells[1].left);
  assert.ok(cells.every(cell=>cell.width>0));
});

test("band choice belongs to the selected channel and retains context around its edges",()=>{
  const channel:SpectrumChannel={id:"x",label:"x",a:[],b:[],bands:[],ratio:27,
    shares:[{from:0,to:794,a:.6,b:.2},{from:800,to:1594,a:.18,b:.63}]};
  assert.equal(comparisonBand(channel)?.from,800);
  assert.equal(comparisonBand(channel,0)?.from,0);
  assert.equal(comparisonBand({...channel,shares:[]}),null);
  assert.deepEqual(aroundBand(channel.shares[1],12800),{from:6,to:2388});
  assert.deepEqual(aroundBand({from:12000,to:12800},12800),{from:11200,to:12800});
});

test("when the vibration grows and one band holds over half of it, the band is said to be where it comes from", () => {
  // 베어링 1-1: 수평 진동 에너지 21배(진폭 약 4.6배), 800–1,594 Hz 비중 17.5% → 63.5%.
  const band = {from: 800, to: 1594, a: 0.175, b: 0.635};
  assert.equal(bandHeadline("수평 진동", band, 21), "수평 진동이 커지면서, 그 절반 이상이 800–1,594 Hz 대역에서 나옵니다.");
  // 크기가 거의 같으면 어디로 옮겨 갔는지만 말한다.
  assert.equal(bandHeadline("수평 진동", band, 1.2), "수평 진동 에너지가 800–1,594 Hz 대역에 몰렸습니다.");
  assert.equal(bandHeadline("수직 진동", {...band, a: 0.6, b: 0.2}, 21), "800–1,594 Hz 대역의 수직 진동 에너지 비중이 줄었습니다.");
});

test("each measurement's band share comes back from the map's decibels", () => {
  const shares = bandShares([100, 900, 2000], [[0, -10, -10], [-10, 0, -10]], {from: 800, to: 1594});
  assert.deepEqual(shares.map(share => Math.round(share * 1000) / 1000), [0.083, 0.833]);
});

test("a band is still rising when its last measurement is well above the rest of the later period", () => {
  const frequencies = [100, 900];
  const rows = [[-10, -30], [-10, -10], [-10, -10], [-10, -9], [-10, 0]];
  const acquisitions = [1, 76, 90, 110, 123];
  const band = {from: 800, to: 1594};
  assert.equal(bandStillRising(frequencies, rows, acquisitions, band, {from: 76, to: 123}, 123), true);
  // 기록 끝이 뒤 기간 밖이거나 마지막 세기가 비슷하면 아니다.
  assert.equal(bandStillRising(frequencies, rows, acquisitions, band, {from: 76, to: 110}, 123), false);
  assert.equal(bandStillRising(frequencies, rows.map((row, i) => i === 4 ? [-10, -9] : row), acquisitions, band, {from: 76, to: 123}, 123), false);
});
