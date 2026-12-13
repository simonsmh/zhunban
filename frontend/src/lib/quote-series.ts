import type { IntradayBar } from "./types";

export type PlotMinute = IntradayBar & { reference: number };

// A provider's index reference line is not the volume-weighted price of an ETF.
// Sum published index points in hundredths so identical observations give an identical line.
function withIndexMean(points: IntradayBar[]): PlotMinute[] {
  let sum = 0;
  return points.map((point, i) => {
    sum += Math.round(point.price * 100);
    return { ...point, reference: Math.round(sum / (i + 1)) / 100 };
  });
}

export function chartMinutes(source: IntradayBar[], isIndex: boolean) {
  if (!isIndex) {
    return { early: [], trading: source.map(point => ({ ...point, reference: point.vwap })) };
  }
  // Eastmoney may include auction indicative levels. Tencent repeats the
  // 11:30 close at 13:00. Use the same 241 regular-session slots as fund_minutes.
  const values = new Map<string, IntradayBar>();
  for (const point of source) {
    if (Number.isFinite(point.price) && point.price > 0) values.set(point.time, point);
  }
  const early: IntradayBar[] = [];
  const trading: IntradayBar[] = [];
  for (const minute of [...values.keys()].sort()) {
    const point = values.get(minute)!;
    if (minute >= "09:15" && minute < "09:30") early.push(point);
    if ((minute >= "09:30" && minute <= "11:30") || (minute >= "13:01" && minute <= "15:00")) {
      trading.push(point);
    }
  }
  return { early: withIndexMean(early), trading: withIndexMean(trading) };
}
