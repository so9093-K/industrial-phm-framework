/** Value-axis ticks for the measurement charts: a few round values inside the drawn range,
 * placed in the chart's own vertical coordinates and labelled with the measurement's unit. */

export type Tick = {value: number; y: number};

/** Round steps (1, 2, 2.5, 5 × 10ⁿ) giving about `count` ticks between lo and hi. */
export function niceTicks(lo: number, hi: number, count = 4): number[] {
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) return [];
  const raw = (hi - lo) / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(raw));
  const within = (step: number) => {
    const ticks: number[] = [];
    for (let value = Math.ceil(lo / step) * step; value <= hi + step * 1e-9; value += step) {
      ticks.push(Number.parseFloat(value.toPrecision(12)));
    }
    return ticks;
  };
  let step = [1, 2, 2.5, 5, 10].map((f) => f * power).find((candidate) => candidate >= raw) ?? 10 * power;
  let ticks = within(step);
  // 눈금 하나로는 크기를 읽을 수 없다. 적어도 세 개가 될 때까지 더 작은 둥근 간격(5→2→1)으로 내린다.
  const want = Math.min(3, Math.max(1, count));
  while (ticks.length < want) {
    const magnitude = 10 ** Math.floor(Math.log10(step) + 1e-9), lead = step / magnitude;
    step = (lead >= 5 ? 2 : lead >= 2 ? 1 : 0.5) * magnitude;
    ticks = within(step);
  }
  return ticks;
}

/** 세로축 눈금 글자 사이의 최소 간격(그래프 좌표, 대개 픽셀). 글자 높이(13px)보다 넉넉하게. */
const MIN_TICK_GAP = 20;

/** Ticks for a chart whose value `lo..hi` runs from `bottom` up to `top`; a tick on the very
 * edge is left out so its label never sits half outside the plot. */
export function yTicks(lo: number, hi: number, top: number, bottom: number, count = 4): Tick[] {
  const margin = (bottom - top) * 0.04;
  let ticks = niceTicks(lo, hi, count).map((value) => ({value, y: bottom - ((value - lo) / (hi - lo)) * (bottom - top)}))
    .filter((tick) => tick.y >= top + margin && tick.y <= bottom - margin);
  // 낮은 그래프에서 눈금 글자가 겹치지 않게 한다(76 높이에 10~60 A 여섯 개가 11 간격으로 겹쳤다). 둘은 남긴다.
  const gap = (rows: Tick[]) => rows.length < 2 ? Infinity : Math.abs(rows[1].y - rows[0].y);
  while (ticks.length > 2 && gap(ticks) < MIN_TICK_GAP) ticks = ticks.filter((_, index) => index % 2 === 0);
  return ticks;
}

/** 유효숫자 `digits`자리. 끝자리 0도 남겨 같은 문장의 두 값이 같은 정밀도로 읽힌다('0.716 g → 3.30 g'). */
export function significant(value: number, digits = 3): string {
  if (value !== 0 && Math.abs(value) < 0.0001) return value.toExponential(digits - 1);
  const fixed = value.toPrecision(digits);
  if (Math.abs(value) >= 1000 || Number.isInteger(value) || fixed.includes("e")) return Math.round(value).toLocaleString("ko-KR");
  const decimals = fixed.split(".")[1]?.length ?? 0;
  return value.toLocaleString("ko-KR", {minimumFractionDigits: decimals, maximumFractionDigits: decimals});
}
const withUnit = (text: string, unit: string | null | undefined) =>
  // 백분율은 붙여 쓴다('17.5%'). 다른 단위는 한 칸 띄운다('7.27 g').
  !unit ? text : unit === "%" ? text + "%" : text + " " + unit;

/** A measured value as people read it: three significant digits and the unit when there is one. */
// 전력 단위는 천을 넘으면 k를 붙여 읽는다: '7,962 W → 14,243 W'보다 '7.96 kW → 14.2 kW'가 바로 읽힌다.
const KILO = new Set(["W", "var", "VA", "Wh"]);
export function measure(value: number, unit: string | null | undefined, digits = 3): string {
  if (unit && KILO.has(unit) && Math.abs(value) >= 1000) return withUnit(significant(value / 1000, digits), "k" + unit);
  return withUnit(significant(value, digits), unit);
}

/** 축 눈금 글자: 둥근 값이라 끝자리 0을 지운다('2.5 g', '220 V'). */
export function tickLabel(value: number, unit: string | null | undefined): string {
  const text = value !== 0 && Math.abs(value) < 0.0001 ? value.toExponential(2)
    : Math.abs(value) >= 1000 || Number.isInteger(value) ? Math.round(value).toLocaleString("ko-KR")
    : Number.parseFloat(value.toPrecision(12)).toLocaleString("ko-KR", {maximumFractionDigits: 6});
  return withUnit(text, unit);
}
