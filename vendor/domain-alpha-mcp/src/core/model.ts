/**
 * 簡明損益模型：營收 → 營業利益 → 淨利 → 每股盈餘。
 *
 * 設計原則（來自回測，見 docs/準度.md）：
 * - 不加任何看法時，數字要等於「目前最準的機械式預測」：
 *   營收用 賣方共識 ＞ 公司財測（加上過去超出幅度）＞ 趨勢推估；
 *   每股盈餘用 共識 ×（1＋這家公司過去超出共識的中位數）。
 * - 使用者的看法（覆寫某個假設）才會讓數字偏離這個錨；偏離多少就是他的預期差。
 * - 純趨勢推估另外列出，當作獨立的對照，不混進錨裡。
 */
import { adaptivePath, guidanceAnchored, mean, median, quantile, type Prediction } from './forecast.js';
import { today } from './http.js';
import { fmtMoney, money } from './money.js';
import { shiftQuarter, shiftYm } from './sec.js';
import type {
  Assumption,
  AssumptionOverride,
  ConsensusData,
  Evidence,
  Fundamentals,
  MonthlyRevenue,
  QuarterRow,
  Range,
  SegmentHistory,
} from './types.js';

export type RevenueSource = 'user' | 'monthly' | 'consensus' | 'guidance' | 'trend';
export type MarginSource = 'user' | 'implied' | 'trend';

export interface ForecastQuarter {
  label: string;
  fy: number;
  fq: number;
  ym: string;
  /** 我的預估；沒有加看法時等於錨 */
  revenue: Range;
  revenueSource: RevenueSource;
  revenueBasis: string;
  segments: Record<string, Range>;
  /** 純趨勢推估（獨立對照） */
  trendRevenue: Range;
  opMargin: Range;
  marginSource: MarginSource;
  trendMargin: number;
  opIncome: number;
  belowLine: number;
  netIncome: number;
  shares: number;
  /** GAAP 稀釋 EPS */
  eps: Range;
  /** 調整後 EPS − GAAP EPS 的每股差額；沒有歷史可比時是 null */
  adjBridge: number | null;
  /** 可以和分析師共識比較的 EPS */
  adjEps: Range | null;
  trendAdjEps: number | null;
  /** 每股盈餘的錨：共識 ×（1＋過去超出幅度） */
  anchorEps: { value: number; consensus: number; typicalBeatPct: number | null; basis: string } | null;
  /** 這一季有沒有放進使用者自己的看法 */
  hasUserView: boolean;
  /** 使用者的看法讓數字偏離錨多少（%）；沒有看法時是 0 */
  userDelta: { revenuePct: number; epsPct: number | null };
  guidanceRevenue: { low: number; high: number; source: string } | null;
  consensusRevenue: { value: number; source: string } | null;
  consensusEps: { value: number; low: number | null; high: number | null; analysts: number | null; source: string } | null;
  yoy: number | null;
  qoq: number | null;
}

export interface YearSummary {
  fy: number;
  label: string;
  revenue: number;
  opIncome: number;
  netIncome: number;
  eps: number;
  adjEps: number | null;
  /** 這個年度裡有幾季是已公布的實際值 */
  actualQuarters: number;
  revenueYoy: number | null;
  consensusEps: number | null;
  consensusRevenue: number | null;
}

export interface Comparison {
  period: string;
  metric: 'revenue' | 'eps';
  ours: number;
  other: number;
  otherName: string;
  diffPct: number;
  /** 差超過 10% */
  flagged: boolean;
}

export interface ModelResult {
  ticker: string;
  asOf: string;
  history: QuarterRow[];
  forecast: ForecastQuarter[];
  years: YearSummary[];
  assumptions: Assumption[];
  comparisons: Comparison[];
  accuracy: {
    revenueMdape: number | null;
    revenueSample: number;
    marginMaePts: number | null;
    /** 這家公司過去幾季「實際 ÷ 共識 − 1」的中位數（%） */
    typicalBeatPct: number | null;
    beatSample: number;
  };
  /** 從「記錄過的財測」和「之後的實際值」自動算出的超出幅度（%） */
  guidanceBeatsPct: number[];
  /** 季度歷史不足以做趨勢推估（剛上市）：營收起點是沿用上一季，利益率以市場隱含為準 */
  limitedHistory: boolean;
  notes: string[];
}

export interface ModelInput {
  fundamentals: Fundamentals;
  consensus: ConsensusData | null;
  evidence: Evidence[];
  segments?: SegmentHistory;
  overrides: AssumptionOverride[];
}

const pct = (x: number, d = 1): string => `${(x * 100).toFixed(d)}%`;

/** 回測用的開關：設 DOMAIN_ALPHA_NO_LEVERAGE=1 可以關掉營業槓桿法做對照 */
const LEVERAGE_ENABLED = process.env.DOMAIN_ALPHA_NO_LEVERAGE !== '1';

/** 少於這個季數就做不了趨勢推估（年增率至少要去年同季再加一季）；仍然可以研究，只是營收起點改成沿用上一季 */
export const MIN_QUARTERS_FOR_TREND = 5;
const MIN_BEAT_SAMPLE = 4;

function findOverride(overrides: AssumptionOverride[], key: string, period: string): AssumptionOverride | undefined {
  return (
    overrides.find((o) => o.key === key && o.period === period) ?? overrides.find((o) => o.key === key && o.period === '*')
  );
}

interface MarginForecast {
  values: number[];
  halfWidth: number;
  basis: string;
  maePts: number | null;
}

/** 營業利益率：比較「最近 4 季平均」與「去年同季＋年對年變化的一半」，用回測誤差小的那個 */
export function forecastMargins(m: number[], steps: number): MarginForecast {
  const n = m.length;
  if (n === 0) return { values: new Array<number>(steps).fill(0), halfWidth: 0.05, basis: '沒有營業利益資料', maePts: null };
  const flat = (h: number[]): number => mean(h.slice(-4));
  const seasonal = (h: number[]): number | null => {
    const k = h.length;
    if (k < 8) return null;
    const delta = mean([1, 2, 3, 4].map((j) => h[k - j] - h[k - j - 4]));
    return h[k - 4] + 0.5 * delta;
  };
  const errA: number[] = [];
  const errB: number[] = [];
  for (let t = Math.max(8, n - 8); t < n; t++) {
    const h = m.slice(0, t);
    errA.push(Math.abs(flat(h) - m[t]));
    const b = seasonal(h);
    if (b !== null) errB.push(Math.abs(b - m[t]));
  }
  const useSeasonal = errB.length >= 4 && mean(errB) < mean(errA);
  const errs = useSeasonal ? errB : errA;
  const ext = [...m];
  const values: number[] = [];
  const delta = n >= 8 ? mean([1, 2, 3, 4].map((j) => m[n - j] - m[n - j - 4])) : 0;
  for (let k = 0; k < steps; k++) {
    const v = useSeasonal ? ext[ext.length - 4] + 0.5 * delta : flat(m);
    values.push(v);
    ext.push(v);
  }
  return {
    values,
    halfWidth: Math.max(errs.length ? quantile(errs, 0.8) : 0.03, 0.005),
    basis: useSeasonal
      ? `去年同季利益率＋近 4 季年對年變化的一半（${(delta * 50).toFixed(1)} 個百分點）`
      : '最近 4 季營業利益率的平均',
    maePts: errs.length ? mean(errs) * 100 : null,
  };
}

export interface LeverageRow {
  revenue: number;
  grossProfit: number;
  opIncome: number;
}

/**
 * 營業槓桿法：毛利率延續最近兩季的平均，營業費用照最近 4 季的季變化（中位數）往後延伸。
 * 營收變大時費用不會等比例變大，所以利益率會跟著營收動；景氣循環股用這個比「利益率不變」準。
 */
export function leverageMargin(rows: LeverageRow[], revenue: number, stepsAhead = 1): number | null {
  const n = rows.length;
  if (n < 5 || !(revenue > 0)) return null;
  const gm = mean(rows.slice(-2).map((r) => r.grossProfit / r.revenue));
  const opex = rows.map((r) => r.grossProfit - r.opIncome);
  const changes = [1, 2, 3, 4].map((j) => (opex[n - j] > 0 && opex[n - j - 1] > 0 ? opex[n - j] / opex[n - j - 1] - 1 : 0));
  const g = Math.max(-0.05, Math.min(0.08, median(changes)));
  return (revenue * gm - opex[n - 1] * Math.pow(1 + g, stepsAhead)) / revenue;
}

function segmentSeries(seg: SegmentHistory, name: string, labels: string[]): number[] {
  const vals = seg.values[name] ?? {};
  const out: number[] = [];
  for (const l of labels) {
    const v = vals[l];
    if (typeof v === 'number' && v > 0) out.push(v);
    else if (out.length) out.length = 0; // 只取到最新一季為止的連續段
  }
  return out;
}

function evidenceFor(evidence: Evidence[], metric: string, period: string, types: Evidence['sourceType'][]): Evidence[] {
  return evidence.filter((e) => e.metric === metric && e.period === period && types.includes(e.sourceType));
}

const mid = (e: Evidence): number | null =>
  e.value ?? (e.low !== undefined && e.high !== undefined ? (e.low + e.high) / 2 : null);

const scaleRange = (r: Range, k: number): Range => ({ value: r.value * k, low: r.low * k, high: r.high * k });

/**
 * 台股每月公布營收：一季的三個月都公布了，季營收就等於三個月合計；
 * 只公布一兩個月時，用去年同期這幾個月占全季的比例推到全季。
 */
export function monthlyAnchor(
  ym: string,
  monthly: MonthlyRevenue[] | undefined,
  trend: Range,
  history: QuarterRow[] = [],
): { range: Range; basis: string; months: number } | { skip: string } | null {
  if (!monthly?.length) return null;
  const byYm = new Map(monthly.map((m) => [m.ym, m.revenue]));
  const monthsOf = (q: string): string[] => [shiftYm(q, -2), shiftYm(q, -1), q];
  const months = monthsOf(ym);
  const known = months.filter((m) => byYm.has(m));
  if (!known.length) return null;

  // 先對口徑：過去幾季「三個月營收合計 ÷ 財報季營收」穩不穩定
  const ratios: number[] = [];
  for (const q of history.slice(-8)) {
    const ms = monthsOf(q.ym);
    if (q.revenue && ms.every((m) => byYm.has(m))) ratios.push(ms.reduce((s, m) => s + (byYm.get(m) ?? 0), 0) / q.revenue);
  }
  let ratio = 1;
  let rLo = 0.99;
  let rHi = 1.01;
  if (ratios.length >= 2) {
    ratio = median(ratios);
    if (Math.abs(ratio - 1) > 0.05 || Math.max(...ratios) - Math.min(...ratios) > 0.08) {
      return { skip: `月營收合計和財報季營收的口徑不一致（過去 ${ratios.length} 季的比值在 ${Math.min(...ratios).toFixed(2)}–${Math.max(...ratios).toFixed(2)}，金融業常見），所以不拿月營收當營收的依據。` };
    }
    rLo = Math.min(...ratios, ratio - 0.003);
    rHi = Math.max(...ratios, ratio + 0.003);
  }
  const sum = known.reduce((s, m) => s + (byYm.get(m) ?? 0), 0);
  const list = known.map((m) => `${Number(m.slice(5))} 月 ${fmtMoney(byYm.get(m))}`).join('、');
  const cal = ratios.length >= 2 ? `；過去 ${ratios.length} 季月營收合計是財報營收的 ${(ratio * 100).toFixed(1)}%，已照這個比例校準` : '';
  if (known.length === 3) {
    return { range: { value: sum / ratio, low: sum / rHi, high: sum / rLo }, basis: `已公布的三個月營收合計（${list} ${money().unit}）${cal}`, months: 3 };
  }
  const lastYear = months.map((m) => byYm.get(shiftYm(m, -12)) ?? 0);
  let est: number;
  let how: string;
  if (lastYear.every((v) => v > 0)) {
    const lyKnown = known.reduce((s, m) => s + (byYm.get(shiftYm(m, -12)) ?? 0), 0);
    const lyTotal = lastYear.reduce((s, v) => s + v, 0);
    est = sum / (lyKnown / lyTotal) / ratio;
    how = `去年同期這 ${known.length} 個月占全季的 ${((lyKnown / lyTotal) * 100).toFixed(0)}%`;
  } else {
    est = (sum * 3) / known.length / ratio;
    how = '假設其餘月份和已公布的月份相同';
  }
  const left = 3 - known.length;
  const lo = Math.min((trend.low / trend.value - 1) * (left / 3), -0.02 * left);
  const hi = Math.max((trend.high / trend.value - 1) * (left / 3), 0.02 * left);
  return {
    range: { value: est, low: est * (1 + lo), high: est * (1 + hi) },
    basis: `已公布 ${known.length} 個月營收（${list} ${money().unit}），依${how}推到全季${cal}`,
    months: known.length,
  };
}

/** 過去記錄的財測，對上之後公布的實際營收，算出每次超出財測中值多少 % */
export function deriveGuidanceBeats(history: QuarterRow[], evidence: Evidence[]): number[] {
  const explicit = evidence.filter((e) => e.metric === 'guidance_beat_pct' && typeof e.value === 'number').map((e) => e.value ?? 0);
  const derived: number[] = [];
  for (const e of evidence) {
    if (e.metric !== 'revenue' || e.sourceType !== 'company' || !e.period) continue;
    const q = history.find((x) => x.label === e.period);
    const m = mid(e);
    if (q?.revenue && m) derived.push((q.revenue / m - 1) * 100);
  }
  return [...explicit, ...derived];
}

/**
 * 歷史不足時不外推：每一季都沿用最近一季。
 * 區間用已知幾季之間最大的季變動幅度（至少 15%），照實反映「其實不知道」。
 */
export function carryForwardPath(h: number[], steps: number): Prediction[] {
  const last = h[h.length - 1];
  const moves: number[] = [];
  for (let i = 1; i < h.length; i++) if (h[i] > 0 && h[i - 1] > 0) moves.push(Math.abs(Math.log(h[i] / h[i - 1])));
  const spread = Math.min(Math.max(0.15, ...moves), 1);
  return Array.from({ length: steps }, () => ({
    value: last,
    low: last * Math.exp(-spread),
    high: last * Math.exp(spread),
    basis: '歷史不足，沿用上一季',
    methods: [],
    historicalMdape: null,
    sampleSize: 0,
    biasApplied: 0,
  }));
}

export function buildModel(input: ModelInput): ModelResult {
  const { fundamentals: f, consensus, evidence, segments, overrides } = input;
  const notes: string[] = [...f.warnings];
  const hist = f.quarters.filter((q) => q.revenue !== null && q.revenue > 0);
  const last = hist.at(-1);
  if (!last) {
    throw new Error(`${f.profile.ticker} 沒有可用的季度營收，無法建立模型。`);
  }
  const limited = hist.length < MIN_QUARTERS_FOR_TREND;
  if (limited) {
    notes.push(`季度營收歷史只有 ${hist.length} 季，趨勢推估做不了：營收與利益率先沿用最近一季，區間是預設值，不是回測出來的。`);
  }
  const steps = Math.max(4, 4 - last.fq + 4);
  const labels = hist.map((q) => q.label);
  const revenueHist = hist.map((q) => q.revenue ?? 0);

  // ── 趨勢推估：整體與各業務 ──
  const totalPath = limited ? carryForwardPath(revenueHist, steps) : adaptivePath(revenueHist, steps);
  const segPaths: Record<string, Prediction[]> = {};
  const segNames = segments?.names ?? [];
  for (const name of segNames) {
    if (!segments) continue;
    const s = segmentSeries(segments, name, labels);
    if (s.length >= 5) segPaths[name] = adaptivePath(s, steps);
    else notes.push(`業務「${name}」只有 ${s.length} 季資料，無法推估，請手動給數字。`);
  }
  const useSegments = segNames.length > 0 && segNames.every((n) => (segPaths[n]?.length ?? 0) === steps);

  // ── 營業利益率、營業利益以下、股數 ──
  const oiHist = hist.map((q) => q.opIncome ?? q.netIncome);
  if (hist.slice(-4).some((q) => q.opIncome === null)) notes.push('部分季度沒有營業利益，改用淨利當作營業利益（營業利益以下視為 0）。');
  const marginHist: number[] = [];
  for (let i = 0; i < hist.length; i++) {
    const oi = oiHist[i];
    const rev = hist[i].revenue;
    if (oi !== null && rev) marginHist.push(oi / rev);
  }
  // 歷史不足時平均沒有意義（剛上市的公司利益率常常一季一個樣）：沿用最近一季，區間用預設的 10 個百分點
  const mf: MarginForecast =
    limited && marginHist.length
      ? { values: new Array<number>(steps).fill(marginHist[marginHist.length - 1]), halfWidth: 0.1, basis: '歷史不足，沿用最近一季的營業利益率', maePts: null }
      : forecastMargins(marginHist, steps);

  // 營業槓桿法：只有在這家公司的回測誤差比上面的方法小時才採用
  const levRows: LeverageRow[] = [];
  for (const q of hist) {
    if (q.revenue && q.grossProfit !== null && q.opIncome !== null) levRows.push({ revenue: q.revenue, grossProfit: q.grossProfit, opIncome: q.opIncome });
    else levRows.length = 0;
  }
  const levErrs: number[] = [];
  for (let t = Math.max(5, levRows.length - 8); t < levRows.length; t++) {
    const p = leverageMargin(levRows.slice(0, t), levRows[t].revenue);
    if (p !== null) levErrs.push(Math.abs(p - levRows[t].opIncome / levRows[t].revenue));
  }
  const useLeverage = LEVERAGE_ENABLED && levErrs.length >= 6 && mf.maePts !== null && mean(levErrs) * 100 < mf.maePts;
  const marginHalfWidth = useLeverage ? Math.max(quantile(levErrs, 0.8), 0.005) : mf.halfWidth;
  const marginBasisText = useLeverage ? '營業槓桿法：毛利率延續最近兩季平均，營業費用照近 4 季的變化延伸（回測誤差比固定利益率小）' : mf.basis;

  const last4 = hist.filter((q) => (q.opIncome ?? q.netIncome) !== null && q.netIncome !== null).slice(-4);
  const blAbs = last4.map((q) => (q.opIncome ?? q.netIncome ?? 0) - (q.netIncome ?? 0));
  const blRatios = last4.map((q) => (q.opIncome && q.opIncome > 0 && q.netIncome !== null ? (q.opIncome - q.netIncome) / q.opIncome : NaN));
  const ratioOk = blRatios.length > 0 && blRatios.every((r) => Number.isFinite(r) && r > -0.6 && r < 0.7);
  const blRatio = ratioOk ? median(blRatios) : null;
  const blMean = blAbs.length ? mean(blAbs) : 0;

  const shareHist = hist.map((q) => q.sharesDiluted).filter((v): v is number => v !== null && v > 0);
  const lastShares = shareHist.at(-1) ?? f.sharesOutstanding ?? NaN;
  let shareGrowth = 0;
  if (shareHist.length >= 5) {
    const k = shareHist.length;
    shareGrowth = Math.max(-0.03, Math.min(0.03, mean([1, 2, 3, 4].map((j) => shareHist[k - j] / shareHist[k - j - 1] - 1))));
  }
  if (!Number.isFinite(lastShares)) notes.push('找不到稀釋股數，EPS 無法計算。');

  // ── GAAP → 調整後 EPS 的每股差額 ──
  const bridges: number[] = [];
  for (const s of consensus?.surprises ?? []) {
    const q = hist.find((x) => x.ym === s.ym);
    if (q && q.epsDiluted !== null) bridges.push(s.actual - q.epsDiluted);
  }
  const bridgeDefault = bridges.length >= 2 ? median(bridges) : null;

  // ── 這家公司過去超出共識的幅度 ──
  const beatRatios = (consensus?.surprises ?? [])
    .filter((s) => s.consensus !== null && Math.abs(s.consensus) >= 0.05)
    .map((s) => s.actual / (s.consensus ?? 1) - 1);
  // 少於一整年的樣本不拿來調整共識：兩三季的中位數很容易被單一季的大幅超出帶偏
  const typicalBeat = beatRatios.length >= MIN_BEAT_SAMPLE ? median(beatRatios) : null;
  const beatResiduals = typicalBeat !== null ? beatRatios.map((b) => b - typicalBeat) : [];

  const guidanceBeatsPct = deriveGuidanceBeats(hist, evidence);

  const assumptions: Assumption[] = [];
  const forecast: ForecastQuarter[] = [];
  const revSoFar = [...revenueHist];

  for (let k = 0; k < steps; k++) {
    const pos = shiftQuarter(last, k + 1);
    const ym = shiftYm(last.ym, 3 * (k + 1));
    const label = pos.label;
    const widen = Math.sqrt(k + 1);
    const trend = totalPath[k];
    const trendRevenue: Range = { value: trend.value, low: trend.low, high: trend.high };

    // ── 市場數字 ──
    const gEv = evidenceFor(evidence, 'revenue', label, ['company'])[0];
    const guidanceRevenue = gEv
      ? { low: gEv.low ?? gEv.value ?? 0, high: gEv.high ?? gEv.value ?? 0, source: `${gEv.sourceName} ${gEv.date}` }
      : null;
    const cEps = consensus?.quarterlyEps.find((r) => r.ym === ym);
    const cEpsEv = evidenceFor(evidence, 'eps', label, ['sellside']);
    const consensusEps = cEpsEv.length
      ? {
          value: mean(cEpsEv.map(mid).filter((v): v is number => v !== null)),
          low: null,
          high: null,
          analysts: cEpsEv.length,
          source: cEpsEv.map((e) => `${e.sourceName} ${e.date}`).join('、'),
        }
      : cEps
        ? { value: cEps.mean, low: cEps.low, high: cEps.high, analysts: cEps.analysts, source: `${consensus?.source ?? ''} ${consensus?.fetchedAt ?? ''}` }
        : null;
    const cRevEv = evidenceFor(evidence, 'revenue', label, ['sellside']);
    const cRev = consensus?.quarterlyRevenue.find((r) => r.ym === ym);
    const consensusRevenue = cRevEv.length
      ? { value: mean(cRevEv.map(mid).filter((v): v is number => v !== null)), source: cRevEv.map((e) => `${e.sourceName} ${e.date}`).join('、') }
      : cRev
        ? { value: cRev.mean, source: `${cRev.source} ${consensus?.fetchedAt ?? ''}` }
        : null;

    // ── 營收的錨 ──
    let anchorRev: Range;
    let anchorSource: RevenueSource;
    let anchorBasis: string;
    let anchorKind: Assumption['kind'] = 'inference';
    const monRaw = monthlyAnchor(ym, f.monthlyRevenue, trendRevenue, hist);
    if (monRaw && 'skip' in monRaw && k === 0) notes.push(monRaw.skip);
    const mon = monRaw && 'range' in monRaw ? monRaw : null;
    if (mon) {
      anchorRev = mon.range;
      anchorSource = 'monthly';
      anchorBasis = mon.basis;
      anchorKind = mon.months === 3 ? 'fact' : 'inference';
    } else if (consensusRevenue && consensusRevenue.value > 0) {
      // 共識的誤差沒有歷史可量：假設是趨勢推估區間的六成
      const lo = (trendRevenue.low / trendRevenue.value - 1) * 0.6;
      const hi = (trendRevenue.high / trendRevenue.value - 1) * 0.6;
      anchorRev = { value: consensusRevenue.value, low: consensusRevenue.value * (1 + lo), high: consensusRevenue.value * (1 + hi) };
      anchorSource = 'consensus';
      anchorBasis = `賣方共識（${consensusRevenue.source}）；區間假設為趨勢推估誤差的六成`;
    } else if (guidanceRevenue && guidanceRevenue.high > 0) {
      const g = guidanceAnchored(guidanceRevenue.low, guidanceRevenue.high, guidanceBeatsPct);
      anchorRev = { value: g.value, low: g.low, high: g.high };
      anchorSource = 'guidance';
      anchorBasis = `${g.basis}；財測 ${fmtMoney(guidanceRevenue.low)}–${fmtMoney(guidanceRevenue.high)} ${money().unit}（${guidanceRevenue.source}）`;
      anchorKind = g.hasHistory ? 'inference' : 'assumption';
    } else {
      anchorRev = trendRevenue;
      anchorSource = 'trend';
      anchorBasis = limited ? `沿用上一季（季度歷史只有 ${hist.length} 季，做不了趨勢推估）` : `趨勢推估：${trend.basis}`;
    }

    // ── 我的營收 ──
    const totalOv = findOverride(overrides, 'revenue', label);
    const segs: Record<string, Range> = {};
    let revenue = anchorRev;
    let revenueSource: RevenueSource = anchorSource;
    let revenueBasis = anchorBasis;
    let userRevenue = false;
    if (useSegments) {
      const trendSum = segNames.reduce((s, n) => s + segPaths[n][k].value, 0);
      const scale = trendSum > 0 ? anchorRev.value / trendSum : 1;
      let anySegOv = false;
      for (const name of segNames) {
        const p = segPaths[name][k];
        const ov = findOverride(overrides, `segment:${name}`, label);
        if (ov) anySegOv = true;
        segs[name] = ov ? { value: ov.value, low: ov.low ?? ov.value, high: ov.high ?? ov.value } : scaleRange({ value: p.value, low: p.low, high: p.high }, scale);
        assumptions.push({
          key: `segment:${name}`,
          label: `${name} 營收`,
          unit: 'USD',
          period: label,
          ...segs[name],
          basis: ov ? ov.basis : `${p.basis}${anchorSource !== 'trend' ? '；再按比例對齊市場預期的總營收' : ''}`,
          kind: ov ? 'assumption' : 'inference',
          needsReview: false,
          overridden: Boolean(ov),
        });
      }
      if (anySegOv && !totalOv) {
        const vals = Object.values(segs);
        revenue = { value: vals.reduce((s, r) => s + r.value, 0), low: vals.reduce((s, r) => s + r.low, 0), high: vals.reduce((s, r) => s + r.high, 0) };
        revenueSource = 'user';
        revenueBasis = '各業務加總（含你給的業務數字）';
        userRevenue = true;
      }
    }
    if (totalOv) {
      revenue = { value: totalOv.value, low: totalOv.low ?? totalOv.value, high: totalOv.high ?? totalOv.value };
      revenueSource = 'user';
      revenueBasis = totalOv.basis;
      userRevenue = true;
      const segSum = Object.values(segs).reduce((s, r) => s + r.value, 0);
      if (segSum > 0) for (const name of Object.keys(segs)) segs[name] = scaleRange(segs[name], revenue.value / segSum);
    }
    if (!useSegments || totalOv) {
      assumptions.push({
        key: 'revenue',
        label: '總營收',
        unit: 'USD',
        period: label,
        ...revenue,
        basis: revenueBasis,
        kind: totalOv ? 'assumption' : anchorKind,
        needsReview: false,
        overridden: Boolean(totalOv),
      });
    }

    // ── 營業利益以下、股數、調整差額 ──
    const blOv = findOverride(overrides, 'below_line', label);
    const shOv = findOverride(overrides, 'shares', label);
    const brOv = findOverride(overrides, 'adj_bridge', label);
    const mOv = findOverride(overrides, 'op_margin', label);
    const shares = shOv ? shOv.value : lastShares * Math.pow(1 + shareGrowth, k + 1);
    const adjBridge = brOv ? brOv.value : bridgeDefault;
    const calc = (rev: number, margin: number): { oi: number; bl: number; ni: number; eps: number } => {
      const oi = rev * margin;
      const bl = blOv ? blOv.value : blRatio !== null && oi > 0 ? oi * blRatio : blMean;
      const ni = oi - bl;
      return { oi, bl, ni, eps: ni / shares };
    };

    // ── 每股盈餘的錨，以及它隱含的營業利益率 ──
    const levAt = (rev: number): number | null => (useLeverage ? leverageMargin(levRows, rev, k + 1) : null);
    const trendMargin = levAt(anchorRev.value) ?? mf.values[k];
    let anchorEps: ForecastQuarter['anchorEps'] = null;
    if (consensusEps && Number.isFinite(consensusEps.value)) {
      const beat = typicalBeat ?? 0;
      anchorEps = {
        value: consensusEps.value * (1 + beat),
        consensus: consensusEps.value,
        typicalBeatPct: typicalBeat !== null ? typicalBeat * 100 : null,
        basis:
          typicalBeat !== null
            ? `共識 ${consensusEps.value.toFixed(2)} ×（1＋過去 ${beatRatios.length} 季實際超出共識的中位數 ${(typicalBeat * 100).toFixed(1)}%）`
            : `共識 ${consensusEps.value.toFixed(2)}（沒有足夠的歷史可以量超出幅度）`,
      };
    }
    let baseMargin = trendMargin;
    let marginSource: MarginSource = 'trend';
    if (anchorEps && Number.isFinite(shares)) {
      const targetNi = (anchorEps.value - (adjBridge ?? 0)) * shares;
      const oi = blOv ? targetNi + blOv.value : blRatio !== null && 1 - blRatio > 0.1 && targetNi > 0 ? targetNi / (1 - blRatio) : targetNi + blMean;
      const implied = oi / anchorRev.value;
      // 下一季嚴格一點（差 15 個百分點以上多半是一次性項目）；更遠的季度趨勢營收本身就不準，放寬到 30
      if (Number.isFinite(implied) && Math.abs(implied - trendMargin) <= (limited ? Infinity : k === 0 ? 0.15 : 0.3) && implied > -0.5 && implied < 0.95) {
        baseMargin = implied;
        marginSource = 'implied';
      } else if (k === 0) {
        notes.push(`${label} 的共識每股盈餘換算成營業利益率是 ${Number.isFinite(implied) ? pct(implied) : '無法計算'}，和趨勢（${pct(trendMargin)}）差太多，可能有一次性項目；這一季改用趨勢利益率，每股盈餘不對齊共識。`);
      }
    }
    // 使用者只改營收時，利益率跟著營業槓桿動（營收多、費用沒有等比例多）
    const leverageShift = userRevenue ? (levAt(revenue.value) ?? 0) - (levAt(anchorRev.value) ?? 0) : 0;
    const marginValue = mOv ? mOv.value : baseMargin + leverageShift;
    const opMargin: Range = mOv
      ? { value: mOv.value, low: mOv.low ?? mOv.value, high: mOv.high ?? mOv.value }
      : { value: marginValue, low: marginValue - marginHalfWidth * widen, high: marginValue + marginHalfWidth * widen };
    if (mOv) marginSource = 'user';
    assumptions.push({
      key: 'op_margin',
      label: '營業利益率',
      unit: 'ratio',
      period: label,
      ...opMargin,
      basis: mOv
        ? mOv.basis
        : marginSource === 'implied'
          ? `市場隱含：讓每股盈餘等於「${anchorEps?.basis ?? ''}」；趨勢推估是 ${pct(trendMargin)}（${marginBasisText}）`
          : marginBasisText,
      kind: mOv ? 'assumption' : 'inference',
      needsReview: marginHist.length < 8 && !mOv,
      reviewReason: marginHist.length < 8 && !mOv ? '營業利益率歷史不到 8 季' : undefined,
      overridden: Boolean(mOv),
    });

    const hasUserView = Boolean(userRevenue || mOv || blOv || shOv || brOv);
    const base = calc(revenue.value, opMargin.value);
    const noView = calc(anchorRev.value, baseMargin);
    const dRevHi = calc(revenue.high, opMargin.value).eps - base.eps;
    const dRevLo = calc(revenue.low, opMargin.value).eps - base.eps;
    const dMarHi = calc(revenue.value, opMargin.high).eps - base.eps;
    const dMarLo = calc(revenue.value, opMargin.low).eps - base.eps;
    let eps: Range = { value: base.eps, low: base.eps - Math.hypot(dRevLo, dMarLo), high: base.eps + Math.hypot(dRevHi, dMarHi) };
    if (!hasUserView && marginSource === 'implied' && anchorEps && beatResiduals.length >= 3) {
      // 沒有加看法時，區間用這家公司過去「實際相對於調整後共識」的離散程度
      const lo = Math.min(Math.min(...beatResiduals), -0.03) * widen;
      const hi = Math.max(Math.max(...beatResiduals), 0.03) * widen;
      const a = Math.abs(anchorEps.value);
      eps = { value: base.eps, low: base.eps + a * lo, high: base.eps + a * hi };
    }
    const adjEps: Range | null = adjBridge === null ? null : { value: eps.value + adjBridge, low: eps.low + adjBridge, high: eps.high + adjBridge };
    const trendCalc = calc(trendRevenue.value, levAt(trendRevenue.value) ?? mf.values[k]);

    if (k === 0) {
      assumptions.push({
        key: 'below_line',
        label: '營業利益以下淨額（利息、稅、其他）',
        unit: 'USD',
        period: label,
        value: base.bl,
        low: Math.min(...blAbs, base.bl),
        high: Math.max(...blAbs, base.bl),
        basis: blOv ? blOv.basis : blRatio !== null ? `營業利益的 ${pct(blRatio)}（最近 4 季中位數）` : '最近 4 季平均（絕對金額）',
        kind: blOv ? 'assumption' : 'inference',
        needsReview: false,
        overridden: Boolean(blOv),
      });
      assumptions.push({
        key: 'shares',
        label: '稀釋加權平均股數',
        unit: 'shares',
        period: label,
        value: shares,
        low: shares * 0.99,
        high: shares * 1.01,
        basis: shOv ? shOv.basis : `上一季 ×（1＋最近 4 季平均變化 ${pct(shareGrowth, 2)}）`,
        kind: shOv ? 'assumption' : 'inference',
        needsReview: false,
        overridden: Boolean(shOv),
      });
      if (consensus !== null || bridges.length > 0 || brOv) assumptions.push({
        key: 'adj_bridge',
        label: '調整後 EPS 與 GAAP EPS 的每股差額',
        unit: 'USD/share',
        period: label,
        value: adjBridge ?? 0,
        low: bridges.length ? Math.min(...bridges) : 0,
        high: bridges.length ? Math.max(...bridges) : 0,
        basis: brOv
          ? brOv.basis
          : bridgeDefault !== null
            ? `最近 ${bridges.length} 季「公布的調整後 EPS − GAAP EPS」的中位數（推算）`
            : '尚無資料：沒有可比的調整後 EPS 歷史',
        kind: brOv ? 'assumption' : 'inference',
        needsReview: adjBridge === null,
        reviewReason: adjBridge === null ? '沒有數據' : undefined,
        overridden: Boolean(brOv),
      });
    }

    const prevYear = revSoFar[revSoFar.length - 4];
    const prevQ = revSoFar[revSoFar.length - 1];
    forecast.push({
      label,
      fy: pos.fy,
      fq: pos.fq,
      ym,
      revenue,
      revenueSource,
      revenueBasis,
      segments: segs,
      trendRevenue,
      opMargin,
      marginSource,
      trendMargin,
      opIncome: base.oi,
      belowLine: base.bl,
      netIncome: base.ni,
      shares,
      eps,
      adjBridge,
      adjEps,
      trendAdjEps: adjBridge === null ? null : trendCalc.eps + adjBridge,
      anchorEps,
      hasUserView,
      userDelta: {
        revenuePct: (revenue.value / anchorRev.value - 1) * 100,
        epsPct: Math.abs(noView.eps + (adjBridge ?? 0)) > 0.005 ? ((base.eps - noView.eps) / Math.abs(noView.eps + (adjBridge ?? 0))) * 100 : null,
      },
      guidanceRevenue,
      consensusRevenue,
      consensusEps,
      yoy: prevYear ? revenue.value / prevYear - 1 : null,
      qoq: prevQ ? revenue.value / prevQ - 1 : null,
    });
    revSoFar.push(revenue.value);
  }

  // ── 年度 ──
  const years: YearSummary[] = [];
  const fyList = [...new Set([...hist.slice(-8).map((q) => q.fy), ...forecast.map((q) => q.fy)])].sort();
  for (const fy of fyList) {
    const act = hist.filter((q) => q.fy === fy);
    const fc = forecast.filter((q) => q.fy === fy);
    if (act.length + fc.length !== 4) continue;
    const revenue = act.reduce((s, q) => s + (q.revenue ?? 0), 0) + fc.reduce((s, q) => s + q.revenue.value, 0);
    const opIncome = act.reduce((s, q) => s + (q.opIncome ?? q.netIncome ?? 0), 0) + fc.reduce((s, q) => s + q.opIncome, 0);
    const netIncome = act.reduce((s, q) => s + (q.netIncome ?? 0), 0) + fc.reduce((s, q) => s + q.netIncome, 0);
    const eps = act.reduce((s, q) => s + (q.epsDiluted ?? 0), 0) + fc.reduce((s, q) => s + q.eps.value, 0);
    let adjEps: number | null = 0;
    for (const q of act) {
      const s = consensus?.surprises.find((x) => x.ym === q.ym);
      if (s) adjEps = adjEps === null ? null : adjEps + s.actual;
      else adjEps = null; // 沒有公布值就留空，不用差額硬推
    }
    for (const q of fc) adjEps = adjEps === null || q.adjEps === null ? null : adjEps + q.adjEps.value;
    const prior = hist.filter((q) => q.fy === fy - 1);
    const priorFc = forecast.filter((q) => q.fy === fy - 1);
    const priorRev =
      prior.length + priorFc.length === 4
        ? prior.reduce((s, q) => s + (q.revenue ?? 0), 0) + priorFc.reduce((s, q) => s + q.revenue.value, 0)
        : null;
    const fyEndYm = (fc.at(-1) ?? act.at(-1))?.ym;
    const label = `FY${String(fy).slice(-2)}`;
    const cEpsEv = evidenceFor(evidence, 'eps', label, ['sellside']);
    const cRevEv = evidenceFor(evidence, 'revenue', label, ['sellside']);
    years.push({
      fy,
      label,
      revenue,
      opIncome,
      netIncome,
      eps,
      adjEps,
      actualQuarters: act.length,
      revenueYoy: priorRev ? revenue / priorRev - 1 : null,
      consensusEps: cEpsEv.length
        ? mean(cEpsEv.map(mid).filter((v): v is number => v !== null))
        : (consensus?.yearlyEps.find((r) => r.ym === fyEndYm)?.mean ?? null),
      consensusRevenue: cRevEv.length
        ? mean(cRevEv.map(mid).filter((v): v is number => v !== null))
        : (consensus?.yearlyRevenue.find((r) => r.ym === fyEndYm)?.mean ?? null),
    });
  }

  // ── 和財測、共識、趨勢比 ──
  const comparisons: Comparison[] = [];
  const push = (period: string, metric: Comparison['metric'], ours: number, other: number, otherName: string): void => {
    if (!Number.isFinite(ours) || !Number.isFinite(other) || other === 0) return;
    const diffPct = (ours / other - 1) * 100;
    comparisons.push({ period, metric, ours, other, otherName, diffPct, flagged: Math.abs(diffPct) > 10 });
  };
  for (const q of forecast) {
    if (q.guidanceRevenue) push(q.label, 'revenue', q.revenue.value, (q.guidanceRevenue.low + q.guidanceRevenue.high) / 2, '公司財測中值');
    if (q.consensusRevenue) push(q.label, 'revenue', q.revenue.value, q.consensusRevenue.value, '賣方共識');
    if (q.revenueSource !== 'trend') push(q.label, 'revenue', q.revenue.value, q.trendRevenue.value, '趨勢推估');
    if (q.consensusEps && q.adjEps) push(q.label, 'eps', q.adjEps.value, q.consensusEps.value, '賣方共識');
  }
  for (const y of years) {
    if (y.actualQuarters === 4) continue;
    if (y.consensusRevenue !== null) push(y.label, 'revenue', y.revenue, y.consensusRevenue, '賣方共識');
    if (y.consensusEps !== null && y.adjEps !== null) push(y.label, 'eps', y.adjEps, y.consensusEps, '賣方共識');
  }

  // ── 哪些假設要請使用者親自看 ──
  const next = forecast[0];
  if (next) {
    const nextAssumptions = assumptions.filter((a) => a.period === next.label && (a.key === 'revenue' || a.key.startsWith('segment:') || a.key === 'op_margin'));
    let top: Assumption | undefined;
    let topImpact = 0;
    for (const a of nextAssumptions) {
      const impact =
        a.key === 'op_margin'
          ? Math.abs((a.high - a.low) * next.revenue.value) / next.shares
          : Math.abs((a.high - a.low) * next.opMargin.value) / next.shares;
      if (impact > topImpact) [top, topImpact] = [a, impact];
    }
    if (top && !top.overridden) {
      top.needsReview = true;
      top.reviewReason = `對 ${next.label} EPS 影響最大（上下緣相差約 ${topImpact.toFixed(2)} ${money().perShare}）`;
    }
    for (const c of comparisons.filter((x) => x.flagged && x.period === next.label)) {
      const a = assumptions.find((x) => x.period === next.label && (c.metric === 'revenue' ? x.key === 'revenue' || x.key.startsWith('segment:') : x.key === 'op_margin'));
      if (a) {
        a.needsReview = true;
        a.reviewReason = `和${c.otherName}差 ${c.diffPct.toFixed(0)}%`;
      }
    }
    if (next.marginSource === 'implied' && Math.abs(next.opMargin.value - next.trendMargin) > 0.02) {
      const a = assumptions.find((x) => x.period === next.label && x.key === 'op_margin');
      if (a && !a.overridden) {
        a.needsReview = true;
        a.reviewReason = `市場隱含的利益率（${pct(next.opMargin.value)}）和趨勢（${pct(next.trendMargin)}）差 ${Math.abs((next.opMargin.value - next.trendMargin) * 100).toFixed(1)} 個百分點`;
      }
    }
  }

  return {
    ticker: f.profile.ticker,
    asOf: today(),
    history: hist,
    forecast,
    years,
    assumptions,
    comparisons,
    accuracy: {
      revenueMdape: totalPath[0]?.historicalMdape ?? null,
      revenueSample: totalPath[0]?.sampleSize ?? 0,
      marginMaePts: useLeverage ? mean(levErrs) * 100 : mf.maePts,
      typicalBeatPct: typicalBeat !== null ? typicalBeat * 100 : null,
      beatSample: beatRatios.length,
    },
    guidanceBeatsPct,
    limitedHistory: limited,
    notes,
  };
}
