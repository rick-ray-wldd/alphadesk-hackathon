/**
 * 把各個引擎串成研究流程：備料 → 核心問題 → 模型 → 估值 → 報告 → 對帳。
 * 這一層不含任何語言模型；命令列與 MCP 伺服器都呼叫這裡。
 */
import path from 'node:path';
import { evaluateChain, solveImplied, type ChainResult, type ChainSpec } from './chain.js';
import { backtestSeries, median, type BacktestSummary } from './forecast.js';
import { Http, today } from './http.js';
import { lockPrediction, reconcileEntry, summarizeLedger, type LedgerEntry, type LedgerSummary, type ReconcileOutcome } from './ledger.js';
import { getAlphaVantageEstimates, getNasdaqConsensus, getNews, getPrices } from './market.js';
import { MIN_QUARTERS_FOR_TREND, buildModel, type ModelResult } from './model.js';
import { fmtMoney, loc, money, useCurrency, type Currency } from './money.js';
import { loadTaiwanFundamentals, parseTaiwanTicker } from './tw.js';
import { addDays, loadFundamentals, normalizeTicker, shiftQuarter, shiftYm } from './sec.js';
import {
  caseDir,
  loadCase,
  loadLedger,
  newCase,
  newId,
  resolveWorkspace,
  saveCase,
  saveLedger,
  type CaseFile,
  type CompanyPrimer,
  type CoreQuestion,
  type QaTopic,
  type Workspace,
} from './store.js';
import type { AssumptionOverride, ConsensusData, Evidence, EvidenceKind, Fundamentals, Lang, NewsItem, PriceHistory, SourceType } from './types.js';
import { buildValuationHistory, runScenarios, suggestScenarios, type ScenarioInput, type ScenarioResult, type ValuationHistory, type ValuationMethod } from './valuation.js';

export interface Ctx {
  http: Http;
  ws: Workspace;
  /** 把工作區裡的檔案路徑換成使用者打得開的連結（遠端部署時用）；沒有就回傳原路徑 */
  linkFor?: (absPath: string) => string;
}

export function createContext(opts: { home?: string; userKey?: string } = {}): Ctx {
  const ws = resolveWorkspace(opts.home, opts.userKey);
  return { ws, http: new Http(path.join(ws.cacheDir, 'http')) };
}

export interface QuestionSeed {
  id: string;
  topic: string;
  /** 給使用者看的白話問題 */
  question: string;
  /** 為什麼這題會影響下一次財報 */
  why: string;
  data: string[];
  suggestedMetric: string;
  linkedAssumption: string;
}

export interface Snapshot {
  caseFile: CaseFile;
  fundamentals: Fundamentals;
  prices: PriceHistory | null;
  consensus: ConsensusData | null;
  news: NewsItem[];
  model: ModelResult;
  valuation: ValuationHistory | null;
  scenarios: ScenarioResult | null;
  scenarioInput: ScenarioInput | null;
  seeds: QuestionSeed[];
  nextEarnings: { date: string; basis: string } | null;
  dataGaps: string[];
}

/** 金額顯示：美股是百萬美元，台股是億元（看目前的幣別） */
export const usdM = fmtMoney;

/** 研究檔的鍵：台股是股票代號，美股是正規化後的代號 */
export function caseKey(raw: string): string {
  return parseTaiwanTicker(raw) ?? normalizeTicker(raw);
}

/** 依代號格式分流：四到六碼數字是台股，其餘當美股 */
export async function loadCompany(http: Http, raw: string): Promise<Fundamentals> {
  const tw = parseTaiwanTicker(raw);
  return tw ? loadTaiwanFundamentals(http, tw) : loadFundamentals(http, normalizeTicker(raw));
}
export const pctStr = (v: number | null | undefined, d = 1): string =>
  v === null || v === undefined || !Number.isFinite(v) ? '尚無資料' : `${(v * 100).toFixed(d)}%`;

function yoySeries(f: Fundamentals, count = 4): { label: string; yoy: number | null }[] {
  const q = f.quarters;
  const out: { label: string; yoy: number | null }[] = [];
  for (let i = Math.max(4, q.length - count); i < q.length; i++) {
    const a = q[i].revenue;
    const b = q[i - 4]?.revenue ?? null;
    out.push({ label: q[i].label, yoy: a !== null && b ? a / b - 1 : null });
  }
  return out;
}

function estimateNextEarnings(f: Fundamentals, c: ConsensusData | null): Snapshot['nextEarnings'] {
  const lastQ = f.quarters.at(-1);
  if (f.profile.market === 'TW' && lastQ) {
    // 台股：法定申報期限是確定的；大公司通常更早開法說會
    const ym = shiftYm(lastQ.ym, 3);
    const y = Number(ym.slice(0, 4));
    const m = Number(ym.slice(5, 7));
    const date = m === 3 ? `${y}-05-15` : m === 6 ? `${y}-08-14` : m === 9 ? `${y}-11-14` : `${y + 1}-03-31`;
    return { date, basis: '這是法定申報期限，最晚這一天；大公司通常更早公布，法說會日期請查公司公告' };
  }
  const dates = (c?.surprises ?? []).map((s) => s.dateReported).filter(Boolean).sort();
  const filed = f.quarters.map((q) => q.filed).sort();
  const series = dates.length >= 2 ? dates : filed;
  const last = series.at(-1);
  if (!last) return null;
  const gaps: number[] = [];
  for (let i = 1; i < series.length; i++) gaps.push((Date.parse(series[i]) - Date.parse(series[i - 1])) / 86_400_000);
  const usual = gaps.filter((g) => g > 60 && g < 130);
  const gap = usual.length ? median(usual.slice(-4)) : 91;
  let next = Date.parse(last) + gap * 86_400_000;
  while (next < Date.now() - 86_400_000) next += 91 * 86_400_000;
  return {
    date: new Date(next).toISOString().slice(0, 10),
    basis: `推算：上次公布日 ${last} 加上過去的平均間隔 ${gap.toFixed(0)} 天；請以公司公告為準`,
  };
}

export function buildSeeds(s: Omit<Snapshot, 'seeds'>): QuestionSeed[] {
  const seeds: QuestionSeed[] = [];
  const { model, fundamentals: f, consensus, valuation, caseFile } = s;
  useCurrency(f.profile.currency);
  const next = model.forecast[0];
  if (!next) return seeds;
  const yoys = yoySeries(f);
  const yoyText = yoys.map((y) => `${y.label} ${pctStr(y.yoy)}`).join(' → ');
  const lastQ = f.quarters.at(-1);
  const sameQLastYear = f.quarters.at(-4)?.revenue ?? null;
  const trendYoy = sameQLastYear ? next.trendRevenue.value / sameQLastYear - 1 : null;
  const marketRev = next.consensusRevenue?.value ?? (next.guidanceRevenue ? (next.guidanceRevenue.low + next.guidanceRevenue.high) / 2 : null);
  const marketYoy = marketRev !== null && sameQLastYear ? marketRev / sameQLastYear - 1 : null;
  const marketName = next.consensusRevenue ? '分析師預期' : '公司財測（中值）';

  if (next.revenueSource === 'monthly' && f.monthlyRevenue?.length) {
    const byYm = new Map(f.monthlyRevenue.map((m) => [m.ym, m.revenue]));
    const months = [shiftYm(next.ym, -2), shiftYm(next.ym, -1), next.ym].filter((m) => byYm.has(m));
    const sum = months.reduce((a, m) => a + (byYm.get(m) ?? 0), 0);
    const lastYear = months.reduce((a, m) => a + (byYm.get(shiftYm(m, -12)) ?? 0), 0);
    seeds.push({
      id: 'monthly',
      topic: '這一季的營收已經知道多少',
      question: `這家公司每個月都公布營收。${next.label} 已經公布 ${months.length} 個月，合計 ${usdM(sum)} 百萬美元${lastYear > 0 ? `，比去年同期${sum >= lastYear ? '多' : '少'} ${pctStr(Math.abs(sum / lastYear - 1))}` : ''}${months.length < 3 ? `；推到全季大約 ${usdM(next.revenue.value)} 百萬美元` : ''}。營收大致確定之後，財報的意外主要來自利潤：產品組合、報價、匯率、費用、業外。這一季在這幾項上，你知道什麼變化？`,
      why: '月營收讓季營收在財報前就幾乎確定，市場也都看得到；真正還不確定的是每一塊錢營收能留下多少利潤。',
      data: [...months.map((m) => `${m}：${usdM(byYm.get(m))} 百萬美元${byYm.get(shiftYm(m, -12)) ? `（年增 ${pctStr((byYm.get(m) ?? 0) / (byYm.get(shiftYm(m, -12)) ?? 1) - 1)}）` : ''}`), `依據：${next.revenueBasis}`],
      suggestedMetric: `${next.label} 營業利益率（%）`,
      linkedAssumption: 'op_margin',
    });
  }

  let demandQ: string;
  if (model.limitedHistory) {
    // 剛上市：沒有去年同季可比，也沒有走勢可推，照實列出已知的幾季
    const known = f.quarters
      .filter((q) => q.revenue !== null)
      .slice(-4)
      .map((q) => `${q.label} ${usdM(q.revenue)} 百萬美元`)
      .join(' → ');
    demandQ = `這家公司的季度財報只有 ${f.quarters.length} 季（${known}），還不能用過去的走勢推下一季。${marketYoy !== null ? `${marketName}下一季（${next.label}）是 ${usdM(next.revenue.value)} 百萬美元。` : `目前下一季（${next.label}）先沿用最近一季的數字當起點，不是推估。`}你在工作或生活裡看到的訂單、客流、客戶預算，最近是變熱還是變冷？`;
  } else if (marketYoy !== null && trendYoy !== null) {
    const gap = marketYoy - trendYoy;
    demandQ = `這家公司的營收年增率最近四季是 ${yoyText}。${marketName}下一季（${next.label}）是 ${pctStr(marketYoy)}；照過去的走勢推下去是 ${pctStr(trendYoy)}。${Math.abs(gap) > 0.02 ? `也就是市場認為成長會${gap < 0 ? '放慢' : '加快'}。` : '兩者差不多。'}你在工作或生活裡看到的訂單、客流、客戶預算，比較像哪一個？`;
  } else {
    demandQ = `這家公司的營收年增率最近四季是 ${yoyText}。照過去的走勢推下去，下一季（${next.label}）是 ${pctStr(trendYoy)}（目前沒有分析師的營收預期或公司財測可以對照）。你在工作或生活裡看到的訂單、客流、客戶預算，是比這個數字熱，還是冷？`;
  }
  seeds.push({
    id: 'demand',
    topic: '需求是加速還是放緩',
    question: demandQ,
    why: '營收是財報上第一個被拿來和預期比的數字；需求的轉折通常先出現在第一線，之後才進到財報。',
    data: [
      model.limitedHistory
        ? `最近一季營收 ${usdM(next.trendRevenue.value)} 百萬美元（歷史不足，沿用當起點，不是推估）`
        : `趨勢推估 ${next.label} 營收 ${usdM(next.trendRevenue.value)} 百萬美元（80% 區間 ${usdM(next.trendRevenue.low)}–${usdM(next.trendRevenue.high)}）`,
      ...(next.consensusRevenue ? [`賣方共識 ${usdM(next.consensusRevenue.value)} 百萬美元（${next.consensusRevenue.source}）`] : ['賣方營收共識：尚無資料']),
      ...(next.guidanceRevenue ? [`公司財測 ${usdM(next.guidanceRevenue.low)}–${usdM(next.guidanceRevenue.high)} 百萬美元（${next.guidanceRevenue.source}）`] : ['公司財測：尚無資料']),
    ],
    suggestedMetric: `${next.label} 營收（百萬美元）`,
    linkedAssumption: 'revenue',
  });

  const yearAgo = f.quarters.at(-5)?.revenue ?? null;
  if (lastQ?.revenue && yearAgo) {
    const delta = lastQ.revenue - yearAgo;
    seeds.push({
      id: 'price_volume',
      topic: '賣得更多，還是賣得更貴',
      question: `營收 ＝ 賣出的數量 × 單價。最近一季比去年同期${delta >= 0 ? '多' : '少'}了 ${usdM(Math.abs(delta))} 百萬美元。就你知道的報價、折扣、漲價或出貨量，這個變化主要來自「量」還是「價」？各大概多少？`,
      why: '把營收拆成量和價，才知道成長能不能持續：量靠需求，價靠定價權，兩者的持續性不同。',
      data: [`${lastQ.label} 營收 ${usdM(lastQ.revenue)} 百萬美元，去年同期 ${usdM(yearAgo)} 百萬美元`],
      suggestedMetric: '數量年增率與單價年增率（%）',
      linkedAssumption: 'revenue',
    });
  }

  const margins = f.quarters.slice(-4).map((q) => `${q.label} ${pctStr(q.opIncome !== null && q.revenue ? q.opIncome / q.revenue : null)}`);
  seeds.push({
    id: 'margin',
    topic: '成本與利潤率',
    question:
      next.marginSource === 'implied'
        ? `每 100 元營收留下多少營業利益：${margins.join(' → ')}。分析師對每股盈餘的預期，換算起來等於認為下一季是 ${pctStr(next.opMargin.value)}；${model.limitedHistory ? '最近一季' : '照過去的走勢'}是 ${pctStr(next.trendMargin)}。你知道的成本（原料、人力、運費、促銷、產能利用率）最近是變貴還是變便宜？`
        : `每 100 元營收留下多少營業利益：${margins.join(' → ')}。${model.limitedHistory ? '歷史不足，先沿用最近一季' : '照過去的走勢'}，下一季是 ${pctStr(next.opMargin.value)}（區間 ${pctStr(next.opMargin.low)}–${pctStr(next.opMargin.high)}）。你知道的成本（原料、人力、運費、促銷、產能利用率）最近是變貴還是變便宜？`,
    why: '利潤率差 1 個百分點，對每股盈餘的影響常常比營收差 1% 大得多。',
    data: [`依據：${model.assumptions.find((a) => a.key === 'op_margin')?.basis ?? ''}`],
    suggestedMetric: `${next.label} 營業利益率（%）`,
    linkedAssumption: 'op_margin',
  });

  const sur = consensus?.surprises ?? [];
  if (next.consensusEps) {
    const a = next.anchorEps;
    seeds.push({
      id: 'expectation',
      topic: '市場已經預期了什麼',
      question: `分析師預期下一季每股賺 ${next.consensusEps.value.toFixed(2)} 美元${next.consensusEps.analysts ? `（${next.consensusEps.analysts} 位` : '（'}${next.consensusEps.low !== null && next.consensusEps.high !== null ? `，最低 ${next.consensusEps.low.toFixed(2)}、最高 ${next.consensusEps.high.toFixed(2)}` : ''}）。${a && a.typicalBeatPct !== null ? `這家公司最近 ${model.accuracy.beatSample} 季，實際數字比預期高的中位數是 ${a.typicalBeatPct.toFixed(1)}%，所以照慣例會落在 ${a.value.toFixed(2)} 美元附近，股價通常已經把這個慣例算進去。` : ''}${a && next.trendAdjEps !== null && Math.abs(next.trendAdjEps / a.value - 1) > 0.05 ? `${model.limitedHistory ? '如果營收和利潤率都和最近一季一樣' : '如果營收和利潤率都照過去的走勢'}，算出來是 ${next.trendAdjEps.toFixed(2)} 美元，比這個數字${next.trendAdjEps > a.value ? '高' : '低'} ${pctStr(Math.abs(next.trendAdjEps / a.value - 1), 0)}：也就是市場認為成長或利潤率會比過去${next.trendAdjEps > a.value ? '差' : '好'}。` : ''}會讓股價動的，是讓數字偏離這個慣例的事。你手上有沒有什麼，是你覺得分析師還沒算進去的？`,
      why: '能賺錢的不是知道公司好，而是知道公司和市場預期的差距；這個差距會在財報日被揭露。',
      data: [
        `共識來源：${next.consensusEps.source}`,
        next.trendAdjEps !== null ? `${model.limitedHistory ? '營收與利潤率都沿用最近一季算出來' : '只看歷史走勢的趨勢推估'}：${next.trendAdjEps.toFixed(2)} 美元（獨立對照，誤差比共識大）` : '趨勢推估的可比 EPS：尚無資料',
        ...sur.map((x) => `${x.ym} 實際 ${x.actual.toFixed(2)}／預期 ${x.consensus?.toFixed(2) ?? '—'}（${x.surprisePct ?? '—'}%）`),
      ],
      suggestedMetric: `${next.label} 每股盈餘（美元）`,
      linkedAssumption: 'op_margin',
    });
  }

  if (valuation?.evSales) {
    const v = valuation.evSales;
    seeds.push({
      id: 'valuation',
      topic: '價格已經算進多少成長',
      question: `市場現在用過去一年營收的 ${v.current.toFixed(1)} 倍買這家公司（企業價值 ÷ 營收），在 ${valuation.since.slice(0, 4)} 年以來排第 ${v.percentile.toFixed(0)} 百分位（數字越大代表越貴；歷史中位數 ${v.median.toFixed(1)} 倍）。要撐住這個價格，你認為公司未來兩三年需要做到什麼？就你對這個產業的了解，做得到嗎？`,
      why: '同樣的好消息，在便宜的時候和貴的時候，股價反應完全不同。',
      data: [`區間：最低 ${v.min.toFixed(1)}、第 25 百分位 ${v.p25.toFixed(1)}、中位數 ${v.median.toFixed(1)}、第 75 百分位 ${v.p75.toFixed(1)}、最高 ${v.max.toFixed(1)} 倍`],
      suggestedMetric: '合理的 EV/Sales 倍數（倍）',
      linkedAssumption: 'scenarios',
    });
  }

  if (caseFile.segments) {
    const seg = caseFile.segments;
    const label = lastQ?.label ?? '';
    const rows = seg.names
      .map((n) => ({ n, v: seg.values[n]?.[label] ?? 0 }))
      .filter((r) => r.v > 0)
      .sort((a, b) => b.v - a.v);
    const total = rows.reduce((a, b) => a + b.v, 0);
    if (rows.length && total > 0) {
      seeds.push({
        id: 'segment',
        topic: '哪一塊業務決定成敗',
        question: `最大的業務是「${rows[0].n}」，占營收 ${pctStr(rows[0].v / total, 0)}。這塊業務的客戶是誰、他們為什麼買、有沒有替代品，你最清楚的是哪一段？`,
        why: '研究資源要集中在占比大、變化大的業務；其他業務用線性推估就夠。',
        data: rows.map((r) => `${r.n}：${usdM(r.v)} 百萬美元（${pctStr(r.v / total, 0)}）`),
        suggestedMetric: `${rows[0].n} 的下一季營收（百萬美元）`,
        linkedAssumption: `segment:${rows[0].n}`,
      });
    }
  }

  const topics = [...(caseFile.qaTopics ?? [])].sort((a, b) => b.count - a.count).slice(0, 3);
  if (topics.length) {
    seeds.push({
      id: 'call_topics',
      topic: '法說會上被問最多的事',
      question: `上一季法說會分析師問最多的是：${topics.map((t) => `${t.topic}（${t.count} 次）`).join('、')}。被問最多的主題通常就是市場最沒把握的地方。這幾題裡，哪一題你有第一手的觀察？`,
      why: '被問最多的主題就是市場正在爭論的關鍵；你在那一題上有獨到資訊，預期差才會大。',
      data: topics.flatMap((t) => t.examples.slice(0, 1).map((e) => `${t.topic}：${e}`)),
      suggestedMetric: '由你選的主題決定',
      linkedAssumption: 'revenue',
    });
  }
  return seeds.map((seed) => ({ ...seed, question: loc(seed.question), data: seed.data.map(loc), suggestedMetric: loc(seed.suggestedMetric) }));
}

export async function snapshot(ctx: Ctx, tickerRaw: string, opts: { language?: Lang; withNews?: boolean } = {}): Promise<Snapshot> {
  const ticker = caseKey(tickerRaw);
  const fundamentals = await loadCompany(ctx.http, tickerRaw);
  const isTw = fundamentals.profile.market === 'TW';
  const usable = fundamentals.quarters.filter((q) => q.revenue !== null && q.revenue > 0).length;
  if (usable === 0) {
    throw new Error(
      isTw
        ? `${ticker} 找不到季度財報。ETF、特別股都沒有可用的財報；請改給一般上市櫃公司的代號。`
        : `${ticker} 在 SEC 沒有可用的季度結構化資料。常見原因：它是外國發行人（申報 20-F，例如 ADR）、ETF，或還沒申報過第一份季報。如果這家公司也在台灣掛牌，請改用台股代號（例如台積電是 2330）。`,
    );
  }
  const dataGaps: string[] = [];
  // 剛上市的公司照樣能研究：核心問題與算式鏈不需要長歷史，只有趨勢推估做不了
  if (usable < MIN_QUARTERS_FOR_TREND) {
    dataGaps.push(
      `結構化的季度財報只有 ${usable} 季（多半是剛上市），不夠用過去的走勢推估。下面的營收起點是「沿用上一季」，不是推估，誤差會很大；請從公開說明書或財報新聞稿找到公司財測、賣方共識，用 record_evidence 記下來取代它。`,
    );
  }
  let prices: PriceHistory | null = null;
  try {
    prices = await getPrices(ctx.http, fundamentals.profile.priceSymbol);
  } catch {
    dataGaps.push('股價抓不到，估值與股價報酬暫時無法計算。');
  }
  let consensus: ConsensusData | null = null;
  try {
    consensus = isTw ? null : await getNasdaqConsensus(ctx.http, ticker);
  } catch {
    consensus = null;
  }
  const avKey = process.env.ALPHAVANTAGE_API_KEY;
  if (avKey && consensus) {
    try {
      const av = await getAlphaVantageEstimates(ctx.http, ticker, avKey);
      consensus.quarterlyRevenue = av.quarterly;
      consensus.yearlyRevenue = av.yearly;
      if (!consensus.quarterlyEps.length) consensus.quarterlyEps = av.quarterlyEps;
      if (!consensus.yearlyEps.length) consensus.yearlyEps = av.yearlyEps;
    } catch {
      dataGaps.push('Alpha Vantage 的營收預估抓不到（可能超過每日次數）。');
    }
  }
  if (isTw) {
    dataGaps.push('分析師共識（每股盈餘、營收）：台股沒有免費的結構化來源。可以請對話裡的 AI 查新聞引用的預估（例如 FactSet 調查），用 record_evidence 記錄，metric 用 eps 或 revenue，source_type 用 sellside，金額單位用 twd_100m（億元）。');
  } else {
    if (!consensus?.quarterlyEps.length) dataGaps.push('賣方 EPS 共識：尚無資料。可以請對話裡的 AI 上網查，再用 record_evidence 記下來源與日期。');
    if (!consensus?.quarterlyRevenue.length) {
      dataGaps.push('賣方營收共識：尚無資料（免費來源沒有）。設定 ALPHAVANTAGE_API_KEY，或由對話裡的 AI 查到後用 record_evidence 記錄。');
    }
  }
  const news =
    opts.withNews === false
      ? []
      : isTw
        ? await getNews(ctx.http, `${fundamentals.profile.name} ${ticker}`, 30, 25, 'TW')
        : await getNews(ctx.http, `"${fundamentals.profile.name.replace(/[,.]? ?(inc|corp|corporation|ltd|plc|co)\.?$/i, '')}" ${ticker}`);

  let caseFile = await loadCase(ctx.ws, ticker);
  if (caseFile) fundamentals.warnings.push(...applyRecordedActuals(fundamentals, caseFile.evidence));
  const lastKnown = fundamentals.quarters.at(-1);
  const lastReported = consensus?.surprises.at(-1);
  if (lastKnown && lastReported && lastReported.ym > lastKnown.ym && fundamentals.quarters.length >= 5) {
    // 財報已公布、結構化資料還沒更新：先放一列暫估，讓「下一季」指向真正還沒公布的那一季
    const pos = shiftQuarter(lastKnown, 1);
    useCurrency(fundamentals.profile.currency);
    const first = buildModel({ fundamentals, consensus, evidence: caseFile?.evidence ?? [], overrides: [] }).forecast[0];
    const gaapEps = lastReported.actual - (first.adjBridge ?? 0);
    fundamentals.quarters.push({
      end: addDays(lastKnown.end, 91),
      ym: shiftYm(lastKnown.ym, 3),
      fy: pos.fy,
      fq: pos.fq,
      label: pos.label,
      filed: lastReported.dateReported || today(),
      derived: false,
      provisional: true,
      revenue: first.trendRevenue.value,
      grossProfit: null,
      opIncome: first.trendRevenue.value * first.trendMargin,
      netIncome: gaapEps * first.shares,
      epsDiluted: gaapEps,
      sharesDiluted: first.shares,
      sbc: null,
      amortIntangibles: null,
      rnd: null,
      sga: null,
      cash: lastKnown.cash,
      debt: lastKnown.debt,
    });
    dataGaps.unshift(
      loc(`最新一季（${pos.label}）已經在 ${lastReported.dateReported || '近期'} 公布（可比每股盈餘 ${lastReported.actual} 美元），但 SEC 結構化資料還沒更新。這一季的營收暫時用趨勢推估值 ${usdM(first.trendRevenue.value)} 百萬美元代替，後面各季的數字會受影響。請從財報新聞稿抄下實際的營收、營業利益、淨利，用 record_evidence 記錄（metric：actual_revenue、actual_op_income、actual_net_income，period：${pos.label}，source_type：company，金額給單位）。`),
    );
  }
  if (!caseFile) {
    caseFile = newCase(ticker, fundamentals.profile.name, opts.language ?? 'zh-TW');
    await saveCase(ctx.ws, caseFile);
  } else if (opts.language && caseFile.language !== opts.language) {
    caseFile.language = opts.language;
    await saveCase(ctx.ws, caseFile);
  }
  if (!caseFile.segments) {
    dataGaps.push(
      isTw
        ? '分業務（或產品別、應用別）營收：尚無資料。請從公司的法說會簡報或年報抄下各業務營收，用 set_segments 記錄，單位用 twd_100m（億元）。'
        : '分業務營收：尚無資料。SEC 的結構化資料不含分業務數字；請從財報新聞稿抄下各業務營收，用 set_segments 記錄。',
    );
  }
  if (!caseFile.evidence.some((e) => e.sourceType === 'company' && e.metric === 'revenue')) {
    dataGaps.push(
      isTw
        ? '公司財測：尚無資料。台股公司多半在法說會口頭給展望（有些只給以美金計的營收或毛利率區間）；查到後用 record_evidence 記錄並寫清楚單位與來源。'
        : '公司財測：尚無資料。請從最新一季的財報新聞稿（8-K）抄下下一季營收財測，用 record_evidence 記錄；有財測時模型會以它為錨，比時間序列推估準。',
    );
  }
  useCurrency(fundamentals.profile.currency);

  const model = buildModel({
    fundamentals,
    consensus,
    evidence: caseFile.evidence,
    segments: caseFile.segments,
    overrides: caseFile.overrides,
  });
  const valuation = prices ? buildValuationHistory(fundamentals, prices) : null;
  let scenarioInput: ScenarioInput | null = caseFile.scenarios ?? null;
  if (!scenarioInput && valuation) scenarioInput = suggestScenarios(valuation, 'ev_sales') ?? suggestScenarios(valuation, 'pe');
  let scenarios: ScenarioResult | null = null;
  if (scenarioInput && valuation) {
    try {
      scenarios = runScenarios(scenarioInput, model, valuation);
    } catch {
      scenarios = null;
    }
  }
  const nextEarnings = estimateNextEarnings(fundamentals, consensus);
  if (nextEarnings && caseFile.nextEarnings?.date !== nextEarnings.date) {
    caseFile.nextEarnings = nextEarnings;
    await saveCase(ctx.ws, caseFile);
  }
  const partial = { caseFile, fundamentals, prices, consensus, news, model, valuation, scenarios, scenarioInput, nextEarnings, dataGaps };
  return { ...partial, seeds: buildSeeds(partial) };
}

// ───────────────────────── 寫入類操作 ─────────────────────────

const UNIT_SCALE: Record<string, number> = {
  usd: 1,
  usd_thousands: 1e3,
  usd_millions: 1e6,
  usd_billions: 1e9,
  twd: 1,
  twd_thousands: 1e3,
  twd_millions: 1e6,
  twd_100m: 1e8,
  twd_billions: 1e9,
  thousands: 1e3,
  millions: 1e6,
  billions: 1e9,
};

/**
 * 財報新聞稿通常比 SEC 結構化資料早幾天到幾週。
 * 使用者或對話端把新聞稿上的實際值記下來之後，先用它接在歷史後面；官方資料更新後自動改用官方數字。
 */
export function applyRecordedActuals(f: Fundamentals, evidence: Evidence[]): string[] {
  const last = f.quarters.at(-1);
  if (!last) return [];
  const pos = shiftQuarter(last, 1);
  const find = (metric: string): Evidence | undefined => evidence.find((x) => x.metric === metric && x.period === pos.label);
  const revE = find('actual_revenue');
  const rev = revE?.value;
  if (!revE || rev === undefined || !(rev > 0)) return [];
  const ni = find('actual_net_income')?.value ?? null;
  const sh = find('actual_shares')?.value ?? last.sharesDiluted;
  f.quarters.push({
    end: addDays(last.end, 91),
    ym: shiftYm(last.ym, 3),
    fy: pos.fy,
    fq: pos.fq,
    label: pos.label,
    filed: revE.date,
    derived: false,
    revenue: rev,
    grossProfit: null,
    opIncome: find('actual_op_income')?.value ?? null,
    netIncome: ni,
    epsDiluted: find('actual_eps')?.value ?? (ni !== null && sh ? ni / sh : null),
    sharesDiluted: sh,
    sbc: null,
    amortIntangibles: null,
    rnd: null,
    sga: null,
    cash: last.cash,
    debt: last.debt,
  });
  return [`${pos.label} 的實際值來自記錄的數字（${revE.sourceName} ${revE.date}）；SEC 結構化資料更新後會自動改用官方數字。`];
}

/** 把「百萬美元」之類的輸入換成原始美元；比率與每股數字不動 */
export function scaleByUnit(v: number | undefined, unit: string | undefined): number | undefined {
  if (v === undefined) return undefined;
  const k = UNIT_SCALE[(unit ?? '').toLowerCase()];
  return k ? v * k : v;
}

/** "Q4 FY26"、"4q26"、"FY2027" → "4Q26"、"FY27" */
export function normalizePeriod(p: string | undefined): string | undefined {
  if (!p) return undefined;
  const s = p.trim().toUpperCase();
  let m = /^([1-4])Q\s*(?:FY)?\s*(\d{2}|\d{4})$/.exec(s) ?? /^Q([1-4])\s*(?:FY)?\s*(\d{2}|\d{4})$/.exec(s);
  if (m) return `${m[1]}Q${m[2].slice(-2)}`;
  m = /^(?:FY)\s*(\d{2}|\d{4})\s*Q([1-4])$/.exec(s);
  if (m) return `${m[2]}Q${m[1].slice(-2)}`;
  m = /^FY\s*(\d{2}|\d{4})$/.exec(s);
  if (m) return `FY${m[1].slice(-2)}`;
  return s;
}

export interface EvidenceInput {
  metric: string;
  period?: string;
  value?: number;
  low?: number;
  high?: number;
  unit?: string;
  sourceType: SourceType;
  sourceName: string;
  date: string;
  url?: string;
  note?: string;
  kind?: EvidenceKind;
}

async function requireCase(ctx: Ctx, ticker: string): Promise<CaseFile> {
  const c = await loadCase(ctx.ws, caseKey(ticker));
  if (!c) throw new Error(`還沒有 ${caseKey(ticker)} 的研究檔。請先執行 research_start（或命令列的 run）。`);
  return c;
}

export async function recordEvidence(ctx: Ctx, ticker: string, items: EvidenceInput[]): Promise<Evidence[]> {
  const c = await requireCase(ctx, ticker);
  const added: Evidence[] = [];
  for (const it of items) {
    const metric = it.metric.trim().toLowerCase().replace(/\s+/g, '_');
    const e: Evidence = {
      id: newId('ev'),
      metric,
      period: normalizePeriod(it.period),
      value: scaleByUnit(it.value, it.unit),
      low: scaleByUnit(it.low, it.unit),
      high: scaleByUnit(it.high, it.unit),
      unit: it.unit,
      sourceType: it.sourceType,
      sourceName: it.sourceName,
      date: it.date,
      url: it.url,
      note: it.note,
      kind: it.kind ?? (it.sourceType === 'company' ? 'fact' : it.sourceType === 'own_experience' ? 'assumption' : 'inference'),
    };
    // 同一來源、同一指標、同一期間的新數字取代舊的
    c.evidence = c.evidence.filter(
      (x) => !(x.metric === e.metric && x.period === e.period && x.sourceType === e.sourceType && x.sourceName === e.sourceName),
    );
    c.evidence.push(e);
    added.push(e);
  }
  await saveCase(ctx.ws, c);
  return added;
}

export async function setSegments(
  ctx: Ctx,
  ticker: string,
  input: { names: string[]; values: Record<string, Record<string, number>>; opIncome?: Record<string, Record<string, number>>; unit?: string; keySegments?: string[]; source: string; date: string },
): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  const values: Record<string, Record<string, number>> = {};
  for (const name of input.names) {
    values[name] = {};
    for (const [period, v] of Object.entries(input.values[name] ?? {})) {
      const p = normalizePeriod(period);
      const scaled = scaleByUnit(v, input.unit);
      if (p && scaled !== undefined) values[name][p] = scaled;
    }
  }
  const opIncome: Record<string, Record<string, number>> = {};
  for (const name of input.names) {
    for (const [period, v] of Object.entries(input.opIncome?.[name] ?? {})) {
      const p = normalizePeriod(period);
      const scaled = scaleByUnit(v, input.unit);
      if (p && scaled !== undefined) (opIncome[name] ??= {})[p] = scaled;
    }
  }
  c.segments = { names: input.names, values, ...(Object.keys(opIncome).length ? { opIncome } : {}), keySegments: input.keySegments ?? [], source: input.source, date: input.date };
  await saveCase(ctx.ws, c);
  return c;
}

export async function setQaTopics(ctx: Ctx, ticker: string, topics: QaTopic[]): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  c.qaTopics = topics;
  await saveCase(ctx.ws, c);
  return c;
}

export async function saveEdge(ctx: Ctx, ticker: string, relationship: string, observations: string[]): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  c.edge = { relationship, observations: [...(c.edge?.observations ?? []), ...observations].filter((v, i, a) => a.indexOf(v) === i) };
  await saveCase(ctx.ws, c);
  return c;
}

export async function savePrimer(ctx: Ctx, ticker: string, primer: Omit<CompanyPrimer, 'updatedAt'>): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  c.primer = { ...primer, updatedAt: today() };
  await saveCase(ctx.ws, c);
  return c;
}

export interface QuestionInput {
  id?: string;
  question: string;
  definition: string;
  metric: string;
  unit: string;
  countsAsAnswer: string;
  notAnAnswer: string;
  linkedAssumption?: { key: string; period: string };
  chosenBy?: 'analyst_topic' | 'user_own';
  userWords?: string;
  /** chosenBy 是 analyst_topic 時，使用者選的是哪一個主題 */
  analystTopic?: string;
}

/** 記下「第一步」剛產出給使用者 */
export async function markFirstStepShown(ctx: Ctx, ticker: string): Promise<void> {
  const c = await requireCase(ctx, ticker);
  c.firstStepShownAt = new Date().toISOString();
  await saveCase(ctx.ws, c);
}

export async function saveQuestion(ctx: Ctx, ticker: string, q: QuestionInput): Promise<CoreQuestion> {
  const c = await requireCase(ctx, ticker);
  const now = new Date().toISOString();
  const existing = q.id ? c.questions.find((x) => x.id === q.id) : undefined;
  const link = q.linkedAssumption ? { key: q.linkedAssumption.key, period: normalizePeriod(q.linkedAssumption.period) ?? q.linkedAssumption.period } : undefined;
  // 關卡：說是「沿用分析師的主題」，就必須真的是記錄過的主題；不能拿別的題目頂替
  if (!existing && q.chosenBy === 'analyst_topic') {
    const topics = (c.qaTopics ?? []).map((t) => t.topic);
    if (topics.length === 0) {
      throw new Error('還沒有整理出分析師的提問，使用者不可能選到分析師的主題。不要拿備用的問題種子或你自己想的題目頂替；照實告訴他這一項目前沒有選項，請他用自己的話說一個想研究的問題（chosen_by 用 user_own），或先用 record_call_topics 補上法說會的提問。');
    }
    const picked = (q.analystTopic ?? '').trim();
    if (!picked || !topics.some((t) => t === picked || t.includes(picked) || picked.includes(t))) {
      throw new Error(`chosen_by 是 analyst_topic 時，analyst_topic 要填使用者選的那個主題，而且必須是記錄過的：${topics.join('、')}。使用者說的不是這幾個，就問清楚他選哪一個，或改用 user_own。`);
    }
  }
  // 關卡：第一步的內容剛產出沒多久就來定題，代表助理沒有等使用者選；人看完四段再回答不會這麼快
  const minSeconds = Number(process.env.DOMAIN_ALPHA_MIN_REPLY_SECONDS ?? 30);
  if (!existing && minSeconds > 0) {
    if (!c.firstStepShownAt) throw new Error('還沒把第一步的內容拿給使用者看。先呼叫 research_start，把「給使用者看」那一段拿給他，問他要研究哪一題。');
    const waited = (Date.now() - Date.parse(c.firstStepShownAt)) / 1000;
    if (waited < minSeconds) {
      throw new Error(
        `第一步的內容 ${Math.round(waited)} 秒前才產生，使用者還沒有機會看完並選題。現在要做的是：把「給使用者看」那一段拿給他，問他要研究哪一題，然後結束這一輪回覆；等他回答之後再呼叫 define_core_question。`,
      );
    }
  }
  if (existing) {
    Object.assign(existing, { ...q, linkedAssumption: link ?? existing.linkedAssumption, updatedAt: now });
    await saveCase(ctx.ws, c);
    return existing;
  }
  const created: CoreQuestion = { ...q, id: newId('q'), linkedAssumption: link, createdAt: now, updatedAt: now };
  c.questions.push(created);
  await saveCase(ctx.ws, c);
  return created;
}

export interface ChainOutcome {
  question: CoreQuestion;
  result: ChainResult;
  applied: AssumptionOverride | null;
  /** 市場共識（或財測）隱含最弱那一步是多少 */
  implied: { stepLabel: string; impliedValue: number; yourValue: number; target: number; targetName: string } | null;
}

export async function saveChain(
  ctx: Ctx,
  ticker: string,
  questionId: string,
  chain: ChainSpec,
  opts: { applyToModel?: boolean; outputUnit?: string; compareTo?: { value: number; name: string; unit?: string } } = {},
): Promise<ChainOutcome> {
  const c = await requireCase(ctx, ticker);
  const q = c.questions.find((x) => x.id === questionId);
  if (!q) throw new Error(`找不到核心問題 ${questionId}。請先用 define_core_question 建立。`);
  const result = evaluateChain(chain);
  q.chain = chain;
  q.result = result;
  q.updatedAt = new Date().toISOString();

  let applied: AssumptionOverride | null = null;
  if (opts.applyToModel && result.ok && result.output && q.linkedAssumption) {
    const r = result.narrowed ?? result.output;
    const isMoney = q.linkedAssumption.key === 'revenue' || q.linkedAssumption.key.startsWith('segment:') || q.linkedAssumption.key === 'below_line';
    const unit = isMoney ? opts.outputUnit : undefined;
    applied = {
      key: q.linkedAssumption.key,
      period: q.linkedAssumption.period,
      value: scaleByUnit(r.value, unit) ?? r.value,
      low: scaleByUnit(r.low, unit),
      high: scaleByUnit(r.high, unit),
      basis: `來自核心問題「${q.question}」的算式鏈`,
      setAt: new Date().toISOString(),
    };
    c.overrides = c.overrides.filter((o) => !(o.key === applied?.key && o.period === applied?.period));
    c.overrides.push(applied);
  }

  let implied: ChainOutcome['implied'] = null;
  if (opts.compareTo && result.ok && result.weakest) {
    const target = opts.compareTo.value;
    const v = solveImplied(chain, result.weakest.id, target);
    const mine = result.steps.find((s) => s.id === result.weakest?.id)?.value;
    if (v !== null && mine !== undefined) {
      implied = { stepLabel: result.weakest.label, impliedValue: v, yourValue: mine, target, targetName: opts.compareTo.name };
    }
  }
  await saveCase(ctx.ws, c);
  return { question: q, result, applied, implied };
}

export async function saveAnswer(ctx: Ctx, ticker: string, questionId: string, answer: string, falsifier?: string): Promise<CoreQuestion> {
  const c = await requireCase(ctx, ticker);
  const q = c.questions.find((x) => x.id === questionId);
  if (!q) throw new Error(`找不到核心問題 ${questionId}。`);
  q.answer = answer;
  if (falsifier) q.falsifier = falsifier;
  q.updatedAt = new Date().toISOString();
  await saveCase(ctx.ws, c);
  return q;
}

export interface OverrideInput {
  key: string;
  period: string;
  value: number;
  low?: number;
  high?: number;
  unit?: string;
  basis: string;
}

export async function setAssumptions(ctx: Ctx, ticker: string, items: OverrideInput[], clearKeys: { key: string; period: string }[] = []): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  for (const k of clearKeys) {
    const period = normalizePeriod(k.period) ?? k.period;
    c.overrides = c.overrides.filter((o) => !(o.key === k.key && o.period === period));
  }
  for (const it of items) {
    const period = it.period === '*' ? '*' : (normalizePeriod(it.period) ?? it.period);
    const isPct = (it.unit ?? '').toLowerCase() === 'pct';
    const conv = (v: number | undefined): number | undefined => (v === undefined ? undefined : isPct ? v / 100 : scaleByUnit(v, it.unit));
    const o: AssumptionOverride = {
      key: it.key,
      period,
      value: conv(it.value) ?? it.value,
      low: conv(it.low),
      high: conv(it.high),
      basis: it.basis,
      setAt: new Date().toISOString(),
    };
    c.overrides = c.overrides.filter((x) => !(x.key === o.key && x.period === o.period));
    c.overrides.push(o);
  }
  await saveCase(ctx.ws, c);
  return c;
}

export async function setScenarios(
  ctx: Ctx,
  ticker: string,
  input: { method: ValuationMethod; bear: { multiple: number; probability: number }; base: { multiple: number; probability: number }; bull: { multiple: number; probability: number } },
): Promise<CaseFile> {
  const c = await requireCase(ctx, ticker);
  const norm = (p: number): number => (p > 1 ? p / 100 : p);
  c.scenarios = {
    method: input.method,
    bear: { multiple: input.bear.multiple, probability: norm(input.bear.probability) },
    base: { multiple: input.base.multiple, probability: norm(input.base.probability) },
    bull: { multiple: input.bull.multiple, probability: norm(input.bull.probability) },
    setBy: 'user',
    setAt: today(),
  };
  await saveCase(ctx.ws, c);
  return c;
}

// ───────────────────────── 對帳 ─────────────────────────

export async function lockFromModel(
  ctx: Ctx,
  snap: Snapshot,
  opts: { confidence?: number; thesis?: string; revenue?: number; eps?: number; opIncome?: number } = {},
): Promise<{ entry: LedgerEntry; replaced: boolean }> {
  const next = snap.model.forecast[0];
  if (!next) throw new Error('模型沒有下一季的預估，無法寫入帳本。');
  const ledger = await loadLedger(ctx.ws);
  const adjusted = next.adjEps !== null;
  const out = lockPrediction(ledger, {
    ticker: snap.caseFile.ticker,
    period: next.label,
    ym: next.ym,
    confidence: opts.confidence,
    thesis: opts.thesis ?? snap.caseFile.questions.find((q) => q.answer)?.answer ?? '',
    revenue: {
      mine: opts.revenue ?? next.revenue.value,
      market: next.consensusRevenue?.value ?? null,
      guidance: next.guidanceRevenue ? (next.guidanceRevenue.low + next.guidanceRevenue.high) / 2 : null,
    },
    opIncome: { mine: opts.opIncome ?? next.opIncome, market: null, guidance: null },
    eps: { mine: opts.eps ?? (adjusted ? (next.adjEps?.value ?? null) : next.eps.value), market: next.consensusEps?.value ?? null, guidance: null },
    epsBasis: adjusted ? 'adjusted' : 'gaap',
    currency: snap.fundamentals.profile.currency,
    marketSource: [next.consensusEps?.source, next.consensusRevenue?.source].filter(Boolean).join('；') || '尚無資料',
  });
  await saveLedger(ctx.ws, ledger);
  return out;
}

export async function reconcileAll(ctx: Ctx, ticker?: string): Promise<{ outcomes: ReconcileOutcome[]; summary: LedgerSummary }> {
  const ledger = await loadLedger(ctx.ws);
  const targets = ledger.entries.filter(
    // 還沒對過帳、報酬還沒到期、或營收實際值還沒補上的，都再對一次
    (e) => (!ticker || e.ticker === caseKey(ticker)) && (!e.reconciledAt || e.returns?.d5 == null || e.returns?.d20 == null || e.revenue.actual === null),
  );
  const outcomes: ReconcileOutcome[] = [];
  for (const e of targets) {
    try {
      const f = await loadCompany(ctx.http, e.ticker);
      // 結構化資料還沒更新時，用使用者記錄的新聞稿實際值
      const saved = await loadCase(ctx.ws, e.ticker);
      if (saved) applyRecordedActuals(f, saved.evidence);
      const c = f.profile.market === 'TW' ? null : await getNasdaqConsensus(ctx.http, e.ticker);
      const p = await getPrices(ctx.http, f.profile.priceSymbol, '2y');
      const outcome = reconcileEntry(e, f, c, p);
      if (f.profile.market === 'TW' && outcome.status !== 'not_reported') {
        outcome.message += '台股的財報日是用法定期限估計的，股價報酬只能當參考；知道實際公布日的話，報酬請以那一天為準。';
      }
      outcomes.push(outcome);
    } catch (err) {
      outcomes.push({ status: 'not_reported', entry: e, message: `${e.ticker} 對帳失敗：${err instanceof Error ? err.message : String(err)}` });
    }
  }
  await saveLedger(ctx.ws, ledger);
  return { outcomes, summary: summarizeLedger(ledger, ticker ? caseKey(ticker) : undefined) };
}

export async function ledgerSummary(ctx: Ctx, ticker?: string): Promise<{ entries: LedgerEntry[]; summary: LedgerSummary }> {
  const ledger = await loadLedger(ctx.ws);
  const t = ticker ? caseKey(ticker) : undefined;
  return { entries: ledger.entries.filter((e) => !t || e.ticker === t), summary: summarizeLedger(ledger, t) };
}

export interface AccuracyReport {
  ticker: string;
  currency: Currency;
  quarters: number;
  revenue: BacktestSummary[];
  details: { label: string; actual: number; predicted: number; low: number; high: number; errorPct: number }[];
  epsSurprises: { ym: string; surprisePct: number | null }[];
}

/** 這套機械式預測在這家公司過去的準度：回答「這個數字我該信幾分」 */
export async function accuracyReport(ctx: Ctx, ticker: string): Promise<AccuracyReport> {
  const f = await loadCompany(ctx.http, ticker);
  const qs = f.quarters.filter((q) => q.revenue !== null && q.revenue > 0);
  const rev = qs.map((q) => q.revenue ?? 0);
  const bt = backtestSeries(rev, 12);
  let c: ConsensusData | null = null;
  try {
    c = f.profile.market === 'TW' ? null : await getNasdaqConsensus(ctx.http, f.profile.ticker);
  } catch {
    c = null;
  }
  return {
    ticker: f.profile.ticker,
    currency: f.profile.currency,
    quarters: qs.length,
    revenue: bt.summaries,
    details: bt.details.map((d) => ({ label: qs[d.index].label, actual: d.actual, predicted: d.predicted, low: d.low, high: d.high, errorPct: d.errorPct })),
    epsSurprises: (c?.surprises ?? []).map((s) => ({ ym: s.ym, surprisePct: s.surprisePct })),
  };
}

export { caseDir };
