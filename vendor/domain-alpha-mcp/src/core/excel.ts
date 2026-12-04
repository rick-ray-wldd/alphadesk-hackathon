/**
 * 簡明損益表 Excel：同一格並排「我的預估、賣方共識、公司財測、財報實際」，財報出來直接看誰錯、錯在哪一格。
 * 藍字＝手填的數字，黑字＝公式；亮黃底＝你可以改的假設。三個分頁：簡明損益表、營收模型、說明。
 */
import ExcelJS from 'exceljs';
import type { ForecastQuarter, YearSummary } from './model.js';
import { loc, money, useCurrency } from './money.js';
import { shiftQuarter } from './sec.js';
import type { QuarterRow } from './types.js';
import type { Snapshot } from './workflow.js';

const DARK_BLUE = 'FF1F3A5F';
const RED = 'FFC00000';
const LIGHT_ORANGE = 'FFFCE4D6';
const LIGHT_YELLOW = 'FFFFF2CC';
const BRIGHT_YELLOW = 'FFFFFF00';
const INPUT_BLUE = 'FF0000FF';
const GREY = 'FF7F7F7F';

type ColKind = 'actual' | 'mine' | 'consensus' | 'guidance' | 'reported' | 'gap';

interface Col {
  n: number;
  period: string;
  kind: ColKind;
  isYear: boolean;
  q?: QuarterRow;
  fq?: ForecastQuarter;
  year?: YearSummary;
}

function letter(n: number): string {
  let s = '';
  let x = n;
  while (x > 0) {
    const r = (x - 1) % 26;
    s = String.fromCharCode(65 + r) + s;
    x = Math.floor((x - 1) / 26);
  }
  return s;
}

const fill = (argb: string): ExcelJS.Fill => ({ type: 'pattern', pattern: 'solid', fgColor: { argb } });
const M = 1e6;

export async function buildWorkbook(s: Snapshot): Promise<Uint8Array> {
  const wb = new ExcelJS.Workbook();
  wb.creator = 'domain-alpha-mcp';
  wb.calcProperties.fullCalcOnLoad = true;
  const ws = wb.addWorksheet('簡明損益表', { views: [{ state: 'frozen', xSplit: 1, ySplit: 3 }] });
  ws.pageSetup = { orientation: 'landscape', fitToPage: true, fitToWidth: 1, fitToHeight: 0 };

  useCurrency(s.fundamentals.profile.currency);
  const D = money().div;
  const isTw = s.fundamentals.profile.market === 'TW';
  const m = s.model;
  const hist = m.history.slice(-8);
  const surprise = (ym: string): number | null => s.consensus?.surprises.find((x) => x.ym === ym)?.actual ?? null;
  const seg = s.caseFile.segments;
  const segNames = seg && m.forecast.every((f) => Object.keys(f.segments).length === seg.names.length) ? seg.names : [];

  // ── 欄 ──
  const cols: Col[] = [];
  let n = 2;
  for (const q of hist) cols.push({ n: n++, period: q.label, kind: 'actual', isYear: false, q });
  for (const fq of m.forecast) {
    for (const kind of ['mine', 'consensus', 'guidance', 'reported'] as const) cols.push({ n: n++, period: fq.label, kind, isYear: false, fq });
  }
  cols.push({ n: n++, period: '', kind: 'gap', isYear: false });
  const own = new Map<string, number>();
  for (const c of cols) if (c.kind === 'actual' || c.kind === 'mine') own.set(c.period, c.n);
  const yearCols: Col[] = [];
  for (const y of m.years) {
    const labels = [1, 2, 3, 4].map((fq) => `${fq}Q${String(y.fy).slice(-2)}`);
    if (!labels.every((l) => own.has(l))) continue;
    if (y.actualQuarters === 4) yearCols.push({ n: n++, period: y.label, kind: 'actual', isYear: true, year: y });
    else for (const kind of ['mine', 'consensus', 'guidance', 'reported'] as const) yearCols.push({ n: n++, period: y.label, kind, isYear: true, year: y });
  }
  cols.push(...yearCols);
  const lastCol = n - 1;

  // ── 列 ──
  let r = 4;
  const R = {
    hdrRev: r++,
    seg: segNames.map(() => r++),
    total: r++,
    yoy: r++,
    qoq: r++,
    hdrProfit: r++,
    oi: r++,
    margin: r++,
    bl: r++,
    ni: r++,
    sh: r++,
    eps: r++,
    br: r++,
    adj: r++,
    adjYoy: r++,
    hdrRef: r++,
    py: r++,
    pyAdj: r++,
    pq: r++,
  };
  const lastRow = r - 1;
  const labels: [number, string][] = [
    [R.hdrRev, '營收'],
    ...segNames.map((name, i): [number, string] => [R.seg[i], name]),
    [R.total, '總營收'],
    [R.yoy, '年增率'],
    [R.qoq, '季增率'],
    [R.hdrProfit, '獲利（GAAP；調整後 EPS 為推算）'],
    [R.oi, '營業利益'],
    [R.margin, '營業利益率'],
    [R.bl, '減：營業利益以下淨額（利息、稅、其他）'],
    [R.ni, '淨利'],
    [R.sh, '稀釋股數（百萬股）'],
    [R.eps, 'EPS（GAAP）'],
    [R.br, '調整差額（每股）'],
    [R.adj, '調整後 EPS（可與共識比較）'],
    [R.adjYoy, '調整後 EPS 年增率'],
    [R.hdrRef, '參考'],
    [R.py, '去年同期總營收'],
    [R.pyAdj, '去年同期調整後 EPS'],
    [R.pq, '上一季總營收'],
  ];

  ws.mergeCells(1, 1, 1, lastCol);
  const title = ws.getCell(1, 1);
  title.value = `${s.fundamentals.profile.name}（${m.ticker}）簡明損益表｜單位：百萬美元，EPS 為美元｜A＝實際、E＝預估｜產出 ${m.asOf}`;
  title.fill = fill(DARK_BLUE);
  title.font = { bold: true, color: { argb: 'FFFFFFFF' }, size: 12 };
  ws.getRow(1).height = 22;
  ws.getColumn(1).width = 38;
  for (const [row, text] of labels) ws.getCell(row, 1).value = text;

  const a = (c: number, row: number): string => `${letter(c)}${row}`;
  const KIND_NAME: Record<ColKind, string> = { actual: '實際', mine: '我的預估', consensus: '賣方共識', guidance: '公司財測', reported: '財報實際', gap: '' };

  const setInput = (c: number, row: number, v: number | null, fmt: string, note?: string, editable = false): void => {
    const cell = ws.getCell(row, c);
    if (v !== null && Number.isFinite(v)) cell.value = v;
    cell.numFmt = fmt;
    cell.font = { color: { argb: INPUT_BLUE } };
    if (editable) cell.fill = fill(BRIGHT_YELLOW);
    if (note) cell.note = note;
  };
  const setFormula = (c: number, row: number, formula: string, result: number | null, fmt: string): void => {
    const cell = ws.getCell(row, c);
    cell.value = result !== null && Number.isFinite(result) ? { formula, result } : { formula };
    cell.numFmt = fmt;
  };
  const ratioF = (num: string, den: string, minusOne: boolean): string =>
    `IF(OR(COUNT(${num})=0,COUNT(${den})=0),"",IFERROR(${num}/${den}${minusOne ? '-1' : ''},""))`;
  const MONEY = '#,##0';
  const PCT = '0.0%';
  const EPS = '0.00';

  const allRev = new Map<string, number>();
  for (const q of m.history) if (q.revenue !== null) allRev.set(q.label, q.revenue);
  for (const f of m.forecast) allRev.set(f.label, f.revenue.value);
  const adjOf = new Map<string, number>();
  for (const q of m.history) {
    const v = surprise(q.ym);
    if (v !== null) adjOf.set(q.label, v);
  }
  for (const f of m.forecast) if (f.adjEps) adjOf.set(f.label, f.adjEps.value);

  for (const c of cols) {
    ws.getColumn(c.n).width = c.kind === 'gap' ? 2 : 13;
    if (c.kind === 'gap') continue;
    const head = ws.getCell(3, c.n);
    head.value = KIND_NAME[c.kind];
    head.fill = fill(RED);
    head.font = { bold: true, color: { argb: 'FFFFFFFF' } };
    head.alignment = { horizontal: 'center' };
    const per = ws.getCell(2, c.n);
    per.font = { bold: true };
    per.alignment = { horizontal: 'center' };
    if (c.kind === 'actual') per.value = c.q?.provisional ? `${c.period} (暫估)` : `${c.period} (A)`;
    else if (c.kind === 'mine') {
      ws.mergeCells(2, c.n, 2, c.n + 3);
      per.value = `${c.period} (E)`;
    }

    const total = a(c.n, R.total);
    const prevLabel = !c.isYear && (c.q || c.fq) ? shiftQuarter(c.q ?? c.fq ?? { fy: 0, fq: 1 }, -1).label : '';
    const pyLabel = !c.isYear && (c.q || c.fq) ? shiftQuarter(c.q ?? c.fq ?? { fy: 0, fq: 1 }, -4).label : '';

    // 參考列：能接到表內就用公式，接不到就填數字
    if (!c.isYear && c.kind !== 'consensus' && c.kind !== 'guidance') {
      const pyCol = own.get(pyLabel);
      if (pyCol) setFormula(c.n, R.py, a(pyCol, R.total), (allRev.get(pyLabel) ?? NaN) / D, MONEY);
      else setInput(c.n, R.py, allRev.has(pyLabel) ? (allRev.get(pyLabel) ?? 0) / D : null, MONEY, allRev.has(pyLabel) ? 'SEC EDGAR 結構化財報' : undefined);
      if (pyCol) setFormula(c.n, R.pyAdj, a(pyCol, R.adj), adjOf.get(pyLabel) ?? null, EPS);
      else setInput(c.n, R.pyAdj, adjOf.get(pyLabel) ?? null, EPS);
      const pqCol = own.get(prevLabel);
      if (pqCol) setFormula(c.n, R.pq, a(pqCol, R.total), (allRev.get(prevLabel) ?? NaN) / D, MONEY);
      else setInput(c.n, R.pq, allRev.has(prevLabel) ? (allRev.get(prevLabel) ?? 0) / D : null, MONEY);
      const curRev = c.kind === 'reported' ? null : (allRev.get(c.period) ?? null);
      const curAdj = c.kind === 'reported' ? null : (adjOf.get(c.period) ?? null);
      const growth = (cur: number | null, base: number | undefined): number | null => (cur !== null && base ? cur / base - 1 : null);
      setFormula(c.n, R.yoy, ratioF(total, a(c.n, R.py), true), growth(curRev, allRev.get(pyLabel)), PCT);
      setFormula(c.n, R.qoq, ratioF(total, a(c.n, R.pq), true), growth(curRev, allRev.get(prevLabel)), PCT);
      setFormula(c.n, R.adjYoy, ratioF(a(c.n, R.adj), a(c.n, R.pyAdj), true), growth(curAdj, adjOf.get(pyLabel)), PCT);
    }

    if (c.isYear && c.year) {
      const y = c.year;
      const qCols = [1, 2, 3, 4].map((fq) => own.get(`${fq}Q${String(y.fy).slice(-2)}`) ?? 0);
      const list = (row: number): string => qCols.map((qc) => a(qc, row)).join(',');
      if (c.kind === 'actual' || c.kind === 'mine') {
        segNames.forEach((_, i) => setFormula(c.n, R.seg[i], `SUM(${list(R.seg[i])})`, null, MONEY));
        setFormula(c.n, R.total, `SUM(${list(R.total)})`, y.revenue / D, MONEY);
        setFormula(c.n, R.oi, `SUM(${list(R.oi)})`, y.opIncome / D, MONEY);
        setFormula(c.n, R.margin, ratioF(a(c.n, R.oi), total, false), y.opIncome / y.revenue, PCT);
        setFormula(c.n, R.bl, `SUM(${list(R.bl)})`, (y.opIncome - y.netIncome) / D, MONEY);
        setFormula(c.n, R.ni, `${a(c.n, R.oi)}-${a(c.n, R.bl)}`, y.netIncome / D, MONEY);
        setFormula(c.n, R.sh, `AVERAGE(${list(R.sh)})`, null, '#,##0.0');
        setFormula(c.n, R.eps, `SUM(${list(R.eps)})`, y.eps, EPS);
        setFormula(c.n, R.adj, `IF(COUNT(${list(R.adj)})<4,"",SUM(${list(R.adj)}))`, y.adjEps, EPS);
      } else if (c.kind === 'consensus') {
        setInput(c.n, R.total, y.consensusRevenue !== null ? y.consensusRevenue / D : null, MONEY, y.consensusRevenue !== null ? `賣方共識（${s.consensus?.source ?? ''} ${s.consensus?.fetchedAt ?? ''}）` : '尚無資料');
        setInput(c.n, R.adj, y.consensusEps, EPS, y.consensusEps !== null ? `賣方共識（${s.consensus?.source ?? ''} ${s.consensus?.fetchedAt ?? ''}）` : '尚無資料');
      }
      continue;
    }

    if (c.kind === 'actual' && c.q) {
      const q = c.q;
      const note = q.provisional
        ? `財報已在 ${q.filed} 公布，但結構化資料還沒更新：這一格是暫估值，請改成新聞稿上的實際數字`
        : `SEC EDGAR 結構化財報，${q.filed} 公布${q.derived ? '；第四季為推算：全年 − 前三季' : ''}`;
      segNames.forEach((name, i) => {
        const v = seg?.values[name]?.[q.label];
        setInput(c.n, R.seg[i], v !== undefined ? v / D : null, MONEY, v !== undefined ? `${seg?.source ?? ''}（${seg?.date ?? ''}）` : '尚無資料');
      });
      setInput(c.n, R.total, q.revenue !== null ? q.revenue / D : null, MONEY, note);
      const oi = q.opIncome ?? q.netIncome;
      setInput(c.n, R.oi, oi !== null ? oi / D : null, MONEY, q.opIncome === null ? '沒有營業利益，暫用淨利' : note);
      setFormula(c.n, R.margin, ratioF(a(c.n, R.oi), total, false), oi !== null && q.revenue ? oi / q.revenue : null, PCT);
      setInput(c.n, R.bl, oi !== null && q.netIncome !== null ? (oi - q.netIncome) / D : null, MONEY, '推算：營業利益 − 淨利');
      setFormula(c.n, R.ni, `IF(COUNT(${a(c.n, R.oi)})=0,"",${a(c.n, R.oi)}-N(${a(c.n, R.bl)}))`, q.netIncome !== null ? q.netIncome / D : null, MONEY);
      setInput(c.n, R.sh, q.sharesDiluted !== null ? q.sharesDiluted / M : null, '#,##0.0', note);
      const gaap = q.netIncome !== null && q.sharesDiluted ? q.netIncome / q.sharesDiluted : null;
      setFormula(c.n, R.eps, ratioF(a(c.n, R.ni), a(c.n, R.sh), false), gaap, EPS);
      const adj = surprise(q.ym);
      setInput(c.n, R.br, adj !== null && gaap !== null ? adj - gaap : null, EPS, adj !== null ? `推算：公布的調整後 EPS ${adj}（Nasdaq.com）− GAAP EPS` : '尚無資料');
      setFormula(c.n, R.adj, `IF(OR(COUNT(${a(c.n, R.eps)})=0,COUNT(${a(c.n, R.br)})=0),"",${a(c.n, R.eps)}+${a(c.n, R.br)})`, adj, EPS);
    } else if ((c.kind === 'mine' || c.kind === 'reported') && c.fq) {
      const f = c.fq;
      const mine = c.kind === 'mine';
      const basis = (key: string): string | undefined => m.assumptions.find((x) => x.period === f.label && x.key === key)?.basis;
      if (segNames.length) {
        segNames.forEach((name, i) => setInput(c.n, R.seg[i], mine ? f.segments[name].value / D : null, MONEY, mine ? basis(`segment:${name}`) : undefined, mine));
        setFormula(c.n, R.total, `IF(COUNT(${a(c.n, R.seg[0])}:${a(c.n, R.seg[R.seg.length - 1])})=0,"",SUM(${a(c.n, R.seg[0])}:${a(c.n, R.seg[R.seg.length - 1])}))`, mine ? f.revenue.value / D : null, MONEY);
      } else {
        setInput(c.n, R.total, mine ? f.revenue.value / D : null, MONEY, mine ? `${f.revenueBasis}；80% 區間 ${(f.revenue.low / D).toFixed(0)}–${(f.revenue.high / D).toFixed(0)}` : undefined, mine);
      }
      setInput(c.n, R.margin, mine ? f.opMargin.value : null, PCT, mine ? `${basis('op_margin') ?? ''}；區間 ${(f.opMargin.low * 100).toFixed(1)}%–${(f.opMargin.high * 100).toFixed(1)}%` : undefined, mine);
      setFormula(c.n, R.oi, `IF(OR(COUNT(${total})=0,COUNT(${a(c.n, R.margin)})=0),"",${total}*${a(c.n, R.margin)})`, mine ? f.opIncome / D : null, MONEY);
      setInput(c.n, R.bl, mine ? f.belowLine / D : null, MONEY, mine ? (basis('below_line') ?? '最近 4 季的水準') : undefined, mine);
      setFormula(c.n, R.ni, `IF(COUNT(${a(c.n, R.oi)})=0,"",${a(c.n, R.oi)}-N(${a(c.n, R.bl)}))`, mine ? f.netIncome / D : null, MONEY);
      setInput(c.n, R.sh, mine ? f.shares / M : null, '#,##0.0', mine ? (basis('shares') ?? '上一季股數依近 4 季趨勢延伸') : undefined, mine);
      setFormula(c.n, R.eps, ratioF(a(c.n, R.ni), a(c.n, R.sh), false), mine ? f.eps.value : null, EPS);
      setInput(c.n, R.br, mine ? f.adjBridge : null, EPS, mine ? (basis('adj_bridge') ?? '最近幾季「調整後 EPS − GAAP EPS」的中位數（推算）') : undefined, mine);
      setFormula(c.n, R.adj, `IF(OR(COUNT(${a(c.n, R.eps)})=0,COUNT(${a(c.n, R.br)})=0),"",${a(c.n, R.eps)}+${a(c.n, R.br)})`, mine && f.adjEps ? f.adjEps.value : null, EPS);
    } else if (c.kind === 'consensus' && c.fq) {
      const f = c.fq;
      setInput(c.n, R.total, f.consensusRevenue ? f.consensusRevenue.value / D : null, MONEY, f.consensusRevenue ? f.consensusRevenue.source : '尚無資料');
      setInput(c.n, R.adj, f.consensusEps ? f.consensusEps.value : null, EPS, f.consensusEps ? `${f.consensusEps.source}${f.consensusEps.analysts ? `；${f.consensusEps.analysts} 位分析師` : ''}${f.consensusEps.low !== null && f.consensusEps.high !== null ? `；最低 ${f.consensusEps.low}、最高 ${f.consensusEps.high}` : ''}` : '尚無資料');
    } else if (c.kind === 'guidance' && c.fq) {
      const g = c.fq.guidanceRevenue;
      setInput(c.n, R.total, g ? (g.low + g.high) / 2 / D : null, MONEY, g ? `財測區間 ${(g.low / D).toFixed(0)}–${(g.high / D).toFixed(0)}，填中值；${g.source}` : '尚無資料');
    }
  }

  // ── 樣式 ──
  for (const row of [R.hdrRev, R.hdrProfit, R.hdrRef]) {
    for (let c = 1; c <= lastCol; c++) ws.getCell(row, c).fill = fill(LIGHT_ORANGE);
    ws.getCell(row, 1).font = { bold: true };
  }
  for (const row of [R.total, R.adj]) {
    for (let c = 1; c <= lastCol; c++) {
      const cell = ws.getCell(row, c);
      const f = cell.fill as ExcelJS.FillPattern | undefined;
      if (!(f && f.fgColor?.argb === BRIGHT_YELLOW)) cell.fill = fill(LIGHT_YELLOW);
      cell.font = { ...cell.font, bold: true };
    }
  }
  for (const row of [R.py, R.pyAdj, R.pq]) {
    for (let c = 1; c <= lastCol; c++) ws.getCell(row, c).font = { color: { argb: GREY }, italic: true };
  }
  const red: Partial<ExcelJS.Border> = { style: 'medium', color: { argb: RED } };
  for (const c of cols.filter((x) => x.kind === 'mine')) {
    for (let row = 2; row <= lastRow; row++) {
      const first = ws.getCell(row, c.n);
      const lastCell = ws.getCell(row, c.n + 3);
      first.border = { ...first.border, left: red };
      lastCell.border = { ...lastCell.border, right: red };
    }
    for (let k = 0; k < 4; k++) {
      const top = ws.getCell(2, c.n + k);
      const bottom = ws.getCell(lastRow, c.n + k);
      top.border = { ...top.border, top: red };
      bottom.border = { ...bottom.border, bottom: red };
    }
  }

  // ── 營收模型 ──
  const w2 = wb.addWorksheet('營收模型');
  w2.columns = [{ width: 12 }, { width: 38 }, { width: 18 }, { width: 18 }, { width: 18 }, { width: 70 }, { width: 10 }, { width: 34 }];
  let row2 = 1;
  const header = (cells: string[]): void => {
    const rr = w2.getRow(row2++);
    cells.forEach((t, i) => {
      const cell = rr.getCell(i + 1);
      cell.value = t;
      cell.fill = fill(DARK_BLUE);
      cell.font = { bold: true, color: { argb: 'FFFFFFFF' } };
    });
  };
  const sectionTitle = (t: string): void => {
    row2++;
    const cell = w2.getCell(row2++, 1);
    cell.value = t;
    cell.font = { bold: true, size: 13, color: { argb: DARK_BLUE } };
  };
  sectionTitle('步驟一：每一個假設的取用值、下緣、上緣與依據');
  header(['期間', '假設', '取用值', '下緣', '上緣', '依據', '類型', '要你看']);
  const scale = (v: number, unit: string): number => (unit === 'USD' ? v / D : unit === 'shares' ? v / M : v);
  const fmtOf = (unit: string): string => (unit === 'ratio' ? PCT : unit === 'USD/share' ? EPS : '#,##0.0');
  for (const x of m.assumptions) {
    const rr = w2.getRow(row2++);
    rr.values = [x.period, `${x.label}${x.unit === 'USD' ? '（百萬美元）' : x.unit === 'shares' ? '（百萬股）' : ''}`, scale(x.value, x.unit), scale(x.low, x.unit), scale(x.high, x.unit), x.basis, x.overridden ? '你給的' : { fact: '事實', inference: '推論', assumption: '假設' }[x.kind], x.needsReview ? `要：${x.reviewReason ?? ''}` : ''];
    for (const k of [3, 4, 5]) rr.getCell(k).numFmt = fmtOf(x.unit);
    if (x.needsReview) rr.getCell(8).fill = fill(BRIGHT_YELLOW);
  }
  sectionTitle('步驟二：和公司財測、賣方共識的差距（超過 10% 才標出）');
  header(['期間', '指標', '本表', '對方', '差距', '對方是誰', '', '']);
  for (const c of m.comparisons) {
    const rr = w2.getRow(row2++);
    const money = c.metric === 'revenue';
    rr.values = [c.period, money ? '營收（百萬美元）' : '每股盈餘（美元）', money ? c.ours / D : c.ours, money ? c.other / D : c.other, c.diffPct / 100, c.otherName, c.flagged ? '超過 10%' : ''];
    rr.getCell(3).numFmt = money ? MONEY : EPS;
    rr.getCell(4).numFmt = money ? MONEY : EPS;
    rr.getCell(5).numFmt = PCT;
    if (c.flagged) rr.getCell(7).fill = fill(BRIGHT_YELLOW);
  }
  sectionTitle('步驟三：核心問題的量化結果');
  if (!s.caseFile.questions.length) w2.getCell(row2++, 1).value = '還沒有核心問題。';
  for (const q of s.caseFile.questions) {
    w2.getCell(row2, 1).value = '問題';
    w2.getCell(row2++, 2).value = q.question;
    w2.getCell(row2, 1).value = '回答';
    w2.getCell(row2++, 2).value = q.answer ?? '尚未回答';
    if (q.result?.ok) {
      header(['', '步驟', '取用值', '下緣', '上緣', '算式或來源', '類型', '']);
      for (const st of q.result.steps) {
        w2.getRow(row2++).values = ['', st.label, st.value, st.low, st.high, st.isInput ? (st.source ?? '尚無來源') : `= ${st.formula ?? ''}`, st.kind ? { fact: '事實', inference: '推論', assumption: '假設' }[st.kind] : '計算'];
      }
      if (q.result.weakest) w2.getCell(row2++, 2).value = `最弱的一步：${q.result.weakest.label}。${q.result.weakest.reason}`;
    }
    row2++;
  }
  sectionTitle('步驟四：這套推估在這家公司過去有多準');
  w2.getCell(row2++, 1).value =
    m.accuracy.revenueMdape !== null
      ? `下一季營收：過去 ${m.accuracy.revenueSample} 季的樣本外誤差中位數 ${m.accuracy.revenueMdape.toFixed(1)}%（每一季都只用當時已知的資料）。`
      : '歷史太短，還量不出準度。';
  if (m.accuracy.marginMaePts !== null) w2.getCell(row2++, 1).value = `營業利益率：平均誤差 ${m.accuracy.marginMaePts.toFixed(1)} 個百分點。`;
  if (s.scenarios) {
    sectionTitle('步驟五：估值情境');
    header(['情境', s.scenarios.method === 'ev_sales' ? 'EV/Sales 倍數' : '本益比', '機率', `到 ${s.scenarios.horizonLabel} 結束時的股價`, '相對現價', s.scenarios.basisLabel, '', '']);
    for (const x of s.scenarios.rows) {
      const rr = w2.getRow(row2++);
      rr.values = [x.name, '', x.multiple, x.probability, x.impliedPrice, x.upsidePct !== null ? x.upsidePct / 100 : ''];
      rr.getCell(2).value = x.multiple;
      rr.getCell(3).value = x.probability;
      rr.getCell(3).numFmt = '0%';
      rr.getCell(4).value = x.impliedPrice;
      rr.getCell(4).numFmt = EPS;
      rr.getCell(5).value = x.upsidePct !== null ? x.upsidePct / 100 : '';
      rr.getCell(5).numFmt = PCT;
      rr.getCell(6).value = '';
    }
    const rr = w2.getRow(row2++);
    rr.values = ['機率加權', '', 1, s.scenarios.weightedPrice, s.scenarios.weightedUpsidePct !== null ? s.scenarios.weightedUpsidePct / 100 : ''];
    rr.getCell(3).numFmt = '0%';
    rr.getCell(4).numFmt = EPS;
    rr.getCell(5).numFmt = PCT;
    for (const note of s.scenarios.notes) w2.getCell(row2++, 1).value = note;
  }

  // ── 說明 ──
  const w3 = wb.addWorksheet('說明');
  w3.getColumn(1).width = 120;
  const lines: [string, boolean][] = [
    ['怎麼用這張表？', true],
    ['亮黃底的格子是假設，可以直接改；總營收、營業利益、淨利、EPS 會自動重算。', false],
    ['每個預估期間有四欄：我的預估、賣方共識、公司財測、財報實際。財報出來把實際值填進「財報實際」，就能看出差在哪一格。', false],
    ['藍字是手填或抓來的數字，黑字是公式；滑鼠移到藍字上可以看到來源。', false],
    ['「營收模型」分頁的「要你看」欄標出需要你親自判斷的假設：沒有數據、來源彼此差很多，或對結果影響最大。', false],
    ['', false],
    ['調整後 EPS 怎麼算出來？', true],
    ['淨利 ＝ 營業利益 − 營業利益以下淨額（利息、稅、其他壓成一個數字）。', false],
    ['EPS（GAAP）＝ 淨利 ÷ 稀釋股數。', false],
    ['調整後 EPS ＝ EPS（GAAP）＋ 調整差額。調整差額是最近幾季「公司公布的調整後 EPS − GAAP EPS」的中位數，屬於推算；要更準，請從財報新聞稿抄下調整後數字覆蓋。', false],
    ['', false],
    ['數字從哪裡來？', true],
    ['實際值：SEC EDGAR 的結構化財報（10-Q、10-K）。第四季公司不單獨申報，用「全年 − 前三季」推出。', false],
    ['賣方共識：Nasdaq.com 公開頁面的 EPS 預估；營收共識要另外設定來源或手動記錄，沒有就寫「尚無資料」。', false],
    ['公司財測：由你或對話裡的 AI 從財報新聞稿抄下來，區間填中值，註解寫完整區間與來源。', false],
    ['我的預估（未改動時）：營收用回測誤差最小的幾種季節性方法加權；營業利益率用去年同季加上年對年變化的一半，或最近四季平均，取回測誤差小的那個。', false],
    ['查不到的數字一律留空，不用別的數字硬填。', false],
    ['', false],
    ['這張表不是什麼？', true],
    ['它是整理你自己判斷的工具，不是投資建議；所有假設都應該由你確認。', false],
  ];
  lines.forEach(([text, bold], i) => {
    const cell = w3.getCell(i + 1, 1);
    cell.value = text;
    cell.alignment = { wrapText: true, vertical: 'top' };
    if (bold) cell.font = { bold: true, size: 13, color: { argb: DARK_BLUE } };
  });

  // 幣別與資料來源名稱換成這家公司適用的說法（台股：億元、FinMind）
  const fix = (t: string): string => {
    const x = loc(t);
    return isTw ? x.replaceAll('SEC EDGAR 結構化財報', 'FinMind 整理的公開財報').replaceAll('SEC EDGAR 的結構化財報（10-Q、10-K）', 'FinMind 整理的公開財報（單季）').replaceAll('Nasdaq.com 公開頁面的 EPS 預估', '由你或對話端記錄的預估（台股沒有免費的共識來源）') : x;
  };
  for (const sheet of wb.worksheets) {
    sheet.eachRow((row) =>
      row.eachCell((cell) => {
        if (typeof cell.value === 'string') cell.value = fix(cell.value);
        if (typeof cell.note === 'string') cell.note = fix(cell.note);
      }),
    );
  }
  const buf = await wb.xlsx.writeBuffer();
  return new Uint8Array(buf as ArrayBuffer);
}
