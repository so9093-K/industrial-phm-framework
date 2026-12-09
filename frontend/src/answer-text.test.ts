import assert from "node:assert/strict";
import test from "node:test";
import {answerBlocks, answerParts, freshLink} from "./answer-text.ts";

test("measured values stand out, dates and counts do not", () => {
  const parts = answerParts("수직 진동 RMS가 0.617g에서 2.19 g으로, 약 3.5배가 됐습니다. 10월 4일 72번째 측정부터 226 V입니다.");
  assert.deepEqual(parts.filter((part) => part.emphasis).map((part) => part.text), ["0.617g", "2.19 g", "3.5배", "226 V"]);
  assert.equal(parts.map((part) => part.text).join(""), "수직 진동 RMS가 0.617g에서 2.19 g으로, 약 3.5배가 됐습니다. 10월 4일 72번째 측정부터 226 V입니다.");
  assert.deepEqual(answerParts("값이 없습니다."), [{text: "값이 없습니다.", emphasis: false}]);
});

test("bold markers disappear from answers without changing the words or units", () => {
  const parts = answerParts("**R상 전압**은 226 V입니다.\n\n**전류 22.7 A**");
  assert.deepEqual(parts.filter(part => part.emphasis).map(part => part.text), ["R상 전압", "226 V", "전류 22.7 A"]);
  assert.equal(parts.map(part => part.text).join(""), "R상 전압은 226 V입니다.\n\n전류 22.7 A");
});

test("the same analysis link is not offered twice in a row", () => {
  const thread = [{analysis: "open_compare"}, {analysis: "open_compare"}, {analysis: "open_spectrum"}, {analysis: null}, {analysis: "open_compare"}];
  assert.deepEqual(thread.map((_, index) => freshLink(thread, index)), [true, false, true, false, true]);
});

test("an answer reads as its first line, the reasons as a list and what to do last", () => {
  const blocks = answerBlocks("지금 교체를 준비해야 합니다.\n\n- 진동 7.27 g · 비교 기간 값의 약 10배\n- 기준까지 0.88 g\n\n오늘 안에 정지 계획을 잡아야 합니다.");
  assert.deepEqual(blocks.map(block => [block.kind, block.lines.length]), [["lead", 1], ["list", 2], ["para", 1]]);
  assert.deepEqual(blocks[1].lines[0].map(part => part.text), ["진동 ", "7.27 g", " · 비교 기간 값의 약 ", "10배"]);
  // 모델이 '- ' 없이 빈 줄로 덩어리를 나누고 근거를 줄마다 써도 같은 모양이다.
  const plain = answerBlocks("계속 운전할 수 있습니다.\n\n정격의 86%입니다.\n하루에 +25.3 A씩 오릅니다.\n\n부하가 늘어난 까닭을 확인해야 합니다.");
  assert.deepEqual(plain.map(block => [block.kind, block.lines.length]), [["lead", 1], ["list", 2], ["para", 1]]);
  // 한 문장짜리 답은 그대로 한 문단이다.
  assert.deepEqual(answerBlocks("함께 커진 신호는 수직 진동입니다.").map(block => block.kind), ["para"]);
});

test("math symbols a model sometimes writes read as the screen's arrows", () => {
  const text = answerParts("T상전류가 98.8 $\\rightarrow$ 185 A로, 약 1.9 $\\times$ 늘었습니다.").map(part => part.text).join("");
  assert.equal(text, "T상전류가 98.8 → 185 A로, 약 1.9 × 늘었습니다.");
});
