import assert from "node:assert/strict";
import {test} from "node:test";
import {clockText, dateTime, dateTimeRange, kstInput, kstInstant, refreshedText, spanText, timeLabel, weekendSpans, yearText} from "./date-format.ts";

test("records and form inputs agree on the Seoul date, including the year boundary", () => {
  const before = "2020-12-31T14:59:59Z", after = "2020-12-31T15:00:01Z";
  assert.equal(dateTime(before), "12월 31일(목) 23:59:59");
  assert.equal(dateTime(after, "minute"), "1월 1일(금) 00:00");
  assert.equal(dateTimeRange(before, after), "12월 31일(목) 23:59:59 ~ 1월 1일(금) 00:00:01");
  assert.equal(kstInput(after, "second"), "2021-01-01T00:00:01");
  assert.equal(Date.parse(kstInstant(kstInput(after, "second"))), Date.parse(after));
  assert.equal(timeLabel(after, "second", "UTC"), "15:00:01");
  assert.equal(clockText(after), "1월 1일(금) 00:00");
  assert.match(spanText(Date.parse(before), Date.parse(after)), /12월 31일.*1월 1일/);
  assert.throws(() => kstInstant("2021-02-30T01:00"), /시각 형식/);
});

test("a moment in a record reads the same on every screen; the list refresh is today's clock", () => {
  assert.equal(clockText("2020-10-22T14:59:00Z"), "10월 22일(목) 23:59");
  assert.equal(clockText("2020-10-22T14:59:08Z", "second"), "10월 22일(목) 23:59:08");
  const now = Date.parse("2026-11-26T11:36:00Z");
  assert.equal(refreshedText("2026-11-26T11:36:12Z", now), "20:36");
  assert.equal(refreshedText("2026-11-25T11:36:12Z", now), "11월 25일(수) 20:36");
  assert.equal(refreshedText(null, now), "기록 없음");
});

test("weekends run from Saturday 0:00 to Monday 0:00 in Seoul and are cut to the range asked", () => {
  const at = (text: string) => Date.parse(text);
  // 2020년 11월 3일(화)부터 12월 5일(토) 23:59까지: 토·일이 다섯 번, 마지막은 토요일 하루만.
  const spans = weekendSpans(at("2020-11-03T00:00:00+09:00"), at("2020-12-05T23:59:00+09:00"));
  assert.equal(spans.length, 5);
  assert.deepEqual(spans[0], {from: at("2020-11-07T00:00:00+09:00"), to: at("2020-11-09T00:00:00+09:00")});
  assert.deepEqual(spans.at(-1), {from: at("2020-12-05T00:00:00+09:00"), to: at("2020-12-05T23:59:00+09:00")});
  // 일요일 낮에 시작하면 그 주말의 남은 부분부터.
  assert.deepEqual(weekendSpans(at("2020-11-08T12:00:00+09:00"), at("2020-11-10T00:00:00+09:00")),
    [{from: at("2020-11-08T12:00:00+09:00"), to: at("2020-11-09T00:00:00+09:00")}]);
});

test("a stored record's year is read on the Seoul calendar", () => {
  // 서울 시각으로는 이미 새해다.
  assert.equal(yearText(Date.parse("2020-12-31T15:30:00Z")), "2021년");
  assert.equal(yearText("2021-02-03T14:59:00Z"), "2021년");
});
