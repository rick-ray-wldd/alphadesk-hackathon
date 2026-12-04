/**
 * 季度數字的機械式預測。
 * 目的不是打敗分析師，而是給使用者一個「不加任何看法」時最準的基準，以及用歷史誤差量出來的區間。
 * 所有方法只用當下已知的歷史，回測用逐季往前走（walk-forward）的方式，不偷看未來。
 */

export const mean = (a: number[]): number => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : NaN);

export function median(a: number[]): number {
  if (!a.length) return NaN;
  const s = [...a].sort((x, y) => x - y);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/** 線性內插的分位數，p 介於 0–1 */
export function quantile(a: number[], p: number): number {
  if (!a.length) return NaN;
  const s = [...a].sort((x, y) => x - y);
  const pos = (s.length - 1) * p;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return s[lo] + (s[hi] - s[lo]) * (pos - lo);
}

/** 最小平方：解 (XᵀX)β = Xᵀy，高斯消去 */
export function leastSquares(X: number[][], y: number[]): number[] | null {
  const k = X[0]?.length ?? 0;
  const A: number[][] = Array.from({ length: k }, () => new Array<number>(k + 1).fill(0));
  for (let r = 0; r < X.length; r++) {
    for (let i = 0; i < k; i++) {
      for (let j = 0; j < k; j++) A[i][j] += X[r][i] * X[r][j];
      A[i][k] += X[r][i] * y[r];
    }
  }
  for (let c = 0; c < k; c++) {
    let piv = c;
    for (let r = c + 1; r < k; r++) if (Math.abs(A[r][c]) > Math.abs(A[piv][c])) piv = r;
    if (Math.abs(A[piv][c]) < 1e-12) return null;
    [A[c], A[piv]] = [A[piv], A[c]];
    for (let r = 0; r < k; r++) {
      if (r === c) continue;
      const f = A[r][c] / A[c][c];
      for (let j = c; j <= k; j++) A[r][j] -= f * A[c][j];
    }
  }
  return A.map((row, i) => row[k] / row[i]);
}

export interface MethodDef {
  id: string;
  label: string;
  /** 最少需要幾季歷史 */
  need: number;
  predict: (h: number[]) => number | null;
}

const positive = (h: number[], count: number): boolean => h.length >= count && h.slice(-count).every((x) => x > 0);

export const METHODS: MethodDef[] = [
  {
    id: 'qoq4',
    label: '上一季 ×（1＋最近 4 季季增率平均）',
    need: 5,
    predict: (h) => {
      if (!positive(h, 5)) return null;
      const n = h.length;
      return h[n - 1] * (1 + mean([1, 2, 3, 4].map((k) => h[n - k] / h[n - k - 1] - 1)));
    },
  },
  {
    id: 'yoy_last',
    label: '去年同季 ×（1＋最近一季年增率）',
    need: 5,
    predict: (h) => {
      if (!positive(h, 5)) return null;
      const n = h.length;
      return h[n - 4] * (h[n - 1] / h[n - 5]);
    },
  },
  {
    id: 'yoy_trend',
    label: '去年同季 ×（1＋年增率，並延續年增率的變化）',
    need: 6,
    predict: (h) => {
      if (!positive(h, 6)) return null;
      const n = h.length;
      const g1 = h[n - 1] / h[n - 5] - 1;
      const g2 = h[n - 2] / h[n - 6] - 1;
      return h[n - 4] * (1 + g1 + 0.5 * (g1 - g2));
    },
  },
  {
    id: 'yoy_avg2',
    label: '去年同季 ×（1＋最近兩季年增率的平均）',
    need: 6,
    predict: (h) => {
      if (!positive(h, 6)) return null;
      const n = h.length;
      return h[n - 4] * (1 + mean([h[n - 1] / h[n - 5] - 1, h[n - 2] / h[n - 6] - 1]));
    },
  },
  {
    id: 'seasonal_reg',
    label: '最近 12 季的對數線性趨勢＋季節因子',
    need: 12,
    predict: (h) => {
      if (!positive(h, 12)) return null;
      const y = h.slice(-12).map(Math.log);
      // 解 y = a + b·t + 季節虛擬變數（3 個）的最小平方
      const rows = y.map((_, i) => {
        const s = i % 4;
        return [1, i, s === 1 ? 1 : 0, s === 2 ? 1 : 0, s === 3 ? 1 : 0];
      });
      const beta = leastSquares(rows, y);
      if (!beta) return null;
      const s = 12 % 4;
      const x = [1, 12, s === 1 ? 1 : 0, s === 2 ? 1 : 0, s === 3 ? 1 : 0];
      return Math.exp(x.reduce((acc, v, i) => acc + v * beta[i], 0));
    },
  },
  {
    id: 'seasonal_mom',
    label: '上一季 ×（去年同季季增率＋近兩季相對去年的動能）',
    need: 7,
    predict: (h) => {
      if (!positive(h, 7)) return null;
      const n = h.length;
      const q = (i: number): number => h[i] / h[i - 1] - 1;
      const momentum = mean([q(n - 1) - q(n - 5), q(n - 2) - q(n - 6)]);
      return h[n - 1] * (1 + q(n - 4) + momentum);
    },
  },
  {
    id: 'seasonal_qoq2',
    label: '上一季 × 過去兩年同季季增幅的平均',
    need: 9,
    predict: (h) => {
      if (!positive(h, 9)) return null;
      const n = h.length;
      return h[n - 1] * mean([h[n - 4] / h[n - 5], h[n - 8] / h[n - 9]]);
    },
  },
];

export interface AdaptiveConfig {
  /** 用最近幾次的誤差評分 */
  window: number;
  /** 取分數最好的前幾個方法加權平均 */
  topK: number;
  /** 偏差修正的收縮係數；0 表示不修正 */
  biasShrink: number;
  /** 至少要有幾次歷史誤差才信任評分，否則用預設方法 */
  minScored: number;
  methods?: string[];
}

export const DEFAULT_CONFIG: AdaptiveConfig = { window: 12, topK: 4, biasShrink: 0, minScored: 4 };

/** errs[methodId][t] = ln(實際值 ÷ 只用 t 之前的資料做出的預測)；算不出來是 null */
export function methodErrors(h: number[], methods: MethodDef[] = METHODS): Record<string, (number | null)[]> {
  const out: Record<string, (number | null)[]> = {};
  for (const m of methods) {
    const row: (number | null)[] = new Array<number | null>(h.length).fill(null);
    for (let t = m.need; t < h.length; t++) {
      const p = m.predict(h.slice(0, t));
      row[t] = p !== null && p > 0 && h[t] > 0 ? Math.log(h[t] / p) : null;
    }
    out[m.id] = row;
  }
  return out;
}

interface Scored {
  method: MethodDef;
  score: number;
  pred: number;
}

function scoreMethods(
  h: number[],
  t: number,
  errs: Record<string, (number | null)[]>,
  cfg: AdaptiveConfig,
  methods: MethodDef[],
): Scored[] {
  const scored: Scored[] = [];
  const hist = h.slice(0, t);
  for (const m of methods) {
    const pred = m.predict(hist);
    if (pred === null || !(pred > 0)) continue;
    const past = (errs[m.id] ?? []).slice(0, t).filter((e): e is number => e !== null).slice(-cfg.window);
    if (past.length < cfg.minScored) continue;
    // 去掉最大的一次誤差再平均，避免單一異常季（例如疫情）決定方法
    const abs = past.map(Math.abs).sort((a, b) => a - b);
    const trimmed = abs.length >= 6 ? abs.slice(0, -1) : abs;
    scored.push({ method: m, score: mean(trimmed), pred });
  }
  return scored.sort((a, b) => a.score - b.score);
}

/** 只用 h[0..t-1] 預測第 t 期（未做偏差修正） */
function combineAt(
  h: number[],
  t: number,
  errs: Record<string, (number | null)[]>,
  cfg: AdaptiveConfig,
  methods: MethodDef[],
): { pred: number; used: Scored[] } | null {
  const scored = scoreMethods(h, t, errs, cfg, methods);
  if (!scored.length) {
    // 歷史太短：依序退回較簡單的方法
    const hist = h.slice(0, t);
    for (const id of ['yoy_last', 'qoq4']) {
      const m = methods.find((x) => x.id === id);
      const p = m?.predict(hist) ?? null;
      if (m && p !== null && p > 0) return { pred: p, used: [{ method: m, score: NaN, pred: p }] };
    }
    const last = hist.at(-1);
    return last !== undefined && last > 0 ? { pred: last, used: [] } : null;
  }
  const top = scored.slice(0, cfg.topK);
  const weights = top.map((s) => 1 / Math.max(s.score, 0.002));
  const wsum = weights.reduce((a, b) => a + b, 0);
  const logPred = top.reduce((s, x, i) => s + (weights[i] / wsum) * Math.log(x.pred), 0);
  return { pred: Math.exp(logPred), used: top };
}

export interface Prediction {
  value: number;
  low: number;
  high: number;
  /** 採用的方法與權重說明 */
  basis: string;
  methods: string[];
  /** 這套做法在這家公司過去幾季的樣本外誤差（絕對值，百分比）的中位數 */
  historicalMdape: number | null;
  sampleSize: number;
  biasApplied: number;
}

/**
 * 預測下一期，並用同一套做法過去的樣本外誤差定出 80% 區間（第 10–90 百分位）。
 * 樣本外誤差：每一期都只用當時已知的資料重跑一次整套流程（含選方法）。
 */
export function adaptivePredict(h: number[], cfg: AdaptiveConfig = DEFAULT_CONFIG): Prediction | null {
  const methods = cfg.methods ? METHODS.filter((m) => cfg.methods?.includes(m.id)) : METHODS;
  const errs = methodErrors(h, methods);
  const n = h.length;
  const raw = combineAt(h, n, errs, cfg, methods);
  if (!raw) return null;

  // 這套「選方法＋加權」流程自己過去的樣本外誤差
  const own: number[] = [];
  for (let t = Math.max(6, n - 12); t < n; t++) {
    const c = combineAt(h, t, errs, cfg, methods);
    if (c && h[t] > 0) own.push(Math.log(h[t] / c.pred));
  }
  const recent = own.slice(-cfg.window);
  const bias = recent.length >= 4 && cfg.biasShrink > 0 ? cfg.biasShrink * median(recent) : 0;
  const value = raw.pred * Math.exp(bias);
  const centered = own.map((e) => e - bias);
  let lo: number;
  let hi: number;
  if (centered.length >= 6) {
    lo = Math.min(quantile(centered, 0.08), -0.002);
    hi = Math.max(quantile(centered, 0.92), 0.002);
  } else {
    const spread = centered.length ? 1.5 * mean(centered.map(Math.abs)) : 0.08;
    lo = -Math.max(spread, 0.01);
    hi = Math.max(spread, 0.01);
  }
  const names = raw.used.map((u) => u.method.label);
  return {
    value,
    low: value * Math.exp(lo),
    high: value * Math.exp(hi),
    basis: names.length
      ? `回測誤差最小的方法：${names.join('；')}${bias !== 0 ? `；再依過去偏差修正 ${(bias * 100).toFixed(1)}%` : ''}`
      : '歷史不足，沿用上一季',
    methods: raw.used.map((u) => u.method.id),
    historicalMdape: own.length ? median(own.map((e) => Math.abs(Math.exp(e) - 1))) * 100 : null,
    sampleSize: own.length,
    biasApplied: bias,
  };
}

/** 往後連續預測 k 期：把上一期的預測接回歷史再預測下一期；區間隨期數放寬（√k） */
export function adaptivePath(h: number[], steps: number, cfg: AdaptiveConfig = DEFAULT_CONFIG): Prediction[] {
  const out: Prediction[] = [];
  const hist = [...h];
  let first: Prediction | null = null;
  for (let k = 1; k <= steps; k++) {
    const p = adaptivePredict(hist, cfg);
    if (!p) break;
    if (!first) first = p;
    const widen = Math.sqrt(k);
    const lowPct = (first.low / first.value - 1) * widen;
    const highPct = (first.high / first.value - 1) * widen;
    out.push({ ...p, low: p.value * (1 + Math.max(lowPct, -0.95)), high: p.value * (1 + highPct) });
    hist.push(p.value);
  }
  return out;
}

export interface BacktestSummary {
  id: string;
  label: string;
  n: number;
  mdape: number;
  mape: number;
  /** 預測落在實際值 ±2% 以內的比例 */
  within2pct: number;
  /** 實際值落在 80% 區間內的比例（只有 adaptive 有） */
  coverage?: number;
}

export interface BacktestDetail {
  index: number;
  actual: number;
  predicted: number;
  low: number;
  high: number;
  errorPct: number;
}

/** 對一條序列做逐季回測：比較每個固定方法與 adaptive 的樣本外誤差 */
export function backtestSeries(
  h: number[],
  evalCount = 12,
  cfg: AdaptiveConfig = DEFAULT_CONFIG,
): { summaries: BacktestSummary[]; details: BacktestDetail[] } {
  const n = h.length;
  const start = Math.max(8, n - evalCount);
  const apes: Record<string, number[]> = { adaptive: [] };
  for (const m of METHODS) apes[m.id] = [];
  const details: BacktestDetail[] = [];
  let covered = 0;
  for (let t = start; t < n; t++) {
    const hist = h.slice(0, t);
    const actual = h[t];
    if (!(actual > 0)) continue;
    for (const m of METHODS) {
      const p = m.predict(hist);
      if (p !== null && p > 0) apes[m.id].push(Math.abs(p / actual - 1) * 100);
    }
    const a = adaptivePredict(hist, cfg);
    if (a) {
      apes.adaptive.push(Math.abs(a.value / actual - 1) * 100);
      if (actual >= a.low && actual <= a.high) covered++;
      details.push({ index: t, actual, predicted: a.value, low: a.low, high: a.high, errorPct: (a.value / actual - 1) * 100 });
    }
  }
  const summarize = (id: string, label: string): BacktestSummary => {
    const e = apes[id] ?? [];
    return {
      id,
      label,
      n: e.length,
      mdape: median(e),
      mape: mean(e),
      within2pct: e.length ? e.filter((x) => x <= 2).length / e.length : NaN,
    };
  };
  const adaptive = summarize('adaptive', '依回測自動選方法（本工具預設）');
  adaptive.coverage = apes.adaptive.length ? covered / apes.adaptive.length : NaN;
  return { summaries: [adaptive, ...METHODS.map((m) => summarize(m.id, m.label))], details };
}

/** 有公司財測時：財測中值 ×（1＋過去實際值超出財測中值的幅度） */
export function guidanceAnchored(
  low: number,
  high: number,
  pastBeatsPct: number[],
): { value: number; low: number; high: number; basis: string; hasHistory: boolean } {
  const mid = (low + high) / 2;
  if (pastBeatsPct.length >= 2) {
    const b = median(pastBeatsPct) / 100;
    const bLo = Math.min(...pastBeatsPct) / 100;
    const bHi = Math.max(...pastBeatsPct) / 100;
    return {
      value: mid * (1 + b),
      low: mid * (1 + bLo),
      high: mid * (1 + bHi),
      basis: `財測中值 ×（1＋過去 ${pastBeatsPct.length} 次超出財測中值的中位數 ${(b * 100).toFixed(1)}%）`,
      hasHistory: true,
    };
  }
  return {
    value: high,
    low: mid,
    high: high + (high - mid),
    basis: '財測上緣（假設：沒有過去超出幅度的紀錄，多數公司實際值落在財測上緣附近）',
    hasHistory: false,
  };
}
