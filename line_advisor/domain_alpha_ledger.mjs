import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { Http } from '../vendor/domain-alpha-mcp/dist/core/http.js';
import { lockPrediction, reconcileEntry, summarizeLedger } from '../vendor/domain-alpha-mcp/dist/core/ledger.js';
import { getNasdaqConsensus } from '../vendor/domain-alpha-mcp/dist/core/market.js';
import { accuracyReport } from '../vendor/domain-alpha-mcp/dist/core/workflow.js';

const [operation, cache, mode] = process.argv.slice(2);
const fixtureURL = new URL('./fixtures/reconcile-demo.json', import.meta.url);
const emptyMetric = { mine: null, market: null, guidance: null };
const demo = mode === 'demo';

async function readRequest() {
  let raw = '';
  for await (const chunk of process.stdin.setEncoding('utf8')) {
    raw += chunk;
    if (raw.length > 2_000_000) throw new Error('Input too large');
  }
  return JSON.parse(raw);
}

function buildLock(item, date) {
  const expected = Number(item.value);
  if (!Number.isFinite(expected)) throw new Error('Invalid forecast');
  return lockPrediction({ version: 1, entries: [] }, {
    ticker: item.ticker, period: item.period, ym: item.period,
    revenue: emptyMetric, opIncome: emptyMetric,
    eps: { ...emptyMetric, mine: expected, market: expected },
    epsBasis: 'adjusted', currency: 'USD', marketSource: item.source,
  }, date).entry;
}

function demoHttp(fixture) {
  const iso = (year, month, day) => new Date(Date.UTC(year, month, day)).toISOString().slice(0, 10);
  const facts = fixture.revenue_history.map((val, index) => ({
    val,
    start: iso(fixture.first_history_year, index * 3, 1),
    end: iso(fixture.first_history_year, (index + 1) * 3, 0),
    filed: iso(fixture.first_history_year, (index + 1) * 3 + 1, 1),
    form: '10-Q',
  }));
  return { async getJson(url) {
    const address = new URL(url);
    if (address.hostname === 'efts.sec.gov') {
      return { hits: { hits: [{ _id: '1730168', _source: { entity: 'AVGO 模擬公司', tickers: fixture.ticker } }] } };
    }
    if (address.hostname === 'www.sec.gov') return { 0: { ticker: fixture.ticker, cik_str: 1730168 } };
    if (address.pathname === '/submissions/CIK0001730168.json') return { name: 'AVGO 模擬公司', fiscalYearEnd: '1231' };
    if (address.pathname === '/api/xbrl/companyfacts/CIK0001730168.json') {
      return { facts: { 'us-gaap': { Revenues: { units: { USD: facts } } } } };
    }
    if (address.hostname === 'api.nasdaq.com') return {};
    throw new Error('No fixture for requested source');
  } };
}

async function main(input) {
  if (operation === 'lock') {
    return { entries: input.forecasts.map(item => buildLock(item, new Date(input.locked_at))) };
  }
  if (operation === 'score') {
    // A zero actual has no percentage error, and repeated locks for the same period count once.
    const samples = new Map();
    for (const entry of input.entries.sort((a, b) => a.lockedAt.localeCompare(b.lockedAt))) {
      if (entry.reconciledAt && Number.isFinite(entry.eps.actual) && entry.eps.actual !== 0 && !samples.has(entry.ym)) {
        samples.set(entry.ym, entry);
      }
    }
    const { scores, enoughSamples } = summarizeLedger({ version: 1, entries: [...samples.values()] }, input.ticker);
    const score = scores.find(row => row.metric === 'eps');
    return { samples: score.n, mape: score.myMape, enough_samples: enoughSamples };
  }

  const fixture = demo ? JSON.parse(await readFile(fixtureURL, 'utf8')) : null;
  const ticker = input.ticker;
  if (!/^[A-Z][A-Z0-9]{0,5}(?:-[A-Z0-9]{1,3})?$/.test(ticker) || (fixture && ticker !== fixture.ticker)) {
    throw new Error('Invalid ticker');
  }
  const http = fixture ? demoHttp(fixture) : new Http(join(cache, 'http'), (url, init) => fetch(url, {
    ...init, signal: AbortSignal.any([init.signal, AbortSignal.timeout(2500)]),
  }));
  if (operation === 'accuracy') {
    const report = await accuracyReport({ http }, ticker);
    const adaptive = report.revenue.find(row => row.id === 'adaptive' && row.n);
    return { samples: adaptive?.n ?? 0, mdape: adaptive?.mdape ?? null };
  }
  if (operation === 'reconcile') {
    const entry = input.entry;
    const freshMarket = { getJson(url, options) {
      const refresh = new URL(url).pathname.endsWith('/earnings-surprise');
      return http.getJson(url, refresh ? { ...options, ttlMs: 0 } : options);
    } };
    const consensus = fixture ? { surprises: [fixture.release] } : await getNasdaqConsensus(freshMarket, ticker);
    if (!consensus.surprises.length) return { status: 'unavailable' };
    const actual = consensus.surprises.find(row => row.ym === entry.ym);
    const observed = fixture ? new Date(`${fixture.release.dateReported}T21:00:00Z`) : new Date(input.checked_at);
    if (!actual || !/^\d{4}-\d{2}-\d{2}$/.test(actual.dateReported)
        || actual.dateReported > observed.toISOString().slice(0, 10)) return { status: 'pending' };
    if (actual.dateReported <= entry.lockedAt.slice(0, 10)) return { status: 'before_lock' };
    const outcome = reconcileEntry(entry, { quarters: [] }, consensus, { points: [] }, observed);
    if (!Number.isFinite(outcome.entry.eps.actual)) return { status: 'unavailable' };
    return { status: 'settled', entry: outcome.entry, actual: String(outcome.entry.eps.actual),
      reported_on: actual.dateReported, checked_at: outcome.entry.reconciledAt };
  }
  throw new Error('Unsupported native ledger operation');
}

try {
  process.stdout.write(JSON.stringify(await main(await readRequest())));
} catch {
  process.exitCode = 1;
}
