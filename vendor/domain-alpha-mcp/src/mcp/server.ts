import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { z } from 'zod';
import type { ChainResult, ChainSpec } from '../core/chain.js';
import { localDay } from '../core/http.js';
import { fmtShares, loc, money, useCurrency } from '../core/money.js';
import { generateReport } from '../core/output.js';
import { daysUntil } from '../core/auto.js';
import { listCases, loadLedger } from '../core/store.js';
import {
  accuracyReport,
  ledgerSummary,
  lockFromModel,
  pctStr,
  reconcileAll,
  recordEvidence,
  saveAnswer,
  scaleByUnit,
  saveChain,
  saveEdge,
  savePrimer,
  markFirstStepShown,
  saveQuestion,
  setAssumptions,
  setQaTopics,
  setScenarios,
  setSegments,
  snapshot,
  usdM,
  type Ctx,
  type Snapshot,
} from '../core/workflow.js';
import { firstStep } from './firstStep.js';
import { DEEP_STEPS, FAILURE_GUIDE, PREVIEW_STEPS, REVIEW_STEPS, SERVER_INSTRUCTIONS, STYLE_RULES } from './guide.js';

export const SERVER_VERSION = '0.1.2';

interface ToolResult {
  [key: string]: unknown;
  content: { type: 'text'; text: string }[];
  isError?: boolean;
}

async function safe(fn: () => Promise<string>): Promise<ToolResult> {
  try {
    return { content: [{ type: 'text', text: await fn() }] };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return {
      content: [{ type: 'text', text: `沒有成功：${msg}\n\n${FAILURE_GUIDE}` }],
      isError: true,
    };
  }
}

const n2 = (v: number | null | undefined): string => (v === null || v === undefined || !Number.isFinite(v) ? '尚無資料' : v.toFixed(2));
const table = (headers: string[], rows: string[][]): string =>
  [`| ${headers.join(' | ')} |`, `| ${headers.map(() => '---').join(' | ')} |`, ...rows.map((r) => `| ${r.join(' | ')} |`)].join('\n');

const SOURCE_NAME: Record<string, string> = { user: '你的看法', monthly: '已公布的月營收', consensus: '賣方共識', guidance: '公司財測', trend: '趨勢推估', implied: '市場隱含' };
/** 歷史不足時「趨勢」其實是沿用最近一季，名稱照實寫 */
const sourceName = (source: string, s: Snapshot): string => (s.model.limitedHistory && source === 'trend' ? '沿用上一季（歷史不足）' : SOURCE_NAME[source]);
const signedPct = (v: number | null): string => (v === null || !Number.isFinite(v) ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`);
function readingGuide(s: Snapshot): string {
  const next = s.model.forecast[0];
  const tail = s.model.limitedHistory
    ? '這家公司的季度歷史不足（多半是剛上市），「趨勢推估」那一欄只是沿用最近一季，不是推估，所以表裡只列下一季；請先補上公司財測或賣方共識。使用者每放進一個看法，最後一欄就顯示他偏離起點多少，那就是他的預期差。'
    : '「趨勢推估」只看歷史走勢，是獨立的對照。使用者每放進一個看法，最後一欄就顯示他偏離起點多少，那就是他的預期差。';
  if (next?.anchorEps && next.marginSource === 'implied') {
    return `讀法：還沒放進使用者的看法時，每股盈餘等於「分析師共識，加上這家公司過去慣常超出預期的幅度」，這是回測下來最貼近實際財報的機械式預測；營收的來源寫在表裡。${tail}`;
  }
  return `讀法：這家公司目前沒有可用的分析師共識，所以起點是：營收用「${sourceName(next?.revenueSource ?? 'trend', s)}」，營業利益率用${s.model.limitedHistory ? '最近一季的數字' : '趨勢推估'}；這樣算出的每股盈餘誤差比有共識時大。查到共識後用 record_evidence 記下來，起點會自動改成市場預期。${tail}`;
}

function baselineTable(s: Snapshot): string {
  // 歷史不足時只列下一季：更遠的季度營收是沿用值，配上逐季上升的共識會算出沒有意義的利益率
  const shown = s.model.limitedHistory ? s.model.forecast.slice(0, 1) : s.model.forecast;
  const rows = shown.map((q) => [
    q.label,
    `${usdM(q.revenue.value)}（${usdM(q.revenue.low)}–${usdM(q.revenue.high)}）`,
    sourceName(q.revenueSource, s),
    usdM(q.trendRevenue.value),
    pctStr(q.yoy),
    q.marginSource === 'trend'
      ? `${pctStr(q.opMargin.value)}（${s.model.limitedHistory ? '沿用最近一季' : '趨勢'}）`
      : `${pctStr(q.opMargin.value)}（${SOURCE_NAME[q.marginSource]}；${s.model.limitedHistory ? '最近一季' : '趨勢'} ${pctStr(q.trendMargin)}）`,
    q.adjEps ? `${n2(q.adjEps.value)}（${n2(q.adjEps.low)}–${n2(q.adjEps.high)}）` : `GAAP ${n2(q.eps.value)}`,
    q.consensusEps ? n2(q.consensusEps.value) : '尚無資料',
    q.anchorEps ? n2(q.anchorEps.value) : '尚無資料',
    q.hasUserView ? `營收 ${signedPct(q.userDelta.revenuePct)}、EPS ${signedPct(q.userDelta.epsPct)}` : '尚未加入',
  ]);
  return `${table(['季別', '營收（80% 區間）', '營收來源', '趨勢推估營收', '年增', '營業利益率', '可比 EPS（區間）', '共識 EPS', '共識＋慣例超出', '使用者看法造成的偏離'], rows)}\n\n${readingGuide(s)}`;
}

function briefingText(s: Snapshot, mode: 'deep' | 'preview' | 'review'): string {
  useCurrency(s.fundamentals.profile.currency);
  const f = s.fundamentals;
  const lastQ = f.quarters.at(-1);
  const out: string[] = [];
  const deep = mode === 'deep';
  if (!deep) out.push(`# ${f.profile.name}（${s.caseFile.ticker}）備料完成｜金額單位：百萬美元`);
  out.push('', deep ? '### 現況' : '## 現況');
  const isTw = f.profile.market === 'TW';
  out.push(`- 產業分類${isTw ? '' : '（SEC）'}：${f.profile.sicDescription || '尚無資料'}；會計年度在 ${f.profile.fiscalYearEndMonth} 月結束，以下季別都是公司財年。`);
  if (lastQ) {
    out.push(`- 最新一季 ${lastQ.label}${lastQ.provisional ? '（已公布，但結構化資料還沒更新；以下營收與利益率是暫估值，請先補上實際值）' : `（截至 ${lastQ.end}${isTw ? '' : `，${lastQ.filed} 公布`}）`}：營收 ${usdM(lastQ.revenue)}，營業利益率 ${pctStr(lastQ.opIncome !== null && lastQ.revenue ? lastQ.opIncome / lastQ.revenue : null)}，GAAP 每股盈餘 ${n2(lastQ.epsDiluted)} 美元。`);
  }
  if (s.nextEarnings) out.push(`- 下一次財報：約 ${s.nextEarnings.date}（${s.nextEarnings.basis}）。`);
  if (s.valuation?.evSales) out.push(`- 價格位置：EV/Sales ${s.valuation.evSales.current.toFixed(1)} 倍，${s.valuation.since.slice(0, 4)} 年以來第 ${s.valuation.evSales.percentile.toFixed(0)} 百分位（中位數 ${s.valuation.evSales.median.toFixed(1)} 倍）。股價 ${n2(s.valuation.current.price)} 美元。`);
  if (s.model.accuracy.revenueMdape !== null) out.push(`- 趨勢推估的可信度：只看歷史走勢預測下一季營收，在這家公司過去 ${s.model.accuracy.revenueSample} 季的誤差中位數是 ${s.model.accuracy.revenueMdape.toFixed(1)}%。`);
  if (s.model.accuracy.typicalBeatPct !== null) out.push(`- 這家公司的慣例：最近 ${s.model.accuracy.beatSample} 季，實際每股盈餘比公布前共識高的中位數是 ${s.model.accuracy.typicalBeatPct.toFixed(1)}%。`);

  out.push('', deep ? '### 模型的起點' : '## 目前的數字', baselineTable(s));
  const sur = s.consensus?.surprises ?? [];
  if (sur.length) out.push('', '最近幾季的每股盈餘（實際／公布前共識／差距）：', ...sur.map((x) => `- ${x.ym}：${n2(x.actual)}／${n2(x.consensus)}／${x.surprisePct ?? '尚無資料'}%（${x.dateReported || '日期尚無資料'}）`));
  const flagged = s.model.limitedHistory ? [] : s.model.comparisons.filter((c) => c.flagged);
  if (flagged.length) out.push('', '和市場差超過 10% 的地方：', ...flagged.map((c) => `- ${c.period} ${c.metric === 'revenue' ? '營收' : '每股盈餘'}比${c.otherName}${c.diffPct >= 0 ? '高' : '低'} ${Math.abs(c.diffPct).toFixed(0)}%`));

  out.push('', deep ? '### 備用的問題種子（使用者說沒有想法時才用）' : '## 問題種子（挑貼近使用者優勢的 2–3 個）');
  s.seeds.forEach((seed, i) => {
    out.push(`${i + 1}. 【${seed.topic}】${seed.question}`, `   - 為什麼重要：${seed.why}`, ...seed.data.map((d) => `   - ${d}`), `   - 建議量法：${seed.suggestedMetric}；接到模型的 ${seed.linkedAssumption}`);
  });

  if (s.dataGaps.length) out.push('', deep ? '### 還查不到的數字' : '## 還查不到的數字（助理先補，補不到就照實說）', ...s.dataGaps.map((g) => `- ${g}`));
  const pick = (pred: (x: (typeof f.filings)[number]) => boolean): (typeof f.filings)[number] | undefined => f.filings.find(pred);
  const docs = [pick((x) => x.form === '8-K' && x.items.includes('2.02')), pick((x) => x.form === '10-Q'), pick((x) => x.form === '10-K')].filter((x): x is (typeof f.filings)[number] => Boolean(x));
  if (docs.length) out.push('', deep ? '### 最近的申報文件' : '## 最近的申報文件', ...docs.map((d) => `- ${d.form}${d.items.includes('2.02') ? '（財報新聞稿）' : ''} ${d.filingDate}：${d.url}`));
  if (s.news.length) out.push('', deep ? '### 最近 30 天新聞標題（只列前 8 則）' : '## 最近 30 天新聞標題（只列前 8 則）', ...s.news.slice(0, 8).map((x) => `- ${x.published} ${x.source}：${x.title}`));

  const c = s.caseFile;
  const saved: string[] = [];
  if (c.primer) saved.push(`- 基本功課已存（${c.primer.updatedAt}）：${c.primer.business}`);
  if (c.edge) saved.push(`- 使用者的優勢：${c.edge.relationship}；觀察：${c.edge.observations.join('；') || '尚未記錄'}`);
  for (const q of c.questions) saved.push(`- 核心問題（${q.id}）：${q.question}｜算式鏈：${q.result?.ok ? '已算出' : '未完成'}｜回答：${q.answer ?? '尚未回答'}`);
  if (c.overrides.length) saved.push(`- 已放進模型的看法：${c.overrides.map((o) => `${o.key}（${o.period}）`).join('、')}`);
  if (saved.length) out.push('', deep ? '### 上次做到哪裡' : '## 上次做到哪裡', ...saved);

  if (f.profile.market === 'TW') out.push('', `這是台股：金額一律是新台幣，記錄數字時單位用 ${money().inputUnit}（億元）；財報與法說會簡報在公開資訊觀測站或公司的投資人關係網頁；台股每月 10 日前公布上個月營收。`);
  if (!deep) {
    out.push('', '## 給助理', STYLE_RULES, '', mode === 'preview' ? PREVIEW_STEPS : REVIEW_STEPS);
    return loc(out.join('\n'));
  }
  // 深度研究：第一步只給事實，由使用者選題。助理要原樣呈現「給使用者看」那一段，然後停下來。
  const fs = firstStep(s);
  const head: string[] = [`# ${f.profile.name}（${s.caseFile.ticker}）備料`, ''];
  if (fs.missing.length) {
    head.push(
      '## 這一輪怎麼做',
      `還沒備齊：${fs.missing.join('、')}。`,
      '有上網工具：先照「第 0 步」把這幾項補上，再呼叫一次 research_start，拿到完整的內容後才給使用者看。',
      '沒有上網工具或查不到：直接把下面「給使用者看」那一段拿給他（缺的段落照實寫尚無資料），問第 4 段那一題，然後結束這一輪回覆。',
    );
  } else {
    head.push(
      '## 這一輪怎麼做',
      '資料已備齊。把下面「給使用者看」那一段原樣拿給使用者（可以翻譯與排版，數字不要改，不要加自己的解讀或建議），問第 4 段那一題，然後結束這一輪回覆。',
      '使用者回答之前，不要再呼叫任何工具。',
    );
  }
  head.push('', '＝＝＝ 給使用者看：開始 ＝＝＝', fs.text, '＝＝＝ 給使用者看：結束 ＝＝＝', '', '## 給助理', STYLE_RULES, '', DEEP_STEPS, '', '## 參考資料（給你查證與之後幾步用；不要整段貼給使用者，也不要拿來寫自己的分析）');
  return loc([...head, ...out].join('\n'));
}

function modelText(s: Snapshot): string {
  useCurrency(s.fundamentals.profile.currency);
  const m = s.model;
  const out: string[] = [`# ${m.ticker} 模型（${m.asOf}）｜金額單位：百萬美元`, '', baselineTable(s), ''];
  if (m.limitedHistory) {
    out.push('年度數字與「和市場差多少」先不列：這家公司的季度歷史不足，更遠的季度只是沿用最近一季，拿去和市場共識比沒有意義。不要把這個差距講成看多或看空。');
  } else {
    out.push(
      table(
        ['年度', '營收', '年增', '營業利益', 'GAAP EPS', '可比 EPS', '共識 EPS', '已公布季數'],
        m.years.map((y) => [y.label, usdM(y.revenue), pctStr(y.revenueYoy), usdM(y.opIncome), n2(y.eps), n2(y.adjEps), n2(y.consensusEps), `${y.actualQuarters}/4`]),
      ),
    );
  }
  if (m.limitedHistory) {
    // 上面已說明，不列差距
  } else if (m.comparisons.length) {
    out.push('', '和各方數字的差距：', ...m.comparisons.map((c) => `- ${c.period} ${c.metric === 'revenue' ? '營收' : '每股盈餘'}：本模型比${c.otherName}${c.diffPct >= 0 ? '高' : '低'} ${Math.abs(c.diffPct).toFixed(1)}%${c.flagged ? '（超過 10%）' : ''}`));
  } else out.push('', '和市場的差距：沒有可比的共識或財測（尚無資料）。');
  const review = m.assumptions.filter((a) => a.needsReview);
  const fmt = (v: number, unit: string): string => (unit === 'USD' ? usdM(v) : unit === 'ratio' ? pctStr(v) : unit === 'shares' ? fmtShares(v) : v.toFixed(2));
  if (review.length) out.push('', '要請使用者親自看的假設：', ...review.map((a) => `- ${a.period} ${a.label}：${fmt(a.value, a.unit)}（${fmt(a.low, a.unit)}–${fmt(a.high, a.unit)}）；依據：${a.basis}；原因：${a.reviewReason ?? ''}`));
  const mine = m.assumptions.filter((a) => a.overridden);
  if (mine.length) out.push('', '使用者已經給的看法：', ...mine.map((a) => `- ${a.period} ${a.label}：${fmt(a.value, a.unit)}；依據：${a.basis}`));
  if (s.scenarios) {
    out.push('', `估值情境（${s.scenarios.basisLabel}；倍數${s.scenarioInput?.setBy === 'suggested' ? '是歷史分位的建議值，尚未確認' : '由使用者設定'}）：`);
    out.push(...s.scenarios.rows.map((r) => `- ${r.name}：${r.multiple.toFixed(1)} 倍、機率 ${pctStr(r.probability, 0)} → 到 ${s.scenarios?.horizonLabel ?? ''} 結束時 ${n2(r.impliedPrice)} 美元`), `- 機率加權 ${n2(s.scenarios.weightedPrice)} 美元；現價 ${n2(s.scenarios.currentPrice)} 美元`, `- ${s.scenarios.notes[0] ?? ''}`);
  }
  if (m.notes.length) out.push('', '注意：', ...m.notes.map((x) => `- ${x}`));
  out.push('', '## 給助理', '用白話告訴使用者：下一季營收與每股盈餘是多少、和市場差多少、差距來自哪個假設。標「要」的假設逐一請他確認（一次一題，附建議值）。倍數與機率只能由他決定。');
  return loc(out.join('\n'));
}

function chainText(r: ChainResult, unit: string): string {
  const out: string[] = [];
  const f = (v: number): string => (Math.abs(v) >= 1000 ? v.toLocaleString('en-US', { maximumFractionDigits: 0 }) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toFixed(4));
  if (!r.ok || !r.output) {
    out.push('算式鏈還算不出來：', ...r.errors.map((e) => `- ${e}`));
    out.push('', '## 給助理', '照上面的原因修正後再呼叫一次。缺的數字先問使用者「最低、最可能、最高」；他也不知道時，用最接近的參照值並把 kind 標成 assumption。');
    return out.join('\n');
  }
  out.push(`結果：${f(r.output.value)} ${unit}（區間 ${f(r.output.low)}–${f(r.output.high)}）`);
  if (r.narrowed) out.push(`和獨立來源取交集後：${f(r.narrowed.low)}–${f(r.narrowed.high)} ${unit}`);
  out.push('', table(['步驟', '算式', '取用值', '下緣', '上緣', '來源', '類型'], r.steps.map((s) => [s.label, s.isInput ? '輸入' : (s.formula ?? ''), f(s.value), f(s.low), f(s.high), s.source ?? (s.isInput ? '尚無來源' : '計算'), s.kind ?? '計算'])));
  if (r.sensitivity.length) out.push('', '哪個數字最影響答案（由大到小）：', ...r.sensitivity.map((s) => `- ${s.label}：從下緣到上緣，答案由 ${f(s.outputAtLow)} 變成 ${f(s.outputAtHigh)}（占不確定性 ${s.sharePct.toFixed(0)}%）`));
  if (r.weakest) out.push('', `最弱的一步：${r.weakest.label}。${r.weakest.reason}`);
  for (const c of r.crossChecks) out.push(`交叉檢查「${c.label}」${f(c.low)}–${f(c.high)}（${c.source}）：${c.overlaps ? '對得上' : '對不上'}`);
  for (const e of r.excluded) out.push(`排除：${e}`);
  return out.join('\n');
}

const sourceType = z.enum(['company', 'sellside', 'buyside', 'own_experience', 'news', 'other']);
const kindEnum = z.enum(['fact', 'inference', 'assumption']);
const leg = z.object({ multiple: z.number().describe('倍數，例 8.5'), probability: z.number().describe('機率，0–1 或 0–100 都可以') });

export function buildServer(ctx: Ctx): McpServer {
  const server = new McpServer({ name: 'domain-alpha', version: SERVER_VERSION }, { instructions: SERVER_INSTRUCTIONS });
  const link = (p: string | null): string => (p ? (ctx.linkFor ? ctx.linkFor(p) : p) : '沒有產出');

  server.registerTool(
    'research_start',
    {
      title: '開始研究一家公司',
      description:
        'ALWAYS call this first when the user names a company or ticker: US-listed (e.g. NVDA) or Taiwan-listed (4-6 digit code, e.g. 2330). Fetches financial statements (SEC for US; quarterly statements and monthly revenue for Taiwan), price, analyst EPS expectations and news; builds a baseline forecast with ranges calibrated on past errors; returns plain-language question seeds and step-by-step guidance for interviewing the user. mode: deep (new company / full research), preview (before earnings), review (after earnings; reconciles the ledger first). Safe to call again to refresh.',
      inputSchema: {
        ticker: z.string().describe('美股代號（NVDA、AAPL、BRK-B）或台股代號（2330、2454）'),
        mode: z.enum(['deep', 'preview', 'review']).optional().describe('預設 deep'),
        language: z.enum(['zh-TW', 'en']).optional().describe('使用者的語言，預設 zh-TW'),
      },
      annotations: { readOnlyHint: false, openWorldHint: true, idempotentHint: true },
    },
    ({ ticker, mode, language }) =>
      safe(async () => {
        const m = mode ?? 'deep';
        let pre = '';
        if (m === 'review') {
          const rec = await reconcileAll(ctx, ticker);
          pre = `## 對帳結果\n${rec.outcomes.map((o) => `- ${o.entry.ticker} ${o.entry.period}：${o.message}`).join('\n') || '- 帳本裡沒有這家公司待對帳的預測。'}\n- ${rec.summary.message}\n\n`;
        }
        const snap = await snapshot(ctx, ticker, { language });
        if (m === 'deep') await markFirstStepShown(ctx, ticker);
        return pre + briefingText(snap, m);
      }),
  );

  server.registerTool(
    'record_evidence',
    {
      title: '記錄一個有來源的數字',
      description:
        'Record numbers with source and date so they appear side by side in the model and report: company guidance (source_type company, metric revenue/eps, low & high), sell-side or buy-side estimates, actuals from a press release not yet in SEC structured data (metric actual_revenue, actual_op_income, actual_net_income, actual_eps, actual_shares), past guidance beats (metric guidance_beat_pct), or the user\'s own observations. Money needs unit (usd_millions etc.).',
      inputSchema: {
        ticker: z.string(),
        items: z
          .array(
            z.object({
              metric: z.string().describe('revenue | eps | op_income | op_margin | guidance_beat_pct | actual_revenue | actual_op_income | actual_net_income | actual_eps | actual_shares | 其他想並列的指標名稱'),
              period: z.string().optional().describe('公司財年的季別或年度，例 4Q26、FY27'),
              value: z.number().optional(),
              low: z.number().optional(),
              high: z.number().optional(),
              unit: z.string().optional().describe('美股：usd | usd_thousands | usd_millions | usd_billions；台股：twd | twd_millions | twd_100m（億元）| twd_billions；其他：millions（股數）| pct | ratio'),
              source_type: sourceType,
              source_name: z.string().describe('誰說的，例「NVIDIA 8-K 財報新聞稿」「某券商報告（新聞轉述）」'),
              date: z.string().describe('來源日期 YYYY-MM-DD'),
              url: z.string().optional(),
              note: z.string().optional(),
              kind: kindEnum.optional(),
            }),
          )
          .min(1),
      },
    },
    ({ ticker, items }) =>
      safe(async () => {
        const added = await recordEvidence(
          ctx,
          ticker,
          items.map((i) => ({ ...i, sourceType: i.source_type, sourceName: i.source_name })),
        );
        return `已記錄 ${added.length} 筆：\n${added.map((e) => `- ${e.metric}${e.period ? `（${e.period}）` : ''}：${e.sourceName} ${e.date}`).join('\n')}\n\n給助理：財測、共識或實際值有更新時，呼叫 get_model 看數字怎麼變。`;
      }),
  );

  server.registerTool(
    'set_segments',
    {
      title: '記錄分業務營收',
      description:
        'Record revenue (and operating income when disclosed) by business segment for recent quarters, copied from earnings press releases or the 10-Q. The first-step briefing shows this table to the user. values = { segmentName: { "3Q26": number, ... } }; op_income has the same shape. Give at least 6 quarters per segment when possible. key_segments = the ones the user wants to research in depth.',
      inputSchema: {
        ticker: z.string(),
        names: z.array(z.string()).min(1),
        values: z.record(z.string(), z.record(z.string(), z.number())),
        op_income: z.record(z.string(), z.record(z.string(), z.number())).optional().describe('各部門各季的營業利益，格式和 values 一樣；公司沒揭露就不要填'),
        unit: z.string().optional().describe('美股預設 usd_millions；台股請給 twd_100m（億元）'),
        key_segments: z.array(z.string()).optional(),
        source: z.string(),
        date: z.string().describe('YYYY-MM-DD'),
      },
    },
    ({ ticker, names, values, op_income, unit, key_segments, source, date }) =>
      safe(async () => {
        await setSegments(ctx, ticker, { names, values, opIncome: op_income, unit: unit ?? 'usd_millions', keySegments: key_segments, source, date });
        return `已記錄 ${names.length} 個業務：${names.join('、')}。\n\n給助理：這是補資料，不用向使用者報告。其他要補的補完之後，再呼叫一次 research_start，拿完整的第一步內容給使用者看。`;
      }),
  );

  server.registerTool(
    'record_call_topics',
    {
      title: '記錄法說會被問最多的主題',
      description: 'Record what analysts asked on the last earnings call, grouped by topic with counts. The most-asked topics are where the market is least sure; they become question seeds.',
      inputSchema: {
        ticker: z.string(),
        topics: z.array(z.object({ topic: z.string(), count: z.number(), examples: z.array(z.string()).describe('一兩句有代表性的提問，改寫成白話') })).min(1),
      },
    },
    ({ ticker, topics }) =>
      safe(async () => {
        await setQaTopics(ctx, ticker, topics);
        return `已記錄 ${topics.length} 個主題。\n\n給助理：這是補資料，不用向使用者報告。其他要補的補完之後，再呼叫一次 research_start，拿完整的第一步內容給使用者看。`;
      }),
  );

  server.registerTool(
    'save_user_edge',
    {
      title: '記下使用者的優勢與觀察',
      description: "Save, in the user's own words, how they relate to this company or industry and what they have personally observed. This is the raw material for the core question.",
      inputSchema: { ticker: z.string(), relationship: z.string().describe('他和這家公司或產業的關係'), observations: z.array(z.string()).describe('他親眼看到或聽到的事，一句一條，用他的原話') },
    },
    ({ ticker, relationship, observations }) =>
      safe(async () => {
        const c = await saveEdge(ctx, ticker, relationship, observations);
        return `已記下。目前共有 ${c.edge?.observations.length ?? 0} 條觀察。\n\n給助理：下一步是選核心問題。把他的觀察對應到「需求（量）、價格、成本、競爭、時間點」其中一項，再從問題種子裡挑最貼近的 2–3 個給他選。`;
      }),
  );

  server.registerTool(
    'save_company_primer',
    {
      title: '存下這家公司的基本功課',
      description:
        'For a company the user has not researched before: after you look it up, save how the company makes money, where it sits in its industry (customers, suppliers, main rivals), and a short glossary of terms a layperson needs (Chinese term, English term, plain meaning). The report uses this section. Facts only, each traceable to a source.',
      inputSchema: {
        ticker: z.string(),
        business: z.string().describe('這家公司靠什麼賺錢，兩三句白話'),
        industry_position: z.string().describe('在產業鏈的位置：客戶是誰、供應商是誰、主要對手是誰'),
        glossary: z.array(z.object({ term: z.string(), english: z.string().optional(), meaning: z.string().describe('一句話的白話解釋') })).optional(),
        sources: z.array(z.string()).optional().describe('來源與日期，例「公司 2025 年報」'),
      },
    },
    ({ ticker, business, industry_position, glossary, sources }) =>
      safe(async () => {
        await savePrimer(ctx, ticker, { business, industryPosition: industry_position, glossary: glossary ?? [], sources: sources ?? [] });
        return `已存。報告的「這家公司賺什麼錢？」會用到這一段。\n\n給助理：接著問使用者和這家公司的關係（save_user_edge）。`;
      }),
  );

  server.registerTool(
    'define_core_question',
    {
      title: '定義核心問題',
      description:
        "Call this ONLY after the user has replied to the first-step question and told you which question to research. Never pick the question yourself. Turns the user's question into one debate that a number can settle; keep the question in the user's own words. linked_assumption connects the answer to the model: key = revenue | segment:<name> | op_margin | below_line | shares | adj_bridge, period = a fiscal quarter like 4Q26.",
      inputSchema: {
        ticker: z.string(),
        question_id: z.string().optional().describe('要修改既有問題時才給'),
        question: z.string().describe('使用者的原話'),
        chosen_by: z.enum(['analyst_topic', 'user_own']).describe('題目怎麼來的：使用者選了分析師問最多的主題，或他自己提的問題'),
        user_words: z.string().min(2).describe('使用者這一次選題時的回答，逐字貼上；他還沒回答就不要呼叫這個工具'),
        analyst_topic: z.string().optional().describe('chosen_by 是 analyst_topic 時必填：他選的那個主題，要和第一步列出的主題名稱一樣'),
        definition: z.string().describe('題目裡關鍵詞最基本的意思'),
        metric: z.string().describe('用哪個量得到的數字代表它，以及為什麼'),
        unit: z.string().describe('答案的單位，例「百萬美元」「%」「萬台」'),
        counts_as_answer: z.string().describe('什麼算答案'),
        not_an_answer: z.string().describe('什麼不算答案（要排除的混淆因素）'),
        linked_assumption: z.object({ key: z.string(), period: z.string() }).optional(),
      },
    },
    (a) =>
      safe(async () => {
        const q = await saveQuestion(ctx, a.ticker, {
          id: a.question_id,
          question: a.question,
          definition: a.definition,
          metric: a.metric,
          unit: a.unit,
          countsAsAnswer: a.counts_as_answer,
          notAnAnswer: a.not_an_answer,
          linkedAssumption: a.linked_assumption,
          chosenBy: a.chosen_by,
          userWords: a.user_words,
          analystTopic: a.analyst_topic,
        });
        return `已存核心問題，question_id：${q.id}\n\n給助理：現在把定義唸給使用者聽，問他「這樣定義對嗎？」，然後結束這一輪回覆——意思：${q.definition}｜用哪個數字量：${q.metric}｜什麼算答案：${q.countsAsAnswer}｜不算答案的：${q.notAnAnswer}。他說對，下一輪才用 build_equation_chain 拆成 2–5 個相乘或相加的數字。`;
      }),
  );

  server.registerTool(
    'build_equation_chain',
    {
      title: '建立並計算算式鏈',
      description:
        'Compute the answer to a core question from a chain of numbers. Steps are either inputs (value plus low/high and a source) or formulas referencing other step ids (e.g. "stores * sales_per_store"; supports + - * / ^ ( ) min max sum avg, and 30% literals). Returns the result range, a sensitivity ranking, the weakest step, cross-check overlap, and (with compare_to) the value the market implies for the weakest step. Call again with tighter inputs to narrow the range. apply_to_model writes the result into the linked model assumption.',
      inputSchema: {
        ticker: z.string(),
        question_id: z.string(),
        steps: z
          .array(
            z.object({
              id: z.string().describe('英文字母、數字、底線，例 store_count'),
              label: z.string().describe('白話名稱'),
              unit: z.string().optional(),
              value: z.number().optional().describe('最可能的值'),
              low: z.number().optional(),
              high: z.number().optional(),
              source: z.string().optional().describe('來源與日期；使用者的經驗就寫「使用者的觀察」'),
              kind: kindEnum.optional(),
              formula: z.string().optional().describe('有算式就不用給 value'),
              hard_min: z.number().optional().describe('邏輯上不可能低於這個值'),
              hard_max: z.number().optional().describe('邏輯上不可能高於這個值'),
            }),
          )
          .min(1),
        output: z.string().describe('最終答案是哪一步的 id'),
        cross_checks: z.array(z.object({ label: z.string(), value: z.number().optional(), low: z.number().optional(), high: z.number().optional(), source: z.string() })).optional(),
        compare_to: z.object({ value: z.number(), name: z.string().describe('例「賣方共識」「公司財測中值」') }).optional().describe('單位要和算式鏈的答案相同'),
        apply_to_model: z.boolean().optional(),
        output_unit: z.string().optional().describe('答案是金額時的單位：usd_millions 等；apply_to_model 時用來換算'),
      },
    },
    (a) =>
      safe(async () => {
        const spec: ChainSpec = {
          output: a.output,
          steps: a.steps.map((s) => ({ id: s.id, label: s.label, unit: s.unit, value: s.value, low: s.low, high: s.high, source: s.source, kind: s.kind, formula: s.formula, hardMin: s.hard_min, hardMax: s.hard_max })),
          crossChecks: a.cross_checks,
        };
        const out = await saveChain(ctx, a.ticker, a.question_id, spec, { applyToModel: a.apply_to_model, outputUnit: a.output_unit, compareTo: a.compare_to });
        const parts = [chainText(out.result, out.question.unit)];
        if (out.implied) {
          parts.push('', `反推：要讓答案等於${out.implied.targetName}（${out.implied.target}），「${out.implied.stepLabel}」得是 ${out.implied.impliedValue.toPrecision(4)}；使用者的數字是 ${out.implied.yourValue.toPrecision(4)}。`);
        }
        if (out.applied) parts.push('', `已放進模型：${out.applied.key}（${out.applied.period}）。`);
        if (out.result.ok) {
          parts.push('', '## 給助理', `1. 用白話告訴使用者結果與區間，並指出最弱的一步。`, `2. 針對最弱的一步再問一個更具體的問題，或找獨立來源放進 cross_checks，然後重跑，把區間壓窄。`, `3. 區間不能再窄時：${out.applied ? '呼叫 get_model 看和市場的差距。' : '設 apply_to_model=true 重跑一次（或用 set_assumptions），再呼叫 get_model。'}`, out.implied ? `4. 把「市場隱含的數字」和「他看到的數字」並排問他：哪一個比較接近他在現場看到的？` : '4. 有市場共識或公司財測時，放進 compare_to 可以反推市場隱含的數字。');
        }
        return parts.join('\n');
      }),
  );

  server.registerTool(
    'set_assumptions',
    {
      title: '把使用者的看法放進模型',
      description:
        'Override model assumptions with the user\'s view. key = revenue | segment:<name> | op_margin | below_line | shares | adj_bridge. period = fiscal quarter (4Q26) or * for all forecast quarters. unit: usd_millions for money, pct for margins (65 means 65%). Always give a basis (why). Use clear to remove an override and go back to the baseline.',
      inputSchema: {
        ticker: z.string(),
        items: z.array(z.object({ key: z.string(), period: z.string(), value: z.number(), low: z.number().optional(), high: z.number().optional(), unit: z.string().optional(), basis: z.string().describe('依據：誰說的、為什麼') })).optional(),
        clear: z.array(z.object({ key: z.string(), period: z.string() })).optional(),
      },
    },
    ({ ticker, items, clear }) =>
      safe(async () => {
        await setAssumptions(ctx, ticker, items ?? [], clear ?? []);
        const snap = await snapshot(ctx, ticker, { withNews: false });
        return `已更新 ${items?.length ?? 0} 個假設${clear?.length ? `，移除 ${clear.length} 個` : ''}。\n\n${modelText(snap)}`;
      }),
  );

  server.registerTool(
    'get_model',
    {
      title: '看模型與預期差',
      description: 'Show the current model: next quarters and fiscal years (revenue, margin, EPS), the gap versus analyst consensus and company guidance, which assumptions need the user\'s review, and valuation scenarios.',
      inputSchema: { ticker: z.string() },
      annotations: { readOnlyHint: true },
    },
    ({ ticker }) => safe(async () => modelText(await snapshot(ctx, ticker, { withNews: false }))),
  );

  server.registerTool(
    'set_valuation',
    {
      title: '設定估值情境',
      description: 'Set Bear/Base/Bull multiples and probabilities chosen BY THE USER (method ev_sales or pe). Returns the implied price per scenario and the probability-weighted price. Show the historical range first (from research_start or get_model) and let the user decide.',
      inputSchema: { ticker: z.string(), method: z.enum(['ev_sales', 'pe']), bear: leg, base: leg, bull: leg },
    },
    ({ ticker, method, bear, base, bull }) =>
      safe(async () => {
        await setScenarios(ctx, ticker, { method, bear, base, bull });
        const snap = await snapshot(ctx, ticker, { withNews: false });
        const sc = snap.scenarios;
        if (!sc) return '已存倍數，但目前缺股價或模型數字，算不出對應股價。';
        useCurrency(snap.fundamentals.profile.currency);
        return loc([`估值基準：${sc.basisLabel}`, ...sc.rows.map((r) => `- ${r.name}：${r.multiple.toFixed(1)} 倍 × 機率 ${pctStr(r.probability, 0)} → 到 ${sc.horizonLabel} 結束時 ${n2(r.impliedPrice)} 美元（相對現價 ${r.upsidePct !== null ? `${r.upsidePct >= 0 ? '+' : ''}${r.upsidePct.toFixed(0)}%` : '尚無資料'}）`), `- 機率加權：${n2(sc.weightedPrice)} 美元；現價 ${n2(sc.currentPrice)} 美元`, ...sc.notes.map((x) => `- ${x}`), '', '給助理：這是使用者自己的情境試算，照數字說明即可，不要加上買賣建議。'].join('\n'));
      }),
  );

  server.registerTool(
    'save_answer',
    {
      title: '存下使用者的回答',
      description: "Save the user's one-sentence answer to the core question (yes/no + reason + number) and what observation would prove it wrong. This sentence becomes the thesis in the report and the ledger.",
      inputSchema: { ticker: z.string(), question_id: z.string(), answer: z.string().describe('一句話：是或否＋原因＋量化數字'), falsifier: z.string().optional().describe('看到什麼就代表答案錯了') },
    },
    ({ ticker, question_id, answer, falsifier }) =>
      safe(async () => {
        await saveAnswer(ctx, ticker, question_id, answer, falsifier);
        return '已存。\n\n給助理：檢查這句話裡的每個形容詞（加速、顯著、放緩）都有數字支持；沒有就請他改寫。接著 generate_report，財報前再用 lock_prediction 把預測寫死。';
      }),
  );

  server.registerTool(
    'generate_report',
    {
      title: '產出報告與 Excel',
      description: 'Write the report (Markdown + single-file HTML with charts) and the condensed income statement Excel into the workspace. kind: deep | preview | review. Returns file locations and the Markdown text.',
      inputSchema: { ticker: z.string(), kind: z.enum(['deep', 'preview', 'review']).optional() },
    },
    ({ ticker, kind }) =>
      safe(async () => {
        const snap = await snapshot(ctx, ticker);
        const files = await generateReport(ctx, snap, kind ?? 'deep');
        const md = files.markdown.length > 14000 ? `${files.markdown.slice(0, 14000)}\n\n（以下省略，完整內容見檔案）` : files.markdown;
        return [`報告（瀏覽器開）：${link(files.htmlPath)}`, `報告（Markdown）：${link(files.markdownPath)}`, `Excel 簡明損益表：${link(files.excelPath)}`, ...files.warnings.map((w) => `注意：${w}`), '', '給助理：把檔案位置告訴使用者，並用三句話唸出「要搞懂什麼」那一段。不要整份貼上，除非他要求。', '', '---', md].join('\n');
      }),
  );

  server.registerTool(
    'lock_prediction',
    {
      title: '財報前把預測寫死',
      description: "Before earnings: freeze the user's prediction for the next quarter (taken from the current model unless revenue/eps are given) together with the market expectation, into the ledger. Cannot be changed after reconciliation. Ask the user for confidence 1-100.",
      inputSchema: {
        ticker: z.string(),
        confidence: z.number().min(1).max(100).optional(),
        thesis: z.string().optional().describe('一句話論述；不給就用核心問題的回答'),
        revenue: z.number().optional().describe('想自己指定營收時才給'),
        revenue_unit: z.string().optional().describe('revenue 的單位：usd_millions（美股預設）或 twd_100m（台股預設，億元）'),
        eps: z.number().optional(),
      },
    },
    ({ ticker, confidence, thesis, revenue, revenue_unit, eps }) =>
      safe(async () => {
        const snap = await snapshot(ctx, ticker, { withNews: false });
        useCurrency(snap.fundamentals.profile.currency);
        const scaled = revenue !== undefined ? (scaleByUnit(revenue, revenue_unit ?? money().inputUnit) ?? revenue) : undefined;
        const { entry, replaced } = await lockFromModel(ctx, snap, { confidence, thesis, revenue: scaled, eps });
        useCurrency(snap.fundamentals.profile.currency);
        return loc(`${replaced ? '已更新' : '已鎖定'} ${entry.ticker} ${entry.period}（${localDay(entry.lockedAt)}）\n- 我的預測：營收 ${usdM(entry.revenue.mine)} 百萬美元、每股盈餘 ${n2(entry.eps.mine)} 美元（${entry.epsBasis === 'adjusted' ? '調整後口徑' : 'GAAP'}）\n- 市場預期：營收 ${usdM(entry.revenue.market)}、每股盈餘 ${n2(entry.eps.market)}（${entry.marketSource}）\n- 信心：${entry.confidence ?? '未填'}\n\n給助理：告訴使用者財報大約在 ${snap.nextEarnings?.date ?? '尚無資料'}；公布後請他回來說「對帳」，你再呼叫 reconcile。`);
      }),
  );

  server.registerTool(
    'reconcile',
    {
      title: '財報後對帳',
      description: 'After earnings: fill in actual numbers for locked predictions, compute errors versus the market, and the stock return on the reaction day, 5 and 20 trading days later. Safe to call repeatedly; pending returns are filled in later.',
      inputSchema: { ticker: z.string().optional().describe('不給就對全部') },
    },
    ({ ticker }) =>
      safe(async () => {
        const { outcomes, summary } = await reconcileAll(ctx, ticker);
        const lines = outcomes.map((o) => {
          const e = o.entry;
          useCurrency(e.currency);
          const err = (p: number | null, act: number | null): string => (p !== null && act ? `${((p / act - 1) * 100).toFixed(1)}%` : '尚無資料');
          return [`### ${e.ticker} ${e.period}：${o.message}`, `- 營收：我 ${usdM(e.revenue.mine)}／市場 ${usdM(e.revenue.market)}／實際 ${e.revenue.actual !== null ? usdM(e.revenue.actual) : '未公布'}（我的誤差 ${err(e.revenue.mine, e.revenue.actual)}，市場 ${err(e.revenue.market, e.revenue.actual)}）`, `- 每股盈餘：我 ${n2(e.eps.mine)}／市場 ${n2(e.eps.market)}／實際 ${e.eps.actual !== null ? n2(e.eps.actual) : '未公布'}（我的誤差 ${err(e.eps.mine, e.eps.actual)}，市場 ${err(e.eps.market, e.eps.actual)}）`, `- 股價（從財報前最後收盤算起）：反應日 ${n2(e.returns?.d1)}%、5 日 ${n2(e.returns?.d5)}%、20 日 ${n2(e.returns?.d20)}%`].join('\n');
        });
        return [...(lines.length ? lines : ['沒有需要對帳的預測。']), '', summary.message, '', '給助理', REVIEW_STEPS].join('\n');
      }),
  );

  server.registerTool(
    'ledger',
    {
      title: '看預期差帳本',
      description: "Show all locked predictions and the user's track record: average error versus the market, how often the user was closer, and whether the direction of the gap matched the surprise and the stock move.",
      inputSchema: { ticker: z.string().optional() },
      annotations: { readOnlyHint: true },
    },
    ({ ticker }) =>
      safe(async () => {
        const { entries, summary } = await ledgerSummary(ctx, ticker);
        const rows = entries.map((e) => (useCurrency(e.currency), [`${e.ticker}（${money().unit}）`, e.period, localDay(e.lockedAt), usdM(e.revenue.mine), usdM(e.revenue.market), e.revenue.actual !== null ? usdM(e.revenue.actual) : '未公布', n2(e.eps.mine), n2(e.eps.market), e.eps.actual !== null ? n2(e.eps.actual) : '未公布', e.returns?.d5 != null ? `${e.returns.d5.toFixed(1)}%` : '']));
        const scores = summary.scores.filter((s) => s.n).map((s) => `- ${s.metric}：我的平均誤差 ${s.myMape?.toFixed(1) ?? '—'}%，市場 ${s.marketMape?.toFixed(1) ?? '—'}%；${s.n} 次裡我比較準 ${s.wins} 次；方向命中 ${s.directionHitRate !== null ? pctStr(s.directionHitRate, 0) : '尚無資料'}`);
        return [entries.length ? table(['代號', '期間', '鎖定日', '營收 我', '營收 市場', '營收 實際', 'EPS 我', 'EPS 市場', 'EPS 實際', '5 日報酬'], rows) : '帳本是空的。', '', summary.message, ...scores, summary.gapToReturnHitRate !== null ? `- 預期差方向和 5 日股價同向的比例：${pctStr(summary.gapToReturnHitRate, 0)}` : ''].join('\n');
      }),
  );

  server.registerTool(
    'check_accuracy',
    {
      title: '這套推估過去有多準',
      description: 'Walk-forward backtest for one company: how far off the baseline next-quarter revenue forecast was in each of the last 12 quarters (using only data known at the time), compared with simpler methods. Use it when the user asks how much to trust the numbers.',
      inputSchema: { ticker: z.string() },
      annotations: { readOnlyHint: true },
    },
    ({ ticker }) =>
      safe(async () => {
        const r = await accuracyReport(ctx, ticker);
        useCurrency(r.currency);
        return [`${r.ticker}（金額單位 ${money().unit}）：用 ${r.quarters} 季歷史，逐季只用當時已知的資料預測下一季營收。`, '', table(['方法', '次數', '誤差中位數', '平均誤差', '誤差 2% 以內的比例'], r.revenue.map((x) => [x.label, String(x.n), `${x.mdape.toFixed(2)}%`, `${x.mape.toFixed(2)}%`, pctStr(x.within2pct, 0)])), '', table(['季別', '實際', '當時的預測（區間）', '誤差'], r.details.map((d) => [d.label, usdM(d.actual), `${usdM(d.predicted)}（${usdM(d.low)}–${usdM(d.high)}）`, `${d.errorPct >= 0 ? '+' : ''}${d.errorPct.toFixed(1)}%`])), '', '給助理：用一句話告訴使用者「這個基準通常差幾 %」。誤差大的公司（景氣循環、新產品週期）更需要他的第一手觀察。有公司財測時，以財測為錨會比這個基準準。'].join('\n');
      }),
  );

  server.registerTool(
    'list_research',
    {
      title: '列出研究過的公司',
      description: 'List companies already researched in this workspace, with the saved core questions and answers, so the user can pick up where they left off.',
      inputSchema: {},
      annotations: { readOnlyHint: true },
    },
    () =>
      safe(async () => {
        const cases = await listCases(ctx.ws);
        if (!cases.length) return '還沒有研究過任何公司。請使用者給一個美股代號，然後呼叫 research_start。';
        const ledgerNow = await loadLedger(ctx.ws);
        const lines = cases.map((c) => {
          const days = daysUntil(c.nextEarnings?.date);
          const locked = ledgerNow.entries.filter((e) => e.ticker === c.ticker && !e.reconciledAt).map((e) => e.period);
          return `- ${c.ticker} ${c.name}（${localDay(c.updatedAt)} 更新）｜下一次財報 ${c.nextEarnings?.date ?? '尚無資料'}${days !== null ? `（${days >= 0 ? `還有 ${days} 天` : `已過 ${-days} 天`}）` : ''}｜${locked.length ? `已鎖定預測 ${locked.join('、')}` : '預測還沒鎖定'}｜${c.questions.length ? c.questions.map((q) => `「${q.question}」→ ${q.answer ?? '尚未回答'}`).join('；') : '還沒有核心問題'}`;
        });
        return `${lines.join('\n')}\n\n給助理：財報已過的公司建議用 research_start 的 review 模式對帳；10 天內要公布的用 preview 模式，並提醒使用者鎖定預測。`;
      }),
  );

  server.registerPrompt(
    'research',
    {
      title: '研究一家公司',
      description: '給代號，照 Domain Alpha 的流程帶我做研究',
      argsSchema: { ticker: z.string().describe('美股代號'), mode: z.string().optional().describe('deep、preview 或 review，預設 deep') },
    },
    ({ ticker, mode }) => ({
      messages: [
        {
          role: 'user',
          content: {
            type: 'text',
            text: `請用 Domain Alpha 研究 ${ticker}（模式：${mode ?? 'deep'}）。先呼叫 research_start，然後照工具回傳的「給助理」一步一步帶我：用白話、一次只問我一題、每題附建議答案；計算都交給工具。`,
          },
        },
      ],
    }),
  );

  return server;
}
