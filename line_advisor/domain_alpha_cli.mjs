import { join } from 'node:path';
import { Http } from '../vendor/domain-alpha-mcp/dist/core/http.js';
import { loadCompany } from '../vendor/domain-alpha-mcp/dist/core/workflow.js';
import { getNasdaqConsensus, getPrices } from '../vendor/domain-alpha-mcp/dist/core/market.js';

const [ticker, cache] = process.argv.slice(2);
if (!/^(?:[0-9]{4,6}|[A-Z][A-Z0-9]{0,5}(?:-[A-Z0-9]{1,3})?)$/.test(ticker ?? '') || !cache) {
  process.exit(2);
}

const http = new Http(join(cache, 'http'));
try {
  const { profile, quarters, monthlyRevenue } = await loadCompany(http, ticker);
  const taiwan = profile.market === 'TW';
  const statements = taiwan
    ? ['FinMind 台灣財報', `https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockFinancialStatements&data_id=${ticker}`]
    : ['SEC EDGAR XBRL 財報', `https://data.sec.gov/api/xbrl/companyfacts/CIK${profile.cik}.json`];
  const pricesSource = ['Yahoo Finance 歷史收盤價', `https://finance.yahoo.com/quote/${profile.priceSymbol}/history/`];
  const consensusSource = ['Nasdaq／Zacks 分析師共識', `https://www.nasdaq.com/market-activity/stocks/${ticker.toLowerCase()}/earnings`];
  const monthSource = ['FinMind 台灣月營收', `https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockMonthRevenue&data_id=${ticker}`];
  const facts = [];
  function add(metric, label, value, unit, period, [source, url]) {
    if (Number.isFinite(value) && /^\d{4}-\d{2}(?:-\d{2})?$/.test(period)) {
      facts.push({ metric, label, value: String(value), unit, period, source, url });
    }
  }

  const fields = {
    revenue: '單季營收', grossProfit: '單季毛利', opIncome: '單季營業利益',
    netIncome: '單季淨利', epsDiluted: '單季稀釋每股盈餘',
  };
  for (const quarter of quarters.filter(row => !row.provisional).slice(-4).reverse()) {
    for (const [metric, label] of Object.entries(fields)) {
      const unit = metric === 'epsDiluted' ? `${profile.currency}/股` : profile.currency;
      const origin = quarter.derived && metric !== 'epsDiluted'
        ? [`${statements[0]}，經 Domain Alpha 轉換為單季`, statements[1]] : statements;
      add(metric, label, quarter[metric], unit, quarter.end, origin);
    }
  }
  for (const month of (monthlyRevenue ?? []).slice(-3).reverse()) {
    add('monthlyRevenue', '月營收', month.revenue, profile.currency, month.ym, monthSource);
  }
  // Optional data sources must not block the company statements when an endpoint hangs.
  const optional = new Http(join(cache, 'http'), (url, init) => fetch(url, {
    ...init, signal: AbortSignal.any([init.signal, AbortSignal.timeout(1600)]),
  }));
  const [prices, consensus] = await Promise.all([
    getPrices(optional, profile.priceSymbol, '1mo').catch(() => null),
    taiwan ? null : getNasdaqConsensus(optional, ticker).catch(() => null),
  ]);
  if (prices?.points.length && prices.currency === profile.currency) {
    const last = prices.points.at(-1);
    add('close', '最近可得收盤價', last.close, `${prices.currency}/股`, last.date, pricesSource);
  }
  for (const estimate of (consensus?.quarterlyEps ?? []).slice(0, 4)) {
    add('consensusEps', '分析師季度 EPS 共識', estimate.mean, `${profile.currency}/股`, estimate.ym, consensusSource);
  }
  if (!facts.length) process.exitCode = 3;
  else process.stdout.write(JSON.stringify({ ticker: profile.ticker, fetched_at: new Date().toISOString(), facts }));
} catch {
  // The parent reports a generic tool failure. Avoid passing requests, headers or upstream errors to LINE logs.
  process.exitCode = 1;
}
