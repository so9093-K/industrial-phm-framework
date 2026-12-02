/** Display real timestamps in Korean standard time, regardless of the browser's locale or zone. */
export const SEOUL = "Asia/Seoul";
const KST_OFFSET = "+09:00";
export const KST_OFFSET_MS = 9 * 60 * 60 * 1000;

type DateInput = string | number | Date;
type Zone = typeof SEOUL | "UTC";
type Precision = "minute" | "second" | "millisecond";
const clocks = new Map<string, Intl.DateTimeFormat>();

function render(at: DateInput, key: string, options: Intl.DateTimeFormatOptions): string {
  const date = new Date(at);
  if (!Number.isFinite(date.getTime())) return "시각 해석 불가";
  let formatter = clocks.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("ko-KR", options);
    clocks.set(key, formatter);
  }
  return formatter.format(date);
}

/** Numeric calendar dates for full timestamps and graph ticks. */
export function dateLabel(at: DateInput, year = true, zone: Zone = SEOUL): string {
  return render(at, `date:${zone}:${year}`, {
    timeZone: zone, year: year ? "numeric" : undefined, month: "numeric", day: "numeric",
  });
}

export function timeLabel(at: DateInput, precision: Precision = "minute", zone: Zone = SEOUL): string {
  return render(at, `time:${zone}:${precision}`, {
    timeZone: zone, hourCycle: "h23", hour: "2-digit", minute: "2-digit",
    second: precision !== "minute" ? "2-digit" : undefined,
    fractionalSecondDigits: precision === "millisecond" ? 3 : undefined,
  });
}

/** A full timestamp on screen: the same form as every other moment ('10월 22일(목) 23:59:08'), with
 * seconds unless the caller asks for minutes. Graph ticks keep their short numeric dates (timeTicks). */
export function dateTime(at: DateInput | null, precision: Precision = "second"): string {
  return clockText(at, precision);
}

export function dateTimeRange(from: DateInput, to: DateInput, precision: Precision = "second"): string {
  const end = dateLabel(from) === dateLabel(to) ? timeLabel(to, precision) : clockText(to, precision);
  return clockText(from, precision) + " ~ " + end;
}

export function dayText(at: DateInput, weekday = false): string {
  return render(at, `day:${weekday}`, {timeZone: SEOUL, month: "long", day: "numeric",
    weekday: weekday ? "short" : undefined}).replace(" (", "(");
}

/** 서울 날짜의 연도: '2021년'. 저장된 기록은 언제의 기록인지 연도가 있어야 읽힌다. */
export function yearText(at: DateInput): string {
  return render(at, "year", {timeZone: SEOUL, year: "numeric"});
}

/** A moment in a record, written the same way on every screen: '10월 22일(목) 23:59'. */
export function clockText(at: DateInput | null, precision: Precision = "minute"): string {
  if (at === null) return "기록 없음";
  if (!Number.isFinite(new Date(at).getTime())) return "시각 해석 불가";
  return dayText(at, true) + " " + timeLabel(at, precision);
}

/** When the screen last read its list (today's clock): the time alone today, with its day otherwise. */
export function refreshedText(at: DateInput | null, now: DateInput = Date.now()): string {
  if (at === null) return "기록 없음";
  return dateLabel(at) === dateLabel(now) ? timeLabel(at) : clockText(at);
}

export function spanText(from: number, to: number): string {
  return clockText(from) + " ~ " + (dateLabel(from) === dateLabel(to) ? timeLabel(to) : clockText(to));
}

/** Machine-readable local form values are separate from the displayed date. */
export function kstInput(at: string | number, precision: "minute" | "second" = "minute"): string {
  const time = typeof at === "number" ? at : Date.parse(at);
  return Number.isFinite(time) ? new Date(time + KST_OFFSET_MS).toISOString().slice(0, precision === "minute" ? 16 : 19) : "";
}

export function kstInstant(value: string): string {
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value);
  if (!match) throw new Error("시각 형식을 확인하세요.");
  const local = match[1] + "T" + match[2] + ":" + match[3] + ":" + (match[4] ?? "00");
  const result = local + KST_OFFSET;
  if (kstInput(result, "second") !== local) throw new Error("시각 형식을 확인하세요.");
  return result;
}

const DAY_MS = 86_400_000;
/** 서울 날짜로 토요일 0시부터 월요일 0시까지의 주말 가운데 [from, to)에 걸친 부분. 그래프에 옅게 칠해
 * 주말마다 멈추는 설비의 0 A가 주말에 있다는 것을 범례를 읽지 않고도 보게 한다. */
export function weekendSpans(from: number, to: number): {from: number; to: number}[] {
  const spans: {from: number; to: number}[] = [];
  // 1970년 1월 1일(목)이 0번째 날이다. 월요일을 0으로 세면 (날 + 3) % 7, 토요일은 5.
  for (let day = Math.floor((from + KST_OFFSET_MS) / DAY_MS) - 1; day * DAY_MS - KST_OFFSET_MS < to; day++) {
    if ((day + 3) % 7 !== 5) continue;
    const start = day * DAY_MS - KST_OFFSET_MS, end = start + 2 * DAY_MS;
    if (end > from) spans.push({from: Math.max(start, from), to: Math.min(end, to)});
  }
  return spans;
}
