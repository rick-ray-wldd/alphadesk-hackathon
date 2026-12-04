import { buildWorkbook } from './excel.js';
import { buildReport, chartsOf, renderHtml, renderMarkdown, type ReportKind } from './report.js';
import { writeArtifact } from './store.js';
import { ledgerSummary, type Ctx, type Snapshot } from './workflow.js';

export interface ReportFiles {
  kind: ReportKind;
  markdown: string;
  markdownPath: string;
  htmlPath: string;
  excelPath: string | null;
  chartPaths: string[];
  warnings: string[];
}

/** 產出報告檔：Markdown、單一檔案的 HTML、各張 SVG 圖、Excel 簡明損益表。全部寫在工作區的公司資料夾。 */
export async function generateReport(ctx: Ctx, snap: Snapshot, kind: ReportKind = 'deep'): Promise<ReportFiles> {
  const t = snap.caseFile.ticker;
  const ledger = await ledgerSummary(ctx, t);
  const doc = buildReport(snap, kind, ledger);
  const stamp = snap.model.asOf;
  const base = `${t}_${kind}_${stamp}`;
  const warnings: string[] = [];
  const markdown = renderMarkdown(doc, `${t}_`);
  const markdownPath = await writeArtifact(ctx.ws, t, `${base}.md`, markdown);
  const htmlPath = await writeArtifact(ctx.ws, t, `${base}.html`, renderHtml(doc));
  const chartPaths: string[] = [];
  for (const c of chartsOf(doc)) chartPaths.push(await writeArtifact(ctx.ws, t, `${t}_${c.file}.svg`, c.svg));
  let excelPath: string | null = null;
  try {
    excelPath = await writeArtifact(ctx.ws, t, `${t}_簡明損益表.xlsx`, await buildWorkbook(snap));
  } catch (err) {
    warnings.push(`Excel 沒有產出：${err instanceof Error ? err.message : String(err)}`);
  }
  return { kind, markdown, markdownPath, htmlPath, excelPath, chartPaths, warnings };
}
