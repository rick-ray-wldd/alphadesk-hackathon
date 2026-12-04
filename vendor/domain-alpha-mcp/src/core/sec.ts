import { readFile } from 'node:fs/promises';
import { Http, TTL, asArray, asNumber, asString, field, pathGet } from './http.js';
import type { CompanyProfile, FilingRef, Fundamentals, QuarterRow } from './types.js';

const SEC_TICKERS_URL = 'https://www.sec.gov/files/company_tickers.json';
const EDGAR_ENTITY_SEARCH_URL = 'https://efts.sec.gov/LATEST/search-index?keysTyped=';
const MIRROR_URL =
  'https://raw.githubusercontent.com/jadchaar/sec-cik-mapper/main/mappings/stocks/ticker_to_cik.json';

export function normalizeTicker(t: string): string {
  return t.trim().toUpperCase().replace(/[.\s/]/g, '-');
}

let bundled: Record<string, string> | null = null;
async function loadBundledMap(): Promise<Record<string, string>> {
  if (bundled) return bundled;
  try {
    const raw = await readFile(new URL('../../data/ticker_to_cik.json', import.meta.url), 'utf8');
    const parsed = JSON.parse(raw) as unknown;
    const out: Record<string, string> = {};
    if (parsed && typeof parsed === 'object') {
      for (const [k, v] of Object.entries(parsed)) if (typeof v === 'string') out[k] = v;
    }
    bundled = out;
  } catch {
    bundled = {};
  }
  return bundled;
}

export interface EntityHit {
  cik: string;
  name: string;
  tickers: string[];
}

/**
 * SEC 自己的公司搜尋（每天更新）。對照表鏡像停在 2025 年 2 月，之後上市的公司只有這裡查得到；
 * 找不到代號時也用它列出候選。
 */
export async function searchEdgarEntities(http: Http, query: string): Promise<EntityHit[]> {
  const data = await http.getJson(`${EDGAR_ENTITY_SEARCH_URL}${encodeURIComponent(query)}`, { ttlMs: TTL.day });
  const out: EntityHit[] = [];
  for (const hit of asArray(pathGet(data, 'hits', 'hits'))) {
    const id = asString(field(hit, '_id'));
    if (!/^\d{1,10}$/.test(id)) continue;
    const src = field(hit, '_source');
    out.push({
      cik: id.padStart(10, '0'),
      name: asString(field(src, 'entity')).replace(/\s*\([^)]*\)\s*$/, ''),
      tickers: asString(field(src, 'tickers'))
        .split(/[,\s]+/)
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean),
    });
  }
  return out;
}

/** 代號 → SEC 公司編號（10 碼）。順序：SEC 官方清單（有設識別字串時）→ SEC 公司搜尋 → 公開鏡像 → 套件內建的快照。 */
export async function resolveCik(http: Http, ticker: string): Promise<string> {
  const t = normalizeTicker(ticker);
  if (/^\d{4,6}$/.test(t)) {
    throw new Error(
      `「${t}」看起來是台股或其他市場的代號。這一版只支援在美國 SEC 申報 10-Q／10-K 的公司（美股代號，例如 NVDA、AAPL）。`,
    );
  }
  if (process.env.SEC_USER_AGENT) {
    try {
      const data = await http.getJson(SEC_TICKERS_URL, { ttlMs: TTL.week });
      if (data && typeof data === 'object') {
        for (const row of Object.values(data)) {
          if (asString(field(row, 'ticker')).toUpperCase() === t) {
            const n = asNumber(field(row, 'cik_str'));
            if (n !== null) return String(n).padStart(10, '0');
          }
        }
      }
    } catch {
      // 官方清單拿不到就用鏡像
    }
  }
  let candidates: EntityHit[] = [];
  try {
    candidates = (await searchEdgarEntities(http, t)).filter((h) => h.tickers.length > 0);
    // 只認代號完全相同的；名字裡剛好有這幾個字的別家公司不算
    const exact = candidates.find((h) => h.tickers.includes(t));
    if (exact) return exact.cik;
  } catch {
    // 公司搜尋連不上就用鏡像
  }
  try {
    const m = await http.getJson(MIRROR_URL, { ttlMs: TTL.week });
    const v = field(m, t);
    if (typeof v === 'string') return v.padStart(10, '0');
  } catch {
    // 鏡像也拿不到就用內建快照
  }
  const snap = await loadBundledMap();
  const hit = snap[t];
  if (hit) return hit.padStart(10, '0');
  const suggest = candidates
    .slice(0, 3)
    .map((h) => `${h.tickers[0]}（${h.name}）`)
    .join('、');
  throw new Error(
    `找不到代號 ${t}。支援的是在美國 SEC 申報 10-Q／10-K 的公司，以及台股（4–6 位數字代號）。${
      suggest ? `SEC 的公司搜尋裡名稱相近的有：${suggest}。` : '請確認代號，或改用公司在美國掛牌的代號。'
    }`,
  );
}

// ───────────────────────── 日期與財年 ─────────────────────────

export function dayDiff(a: string, b: string): number {
  return Math.round((Date.parse(b) - Date.parse(a)) / 86_400_000);
}

export function addDays(d: string, n: number): string {
  return new Date(Date.parse(d) + n * 86_400_000).toISOString().slice(0, 10);
}

/** 52／53 週制的季末會落在月初幾天，往前歸到上個月 */
function monthOf(end: string): { y: number; m: number } {
  const y = Number(end.slice(0, 4));
  const m = Number(end.slice(5, 7));
  const d = Number(end.slice(8, 10));
  if (d <= 14) return m === 1 ? { y: y - 1, m: 12 } : { y, m: m - 1 };
  return { y, m };
}

export interface FiscalPos {
  fy: number;
  fq: number;
  ym: string;
  label: string;
}

export function fiscalPosition(end: string, fyEndMonth: number, fyOffset: number): FiscalPos {
  const { y, m } = monthOf(end);
  const diff = (m - fyEndMonth + 12) % 12;
  const fq = diff === 0 ? 4 : Math.max(1, Math.min(3, Math.round(diff / 3)));
  const monthsToEnd = (12 - diff) % 12;
  const endYear = y + Math.floor((m - 1 + monthsToEnd) / 12);
  const fy = endYear + fyOffset;
  return {
    fy,
    fq,
    ym: `${y}-${String(m).padStart(2, '0')}`,
    label: `${fq}Q${String(fy).slice(-2)}`,
  };
}

/** 往後推 n 季的財年位置（n 可為負） */
export function shiftQuarter(pos: { fy: number; fq: number }, n: number): { fy: number; fq: number; label: string } {
  const idx = pos.fy * 4 + (pos.fq - 1) + n;
  const fy = Math.floor(idx / 4);
  const fq = (idx % 4) + 1;
  return { fy, fq, label: `${fq}Q${String(fy).slice(-2)}` };
}

export function shiftYm(ym: string, months: number): string {
  const y = Number(ym.slice(0, 4));
  const m = Number(ym.slice(5, 7));
  const idx = y * 12 + (m - 1) + months;
  return `${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, '0')}`;
}

// ───────────────────────── XBRL 事實 → 季度序列 ─────────────────────────

interface RawFact {
  start: string | null;
  end: string;
  val: number;
  form: string;
  filed: string;
  fy: number | null;
  fp: string;
  accn: string;
}

export interface Flow {
  start: string;
  end: string;
  val: number;
  filed: string;
  days: number;
}

export interface QVal {
  end: string;
  start: string;
  val: number;
  filed: string;
  derived: boolean;
}

function rawFacts(facts: unknown, taxonomy: string, tag: string, unit: string): RawFact[] {
  const arr = asArray(pathGet(facts, 'facts', taxonomy, tag, 'units', unit));
  const out: RawFact[] = [];
  for (const r of arr) {
    const end = asString(field(r, 'end'));
    const val = asNumber(field(r, 'val'));
    if (!end || val === null) continue;
    const start = field(r, 'start');
    out.push({
      start: typeof start === 'string' ? start : null,
      end,
      val,
      form: asString(field(r, 'form')),
      filed: asString(field(r, 'filed')),
      fy: asNumber(field(r, 'fy')),
      fp: asString(field(r, 'fp')),
      accn: asString(field(r, 'accn')),
    });
  }
  return out;
}

/** 同一期間取最後申報的數字（含重編），但保留第一次公開的日期 */
export function collectFlows(raw: RawFact[]): Flow[] {
  const m = new Map<string, { f: Flow; latest: string }>();
  for (const r of raw) {
    if (!r.start) continue;
    const key = `${r.start}|${r.end}`;
    const cur = m.get(key);
    if (!cur) {
      m.set(key, {
        f: { start: r.start, end: r.end, val: r.val, filed: r.filed, days: dayDiff(r.start, r.end) },
        latest: r.filed,
      });
    } else {
      if (r.filed < cur.f.filed) cur.f.filed = r.filed;
      if (r.filed >= cur.latest) {
        cur.f.val = r.val;
        cur.latest = r.filed;
      }
    }
  }
  return [...m.values()].map((x) => x.f);
}

const isQuarterLen = (d: number): boolean => d >= 70 && d <= 125;

/**
 * 把「單季、累計、全年」混在一起的事實整理成單季。
 * 第四季公司通常不單獨申報：用 全年 − 前九個月（或 − 前三季加總）推出來。
 * mode='average' 用在加權平均股數：用天數加權反推。
 */
export function toQuarterly(flows: Flow[], mode: 'sum' | 'average' = 'sum'): QVal[] {
  const out = new Map<string, QVal>();
  for (const f of flows) {
    if (!isQuarterLen(f.days)) continue;
    const cur = out.get(f.end);
    if (!cur || Math.abs(f.days - 91) < Math.abs(dayDiff(cur.start, cur.end) - 91)) {
      out.set(f.end, { end: f.end, start: f.start, val: f.val, filed: f.filed, derived: false });
    }
  }
  const direct = [...out.values()];
  // 往回推第一季：公司只申報了「上半年」與「第二季」時（剛上市的公司常見），第一季＝上半年−第二季
  for (const c of flows) {
    if (c.days <= 125 || c.days > 200) continue;
    const q = direct.find((d) => d.end === c.end);
    if (!q) continue;
    const end = addDays(q.start, -1);
    const days = dayDiff(c.start, end);
    if (!isQuarterLen(days) || out.has(end)) continue;
    const val = mode === 'sum' ? c.val - q.val : (c.val * c.days - q.val * dayDiff(q.start, q.end)) / Math.max(days, 1);
    out.set(end, { end, start: c.start, val, filed: c.filed, derived: true });
  }
  const cums = flows
    .filter((f) => f.days > 125 && f.days <= 385)
    .sort((a, b) => a.end.localeCompare(b.end) || a.days - b.days);
  for (const c of cums) {
    if (out.has(c.end)) continue;
    let prev: Flow | undefined;
    for (const p of flows) {
      if (p === c || p.end >= c.end) continue;
      if (Math.abs(dayDiff(p.start, c.start)) > 10) continue;
      if (!prev || p.end > prev.end) prev = p;
    }
    if (prev) {
      const gap = dayDiff(prev.end, c.end);
      if (isQuarterLen(gap)) {
        const val =
          mode === 'sum' ? c.val - prev.val : (c.val * c.days - prev.val * prev.days) / Math.max(gap, 1);
        out.set(c.end, { end: c.end, start: addDays(prev.end, 1), val, filed: c.filed, derived: true });
        continue;
      }
    }
    if (c.days >= 340) {
      const inside = direct.filter((q) => q.end > c.start && q.end < c.end);
      if (inside.length === 3) {
        const sum = inside.reduce((s, q) => s + q.val, 0);
        const lastEnd = inside.map((q) => q.end).sort().at(-1) ?? c.start;
        out.set(c.end, {
          end: c.end,
          start: addDays(lastEnd, 1),
          val: mode === 'sum' ? c.val - sum : 4 * c.val - sum,
          filed: c.filed,
          derived: true,
        });
      }
    }
  }
  return [...out.values()].sort((a, b) => a.end.localeCompare(b.end));
}

function instants(raw: RawFact[]): Map<string, number> {
  const m = new Map<string, { val: number; filed: string }>();
  for (const r of raw) {
    if (r.start) continue;
    const cur = m.get(r.end);
    if (!cur || r.filed >= cur.filed) m.set(r.end, { val: r.val, filed: r.filed });
  }
  return new Map([...m.entries()].map(([k, v]) => [k, v.val]));
}

type Pick = 'max' | 'first';

function quarterlyOf(
  facts: unknown,
  tags: string[],
  unit: string,
  mode: 'sum' | 'average',
  pick: Pick,
): Map<string, QVal> {
  const merged = new Map<string, QVal>();
  for (const tag of tags) {
    const qs = toQuarterly(collectFlows(rawFacts(facts, 'us-gaap', tag, unit)), mode);
    for (const q of qs) {
      const cur = merged.get(q.end);
      if (!cur) merged.set(q.end, q);
      else if (pick === 'max' && q.val > cur.val) merged.set(q.end, { ...q, filed: cur.filed < q.filed ? cur.filed : q.filed });
    }
  }
  return merged;
}

function instantOf(facts: unknown, tags: string[], unit = 'USD'): Map<string, number> {
  const merged = new Map<string, number>();
  for (const tag of tags) {
    for (const [end, v] of instants(rawFacts(facts, 'us-gaap', tag, unit))) {
      if (!merged.has(end)) merged.set(end, v);
    }
  }
  return merged;
}

const REVENUE_TAGS = [
  'RevenueFromContractWithCustomerExcludingAssessedTax',
  'Revenues',
  'RevenueFromContractWithCustomerIncludingAssessedTax',
  'SalesRevenueNet',
  'RevenuesNetOfInterestExpense',
];

const SPLIT_FACTORS = [1.5, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 50];

/** 股數突然跳一個整數倍、獲利卻沒跟著跳，就是拆股：把更早的季度調到同一個基準 */
export function adjustForSplits(rows: QuarterRow[]): string[] {
  const notes: string[] = [];
  let factor = 1;
  for (let i = rows.length - 1; i > 0; i--) {
    const cur = rows[i];
    const prev = rows[i - 1];
    if (!cur || !prev) continue;
    if (factor !== 1) {
      // 先把 cur 之前累積的倍數套到 prev（下面再判斷 prev 與 cur 之間有沒有新的拆股）
    }
    const a = cur.sharesDiluted;
    const b = prev.sharesDiluted;
    if (a !== null && b !== null && b > 0 && !cur.derived && !prev.derived) {
      const ratio = (a / factor) / b;
      const hit = SPLIT_FACTORS.find((k) => Math.abs(ratio / k - 1) < 0.12);
      if (hit && ratio > 1.35) {
        factor *= hit;
        notes.push(`${cur.label} 前後股數差 ${hit} 倍，判定為 1 拆 ${hit}，更早的股數與 EPS 已調整到拆股後基準。`);
      }
    }
    if (factor !== 1) {
      if (prev.sharesDiluted !== null) prev.sharesDiluted *= factor;
      if (prev.epsDiluted !== null) prev.epsDiluted /= factor;
    }
  }
  // 推算出來的第四季若和前後季差太多（全年已重編、前九個月沒重編），改用前後季內插並重算 EPS
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (!r) continue;
    const before = rows[i - 1]?.sharesDiluted ?? null;
    const after = rows[i + 1]?.sharesDiluted ?? null;
    const ref = before !== null && after !== null ? (before + after) / 2 : (before ?? after);
    if (ref === null || ref <= 0) continue;
    const off = r.sharesDiluted === null ? Infinity : Math.abs(r.sharesDiluted / ref - 1);
    if (off > 0.15) {
      r.sharesDiluted = ref;
      if (r.netIncome !== null) r.epsDiluted = r.netIncome / ref;
    } else if (r.netIncome !== null && r.sharesDiluted !== null && r.sharesDiluted > 0) {
      const implied = r.netIncome / r.sharesDiluted;
      if (r.epsDiluted === null || (Math.abs(implied) > 0.01 && Math.abs(r.epsDiluted / implied - 1) > 0.25)) {
        r.epsDiluted = implied;
      }
    }
  }
  return notes;
}

function fiscalOffset(facts: unknown, fyEndMonth: number): number {
  const votes = new Map<number, number>();
  for (const tag of REVENUE_TAGS) {
    const byAccn = new Map<string, { end: string; fy: number }>();
    for (const r of rawFacts(facts, 'us-gaap', tag, 'USD')) {
      if (r.form !== '10-K' || r.fp !== 'FY' || r.fy === null || !r.start) continue;
      if (dayDiff(r.start, r.end) < 340) continue;
      const cur = byAccn.get(r.accn);
      if (!cur || r.end > cur.end) byAccn.set(r.accn, { end: r.end, fy: r.fy });
    }
    for (const { end, fy } of byAccn.values()) {
      const pos = fiscalPosition(end, fyEndMonth, 0);
      const off = fy - pos.fy;
      if (Math.abs(off) <= 1) votes.set(off, (votes.get(off) ?? 0) + 1);
    }
  }
  let best = 0;
  let bestN = 0;
  for (const [off, n] of votes) if (n > bestN) [best, bestN] = [off, n];
  return best;
}

export function buildQuarters(facts: unknown, fyEndMonth: number, maxQuarters = 28): {
  quarters: QuarterRow[];
  fiscalYearOffset: number;
  warnings: string[];
} {
  const warnings: string[] = [];
  const offset = fiscalOffset(facts, fyEndMonth);
  const rev = quarterlyOf(facts, REVENUE_TAGS, 'USD', 'sum', 'max');
  const cost = quarterlyOf(facts, ['CostOfRevenue', 'CostOfGoodsAndServicesSold', 'CostOfGoodsSold'], 'USD', 'sum', 'first');
  const gp = quarterlyOf(facts, ['GrossProfit'], 'USD', 'sum', 'first');
  const oi = quarterlyOf(facts, ['OperatingIncomeLoss'], 'USD', 'sum', 'first');
  const ni = quarterlyOf(facts, ['NetIncomeLoss', 'ProfitLoss', 'NetIncomeLossAvailableToCommonStockholdersBasic'], 'USD', 'sum', 'first');
  const eps = quarterlyOf(facts, ['EarningsPerShareDiluted', 'EarningsPerShareBasicAndDiluted', 'EarningsPerShareBasic'], 'USD/shares', 'sum', 'first');
  const sh = quarterlyOf(
    facts,
    ['WeightedAverageNumberOfDilutedSharesOutstanding', 'WeightedAverageNumberOfShareOutstandingBasicAndDiluted', 'WeightedAverageNumberOfSharesOutstandingBasic'],
    'shares',
    'average',
    'first',
  );
  const sbc = quarterlyOf(facts, ['ShareBasedCompensation', 'AllocatedShareBasedCompensationExpense'], 'USD', 'sum', 'first');
  const amort = quarterlyOf(facts, ['AmortizationOfIntangibleAssets'], 'USD', 'sum', 'first');
  const rnd = quarterlyOf(facts, ['ResearchAndDevelopmentExpense'], 'USD', 'sum', 'first');
  const sga = quarterlyOf(facts, ['SellingGeneralAndAdministrativeExpense'], 'USD', 'sum', 'first');
  const snm = quarterlyOf(facts, ['SellingAndMarketingExpense'], 'USD', 'sum', 'first');
  const gna = quarterlyOf(facts, ['GeneralAndAdministrativeExpense'], 'USD', 'sum', 'first');
  const cash = instantOf(facts, ['CashAndCashEquivalentsAtCarryingValue', 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents']);
  const sti = instantOf(facts, ['ShortTermInvestments', 'MarketableSecuritiesCurrent', 'AvailableForSaleSecuritiesDebtSecuritiesCurrent']);
  const ltd = instantOf(facts, ['LongTermDebt', 'LongTermDebtNoncurrent', 'ConvertibleNotesPayableNoncurrent', 'ConvertibleDebtNoncurrent', 'SeniorNotes', 'LongTermNotesPayable', 'LongTermDebtAndCapitalLeaseObligations']);
  const std = instantOf(facts, ['LongTermDebtCurrent', 'DebtCurrent', 'ShortTermBorrowings', 'CommercialPaper']);

  // 以營收的季別當時間軸；相距不到 45 天的重複季末只留一筆
  const ends = [...rev.keys()].sort();
  const timeline: string[] = [];
  for (const e of ends) {
    const last = timeline.at(-1);
    if (last && dayDiff(last, e) < 45) {
      const a = rev.get(last);
      const b = rev.get(e);
      if (a && b && a.derived && !b.derived) timeline[timeline.length - 1] = e;
      continue;
    }
    timeline.push(e);
  }
  const quarters: QuarterRow[] = [];
  for (const end of timeline.slice(-maxQuarters)) {
    const r = rev.get(end);
    if (!r) continue;
    const pos = fiscalPosition(end, fyEndMonth, offset);
    const g = gp.get(end)?.val ?? (cost.has(end) ? r.val - (cost.get(end)?.val ?? 0) : null);
    const sgaVal = sga.get(end)?.val ?? (snm.has(end) || gna.has(end) ? (snm.get(end)?.val ?? 0) + (gna.get(end)?.val ?? 0) : null);
    const cashVal = cash.has(end) ? (cash.get(end) ?? 0) + (sti.get(end) ?? 0) : null;
    const debtVal = ltd.has(end) || std.has(end) ? (ltd.get(end) ?? 0) + (std.get(end) ?? 0) : null;
    quarters.push({
      end,
      ym: pos.ym,
      fy: pos.fy,
      fq: pos.fq,
      label: pos.label,
      filed: r.filed,
      derived: r.derived,
      revenue: r.val,
      grossProfit: g,
      opIncome: oi.get(end)?.val ?? null,
      netIncome: ni.get(end)?.val ?? null,
      epsDiluted: eps.get(end)?.val ?? null,
      sharesDiluted: sh.get(end)?.val ?? null,
      sbc: sbc.get(end)?.val ?? null,
      amortIntangibles: amort.get(end)?.val ?? null,
      rnd: rnd.get(end)?.val ?? null,
      sga: sgaVal,
      cash: cashVal,
      debt: debtVal,
    });
  }
  // 中間缺季會讓季增率、年增率算錯：只保留最後一段連續的季度
  let startIdx = 0;
  for (let i = quarters.length - 1; i > 0; i--) {
    const a = quarters[i - 1];
    const b = quarters[i];
    if (a && b && dayDiff(a.end, b.end) > 135) {
      startIdx = i;
      warnings.push(`${a.label} 和 ${b.label} 之間缺季，只使用 ${b.label} 之後的資料。`);
      break;
    }
  }
  const usable = quarters.slice(startIdx);
  warnings.push(...adjustForSplits(usable));
  if (usable.length === 0) warnings.push('SEC 結構化資料裡找不到季度營收。這家公司可能不是申報 10-Q／10-K 的美國發行人。');
  return { quarters: usable, fiscalYearOffset: offset, warnings };
}

// ───────────────────────── 對外入口 ─────────────────────────

export async function loadFundamentals(http: Http, ticker: string): Promise<Fundamentals> {
  const t = normalizeTicker(ticker);
  const cik = await resolveCik(http, t);
  const sub = await http.getJson(`https://data.sec.gov/submissions/CIK${cik}.json`, { ttlMs: TTL.short * 4 });
  const fye = asString(field(sub, 'fiscalYearEnd'), '1231');
  let fyEndMonth = Number(fye.slice(0, 2)) || 12;
  if (Number(fye.slice(2, 4)) <= 14) fyEndMonth = fyEndMonth === 1 ? 12 : fyEndMonth - 1;

  const recent = pathGet(sub, 'filings', 'recent');
  const col = (k: string): unknown[] => asArray(field(recent, k));
  const forms = col('form');
  const filings: FilingRef[] = [];
  for (let i = 0; i < forms.length && filings.length < 40; i++) {
    const form = asString(forms[i]);
    if (!['10-K', '10-Q', '8-K', '20-F', '6-K'].includes(form)) continue;
    const accession = asString(col('accessionNumber')[i]);
    const doc = asString(col('primaryDocument')[i]);
    filings.push({
      form,
      filingDate: asString(col('filingDate')[i]),
      reportDate: asString(col('reportDate')[i]),
      items: asString(col('items')[i]),
      accession,
      url: `https://www.sec.gov/Archives/edgar/data/${Number(cik)}/${accession.replace(/-/g, '')}/${doc}`,
    });
  }

  const facts = await http.getJson(`https://data.sec.gov/api/xbrl/companyfacts/CIK${cik}.json`, { ttlMs: TTL.short * 4 });
  const built = buildQuarters(facts, fyEndMonth);
  const shares = [...instants(rawFacts(facts, 'dei', 'EntityCommonStockSharesOutstanding', 'shares')).entries()].sort((a, b) =>
    a[0].localeCompare(b[0]),
  );
  const profile: CompanyProfile = {
    ticker: t,
    cik,
    name: asString(field(sub, 'name'), t),
    sic: asString(field(sub, 'sic')),
    sicDescription: asString(field(sub, 'sicDescription')),
    fiscalYearEndMonth: fyEndMonth,
    fiscalYearOffset: built.fiscalYearOffset,
    exchanges: asArray(field(sub, 'exchanges')).map((e) => asString(e)),
    currency: 'USD',
    market: 'US',
    priceSymbol: t,
    website: asString(field(sub, 'website')) || undefined,
    description: asString(field(sub, 'description')) || undefined,
  };
  return {
    profile,
    quarters: built.quarters,
    sharesOutstanding: shares.at(-1)?.[1] ?? null,
    filings,
    warnings: built.warnings,
  };
}
