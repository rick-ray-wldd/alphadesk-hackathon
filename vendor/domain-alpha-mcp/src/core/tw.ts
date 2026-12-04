/**
 * 台股資料：FinMind 開放資料（單季財報、資產負債表、月營收、公司基本資料）。
 * 月營收每月 10 日前公布，所以一季結束後大約 10 天，季營收就幾乎確定了，比財報早一個多月。
 */
import { Http, TTL, asArray, asNumber, asString, field, today } from './http.js';
import { fiscalPosition } from './sec.js';
import type { Fundamentals, MonthlyRevenue, QuarterRow } from './types.js';

const BASE = 'https://api.finmindtrade.com/api/v4/data';

/** "2330"、"2330.TW"、"6488.two" → 股票代號；不是台股格式回傳 null */
export function parseTaiwanTicker(raw: string): string | null {
  const m = /^(\d{4,6}[A-Za-z]?)(?:\.(?:TW|TWO))?$/i.exec(raw.trim());
  return m ? m[1].toUpperCase() : null;
}

async function dataset(http: Http, name: string, id: string, start: string): Promise<unknown[]> {
  const token = process.env.FINMIND_TOKEN;
  const url = `${BASE}?dataset=${name}&data_id=${encodeURIComponent(id)}&start_date=${start}`;
  const json = await http.getJson(url, { ttlMs: TTL.short * 6, headers: token ? { Authorization: `Bearer ${token}` } : undefined });
  return asArray(field(json, 'data'));
}

/** 法定申報期限：第一季 5/15、第二季 8/14、第三季 11/14、年度隔年 3/31。資料已經出現就代表已公布。 */
export function taiwanFilingDeadline(end: string): string {
  const y = Number(end.slice(0, 4));
  const m = Number(end.slice(5, 7));
  const deadline = m === 3 ? `${y}-05-15` : m === 6 ? `${y}-08-14` : m === 9 ? `${y}-11-14` : `${y + 1}-03-31`;
  const now = today();
  return deadline > now ? now : deadline;
}

type Pivot = Map<string, Record<string, number>>;

function pivot(rows: unknown[]): Pivot {
  const out: Pivot = new Map();
  for (const r of rows) {
    const date = asString(field(r, 'date'));
    const type = asString(field(r, 'type'));
    const value = asNumber(field(r, 'value'));
    if (!date || !type || value === null) continue;
    const cur = out.get(date) ?? {};
    cur[type] = value;
    out.set(date, cur);
  }
  return out;
}

export function buildTaiwanQuarters(statements: unknown[], balance: unknown[]): { quarters: QuarterRow[]; warnings: string[]; sharesOutstanding: number | null } {
  const warnings: string[] = [];
  const st = pivot(statements);
  const bs = pivot(balance);
  const quarters: QuarterRow[] = [];
  let usedPreTax = false;
  let lastShares: number | null = null;
  for (const end of [...st.keys()].sort()) {
    const v = st.get(end) ?? {};
    const revenue = v.Revenue ?? null;
    if (revenue === null || revenue <= 0) continue;
    const pos = fiscalPosition(end, 12, 0);
    const netIncome = v.EquityAttributableToOwnersOfParent ?? v.IncomeAfterTaxes ?? v.IncomeAfterTax ?? null;
    const eps = v.EPS ?? null;
    let opIncome = v.OperatingIncome ?? null;
    if (opIncome === null && v.PreTaxIncome !== undefined) {
      opIncome = v.PreTaxIncome;
      usedPreTax = true;
    }
    if (netIncome !== null && eps !== null && Math.abs(eps) >= 0.05) lastShares = netIncome / eps;
    const b = bs.get(end);
    const debt = b ? (b.BondsPayable ?? 0) + (b.LongtermBorrowings ?? 0) + (b.ShorttermBorrowings ?? 0) + (b.LongtermLiabilitiesCurrentPortion ?? 0) + (b.ShortTermNotesAndBillsPayable ?? 0) : null;
    quarters.push({
      end,
      ym: pos.ym,
      fy: pos.fy,
      fq: pos.fq,
      label: pos.label,
      filed: taiwanFilingDeadline(end),
      derived: false,
      revenue,
      grossProfit: v.GrossProfit ?? null,
      opIncome,
      netIncome,
      epsDiluted: eps,
      sharesDiluted: lastShares,
      sbc: null,
      amortIntangibles: null,
      rnd: null,
      sga: v.OperatingExpenses ?? null,
      cash: b?.CashAndCashEquivalents ?? null,
      debt,
    });
  }
  if (usedPreTax) warnings.push('這家公司的財報沒有「營業利益」這一項（金融業常見），改用稅前淨利代替；利益率的意義和一般公司不同。');
  if (quarters.length) warnings.push('台股的每股盈餘是基本每股盈餘（IFRS），股數由「歸屬母公司淨利 ÷ 每股盈餘」反推。');
  const lastBs = [...bs.keys()].sort().at(-1);
  const ordinary = lastBs ? bs.get(lastBs)?.OrdinaryShare : undefined;
  return { quarters: quarters.slice(-28), warnings, sharesOutstanding: ordinary ? ordinary / 10 : lastShares };
}

export function parseMonthlyRevenue(rows: unknown[]): MonthlyRevenue[] {
  const out: MonthlyRevenue[] = [];
  for (const r of rows) {
    const y = asNumber(field(r, 'revenue_year'));
    const m = asNumber(field(r, 'revenue_month'));
    const revenue = asNumber(field(r, 'revenue'));
    if (y === null || m === null || revenue === null) continue;
    out.push({ ym: `${y}-${String(m).padStart(2, '0')}`, revenue, published: asString(field(r, 'create_time')) || asString(field(r, 'date')) });
  }
  return out.sort((a, b) => a.ym.localeCompare(b.ym));
}

export async function loadTaiwanFundamentals(http: Http, id: string): Promise<Fundamentals> {
  const startYear = new Date().getFullYear() - 7;
  const start = `${startYear}-01-01`;
  const info = await dataset(http, 'TaiwanStockInfo', id, '');
  const first = info[0];
  if (!first) throw new Error(`找不到台股代號 ${id}。請確認是上市或上櫃公司的股票代號（例如 2330）。`);
  const [statements, balance, monthly] = await Promise.all([
    dataset(http, 'TaiwanStockFinancialStatements', id, start),
    dataset(http, 'TaiwanStockBalanceSheet', id, `${startYear + 4}-01-01`),
    dataset(http, 'TaiwanStockMonthRevenue', id, start),
  ]);
  const built = buildTaiwanQuarters(statements, balance);
  if (!built.quarters.length) built.warnings.push('找不到這家公司的季度財報。ETF、特別股或剛上市的公司可能沒有資料。');
  const market = asString(field(first, 'type'));
  return {
    profile: {
      ticker: id,
      cik: '',
      name: asString(field(first, 'stock_name'), id),
      sic: '',
      sicDescription: asString(field(first, 'industry_category')),
      fiscalYearEndMonth: 12,
      fiscalYearOffset: 0,
      exchanges: [market === 'tpex' ? '上櫃' : '上市'],
      currency: 'TWD',
      market: 'TW',
      priceSymbol: market === 'tpex' ? `${id}.TWO` : `${id}.TW`,
    },
    quarters: built.quarters,
    sharesOutstanding: built.sharesOutstanding,
    filings: [],
    warnings: built.warnings,
    monthlyRevenue: parseMonthlyRevenue(monthly),
  };
}
