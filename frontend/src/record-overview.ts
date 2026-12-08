/** 변화가 기록 전체의 어디에 있었는지 보여 주는 표시용 계열 (findings의 `overview`). */

export type OverviewRow = {at: string; mean: number; low: number; high: number; judged: number | null; join: boolean};
/** 판단한 값이 기록 전체와 어떻게 다른지: 같음, 한 부하만, 정지를 뺀 값. */
export type OverviewKind = "all" | "level" | "running";

function invalid(): never { throw new Error("기록 전체 추이의 형식이 올바르지 않습니다."); }
const finite = (raw: unknown): number => typeof raw === "number" && Number.isFinite(raw) ? raw : invalid();

export function parseOverview(raw: unknown): OverviewRow[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw)) invalid();
  return raw.map((row: unknown) => {
    if (!Array.isArray(row) || row.length !== 6 || typeof row[0] !== "string" || Number.isNaN(Date.parse(row[0]))
      || typeof row[5] !== "boolean") invalid();
    const [at, mean, low, high, judged, join] = row;
    const read = {at, mean: finite(mean), low: finite(low), high: finite(high), judged: judged === null ? null : finite(judged), join};
    if (read.low > read.mean || read.mean > read.high) invalid();
    return read;
  });
}
export function overviewKind(raw: unknown): OverviewKind {
  return raw === "level" || raw === "running" ? raw : "all";
}

