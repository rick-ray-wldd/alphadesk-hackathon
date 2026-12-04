import { readFile } from 'node:fs/promises';
import { stdin } from 'node:process';
import { Http } from '../vendor/domain-alpha-mcp/dist/core/http.js';
import { getPrices } from '../vendor/domain-alpha-mcp/dist/core/market.js';
import { buildValuationHistory } from '../vendor/domain-alpha-mcp/dist/core/valuation.js';
import { loadCompany } from '../vendor/domain-alpha-mcp/dist/core/workflow.js';

const positive = number => Number.isFinite(number) && number > 0;
const exact = number => positive(number) ? String(number) : null;
const dateString = value => /^\d{4}-\d{2}-\d{2}$/.test(value);

function quarterWindow(quarters, day) {
  const firstUnavailable = quarters.findIndex(quarter => quarter.filed > day);
  const stop = firstUnavailable < 0 ? quarters.length : firstUnavailable;
  return quarters.slice(Math.max(0, stop - 4), stop);
}

function stamp(quarters, day) {
  const window = quarterWindow(quarters, day);
  return {
    date: day,
    fiscal_end: window.at(-1)?.end ?? null,
    available_on: window.length ? window.map(row => row.filed).sort().at(-1) : null,
  };
}

function historyStats(rows, current, quarters, nativeStats) {
  if (rows.length < 20 || !positive(current)) return null;
  const values = rows.map(row => row.value);
  const minimum = nativeStats?.min ?? Math.min(...values);
  const maximum = nativeStats?.max ?? Math.max(...values);
  const percentile = nativeStats?.percentile ?? (values.filter(value => value <= current).length / values.length) * 100;
  const low = rows.find(row => row.value === minimum);
  const high = rows.find(row => row.value === maximum);
  if (!low || !high) return null;
  return {
    low: { value: String(minimum), stamp: stamp(quarters, low.date) },
    high: { value: String(maximum), stamp: stamp(quarters, high.date) },
    percentile: String(percentile),
    first: rows[0].date,
    last: rows.at(-1).date,
  };
}

function multiple(value, valuationDate, history) {
  return { current: exact(value), stamp: valuationDate, history };
}

function reference(ticker, fundamentals, prices, includeHistory) {
  const last = prices.points.at(-1);
  if (!last || prices.currency !== fundamentals.profile.currency || !positive(last.close) || !dateString(last.date)) {
    return null;
  }
  const quarters = fundamentals.quarters.filter(row => (
    !row.provisional && dateString(row.end) && dateString(row.filed) && row.filed <= last.date
  ));
  const native = buildValuationHistory({ ...fundamentals, quarters }, { ...prices, last: last.close });
  const asOf = stamp(quarters, last.date);
  const recent = quarterWindow(quarters, last.date);
  const pe = native.pe?.current ?? (
    positive(native.current.ttmEps) ? native.current.price / native.current.ttmEps : null
  );
  // The native series includes sales per share and enterprise-value multiples.
  // P/S uses equity market cap (or the price per share), without the debt component.
  const ps = recent.length === 4 && positive(recent.at(-1).sharesDiluted)
    && recent.every(row => Number.isFinite(row.revenue)) && positive(native.current.ttmRevenue)
    ? native.current.marketCap / native.current.ttmRevenue : null;
  let peRange = null;
  let psRange = null;
  if (includeHistory) {
    const peRows = native.points.filter(point => positive(point.pe) && point.pe < 500)
      .map(point => ({ date: point.date, value: point.pe }));
    const psRows = native.points.filter(point => positive(point.salesPerShare)
      && quarterWindow(quarters, point.date).every(row => Number.isFinite(row.revenue)))
      .map(point => ({ date: point.date, value: point.price / point.salesPerShare }))
      .filter(point => positive(point.value));
    peRange = historyStats(peRows, pe, quarters, native.pe);
    psRange = historyStats(psRows, ps, quarters);
  }
  const { profile } = fundamentals;
  return {
    ticker,
    currency: profile.currency,
    market: profile.market,
    pe: multiple(pe, asOf, peRange),
    ps: multiple(ps, asOf, psRange),
    quote_url: `https://finance.yahoo.com/quote/${encodeURIComponent(profile.priceSymbol)}/history/`,
    statements_url: profile.market === 'TW'
      ? `https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockFinancialStatements&data_id=${ticker}`
      : `https://data.sec.gov/api/xbrl/companyfacts/CIK${profile.cik}.json`,
  };
}

async function recorded(ticker, history) {
  const fixtureURL = new URL('./fixtures/market-reference-recorded.json', import.meta.url);
  const fixture = JSON.parse(await readFile(fixtureURL, 'utf8'));
  const factor = fixture.price_multipliers[ticker];
  if (!factor) return null;
  const market = /^\d+$/.test(ticker) ? 'TW' : 'US';
  const currency = market === 'TW' ? 'TWD' : 'USD';
  const quarters = fixture.quarters.map(quarter => ({
    ...quarter, sharesDiluted: fixture.shares, cash: fixture.cash, debt: fixture.debt,
  }));
  const date = new Date(fixture.calendar_start);
  const points = [];
  while (points.length < fixture.calendar_sessions) {
    if (![0, 6].includes(date.getUTCDay())) {
      points.push({
        date: date.toISOString().slice(0, 10),
        close: (fixture.price_start + points.length * fixture.price_step) * factor,
      });
    }
    date.setUTCDate(date.getUTCDate() + 1);
  }
  const row = reference(ticker, { quarters, profile: { currency, market }, sharesOutstanding: null },
    { currency, last: points.at(-1).close, points }, history);
  return row && { ...row, quote_url: null, statements_url: null };
}

async function live(http, ticker, history) {
  let fundamentals;
  try {
    fundamentals = await loadCompany(http, ticker);
  } catch {
    fundamentals = await loadCompany(http, ticker);
  }
  const ranges = history ? ['5y', '2y', '1mo'] : ['1mo', '3mo'];
  for (const range of ranges) {
    try {
      const prices = await getPrices(http, fundamentals.profile.priceSymbol, range);
      const row = reference(ticker, fundamentals, prices, history);
      if (row) return row;
    } catch {
      // A shorter daily history may still provide a dated current value.
    }
  }
  return null;
}

const chunks = [];
for await (const chunk of stdin) chunks.push(chunk);
const { tickers, cache, offline } = JSON.parse(Buffer.concat(chunks).toString('utf8'));
if (!Array.isArray(tickers) || tickers.length > 6 ||
    !tickers.every(ticker => /^(?:\d{4,6}|[A-Z][A-Z0-9]{0,5})$/.test(ticker))) process.exit(2);
const http = new Http(cache, (url, init) => fetch(url, {
  ...init, signal: AbortSignal.any([init.signal, AbortSignal.timeout(5500)]),
}));

const rows = await Promise.all(tickers.map(async (ticker, index) => {
  try {
    return [ticker, await (offline ? recorded(ticker, index === 0) : live(http, ticker, index === 0))];
  } catch {
    return [ticker, null];
  }
}));
process.stdout.write(JSON.stringify(Object.fromEntries(rows)));
