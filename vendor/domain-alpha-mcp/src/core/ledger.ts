/**
 * 預期差帳本：財報前把自己的預測和市場預期一起寫死，財報後用實際數字與股價對帳。
 * 目的：知道自己的預期有沒有越來越準，以及「我和市場的差」能不能轉成股價報酬。
 */
import { mean } from './forecast.js';
import type { Currency } from './money.js';
import type { ConsensusData, Fundamentals, PriceHistory } from './types.js';

export interface LedgerMetric {
  mine: number | null;
  market: number | null;
  guidance: number | null;
  actual: number | null;
}

export interface LedgerEntry {
  id: string;
  ticker: string;
  /** 季別標籤，例 4Q26 */
  period: string;
  ym: string;
  lockedAt: string;
  /** 信心 1–100 */
  confidence: number | null;
  thesis: string;
  revenue: LedgerMetric;
  opIncome: LedgerMetric;
  /** 可和共識比較的 EPS（有調整後就用調整後） */
  eps: LedgerMetric;
  epsBasis: 'adjusted' | 'gaap';
  currency?: Currency;
  marketSource: string;
  /** 鎖定之後又改過幾次（每次都留底） */
  revisions: { at: string; revenue: number | null; eps: number | null }[];
  earningsDate?: string;
  reconciledAt?: string;
  returns?: { baseClose: number | null; d1: number | null; d5: number | null; d20: number | null };
}

export interface Ledger {
  version: 1;
  entries: LedgerEntry[];
}

export interface LockInput {
  ticker: string;
  period: string;
  ym: string;
  confidence?: number;
  thesis?: string;
  revenue: { mine: number | null; market: number | null; guidance: number | null };
  opIncome: { mine: number | null; market: number | null; guidance: number | null };
  eps: { mine: number | null; market: number | null; guidance: number | null };
  epsBasis: 'adjusted' | 'gaap';
  currency?: Currency;
  marketSource: string;
}

export function lockPrediction(ledger: Ledger, input: LockInput, now = new Date()): { entry: LedgerEntry; replaced: boolean } {
  const id = `${input.ticker}-${input.period}`;
  const existing = ledger.entries.find((e) => e.id === id);
  if (existing?.reconciledAt) {
    throw new Error(`${input.ticker} ${input.period} 已經對過帳，預測不能再改。這是帳本的規則：財報公布後預測欄不動。`);
  }
  const stamp = now.toISOString();
  const entry: LedgerEntry = {
    id,
    ticker: input.ticker,
    period: input.period,
    ym: input.ym,
    lockedAt: stamp,
    confidence: input.confidence ?? null,
    thesis: input.thesis ?? '',
    revenue: { ...input.revenue, actual: null },
    opIncome: { ...input.opIncome, actual: null },
    eps: { ...input.eps, actual: null },
    epsBasis: input.epsBasis,
    currency: input.currency,
    marketSource: input.marketSource,
    revisions: existing
      ? [...existing.revisions, { at: existing.lockedAt, revenue: existing.revenue.mine, eps: existing.eps.mine }]
      : [],
  };
  if (existing) ledger.entries[ledger.entries.indexOf(existing)] = entry;
  else ledger.entries.push(entry);
  return { entry, replaced: Boolean(existing) };
}

function closeOnOrBefore(prices: PriceHistory, date: string): { idx: number; close: number } | null {
  let idx = -1;
  for (let i = 0; i < prices.points.length; i++) {
    if (prices.points[i].date <= date) idx = i;
    else break;
  }
  return idx >= 0 ? { idx, close: prices.points[idx].close } : null;
}

export interface ReconcileOutcome {
  status: 'reconciled' | 'not_reported' | 'partial';
  entry: LedgerEntry;
  message: string;
}

/** 財報後對帳：填實際值、算股價報酬。還沒滿 5 天或 20 天的報酬先留空，之後再跑一次會補上。 */
export function reconcileEntry(
  entry: LedgerEntry,
  f: Fundamentals,
  consensus: ConsensusData | null,
  prices: PriceHistory,
  now = new Date(),
): ReconcileOutcome {
  const q = f.quarters.find((x) => x.label === entry.period);
  const s = consensus?.surprises.find((x) => x.ym === entry.ym);
  if (!q && !s) {
    return { status: 'not_reported', entry, message: `${entry.ticker} ${entry.period} 的財報還沒出現在 SEC 資料或 EPS 紀錄裡，先不對帳。` };
  }
  if (q) {
    entry.revenue.actual = q.revenue;
    entry.opIncome.actual = q.opIncome;
  }
  if (entry.epsBasis === 'adjusted') entry.eps.actual = s?.actual ?? null;
  else entry.eps.actual = q?.epsDiluted ?? null;
  if (entry.eps.market === null && s?.consensus != null) entry.eps.market = s.consensus;
  entry.earningsDate = s?.dateReported || q?.filed || entry.earningsDate;

  if (entry.earningsDate) {
    // 基準：財報日前最後一個收盤。反應日取財報日的下一個交易日收盤（盤前或盤後公布都涵蓋）。
    const dayBefore = new Date(Date.parse(entry.earningsDate) - 86_400_000).toISOString().slice(0, 10);
    const base = closeOnOrBefore(prices, dayBefore);
    const day0 = closeOnOrBefore(prices, entry.earningsDate);
    if (base && day0) {
      const at = (offset: number): number | null => {
        const p = prices.points[day0.idx + offset];
        return p ? (p.close / base.close - 1) * 100 : null;
      };
      entry.returns = { baseClose: base.close, d1: at(1), d5: at(5), d20: at(20) };
    }
  }
  entry.reconciledAt = now.toISOString();
  const pending = !entry.returns || entry.returns.d5 === null || entry.returns.d20 === null;
  return {
    status: pending ? 'partial' : 'reconciled',
    entry,
    message: pending ? '實際值已填；5 日或 20 日報酬還沒到期，之後再對一次帳會自動補上。' : '實際值與 1、5、20 日報酬都已填好。',
  };
}

export interface MetricScore {
  metric: 'revenue' | 'opIncome' | 'eps';
  n: number;
  /** 我的預測的平均絕對誤差（%） */
  myMape: number | null;
  marketMape: number | null;
  /** 我比市場準的次數 */
  wins: number;
  /** 「我比市場高或低」的方向，和「實際比市場高或低」同向的比例 */
  directionHitRate: number | null;
}

export interface LedgerSummary {
  reconciled: number;
  open: number;
  scores: MetricScore[];
  /** 預期差（我 − 市場，%）和 5 日報酬同向的比例 */
  gapToReturnHitRate: number | null;
  enoughSamples: boolean;
  message: string;
}

const errPct = (pred: number | null, actual: number | null): number | null =>
  pred === null || actual === null || actual === 0 ? null : (pred / actual - 1) * 100;

export function summarizeLedger(ledger: Ledger, ticker?: string): LedgerSummary {
  const all = ledger.entries.filter((e) => !ticker || e.ticker === ticker);
  const done = all.filter((e) => e.reconciledAt);
  const scores: MetricScore[] = (['revenue', 'opIncome', 'eps'] as const).map((metric) => {
    const rows = done.map((e) => e[metric]).filter((m) => m.actual !== null && m.mine !== null);
    const mine = rows.map((m) => Math.abs(errPct(m.mine, m.actual) ?? 0));
    const withMarket = rows.filter((m) => m.market !== null);
    const market = withMarket.map((m) => Math.abs(errPct(m.market, m.actual) ?? 0));
    const wins = withMarket.filter((m) => Math.abs(errPct(m.mine, m.actual) ?? 0) < Math.abs(errPct(m.market, m.actual) ?? 0)).length;
    const dir = withMarket.filter((m) => m.mine !== m.market && m.actual !== m.market);
    const hits = dir.filter((m) => Math.sign((m.mine ?? 0) - (m.market ?? 0)) === Math.sign((m.actual ?? 0) - (m.market ?? 0))).length;
    return {
      metric,
      n: rows.length,
      myMape: mine.length ? mean(mine) : null,
      marketMape: market.length ? mean(market) : null,
      wins,
      directionHitRate: dir.length ? hits / dir.length : null,
    };
  });
  const gapRows = done.filter((e) => e.eps.mine !== null && e.eps.market !== null && e.returns?.d5 != null && e.eps.mine !== e.eps.market);
  const gapHits = gapRows.filter((e) => Math.sign((e.eps.mine ?? 0) - (e.eps.market ?? 0)) === Math.sign(e.returns?.d5 ?? 0)).length;
  const enough = done.length >= 12;
  return {
    reconciled: done.length,
    open: all.length - done.length,
    scores,
    gapToReturnHitRate: gapRows.length ? gapHits / gapRows.length : null,
    enoughSamples: enough,
    message: enough
      ? `已對帳 ${done.length} 次，樣本足夠看趨勢。`
      : `已對帳 ${done.length} 次。不到 12 次屬於樣本不足，下面的數字只能當紀錄，不能下結論。`,
  };
}
