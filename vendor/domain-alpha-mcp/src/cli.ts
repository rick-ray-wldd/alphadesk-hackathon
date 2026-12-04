#!/usr/bin/env node
/**
 * 不需要 Agent 的命令列：把研究流程裡能用程式做的部分一次跑完。
 *   domain-alpha run NVDA            備料 + 模型 + 估值 + 報告（Markdown、HTML、Excel）
 *   domain-alpha run NVDA preview    財報前預覽
 *   domain-alpha run NVDA review     財報後對帳
 */
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { autoRun, status } from './core/auto.js';
import { localDay } from './core/http.js';
import { loc, money, useCurrency } from './core/money.js';
import { generateReport } from './core/output.js';
import type { ReportKind } from './core/report.js';
import {
  accuracyReport,
  createContext,
  ledgerSummary,
  lockFromModel,
  pctStr,
  reconcileAll,
  recordEvidence,
  setAssumptions,
  setSegments,
  snapshot,
  usdM,
  type EvidenceInput,
} from './core/workflow.js';

const HELP = `domain-alpha：把個股研究流程裡能用程式做的部分自動跑完

用法
  domain-alpha run <代號> [deep|preview|review]   備料、建模型、估值、產出報告與 Excel
  domain-alpha accuracy <代號>                    這套推估在這家公司過去有多準
  domain-alpha lock <代號> [--confidence 70] [--thesis "一句話"] [--revenue 百萬美元或億元] [--eps 每股盈餘]
                                                  財報前把預測寫進帳本
  domain-alpha reconcile [代號]                   財報後對帳（填實際值、算 1/5/20 日報酬）
  domain-alpha ledger [代號]                      看帳本與準度統計
  domain-alpha evidence <代號> --file 檔案.json    記錄財測、共識等數字（含來源與日期）
  domain-alpha segments <代號> --file 檔案.json    記錄分業務營收
  domain-alpha assume <代號> <假設> <期間> <值> [下緣 上緣] [--unit usd_millions|pct] [--basis "依據"]
  domain-alpha auto [代號 ...]                     例行更新：所有研究過的公司重跑一次，自動判斷要出預覽或對帳，並寫一份摘要
  domain-alpha status                             不連網，列出研究過的公司、下一次財報日、預測有沒有鎖定
  domain-alpha connect                            印出接到 Claude Desktop、Claude Code、ChatGPT 的設定

共用選項
  --home <資料夾>   工作區位置（預設 ~/DomainAlpha，或環境變數 DOMAIN_ALPHA_HOME）

環境變數（都是選配）
  SEC_USER_AGENT          你自己的識別字串（SEC 要求自動化工具表明身分），例："Your Name you@example.com"
  ALPHAVANTAGE_API_KEY    有的話會多抓營收共識
`;

function parseArgs(argv: string[]): { pos: string[]; flags: Record<string, string> } {
  const pos: string[] = [];
  const flags: Record<string, string> = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith('--')) {
        flags[a.slice(2)] = next;
        i++;
      } else flags[a.slice(2)] = 'true';
    } else pos.push(a);
  }
  return { pos, flags };
}

/** 依目前的幣別把「百萬美元」換成正確的單位再印出 */
const say = (text = ''): void => console.log(loc(text));

async function readJsonFile(file: string | undefined): Promise<unknown> {
  if (!file) throw new Error('請用 --file 指定 JSON 檔。');
  return JSON.parse(await readFile(file, 'utf8')) as unknown;
}

async function main(): Promise<void> {
  const { pos, flags } = parseArgs(process.argv.slice(2));
  const cmd = pos[0];
  if (!cmd || cmd === 'help' || flags.help) {
    say(HELP);
    return;
  }
  if (cmd === 'connect') {
    const here = fileURLToPath(new URL('./mcp/stdio.js', import.meta.url));
    const built = !import.meta.url.endsWith('.ts');
    const stdio = built ? here : here.replace(/\/src\/mcp\/stdio\.js$/, '/dist/mcp/stdio.js');
    if (!built) say('提醒：你現在是用原始碼執行。請先跑 npm run build，下面的路徑才會存在。\n');
    say('一、Claude Desktop：設定 → 開發者 → 編輯設定檔，在 mcpServers 裡加入：\n');
    say(JSON.stringify({ mcpServers: { 'domain-alpha': { command: 'node', args: [stdio] } } }, null, 2));
    say('\n存檔後重開 Claude Desktop，對它說「幫我研究 NVDA」或「幫我研究 2330」。\n');
    say('二、Claude Code：\n');
    say(`claude mcp add domain-alpha -- node "${stdio}"\n`);
    say('三、ChatGPT 或 claude.ai（要網址）：先啟動 HTTP 模式');
    say(`node "${stdio.replace(/stdio\.js$/, 'http.js')}"`);
    say('本機網址是 http://localhost:3333/mcp；要給別人用，請部署到有網址的主機並設定 PUBLIC_URL 與 DOMAIN_ALPHA_KEYS（見 README）。');
    return;
  }
  const ctx = createContext({ home: flags.home });
  if (cmd === 'auto') {
    const { rows, digestPath } = await autoRun(ctx, pos.slice(1).map((t) => t.toUpperCase()));
    if (!rows.length) say('還沒有研究過任何公司。先執行：domain-alpha run <代號>');
    for (const r of rows) console.log(`${r.ticker} ${r.name}：${r.message}`);
    if (rows.length) console.log(`\n摘要：${digestPath}`);
    return;
  }
  if (cmd === 'status') {
    for (const line of await status(ctx)) console.log(line);
    return;
  }
  const ticker = pos[1];
  const need = (): string => {
    if (!ticker) throw new Error('請給公司代號，例如：domain-alpha run NVDA');
    return ticker;
  };

  if (cmd === 'run') {
    const kind = (pos[2] ?? 'deep') as ReportKind;
    if (!['deep', 'preview', 'review'].includes(kind)) throw new Error('報告種類只能是 deep、preview、review。');
    if (kind === 'review') await reconcileAll(ctx, need());
    const snap = await snapshot(ctx, need());
    const files = await generateReport(ctx, snap, kind);
    useCurrency(snap.fundamentals.profile.currency);
    const next = snap.model.forecast[0];
    say(`${snap.fundamentals.profile.name}（${snap.caseFile.ticker}）`);
    if (next) {
      const src = { user: '你的看法', monthly: '已公布的月營收', consensus: '賣方共識', guidance: '公司財測加慣例', trend: snap.model.limitedHistory ? '沿用上一季（歷史不足）' : '趨勢推估' }[next.revenueSource];
      say(`下一季 ${next.label}：營收 ${usdM(next.revenue.value)} 百萬美元（${usdM(next.revenue.low)}–${usdM(next.revenue.high)}），年增 ${pctStr(next.yoy)}，來源：${src}${snap.model.limitedHistory ? '' : `；趨勢推估 ${usdM(next.trendRevenue.value)}`}`);
      say(
        next.adjEps
          ? `  可比 EPS ${next.adjEps.value.toFixed(2)}；共識 ${next.consensusEps ? next.consensusEps.value.toFixed(2) : '尚無資料'}${next.anchorEps?.typicalBeatPct != null ? `（慣例超出 ${next.anchorEps.typicalBeatPct.toFixed(1)}%）` : ''}；趨勢推估 ${next.trendAdjEps !== null ? next.trendAdjEps.toFixed(2) : '尚無資料'}`
          : `  每股盈餘（GAAP）${next.eps.value.toFixed(2)}（區間 ${next.eps.low.toFixed(2)}–${next.eps.high.toFixed(2)}）；共識 ${next.consensusEps ? next.consensusEps.value.toFixed(2) : '尚無資料'}；營業利益率 ${pctStr(next.opMargin.value)}`,
      );
      say(next.hasUserView ? `  你的看法造成的偏離：營收 ${next.userDelta.revenuePct.toFixed(1)}%、EPS ${next.userDelta.epsPct?.toFixed(1) ?? '—'}%` : `  還沒有放進你的看法：營收來自${src}，營業利益率來自${next.marginSource === 'implied' ? '市場隱含值' : '趨勢'}`);
    }
    if (snap.model.accuracy.revenueMdape !== null) say(`趨勢推估過去 ${snap.model.accuracy.revenueSample} 季的營收誤差中位數：${snap.model.accuracy.revenueMdape.toFixed(1)}%`);
    say('\n可以從這些問題開始想：');
    for (const s of snap.seeds) say(`- ${s.topic}：${s.question}`);
    if (snap.dataGaps.length) {
      say('\n還查不到的數字：');
      for (const g of snap.dataGaps) say(`- ${g}`);
    }
    say(`\n報告（瀏覽器開）：${files.htmlPath}`);
    say(`報告（Markdown）：${files.markdownPath}`);
    if (files.excelPath) say(`Excel：${files.excelPath}`);
    for (const w of files.warnings) say(`注意：${w}`);
    return;
  }

  if (cmd === 'accuracy') {
    const r = await accuracyReport(ctx, need());
    useCurrency(r.currency);
    say(`${r.ticker}：用 ${r.quarters} 季歷史回測下一季營收`);
    for (const x of r.revenue) say(`${x.label.padEnd(30)} 次數 ${String(x.n).padEnd(3)} 中位誤差 ${x.mdape.toFixed(2)}%  平均 ${x.mape.toFixed(2)}%`);
    say('\n逐季（本工具預設做法）：');
    for (const d of r.details) say(`${d.label} 實際 ${usdM(d.actual)}  預測 ${usdM(d.predicted)}（${usdM(d.low)}–${usdM(d.high)}）  誤差 ${d.errorPct >= 0 ? '+' : ''}${d.errorPct.toFixed(1)}%`);
    return;
  }

  if (cmd === 'lock') {
    const snap = await snapshot(ctx, need(), { withNews: false });
    const { entry, replaced } = await lockFromModel(ctx, snap, {
      confidence: flags.confidence ? Number(flags.confidence) : undefined,
      thesis: flags.thesis,
      revenue: flags.revenue ? Number(flags.revenue) * (snap.fundamentals.profile.currency === 'TWD' ? 1e8 : 1e6) : undefined,
      eps: flags.eps ? Number(flags.eps) : undefined,
    });
    useCurrency(snap.fundamentals.profile.currency);
    say(`${replaced ? '已更新' : '已鎖定'} ${entry.ticker} ${entry.period}：營收 ${usdM(entry.revenue.mine)} 百萬美元、EPS ${entry.eps.mine?.toFixed(2) ?? '尚無資料'}（${entry.epsBasis === 'adjusted' ? '調整後' : 'GAAP'}）；市場預期 EPS ${entry.eps.market?.toFixed(2) ?? '尚無資料'}`);
    return;
  }

  if (cmd === 'reconcile') {
    const { outcomes, summary } = await reconcileAll(ctx, ticker);
    if (!outcomes.length) say('沒有需要對帳的預測。');
    for (const o of outcomes) say(`${o.entry.ticker} ${o.entry.period}：${o.message}`);
    say(summary.message);
    return;
  }

  if (cmd === 'ledger') {
    const { entries, summary } = await ledgerSummary(ctx, ticker);
    for (const e of entries) {
      useCurrency(e.currency);
      say(`${e.ticker} ${e.period} 鎖定 ${localDay(e.lockedAt)}｜營收 我 ${usdM(e.revenue.mine)}／市場 ${usdM(e.revenue.market)}／實際 ${e.revenue.actual !== null ? usdM(e.revenue.actual) : '未公布'}｜EPS 我 ${e.eps.mine?.toFixed(2) ?? '—'}／市場 ${e.eps.market?.toFixed(2) ?? '—'}／實際 ${e.eps.actual?.toFixed(2) ?? '未公布'}`);
    }
    say(summary.message);
    for (const sc of summary.scores) {
      if (sc.n) say(`${sc.metric}：我的平均誤差 ${sc.myMape?.toFixed(1)}%，市場 ${sc.marketMape?.toFixed(1) ?? '—'}%，${sc.n} 次裡我比較準 ${sc.wins} 次`);
    }
    return;
  }

  if (cmd === 'evidence') {
    const data = await readJsonFile(flags.file);
    if (!Array.isArray(data)) throw new Error('evidence 檔要是陣列，格式見 docs/輸入格式.md。');
    await snapshot(ctx, need(), { withNews: false });
    const added = await recordEvidence(ctx, need(), data as EvidenceInput[]);
    say(`已記錄 ${added.length} 筆。`);
    return;
  }

  if (cmd === 'segments') {
    const data = (await readJsonFile(flags.file)) as Parameters<typeof setSegments>[2];
    await snapshot(ctx, need(), { withNews: false });
    await setSegments(ctx, need(), data);
    say(`已記錄 ${data.names.length} 個業務的營收。`);
    return;
  }

  if (cmd === 'assume') {
    const [key, period, value, low, high] = pos.slice(2);
    if (!key || !period || value === undefined) throw new Error('用法：domain-alpha assume <代號> <假設> <期間> <值> [下緣 上緣]');
    await snapshot(ctx, need(), { withNews: false });
    await setAssumptions(ctx, need(), [
      { key, period, value: Number(value), low: low !== undefined ? Number(low) : undefined, high: high !== undefined ? Number(high) : undefined, unit: flags.unit, basis: flags.basis ?? '命令列手動設定' },
    ]);
    say(`已設定 ${key}（${period}）＝ ${value}。重新執行 run 就會用新的假設。`);
    return;
  }

  say(HELP);
  process.exitCode = 1;
}

main().catch((err: unknown) => {
  console.error(`出錯了：${err instanceof Error ? err.message : String(err)}`);
  process.exitCode = 1;
});
