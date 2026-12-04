import { XMLParser } from 'fast-xml-parser';
import { Http, TTL, asArray, asNumber, asString, field, pathGet, today } from './http.js';
import type {
  ConsensusData,
  EpsForecastRow,
  EpsSurpriseRow,
  NewsItem,
  PriceHistory,
  PricePoint,
  RevenueEstimateRow,
} from './types.js';

const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];

/** "Jan 2027" → "2027-01" */
export function parseMonthYear(s: string): string | null {
  const m = /([A-Za-z]{3})[a-z]*\s+(\d{4})/.exec(s);
  if (!m) return null;
  const idx = MONTHS.indexOf((m[1] ?? '').toLowerCase());
  if (idx < 0) return null;
  return `${m[2]}-${String(idx + 1).padStart(2, '0')}`;
}

/** "11/17/2026" → "2026-11-17" */
export function parseUsDate(s: string): string | null {
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s.trim());
  if (!m) return null;
  return `${m[3]}-${(m[1] ?? '').padStart(2, '0')}-${(m[2] ?? '').padStart(2, '0')}`;
}

export async function getPrices(http: Http, ticker: string, range = '5y'): Promise<PriceHistory> {
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}?range=${range}&interval=1d`;
  const json = await http.getJson(url, { ttlMs: TTL.short });
  const res = asArray(pathGet(json, 'chart', 'result'))[0];
  const ts = asArray(field(res, 'timestamp'));
  const closes = asArray(field(asArray(pathGet(res, 'indicators', 'quote'))[0], 'close'));
  const points: PricePoint[] = [];
  for (let i = 0; i < ts.length; i++) {
    const t = asNumber(ts[i]);
    const c = asNumber(closes[i]);
    if (t === null || c === null) continue;
    points.push({ date: new Date(t * 1000).toISOString().slice(0, 10), close: c });
  }
  const meta = field(res, 'meta');
  return {
    ticker,
    currency: asString(field(meta, 'currency'), 'USD'),
    name: asString(field(meta, 'longName')) || asString(field(meta, 'shortName')) || undefined,
    last: asNumber(field(meta, 'regularMarketPrice')) ?? points.at(-1)?.close ?? null,
    points,
  };
}

function epsRows(rows: unknown[]): EpsForecastRow[] {
  const out: EpsForecastRow[] = [];
  for (const r of rows) {
    const ym = parseMonthYear(asString(field(r, 'fiscalEnd')));
    const mean = asNumber(field(r, 'consensusEPSForecast'));
    if (!ym || mean === null) continue;
    out.push({
      ym,
      mean,
      high: asNumber(field(r, 'highEPSForecast')),
      low: asNumber(field(r, 'lowEPSForecast')),
      analysts: asNumber(field(r, 'noOfEstimates')),
      revisionsUp: asNumber(field(r, 'up')),
      revisionsDown: asNumber(field(r, 'down')),
    });
  }
  return out;
}

/** Nasdaq 公開頁面用的 API：EPS 共識（季、年）與最近四季的 EPS 驚喜。沒有營收共識。 */
export async function getNasdaqConsensus(http: Http, ticker: string): Promise<ConsensusData> {
  const sym = encodeURIComponent(ticker.replace('-', '.'));
  const out: ConsensusData = {
    source: 'Nasdaq.com（Zacks 彙整）',
    fetchedAt: today(),
    quarterlyEps: [],
    yearlyEps: [],
    surprises: [],
    quarterlyRevenue: [],
    yearlyRevenue: [],
  };
  try {
    const f = await http.getJson(`https://api.nasdaq.com/api/analyst/${sym}/earnings-forecast`, { ttlMs: TTL.short * 4 });
    out.quarterlyEps = epsRows(asArray(pathGet(f, 'data', 'quarterlyForecast', 'rows')));
    out.yearlyEps = epsRows(asArray(pathGet(f, 'data', 'yearlyForecast', 'rows')));
  } catch {
    // 共識抓不到不算致命：報告裡寫「尚無資料」
  }
  try {
    const s = await http.getJson(`https://api.nasdaq.com/api/company/${sym}/earnings-surprise`, { ttlMs: TTL.short * 4 });
    const rows: EpsSurpriseRow[] = [];
    for (const r of asArray(pathGet(s, 'data', 'earningsSurpriseTable', 'rows'))) {
      const ym = parseMonthYear(asString(field(r, 'fiscalQtrEnd')));
      const actual = asNumber(field(r, 'eps'));
      if (!ym || actual === null) continue;
      rows.push({
        ym,
        dateReported: parseUsDate(asString(field(r, 'dateReported'))) ?? '',
        actual,
        consensus: asNumber(field(r, 'consensusForecast')),
        surprisePct: asNumber(field(r, 'percentageSurprise')),
      });
    }
    out.surprises = rows.sort((a, b) => a.ym.localeCompare(b.ym));
  } catch {
    // 同上
  }
  return out;
}

/** 選配：有 ALPHAVANTAGE_API_KEY 才會呼叫。補上營收共識。 */
export async function getAlphaVantageEstimates(
  http: Http,
  ticker: string,
  apiKey: string,
): Promise<{ quarterly: RevenueEstimateRow[]; yearly: RevenueEstimateRow[]; quarterlyEps: EpsForecastRow[]; yearlyEps: EpsForecastRow[] }> {
  const url = `https://www.alphavantage.co/query?function=EARNINGS_ESTIMATES&symbol=${encodeURIComponent(ticker)}&apikey=${encodeURIComponent(apiKey)}`;
  const json = await http.getJson(url, { ttlMs: TTL.day });
  const quarterly: RevenueEstimateRow[] = [];
  const yearly: RevenueEstimateRow[] = [];
  const quarterlyEps: EpsForecastRow[] = [];
  const yearlyEps: EpsForecastRow[] = [];
  for (const r of asArray(field(json, 'estimates'))) {
    const date = asString(field(r, 'date'));
    const horizon = asString(field(r, 'horizon')).toLowerCase();
    if (date.length < 7) continue;
    const ym = date.slice(0, 7);
    const isYear = horizon.includes('year');
    const rev = asNumber(field(r, 'revenue_estimate_average'));
    if (rev !== null) {
      (isYear ? yearly : quarterly).push({
        ym,
        mean: rev,
        high: asNumber(field(r, 'revenue_estimate_high')),
        low: asNumber(field(r, 'revenue_estimate_low')),
        analysts: asNumber(field(r, 'revenue_estimate_analyst_count')),
        source: 'Alpha Vantage',
      });
    }
    const eps = asNumber(field(r, 'eps_estimate_average'));
    if (eps !== null) {
      (isYear ? yearlyEps : quarterlyEps).push({
        ym,
        mean: eps,
        high: asNumber(field(r, 'eps_estimate_high')),
        low: asNumber(field(r, 'eps_estimate_low')),
        analysts: asNumber(field(r, 'eps_estimate_analyst_count')),
        revisionsUp: asNumber(field(r, 'eps_estimate_revision_up_trailing_30_days')),
        revisionsDown: asNumber(field(r, 'eps_estimate_revision_down_trailing_30_days')),
      });
    }
  }
  return { quarterly, yearly, quarterlyEps, yearlyEps };
}

export interface TranscriptTurn {
  speaker: string;
  title: string;
  content: string;
}

/** 選配：Alpha Vantage 的法說逐字稿。quarter 例：2026Q3（公司財年） */
export async function getAlphaVantageTranscript(
  http: Http,
  ticker: string,
  quarter: string,
  apiKey: string,
): Promise<TranscriptTurn[]> {
  const url = `https://www.alphavantage.co/query?function=EARNINGS_CALL_TRANSCRIPT&symbol=${encodeURIComponent(ticker)}&quarter=${encodeURIComponent(quarter)}&apikey=${encodeURIComponent(apiKey)}`;
  const json = await http.getJson(url, { ttlMs: TTL.week });
  return asArray(field(json, 'transcript')).map((t) => ({
    speaker: asString(field(t, 'speaker')),
    title: asString(field(t, 'title')),
    content: asString(field(t, 'content')),
  }));
}

/** 把逐字稿裡分析師的提問挑出來（主持人、公司高層以外的發言，且句子裡有問號） */
export function extractAnalystQuestions(turns: TranscriptTurn[]): { analyst: string; question: string }[] {
  const out: { analyst: string; question: string }[] = [];
  for (const t of turns) {
    const title = t.title.toLowerCase();
    if (/operator|moderator/.test(t.speaker.toLowerCase())) continue;
    if (/(chief|ceo|cfo|coo|president|officer|investor relations|vp|vice president|head of|chair|founder|treasurer|director of ir)/.test(title)) continue;
    if (!t.content.includes('?')) continue;
    out.push({ analyst: `${t.speaker}${t.title ? `（${t.title}）` : ''}`, question: t.content.trim() });
  }
  return out;
}

export async function getNews(http: Http, query: string, days = 30, limit = 25, locale: 'US' | 'TW' = 'US'): Promise<NewsItem[]> {
  const region = locale === 'TW' ? 'hl=zh-TW&gl=TW&ceid=TW:zh-Hant' : 'hl=en-US&gl=US&ceid=US:en';
  const url = `https://news.google.com/rss/search?q=${encodeURIComponent(`${query} when:${days}d`)}&${region}`;
  let xml: string;
  try {
    xml = await http.getText(url, { ttlMs: TTL.short * 2 });
  } catch {
    return [];
  }
  const parser = new XMLParser({ ignoreAttributes: false, attributeNamePrefix: '@_' });
  const doc = parser.parse(xml) as unknown;
  const rawItems = pathGet(doc, 'rss', 'channel', 'item');
  const items = Array.isArray(rawItems) ? rawItems : rawItems ? [rawItems] : [];
  const out: NewsItem[] = [];
  for (const it of items) {
    const title = asString(field(it, 'title'));
    // 論壇貼文不是新聞
    if (!title || /爆料同學會|股市同學會|討論區/.test(title)) continue;
    const src = field(it, 'source');
    const pub = asString(field(it, 'pubDate'));
    const ms = Date.parse(pub);
    out.push({
      title,
      link: asString(field(it, 'link')),
      published: Number.isFinite(ms) ? new Date(ms).toISOString().slice(0, 10) : pub,
      source: typeof src === 'string' ? src : asString(field(src, '#text')),
    });
  }
  return out.sort((a, b) => b.published.localeCompare(a.published)).slice(0, limit);
}
