import assert from "node:assert/strict";
import {test} from "node:test";
import {forecastApart,forecastMovement,parseForecastFit,worseThanPersistence,outsideRecentRange} from "./forecast-fit.ts";
import {forecastMessage} from "./analysis-messages.ts";

test("repeated swings are distinct from a sustained rise or fall in the forecast", () => {
  assert.deepEqual(forecastMovement([49, 61, 49, 61, 49, 61, 49, 61]), {low: 49, high: 61, direction: "level"});
  assert.equal(forecastMovement([49, 52, 54, 57, 61])?.direction, "up");
  assert.equal(forecastMovement([61, 57, 54, 52, 49])?.direction, "down");
  assert.equal(forecastMovement([50, 50, 61, 50])?.direction, "level");
});

test("the model start gap remains an observed difference, without offsetting its forecast",()=>{
  const raw={history:[["2026-11-05T00:00:00Z",42.96],["missing",null]],forecast:[["2026-11-05T00:00:00Z",50.99,38.65,64.58],["2026-11-05T01:00:00Z",50.97,37,64]],bucket_seconds:3196.749,model:{points:1000,interval_width:0.8}};
  const fit=parseForecastFit(raw)!;
  assert.equal(fit.observed,42.96);
  assert.equal(fit.modeled,50.99);
  assert.ok(Math.abs(fit.gap-8.03)<1e-10);
  assert.equal(outsideRecentRange(fit),true);
  assert.equal(fit.bucketSeconds,3196.749);
  assert.equal(raw.forecast[0][1],50.99);
  assert.equal(worseThanPersistence({error:1e-12,naive:0}),false);
  assert.equal(worseThanPersistence({error:8,naive:0.5}),true);
  const told=forecastMessage({last:42.96,end:{estimate:50.97,lower:37.14,upper:64.43},unit:null,horizon:"1시간 뒤",
    checks:[{points:5,error:8,naive:0.5,coverage:1}]});
  assert.match(told.headline,/마지막 값이 계속된다고 가정했을 때보다 모델 예측의 오차가 컸습니다/);
  assert.match(told.meaning!,/42.96|43/);
});


test("the fitted start gap is separate from movement during the forecast horizon",()=>{
  const message=forecastMessage({last:42.96,start:50.99,end:{estimate:50.97,lower:37,upper:64},unit:null,horizon:"1시간 뒤",checks:[]});
  assert.match(message.meaning!,/예측값은 이 기간 동안 -0.02만큼 변합니다/);
  assert.match(message.meaning!,/모델 시작값의 차이는 8.03/);
});

test("a forecast that starts far from the last measurement and did worse than repeating it is not drawn", () => {
  // 베어링 1-1: 마지막 측정 7.27 g, 예측 시작 4.49 g(범위 4.2~4.8 g), 과거 검증 오차가 단순 지속보다 컸다.
  const fit = {observed: 7.27, modeled: 4.49, recentLow: null, recentHigh: null} as never;
  const start = {estimate: 4.49, lower: 4.2, upper: 4.8};
  assert.equal(forecastApart(fit, start, [{error: 1.2, naive: 0.4}]), true);
  assert.equal(forecastApart(fit, start, [{error: 0.3, naive: 0.4}]), false, "과거에 단순 지속보다 나았던 예측은 그린다");
  assert.equal(forecastApart(fit, {estimate: 7.1, lower: 6.8, upper: 7.6}, [{error: 1.2, naive: 0.4}]), false);
});
