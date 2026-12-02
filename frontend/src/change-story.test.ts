import assert from "node:assert/strict";
import {test} from "node:test";
import {changeEnded, changeSentence, lastNumber, quantityName, toward, versusStart} from "./change-story.ts";

test("a change that ended well before the record's end is told apart from one that reached it", () => {
  // 마지막 두 구간 안에서 끝났으면 기록 끝까지 이어진 변화다.
  assert.notEqual(changeEnded("2020-10-05T07:31:42+09:00", "2020-10-22T23:59:09+09:00", 3196.7), null);
  assert.equal(changeEnded("2020-10-22T22:30:00+09:00", "2020-10-22T23:59:09+09:00", 3196.7), null);
  assert.equal(changeEnded("2020-10-05T07:31:42+09:00", null, 60), null);
});

test("a period name takes 으로 after a closed syllable and 로 after an open one or ㄹ", () => {
  assert.equal(toward("초기"), "초기로");
  assert.equal(toward("변화 구간"), "변화 구간으로");
  assert.equal(toward("기간 A"), "기간 A로");
  assert.equal(toward("직전 구간"), "직전 구간으로");
  assert.equal(toward("1번 측정"), "1번 측정으로");
  assert.equal(toward("레일"), "레일로");
});

test("a multiple reads with one decimal everywhere, like the monitor card", () => {
  // 서버가 '비교 기간 값의 약 10.1배'라고 쓰는 값을 화면 일부가 '10배'로 줄이면 같은 값에 표기가 둘이 된다.
  assert.equal(versusStart(7.268, 0.716, "g"), "비교 기간 값의 약 10.2배");
  assert.equal(versusStart(3.3, 0.716, "g"), "비교 기간 값의 약 4.6배");
  const facts = {label: "수평 진동 RMS", unit: "g", direction: "up" as const, reference: 0.716, typical: 3.3};
  assert.deepEqual(lastNumber(facts, 7.268, "마지막 측정 · 123번째 측정"),
    {caption: "마지막 측정 · 123번째 측정", value: "7.27 g", note: "비교 기간 값의 약 10.2배"});
});

test("a change is said with the quantity people call it, the signal named below it", () => {
  assert.equal(quantityName("R상전압"), "전압");
  assert.equal(quantityName("전류평균"), "전류");
  assert.equal(quantityName("수평 진동 크기 (RMS)"), "진동");
  assert.equal(changeSentence("R상전압", 226.27, 222.01, "V", true), "전압이 4.26 V(1.9%) 높아졌습니다.");
  assert.equal(changeSentence("수평 진동 크기 (RMS)", 7.27, 0.716, "g", true), "진동이 비교 기간 값의 약 10.2배로 커졌습니다.");
  assert.equal(changeSentence("전류평균", 27, 30, "A", false), "전류가 3 A(10%) 낮아졌습니다.");
  assert.equal(changeSentence("전류평균", 20, 30, "A", false), "전류가 비교 기간 값의 약 67%로 낮아졌습니다.");
});
