/** Links that keep one vibration measurement in view across the feature trend, the model score
 * and raw waveform, the spectrum and the feature comparison. Every target reads the measurement
 * from its own address and shows it as the chosen one; nothing else of the current screen travels. */
import {assetTabUrl} from "./routes.ts";
import {acquisitionCount} from "./time-axis.ts";

/** Measurements on each side of the chosen one for a before/after feature comparison. */
export const AROUND = 10;

export type MeasurementLink = {key: "trend" | "model" | "spectrum" | "features"; label: string; href: string};
export type MeasurementContext = {
  /** First and last stored measurement of the stream, so no link asks for one that is not there. */
  first: number; last: number;
  feature?: string | null;
  /** 측정 간격(초). 알면 링크 이름을 시간으로 말한다(앞뒤 10분 비교). */
  period?: number | null;
  /** The applied model whose results carry this measurement, when known. */
  bindingId?: string | null;
};

function withParams(href: string, params: Record<string, string | number>): string {
  const url = new URL(href, "http://local");
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, String(value));
  return url.pathname + url.search;
}

type Range = {from: number; to: number};
/** The vibration feature's measurement-by-measurement record, nothing chosen in it. */
export function featureTrendHref(assetId: string, feature: string): string {
  return withParams(assetTabUrl(assetId, "signals"), {vibration_feature: feature});
}
/** The feature comparison of one feature over two chosen ranges of measurements. */
export function featureCompareHref(assetId: string, feature: string | null | undefined, spans: {a: Range; b: Range}): string {
  return withParams(assetTabUrl(assetId, "change", "compare", "vibration"), {
    feature_a_from: spans.a.from, feature_a_to: spans.a.to, feature_b_from: spans.b.from, feature_b_to: spans.b.to,
    ...(feature ? {acquisition_feature: feature} : {}),
  });
}

export function measurementLinks(assetId: string, ordinal: number, context: MeasurementContext,
  omit: MeasurementLink["key"] | null = null): MeasurementLink[] {
  const {first, last, feature, bindingId, period = null} = context;
  if (!Number.isSafeInteger(ordinal) || ordinal < first || ordinal > last) return [];
  const chosenFeature: Record<string, string> = feature ? {vibration_feature: feature} : {};
  const links: MeasurementLink[] = [
    {key: "trend", label: "이 측정의 진동 추이",
      href: withParams(assetTabUrl(assetId, "signals"), {vibration_at: ordinal, ...chosenFeature})},
    {key: "model", label: "원본 파형·이상 점수",
      href: withParams(assetTabUrl(assetId, "anomaly", "model"),
        {model_position: ordinal, ...(bindingId ? {model_binding: bindingId} : {})})},
  ];
  if (ordinal > first) {
    links.push({key: "spectrum", label: "바로 앞 측정과 주파수 비교",
      href: withParams(assetTabUrl(assetId, "change", "spectrum"),
        {spectrum_a_from: ordinal - 1, spectrum_a_to: ordinal - 1, spectrum_b_from: ordinal, spectrum_b_to: ordinal})});
    links.push({key: "features", label: "앞뒤 " + acquisitionCount(AROUND, period) + " 비교",
      href: featureCompareHref(assetId, feature, {a: {from: Math.max(first, ordinal - AROUND), to: ordinal - 1},
        b: {from: ordinal, to: Math.min(last, ordinal + AROUND - 1)}})});
  }
  return links.filter((link) => link.key !== omit);
}
