import { quantile } from './forecast.js';
import { today } from './http.js';
import type { ModelResult } from './model.js';
import type { Fundamentals, PriceHistory } from './types.js';

export interface MultiplePoint {
  date: string;
  price: number;
  evSales: number | null;
  pe: number | null;
  /** 每股過去四季營收與每股淨負債，畫河流圖用 */
  salesPerShare: number | null;
  netDebtPerShare: number | null;
  ttmEps: number | null;
}

export interface MultipleStats {
  n: number;
  min: number;
  p10: number;
  p25: number;
  median: number;
  p75: number;
  p90: number;
  max: number;
  current: number;
  /** 現在的倍數在歷史上的百分位（0–100） */
  percentile: number;
}

export interface ValuationHistory {
  since: string;
  points: MultiplePoint[];
  evSales: MultipleStats | null;
  pe: MultipleStats | null;
  current: {
    price: number | null;
    shares: number | null;
    marketCap: number | null;
    netDebt: number | null;
    ev: number | null;
    ttmRevenue: number | null;
    ttmEps: number | null;
  };
  notes: string[];
}

function stats(values: number[], current: number): MultipleStats {
  const below = values.filter((v) => v <= current).length;
  return {
    n: values.length,
    min: Math.min(...values),
    p10: quantile(values, 0.1),
    p25: quantile(values, 0.25),
    median: quantile(values, 0.5),
    p75: quantile(values, 0.75),
    p90: quantile(values, 0.9),
    max: Math.max(...values),
    current,
    percentile: (below / values.length) * 100,
  };
}

/**
 * 歷史倍數：每個日期只用當天已經公布的財報（看 filed 日期），避免用到當時還不知道的數字。
 * EV = 股價 × 稀釋股數 ＋ 負債 − 現金與短期投資。
 */
export function buildValuationHistory(f: Fundamentals, prices: PriceHistory, since = '2023-01-01'): ValuationHistory {
  const notes: string[] = [];
  const qs = f.quarters;
  const points: MultiplePoint[] = [];
  const pts = prices.points.filter((p) => p.date >= since);
  let qi = 0;
  for (let i = 0; i < pts.length; i += 5) {
    const p = pts[i];
    while (qi < qs.length && qs[qi].filed <= p.date) qi++;
    if (qi < 4) continue;
    const known = qs.slice(qi - 4, qi);
    const lastQ = known[3];
    const ttmRev = known.reduce((s, q) => s + (q.revenue ?? 0), 0);
    const epsOk = known.every((q) => q.epsDiluted !== null);
    const ttmEps = epsOk ? known.reduce((s, q) => s + (q.epsDiluted ?? 0), 0) : null;
    const shares = lastQ.sharesDiluted;
    const netDebt = (lastQ.debt ?? 0) - (lastQ.cash ?? 0);
    const ev = shares ? p.close * shares + netDebt : null;
    points.push({
      date: p.date,
      price: p.close,
      evSales: ev !== null && ttmRev > 0 ? ev / ttmRev : null,
      pe: ttmEps !== null && ttmEps > 0 ? p.close / ttmEps : null,
      salesPerShare: shares ? ttmRev / shares : null,
      netDebtPerShare: shares ? netDebt / shares : null,
      ttmEps,
    });
  }
  const lastQ = qs.at(-1);
  const last4 = qs.slice(-4);
  const price = prices.last;
  const shares = lastQ?.sharesDiluted ?? f.sharesOutstanding ?? null;
  const netDebt = lastQ ? (lastQ.debt ?? 0) - (lastQ.cash ?? 0) : null;
  const ttmRevenue = last4.length === 4 ? last4.reduce((s, q) => s + (q.revenue ?? 0), 0) : null;
  const ttmEps = last4.length === 4 && last4.every((q) => q.epsDiluted !== null) ? last4.reduce((s, q) => s + (q.epsDiluted ?? 0), 0) : null;
  const marketCap = price !== null && shares ? price * shares : null;
  const ev = marketCap !== null && netDebt !== null ? marketCap + netDebt : null;
  if (lastQ && lastQ.cash === null) notes.push('最新一季找不到現金數字，EV 以負債計、可能高估。');
  if (lastQ && lastQ.debt === null) notes.push('最新一季找不到負債數字，EV 視為沒有負債。');

  const evs = points.map((p) => p.evSales).filter((v): v is number => v !== null && Number.isFinite(v));
  const pes = points.map((p) => p.pe).filter((v): v is number => v !== null && Number.isFinite(v) && v < 500);
  const curEvSales = ev !== null && ttmRevenue ? ev / ttmRevenue : null;
  const curPe = price !== null && ttmEps !== null && ttmEps > 0 ? price / ttmEps : null;
  return {
    since,
    points,
    evSales: evs.length >= 20 && curEvSales !== null ? stats(evs, curEvSales) : null,
    pe: pes.length >= 20 && curPe !== null ? stats(pes, curPe) : null,
    current: { price, shares, marketCap, netDebt, ev, ttmRevenue, ttmEps },
    notes,
  };
}

export type ValuationMethod = 'ev_sales' | 'pe';

export interface ScenarioLeg {
  multiple: number;
  probability: number;
}

export interface ScenarioInput {
  method: ValuationMethod;
  bear: ScenarioLeg;
  base: ScenarioLeg;
  bull: ScenarioLeg;
  /** 是誰定的：'suggested' 表示程式給的歷史分位建議值，使用者還沒確認 */
  setBy: 'user' | 'suggested';
  setAt: string;
}

export interface ScenarioRow {
  name: 'Bear' | 'Base' | 'Bull';
  multiple: number;
  probability: number;
  impliedPrice: number;
  upsidePct: number | null;
}

export interface ScenarioResult {
  method: ValuationMethod;
  basisLabel: string;
  /** 倍數套用在哪一個年度的數字上：對應股價是「到那一年結束時」的股價 */
  horizonLabel: string;
  basisValue: number;
  rows: ScenarioRow[];
  weightedPrice: number;
  weightedUpsidePct: number | null;
  currentPrice: number | null;
  /** 營收（或 EPS）每變動 1%，加權價格變動多少 % */
  sensitivityPer1Pct: number;
  notes: string[];
}

/** 建議值：歷史第 25、50、75 百分位，機率 25／50／25。只是起點，要由使用者確認。 */
export function suggestScenarios(h: ValuationHistory, method: ValuationMethod): ScenarioInput | null {
  const s = method === 'ev_sales' ? h.evSales : h.pe;
  if (!s) return null;
  return {
    method,
    bear: { multiple: round2(s.p25), probability: 0.25 },
    base: { multiple: round2(s.median), probability: 0.5 },
    bull: { multiple: round2(s.p75), probability: 0.25 },
    setBy: 'suggested',
    setAt: today(),
  };
}

const round2 = (x: number): number => Math.round(x * 100) / 100;

export function runScenarios(input: ScenarioInput, model: ModelResult, h: ValuationHistory): ScenarioResult {
  const notes: string[] = [];
  const year = [...model.years].reverse().find((y) => y.actualQuarters < 4) ?? model.years.at(-1);
  if (!year) throw new Error('模型裡沒有完整的預估年度，無法估值。');
  const shares = model.forecast.at(-1)?.shares ?? h.current.shares ?? NaN;
  const netDebt = h.current.netDebt ?? 0;
  let basisValue: number;
  let basisLabel: string;
  let priceOf: (multiple: number, basis: number) => number;
  if (input.method === 'ev_sales') {
    basisValue = year.revenue;
    basisLabel = `${year.label} 預估營收`;
    priceOf = (m, b) => (m * b - netDebt) / shares;
  } else {
    basisValue = year.adjEps ?? year.eps;
    basisLabel = `${year.label} 預估 EPS（${year.adjEps !== null ? '調整後' : 'GAAP'}）`;
    priceOf = (m, b) => m * b;
    if (basisValue <= 0) notes.push('預估 EPS 不是正數，本益比估值沒有意義，建議改用 EV/Sales。');
  }
  const legs: [ScenarioRow['name'], ScenarioLeg][] = [
    ['Bear', input.bear],
    ['Base', input.base],
    ['Bull', input.bull],
  ];
  const psum = legs.reduce((s, [, l]) => s + l.probability, 0);
  if (Math.abs(psum - 1) > 0.001) notes.push(`三個情境的機率加起來是 ${(psum * 100).toFixed(0)}%，已按比例調成 100%。`);
  const cur = h.current.price;
  const rows: ScenarioRow[] = legs.map(([name, l]) => {
    const impliedPrice = priceOf(l.multiple, basisValue);
    return {
      name,
      multiple: l.multiple,
      probability: l.probability / psum,
      impliedPrice,
      upsidePct: cur ? (impliedPrice / cur - 1) * 100 : null,
    };
  });
  const weightedPrice = rows.reduce((s, r) => s + r.impliedPrice * r.probability, 0);
  const bumped = legs.reduce((s, [, l]) => s + priceOf(l.multiple, basisValue * 1.01) * (l.probability / psum), 0);
  notes.unshift(
    `讀法：這是把倍數套在 ${year.label} 的預估數字上，等於在問「到 ${year.label} 結束時，如果市場願意給這個倍數，股價會是多少」，不是今天的合理價；${year.label} 有 ${4 - year.actualQuarters} 季是推估值。`,
  );
  notes.push('三個情境用同一個模型數字，差別只在倍數：情境差異已經反映在倍數上，不再另外調營收，避免重複計算。');
  if (input.setBy === 'suggested') notes.push('倍數與機率是程式用歷史第 25／50／75 百分位給的建議值，還沒有經過你確認。');
  return {
    method: input.method,
    basisLabel,
    horizonLabel: year.label,
    basisValue,
    rows,
    weightedPrice,
    weightedUpsidePct: cur ? (weightedPrice / cur - 1) * 100 : null,
    currentPrice: cur,
    sensitivityPer1Pct: (bumped / weightedPrice - 1) * 100,
    notes,
  };
}
