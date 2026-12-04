/**
 * 不需要 Agent 的例行更新：把工作區裡研究過的公司全部重跑一次。
 * 每家公司自動判斷該做什麼：財報已公布就對帳（review）、財報前 10 天內出預覽（preview）、其餘更新深度報告（deep）。
 * 適合用 cron 或 launchd 每天跑一次。
 */
import path from 'node:path';
import { today } from './http.js';
import { fmtMoney, loc, money, useCurrency } from './money.js';
import { generateReport } from './output.js';
import type { ReportKind } from './report.js';
import { listCases, loadCase, loadLedger, saveCase, writeArtifact, type CaseFile } from './store.js';
import { reconcileAll, snapshot, type Ctx } from './workflow.js';

export interface AutoRow {
  ticker: string;
  name: string;
  ok: boolean;
  kind?: ReportKind;
  message: string;
  htmlPath?: string;
  nextEarnings?: string;
  daysToEarnings?: number | null;
  locked?: boolean;
}

export function daysUntil(date: string | undefined, from = today()): number | null {
  if (!date) return null;
  const ms = Date.parse(date) - Date.parse(from);
  return Number.isFinite(ms) ? Math.round(ms / 86_400_000) : null;
}

function describeChange(c: CaseFile, period: string, revenue: number, eps: number | null, consensusEps: number | null): string {
  const prev = c.lastRun;
  if (!prev) return '第一次更新';
  if (prev.period !== period) return `下一季從 ${prev.period} 換成 ${period}`;
  const parts: string[] = [];
  const pct = (a: number, b: number): string => `${a >= b ? '+' : ''}${((a / b - 1) * 100).toFixed(1)}%`;
  if (prev.revenue && Math.abs(revenue / prev.revenue - 1) > 0.002) parts.push(`營收 ${pct(revenue, prev.revenue)}`);
  if (eps !== null && prev.eps && Math.abs(eps / prev.eps - 1) > 0.002) parts.push(`每股盈餘 ${pct(eps, prev.eps)}`);
  if (consensusEps !== null && prev.consensusEps && Math.abs(consensusEps / prev.consensusEps - 1) > 0.002) parts.push(`共識每股盈餘 ${pct(consensusEps, prev.consensusEps)}`);
  return parts.length ? `和 ${prev.at} 相比：${parts.join('、')}` : `和 ${prev.at} 相比沒有變化`;
}

export async function autoRun(ctx: Ctx, only?: string[]): Promise<{ rows: AutoRow[]; digestPath: string }> {
  const cases = (await listCases(ctx.ws)).filter((c) => !only?.length || only.includes(c.ticker));
  const rows: AutoRow[] = [];
  const ledger = await loadLedger(ctx.ws);
  for (const c of cases) {
    try {
      const rec = await reconcileAll(ctx, c.ticker);
      const justReported = rec.outcomes.some((o) => o.status !== 'not_reported');
      const snap = await snapshot(ctx, c.ticker);
      const next = snap.model.forecast[0];
      const days = daysUntil(snap.nextEarnings?.date);
      const kind: ReportKind = justReported ? 'review' : days !== null && days >= 0 && days <= 10 ? 'preview' : 'deep';
      const files = await generateReport(ctx, snap, kind);
      useCurrency(snap.fundamentals.profile.currency);
      const eps = next ? (next.adjEps?.value ?? next.eps.value) : null;
      const change = next ? describeChange(snap.caseFile, next.label, next.revenue.value, eps, next.consensusEps?.value ?? null) : '沒有預估';
      const locked = next ? ledger.entries.some((e) => e.ticker === c.ticker && e.period === next.label) : false;
      const fresh = await loadCase(ctx.ws, c.ticker);
      if (fresh && next) {
        fresh.lastRun = { at: today(), period: next.label, revenue: next.revenue.value, eps, consensusEps: next.consensusEps?.value ?? null };
        await saveCase(ctx.ws, fresh);
      }
      const kindName = { deep: '更新', preview: '財報前預覽', review: '財報後對帳' }[kind];
      rows.push({
        ticker: c.ticker,
        name: snap.fundamentals.profile.name,
        ok: true,
        kind,
        message: loc(
          next
            ? `${kindName}｜${next.label} 營收 ${fmtMoney(next.revenue.value)} ${money().unit}、每股盈餘 ${eps?.toFixed(2) ?? '尚無資料'}（共識 ${next.consensusEps?.value.toFixed(2) ?? '尚無資料'}）｜${change}${next.hasUserView ? `｜你的看法讓每股盈餘偏離 ${next.userDelta.epsPct?.toFixed(1) ?? '—'}%` : '｜還沒放進你的看法'}`
            : `${kindName}｜沒有預估`,
        ),
        htmlPath: files.htmlPath,
        nextEarnings: snap.nextEarnings?.date,
        daysToEarnings: days,
        locked,
      });
    } catch (err) {
      rows.push({ ticker: c.ticker, name: c.name, ok: false, message: `沒有成功：${err instanceof Error ? err.message : String(err)}` });
    }
  }
  const due = rows.filter((r) => r.ok && r.daysToEarnings !== null && r.daysToEarnings !== undefined && r.daysToEarnings >= 0 && r.daysToEarnings <= 10);
  const lines = [
    `# 研究摘要 ${today()}`,
    '',
    '## 要搞懂什麼',
    '',
    `**共更新 ${rows.filter((r) => r.ok).length} 家公司${rows.some((r) => !r.ok) ? `，${rows.filter((r) => !r.ok).length} 家沒有成功` : ''}；${due.length ? `${due.length} 家在 10 天內公布財報` : '10 天內沒有公司公布財報'}。**`,
    '',
    ...rows.map(
      (r) =>
        `- ${r.ticker} ${r.name}：${r.message}${r.ok ? `｜下一次財報 ${r.nextEarnings ?? '尚無資料'}${r.daysToEarnings !== null && r.daysToEarnings !== undefined ? `（${r.daysToEarnings >= 0 ? `還有 ${r.daysToEarnings} 天` : `已過 ${-r.daysToEarnings} 天`}）` : ''}｜預測${r.locked ? '已鎖定' : '還沒鎖定'}${r.htmlPath ? `｜[報告](${encodeURI(path.relative(ctx.ws.root, r.htmlPath))})` : ''}` : ''}`,
    ),
    '',
    ...(due.filter((r) => !r.locked).length ? ['## 哪幾家該在財報前寫下預測？', '', `**${due.filter((r) => !r.locked).map((r) => r.ticker).join('、')} 快公布財報了，預測還沒鎖定。**`, '', '- 用 `domain-alpha lock <代號> --confidence <1–100>` 寫進帳本；財報公布後這筆不能再改。', ''] : []),
  ];
  const digestPath = path.join(ctx.ws.root, `研究摘要_${today()}.md`);
  await writeArtifact(ctx.ws, '.', `研究摘要_${today()}.md`, lines.join('\n'));
  return { rows, digestPath };
}

/** 不連網，只看工作區裡存的資料：研究過哪些公司、下一次財報、預測有沒有鎖定 */
export async function status(ctx: Ctx): Promise<string[]> {
  const cases = await listCases(ctx.ws);
  const ledger = await loadLedger(ctx.ws);
  if (!cases.length) return ['還沒有研究過任何公司。先執行：domain-alpha run <代號>'];
  return cases.map((c) => {
    const days = daysUntil(c.nextEarnings?.date);
    const open = ledger.entries.filter((e) => e.ticker === c.ticker && !e.reconciledAt).map((e) => e.period);
    const answered = c.questions.filter((q) => q.answer).length;
    return `${c.ticker} ${c.name}｜下一次財報 ${c.nextEarnings?.date ?? '尚無資料'}${days !== null ? `（${days >= 0 ? `還有 ${days} 天` : `已過 ${-days} 天`}）` : ''}｜核心問題 ${c.questions.length} 個、已回答 ${answered} 個｜${open.length ? `已鎖定預測：${open.join('、')}` : '沒有待對帳的預測'}｜${c.lastRun ? `上次更新 ${c.lastRun.at}` : '尚未例行更新'}`;
  });
}
