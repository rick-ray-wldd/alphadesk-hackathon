/**
 * 報告：同一份內容輸出成 Markdown（給筆記軟體或對話）與單一檔案的 HTML（瀏覽器直接開）。
 * 版面規則：第一個標題「要搞懂什麼」，之後標題用問句，標題下第一行是粗體結論，內文一句一條。
 */
import { barChart, donutChart, riverChart, tornadoChart, type Bar } from './charts.js';
import { localDay } from './http.js';
import type { LedgerEntry, LedgerSummary } from './ledger.js';
import { fmtShares, loc, money, useCurrency } from './money.js';
import type { CoreQuestion } from './store.js';
import { pctStr, usdM, type Snapshot } from './workflow.js';

export type ReportKind = 'deep' | 'preview' | 'review';

export interface Table {
  headers: string[];
  rows: string[][];
}

export interface Chart {
  file: string;
  title: string;
  svg: string;
}

export interface Section {
  heading: string;
  lead: string;
  bullets: string[];
  tables: Table[];
  charts: Chart[];
}

export interface ReportDoc {
  title: string;
  subtitle: string;
  sections: Section[];
  footer: string[];
}

const num = (v: number | null | undefined, d = 2): string => (v === null || v === undefined || !Number.isFinite(v) ? '尚無資料' : v.toFixed(d));
const signed = (v: number, d = 1): string => `${v >= 0 ? '+' : ''}${v.toFixed(d)}%`;
const KIND_LABEL: Record<string, string> = { fact: '事實', inference: '推論', assumption: '假設' };
const SOURCE_LABEL: Record<string, string> = {
  company: '公司',
  sellside: '賣方',
  buyside: '買方',
  own_experience: '自己的觀察',
  news: '新聞',
  other: '其他',
};

const REV_SOURCE: Record<string, string> = { user: '你的看法', monthly: '已公布的月營收', consensus: '賣方共識', guidance: '公司財測加上過去超出幅度', trend: '趨勢推估' };
/** 歷史不足時「趨勢」其實是沿用上一季，名稱要照實寫 */
const revSourceName = (source: string, limited: boolean): string => (limited && source === 'trend' ? '沿用上一季（歷史不足）' : REV_SOURCE[source]);

function summarySection(s: Snapshot): Section {
  const next = s.model.forecast[0];
  const answered = s.caseFile.questions.find((q) => q.answer);
  const bullets: string[] = [];
  if (next) {
    bullets.push(
      `下一季（${next.label}）營收 ${usdM(next.revenue.value)} 百萬美元，80% 區間 ${usdM(next.revenue.low)}–${usdM(next.revenue.high)}，年增 ${pctStr(next.yoy)}；來源：${REV_SOURCE[next.revenueSource]}。`,
    );
    if (next.revenueSource !== 'trend') bullets.push(`只看歷史走勢的趨勢推估是 ${usdM(next.trendRevenue.value)} 百萬美元（區間 ${usdM(next.trendRevenue.low)}–${usdM(next.trendRevenue.high)}），當作獨立對照。`);
    bullets.push(
      next.adjEps
        ? `可和共識比較的每股盈餘 ${num(next.adjEps.value)} 美元，區間 ${num(next.adjEps.low)}–${num(next.adjEps.high)}${next.anchorEps && next.marginSource === 'implied' && !next.hasUserView ? `；算法：${next.anchorEps.basis}` : ''}。`
        : `GAAP 每股盈餘 ${num(next.eps.value)} 美元，區間 ${num(next.eps.low)}–${num(next.eps.high)}；調整後口徑尚無資料。`,
    );
    bullets.push(
      next.consensusEps
        ? `賣方共識每股盈餘 ${num(next.consensusEps.value)} 美元${next.consensusEps.analysts ? `（${next.consensusEps.analysts} 位分析師）` : ''}，來源 ${next.consensusEps.source}。`
        : '賣方共識每股盈餘：尚無資料。',
    );
    bullets.push(next.consensusRevenue ? `賣方共識營收 ${usdM(next.consensusRevenue.value)} 百萬美元，來源 ${next.consensusRevenue.source}。` : '賣方共識營收：尚無資料。');
    bullets.push(
      next.guidanceRevenue
        ? `公司財測營收 ${usdM(next.guidanceRevenue.low)}–${usdM(next.guidanceRevenue.high)} 百萬美元，來源 ${next.guidanceRevenue.source}。`
        : '公司財測：尚無資料。',
    );
    bullets.push(
      next.hasUserView
        ? `你的看法讓下一季營收偏離市場 ${signed(next.userDelta.revenuePct)}、每股盈餘偏離 ${next.userDelta.epsPct !== null ? signed(next.userDelta.epsPct) : '尚無資料'}；這個偏離就是你的預期差。`
        : next.anchorEps && next.marginSource === 'implied'
          ? '還沒有放進你的看法，所以上面的數字等於市場預期加上這家公司過去慣常超出的幅度；偏離為 0。'
          : `還沒有放進你的看法，而且沒有可用的分析師共識：營收來自${revSourceName(next.revenueSource, s.model.limitedHistory)}，營業利益率來自${s.model.limitedHistory ? '最近一季' : '趨勢推估'}。`,
    );
    for (const c of s.model.comparisons.filter((x) => x.period === next.label && x.flagged)) {
      bullets.push(`${c.metric === 'revenue' ? '營收' : '每股盈餘'}比${c.otherName}${c.diffPct >= 0 ? '高' : '低'} ${Math.abs(c.diffPct).toFixed(1)}%，差距超過 10%，需要確認原因。`);
    }
  }
  if (s.nextEarnings) bullets.push(`下一次財報日約在 ${s.nextEarnings.date}（${s.nextEarnings.basis}）。`);
  if (s.model.accuracy.revenueMdape !== null) {
    bullets.push(`趨勢推估在這家公司過去 ${s.model.accuracy.revenueSample} 季的樣本外誤差，中位數是 ${s.model.accuracy.revenueMdape.toFixed(1)}%（只用當時已知的資料預測下一季營收）。`);
  }
  return {
    heading: '要搞懂什麼',
    lead:
      answered?.answer ??
      (s.model.forecast.some((q) => q.hasUserView)
        ? '你已經放進自己的看法，但還沒有寫下一句話的結論。結論要包含：是或否、原因、量化數字。'
        : next?.anchorEps && next.marginSource === 'implied'
          ? '這份是還沒有放進你的看法的版本：數字等於市場預期加上這家公司的慣例。你的產業觀察放進來之後，才會出現你和市場的差距。'
          : '這份是還沒有放進你的看法的版本：沒有可用的分析師共識，數字來自已知的營收與趨勢推估。你的產業觀察放進來之後，才會出現你的預期差。'),
    bullets,
    tables: [],
    charts: [],
  };
}

function businessSection(s: Snapshot): Section {
  const f = s.fundamentals;
  const q = f.quarters;
  const last4 = q.slice(-4);
  const prev4 = q.slice(-8, -4);
  const ttm = last4.reduce((a, b) => a + (b.revenue ?? 0), 0);
  const ttmPrev = prev4.length === 4 ? prev4.reduce((a, b) => a + (b.revenue ?? 0), 0) : null;
  const lastQ = q.at(-1);
  const bullets: string[] = [];
  const tables: Table[] = [];
  const charts: Chart[] = [];
  const primer = s.caseFile.primer;
  if (primer) {
    bullets.push(`怎麼賺錢：${primer.business}`);
    bullets.push(`產業位置：${primer.industryPosition}`);
    if (primer.glossary.length) tables.push({ headers: ['名詞', '英文', '白話意思'], rows: primer.glossary.map((g) => [g.term, g.english ?? '', g.meaning]) });
    if (primer.sources.length) bullets.push(`以上兩條的來源：${primer.sources.join('；')}（${primer.updatedAt} 整理）。`);
  }
  bullets.push(`會計年度在每年 ${f.profile.fiscalYearEndMonth} 月結束；以下的季別都用公司自己的財年。`);
  if (lastQ) {
    bullets.push(
      `最新一季（${lastQ.label}${lastQ.provisional ? '，財報已公布但結構化資料還沒更新，以下是暫估值' : `，截至 ${lastQ.end}`}）營收 ${usdM(lastQ.revenue)} 百萬美元，營業利益 ${usdM(lastQ.opIncome)} 百萬美元，營業利益率 ${pctStr(lastQ.opIncome !== null && lastQ.revenue ? lastQ.opIncome / lastQ.revenue : null)}，淨利 ${usdM(lastQ.netIncome)} 百萬美元。`,
    );
  }
  const seg = s.caseFile.segments;
  if (seg && lastQ) {
    const rows = seg.names.map((n) => {
      const v = seg.values[n]?.[lastQ.label] ?? null;
      const prevLabel = q.at(-5)?.label;
      const pv = prevLabel ? (seg.values[n]?.[prevLabel] ?? null) : null;
      return { n, v, yoy: v !== null && pv ? v / pv - 1 : null };
    });
    const total = rows.reduce((a, b) => a + (b.v ?? 0), 0);
    tables.push({
      headers: ['業務', `${lastQ.label} 營收（百萬美元）`, '占比', '年增率', '重點業務'],
      rows: rows.map((r) => [r.n, usdM(r.v), r.v !== null && total ? pctStr(r.v / total, 0) : '尚無資料', pctStr(r.yoy), seg.keySegments.includes(r.n) ? '是' : '']),
    });
    bullets.push(`分業務數字來源：${seg.source}（${seg.date}）。`);
    const slices = rows.filter((r) => (r.v ?? 0) > 0).map((r) => ({ label: r.n, value: r.v ?? 0 }));
    if (slices.length >= 2) {
      charts.push({ file: 'revenue_mix', title: `${lastQ.label} 營收組成`, svg: donutChart(`${f.profile.ticker} ${lastQ.label} 營收組成`, slices, `來源：${seg.source}（${seg.date}）`) });
    }
  } else {
    bullets.push('分業務營收：尚無資料。SEC 的結構化資料只有合併數字；把財報新聞稿裡各業務的營收記下來之後，這裡會出現業務表與組成圖。');
  }
  // 年度營收長條圖與 CAGR
  const byFy = new Map<number, { rev: number; n: number }>();
  for (const x of q) {
    const cur = byFy.get(x.fy) ?? { rev: 0, n: 0 };
    byFy.set(x.fy, { rev: cur.rev + (x.revenue ?? 0), n: cur.n + 1 });
  }
  const bars: Bar[] = [...byFy.entries()].filter(([, v]) => v.n === 4).slice(-4).map(([fy, v]) => ({ label: `FY${String(fy).slice(-2)}`, value: v.rev / money().div }));
  for (const y of s.model.years.filter((x) => x.actualQuarters < 4)) bars.push({ label: `${y.label}E`, value: y.revenue / money().div, forecast: true });
  if (bars.length >= 2) {
    const actual = bars.filter((b) => !b.forecast);
    const cagr = actual.length >= 2 ? Math.pow(actual[actual.length - 1].value / actual[0].value, 1 / (actual.length - 1)) - 1 : null;
    charts.push({
      file: 'annual_revenue',
      title: '年度營收',
      svg: barChart(`${f.profile.ticker} 年度營收`, bars, '來源：SEC EDGAR 結構化財報；E 為本工具推估', {
        unit: '百萬美元',
        note: cagr !== null ? `${actual[0].label}–${actual[actual.length - 1].label} 年複合成長率 ${pctStr(cagr)}` : undefined,
      }),
    });
  }
  return {
    heading: '這家公司賺什麼錢？',
    lead: `${f.profile.name} 在 SEC 的產業分類是「${f.profile.sicDescription || '未分類'}」；過去四季營收合計 ${usdM(ttm)} 百萬美元${ttmPrev ? `，比前四季${ttm >= ttmPrev ? '成長' : '減少'} ${pctStr(Math.abs(ttm / ttmPrev - 1))}` : ''}。`,
    bullets,
    tables,
    charts,
  };
}

function numbersSection(s: Snapshot): Section {
  const rows: string[][] = [];
  for (const fq of s.model.forecast.slice(0, 2)) {
    rows.push([
      fq.label,
      '營收（百萬美元）',
      `${usdM(fq.revenue.value)}（${usdM(fq.revenue.low)}–${usdM(fq.revenue.high)}）`,
      fq.consensusRevenue ? usdM(fq.consensusRevenue.value) : '尚無資料',
      fq.guidanceRevenue ? `${usdM(fq.guidanceRevenue.low)}–${usdM(fq.guidanceRevenue.high)}` : '尚無資料',
      usdM(fq.trendRevenue.value),
    ]);
    rows.push([
      fq.label,
      '每股盈餘（美元，可比口徑）',
      fq.adjEps ? `${num(fq.adjEps.value)}（${num(fq.adjEps.low)}–${num(fq.adjEps.high)}）` : `GAAP ${num(fq.eps.value)}`,
      fq.consensusEps ? num(fq.consensusEps.value) : '尚無資料',
      '尚無資料',
      num(fq.trendAdjEps),
    ]);
  }
  for (const y of s.model.years.filter((x) => x.actualQuarters < 4)) {
    rows.push([y.label, '營收（百萬美元）', usdM(y.revenue), y.consensusRevenue !== null ? usdM(y.consensusRevenue) : '尚無資料', '尚無資料', '']);
    rows.push([y.label, '每股盈餘（美元，可比口徑）', y.adjEps !== null ? num(y.adjEps) : `GAAP ${num(y.eps)}`, num(y.consensusEps), '尚無資料', '']);
  }
  const tables: Table[] = [{ headers: ['期間', '指標', '我的預估（區間）', '賣方共識', '公司財測', '趨勢推估（對照）'], rows }];
  const ev = s.caseFile.evidence;
  if (ev.length) {
    tables.push({
      headers: ['指標', '期間', '數字', '誰說的', '日期', '類型'],
      rows: ev.map((e) => [
        e.metric,
        e.period ?? '',
        e.value !== undefined ? fmtEvidence(e.value, e.unit) : e.low !== undefined && e.high !== undefined ? `${fmtEvidence(e.low, e.unit)}–${fmtEvidence(e.high, e.unit)}` : (e.note ?? ''),
        `${SOURCE_LABEL[e.sourceType] ?? e.sourceType}：${e.url ? `[${e.sourceName}](${e.url})` : e.sourceName}`,
        e.date,
        KIND_LABEL[e.kind] ?? e.kind,
      ]),
    });
  }
  const sur = s.consensus?.surprises ?? [];
  const bullets = sur.map((x) => `${x.ym} 當季：實際每股盈餘 ${num(x.actual)} 美元，公布前共識 ${num(x.consensus)}，差 ${x.surprisePct ?? '尚無資料'}%（公布日 ${x.dateReported || '尚無資料'}）。`);
  return {
    heading: '各方的數字是多少？',
    lead: '下表把我的預估、賣方共識、公司財測、趨勢推估並排；只列數字與來源，不評論誰對。',
    bullets,
    tables,
    charts: [],
  };
}

function fmtEvidence(v: number, unit?: string): string {
  const u = (unit ?? '').toLowerCase();
  if (u.startsWith('usd') && u !== 'usd_per_share') return `${usdM(v, Math.abs(v) < 1e8 ? 1 : 0)} 百萬美元`;
  if (u === 'pct') return `${v}%`;
  return `${v}${unit && unit !== 'ratio' ? ` ${unit}` : ''}`;
}

function questionSection(q: CoreQuestion, ticker: string): Section {
  const bullets: string[] = [];
  const tables: Table[] = [];
  const charts: Chart[] = [];
  bullets.push(`定義：${q.definition}`);
  bullets.push(`量法：${q.metric}（單位 ${q.unit}）。`);
  bullets.push(`什麼算答案：${q.countsAsAnswer}`);
  bullets.push(`什麼不算答案：${q.notAnAnswer}`);
  const r = q.result;
  if (r?.ok && r.output) {
    const out = r.narrowed ?? r.output;
    bullets.push(`算式鏈的結果：${fmtAuto(out.value)} ${q.unit}，區間 ${fmtAuto(out.low)}–${fmtAuto(out.high)}${r.narrowed ? '（已和獨立來源取交集）' : ''}。`);
    for (const c of r.crossChecks) {
      bullets.push(`交叉檢查「${c.label}」：${fmtAuto(c.low)}–${fmtAuto(c.high)}（${c.source}），${c.overlaps ? '對得上' : '對不上，需要找出是哪一步不同'}。`);
    }
    for (const e of r.excluded) bullets.push(`排除：${e}`);
    if (r.weakest) bullets.push(`整條鏈最弱的一步是「${r.weakest.label}」：${r.weakest.reason}`);
    tables.push({
      headers: ['步驟', '算式或數值', '取用值', '下緣', '上緣', '來源', '類型'],
      rows: r.steps.map((st) => [st.label, st.isInput ? '（輸入）' : (st.formula ?? ''), fmtAuto(st.value), fmtAuto(st.low), fmtAuto(st.high), st.source ?? (st.isInput ? '尚無來源' : '由上面的步驟算出'), st.kind ? KIND_LABEL[st.kind] : '計算']),
    });
    if (r.sensitivity.length) {
      charts.push({
        file: `question_${q.id}_sensitivity`,
        title: '哪個數字最影響答案',
        svg: tornadoChart(`哪個數字最影響答案（${q.unit}）`, r.sensitivity.map((x) => ({ label: x.label, low: x.outputAtLow, high: x.outputAtHigh })), r.output.value, `${ticker}：每次只把一個數字從下緣移到上緣，其他維持取用值`),
      });
    }
  } else if (r && !r.ok) {
    for (const e of r.errors) bullets.push(`算式鏈還算不出來：${e}`);
  } else {
    bullets.push('算式鏈：還沒有建立。');
  }
  if (q.falsifier) bullets.push(`看到什麼就代表答案錯了：${q.falsifier}`);
  return {
    heading: /[?？]$/.test(q.question.trim()) ? q.question.trim() : `${q.question.trim()}？`,
    lead: q.answer ?? '還沒有你的回答。回答要是一句話，包含是或否、原因、量化數字。',
    bullets,
    tables,
    charts,
  };
}

function fmtAuto(v: number): string {
  if (!Number.isFinite(v)) return '尚無資料';
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toLocaleString('en-US', { maximumFractionDigits: 1 })} 百萬`;
  if (a >= 1000) return v.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (a >= 10) return v.toFixed(1);
  if (a >= 1) return v.toFixed(2);
  return v.toFixed(3);
}

function modelSection(s: Snapshot): Section {
  const m = s.model;
  const hist = m.history.slice(-4);
  const headers = ['項目', ...hist.map((q) => `${q.label} ${q.provisional ? '暫估' : '實際'}`), ...m.forecast.map((q) => `${q.label} 預估`)];
  const row = (label: string, a: (q: (typeof hist)[number]) => string, b: (q: (typeof m.forecast)[number]) => string): string[] => [label, ...hist.map(a), ...m.forecast.map(b)];
  const allRev = [...m.history.map((q) => q.revenue ?? 0)];
  const yoyOf = (idx: number): string => (idx >= 4 && allRev[idx - 4] ? pctStr(allRev[idx] / allRev[idx - 4] - 1) : '尚無資料');
  const base = m.history.length - hist.length;
  const rows: string[][] = [
    row('營收（百萬美元）', (q) => usdM(q.revenue), (q) => usdM(q.revenue.value)),
    row('營收來源', () => '實際', (q) => revSourceName(q.revenueSource, m.limitedHistory).replace('加上過去超出幅度', '')),
    row('趨勢推估營收（對照）', () => '', (q) => usdM(q.trendRevenue.value)),
    ['營收年增率', ...hist.map((_, i) => yoyOf(base + i)), ...m.forecast.map((q) => pctStr(q.yoy))],
    row('營業利益率', (q) => pctStr(q.opIncome !== null && q.revenue ? q.opIncome / q.revenue : null), (q) => pctStr(q.opMargin.value)),
    row('營業利益（百萬美元）', (q) => usdM(q.opIncome), (q) => usdM(q.opIncome)),
    row('淨利（百萬美元）', (q) => usdM(q.netIncome), (q) => usdM(q.netIncome)),
    row('稀釋股數（百萬股）', (q) => fmtShares(q.sharesDiluted), (q) => fmtShares(q.shares)),
    row('GAAP 每股盈餘（美元）', (q) => num(q.epsDiluted), (q) => num(q.eps.value)),
    row(
      '可比每股盈餘（美元）',
      (q) => num(s.consensus?.surprises.find((x) => x.ym === q.ym)?.actual),
      (q) => (q.adjEps ? num(q.adjEps.value) : '尚無資料'),
    ),
    row('賣方共識每股盈餘', (q) => num(s.consensus?.surprises.find((x) => x.ym === q.ym)?.consensus), (q) => (q.consensusEps ? num(q.consensusEps.value) : '尚無資料')),
    row('共識＋慣例超出', () => '', (q) => (q.anchorEps ? num(q.anchorEps.value) : '尚無資料')),
    row('趨勢推估的可比每股盈餘（對照）', () => '', (q) => num(q.trendAdjEps)),
  ];
  const yearTable: Table = {
    headers: ['年度', '營收（百萬美元）', '年增率', '營業利益（百萬美元）', 'GAAP 每股盈餘', '可比每股盈餘', '賣方共識每股盈餘', '已公布季數'],
    rows: m.years.map((y) => [y.label, usdM(y.revenue), pctStr(y.revenueYoy), usdM(y.opIncome), num(y.eps), num(y.adjEps), num(y.consensusEps), `${y.actualQuarters}/4`]),
  };
  const next = m.forecast[0];
  const aTable: Table = {
    headers: ['期間', '假設', '取用值', '下緣', '上緣', '依據', '類型', '要你看'],
    rows: m.assumptions
      .filter((a) => a.period === next?.label || a.overridden || a.needsReview)
      .map((a) => [
        a.period,
        a.label,
        fmtAssumption(a.value, a.unit),
        fmtAssumption(a.low, a.unit),
        fmtAssumption(a.high, a.unit),
        a.basis,
        a.overridden ? '你給的' : (KIND_LABEL[a.kind] ?? a.kind),
        a.needsReview ? `要：${a.reviewReason ?? ''}` : '',
      ]),
  };
  const bars: Bar[] = [
    ...m.history.slice(-6).map((q) => ({ label: q.label, value: (q.revenue ?? 0) / money().div })),
    ...m.forecast.map((q) => ({ label: `${q.label}E`, value: q.revenue.value / money().div, forecast: true, low: q.revenue.low / money().div, high: q.revenue.high / money().div })),
  ];
  const bullets = [
    `下一季營收的依據：${next?.revenueBasis ?? '尚無資料'}。`,
    '沒有放進你的看法時，營收與每股盈餘對齊市場預期加上慣例超出幅度；營業利益率是由它反推出來的「市場隱含」值。你改任何一個假設，數字就會偏離市場。',
    '可比每股盈餘 ＝ GAAP 每股盈餘 ＋ 推算的調整差額；差額取自最近幾季「公布的調整後 EPS − GAAP EPS」，屬於推論。',
    ...m.notes.map((n) => `注意：${n}`),
  ];
  return {
    heading: '模型算出什麼？',
    lead: next
      ? `下一季（${next.label}）營收 ${usdM(next.revenue.value)} 百萬美元、可比每股盈餘 ${next.adjEps ? num(next.adjEps.value) : `尚無資料（GAAP ${num(next.eps.value)}）`} 美元。`
      : '模型沒有產出預估。',
    bullets,
    tables: [{ headers, rows }, yearTable, aTable],
    charts: [{ file: 'quarterly_revenue', title: '季度營收', svg: barChart(`${m.ticker} 季度營收`, bars, '來源：SEC EDGAR 結構化財報；E 為本工具推估，細線為用歷史誤差量出的 80% 區間', { unit: '百萬美元' }) }],
  };
}

function fmtAssumption(v: number, unit: string): string {
  if (!Number.isFinite(v)) return '尚無資料';
  if (unit === 'USD') return `${usdM(v)} 百萬美元`;
  if (unit === 'ratio') return pctStr(v);
  if (unit === 'shares') return `${fmtShares(v)} 百萬股`;
  return v.toFixed(2);
}

function valuationSection(s: Snapshot): Section | null {
  const v = s.valuation;
  if (!v) return null;
  const bullets: string[] = [];
  const tables: Table[] = [];
  const charts: Chart[] = [];
  const c = v.current;
  bullets.push(`股價 ${num(c.price)} 美元 × 稀釋股數 ${fmtShares(c.shares)} 百萬股 ＝ 市值 ${usdM(c.marketCap)} 百萬美元；加上淨負債 ${usdM(c.netDebt)} 百萬美元，企業價值 ${usdM(c.ev)} 百萬美元。`);
  if (v.evSales) {
    const e = v.evSales;
    bullets.push(`EV/Sales 自 ${v.since} 以來：最低 ${e.min.toFixed(1)}、第 25 百分位 ${e.p25.toFixed(1)}、中位數 ${e.median.toFixed(1)}、第 75 百分位 ${e.p75.toFixed(1)}、最高 ${e.max.toFixed(1)} 倍。`);
  }
  if (v.pe) {
    const e = v.pe;
    bullets.push(`本益比（過去四季 GAAP EPS）現在 ${e.current.toFixed(1)} 倍，歷史第 ${e.percentile.toFixed(0)} 百分位；中位數 ${e.median.toFixed(1)} 倍。`);
  } else bullets.push('本益比：過去四季 GAAP EPS 不是正數或資料不足，不列。');
  for (const n of v.notes) bullets.push(`注意：${n}`);
  if (s.scenarios) {
    const sc = s.scenarios;
    tables.push({
      headers: ['情境', sc.method === 'ev_sales' ? 'EV/Sales 倍數' : '本益比', '機率', `到 ${sc.horizonLabel} 結束時的股價（美元）`, '相對現價'],
      rows: [
        ...sc.rows.map((r) => [r.name, r.multiple.toFixed(1), pctStr(r.probability, 0), num(r.impliedPrice), r.upsidePct !== null ? signed(r.upsidePct) : '尚無資料']),
        ['機率加權', '', '100%', num(sc.weightedPrice), sc.weightedUpsidePct !== null ? signed(sc.weightedUpsidePct) : '尚無資料'],
      ],
    });
    bullets.push(`估值基準：${sc.basisLabel} ${sc.method === 'ev_sales' ? `${usdM(sc.basisValue)} 百萬美元` : `${num(sc.basisValue)} 美元`}。`);
    bullets.push(`敏感度：${sc.method === 'ev_sales' ? '營收' : '每股盈餘'}每多 1%，加權股價多 ${sc.sensitivityPer1Pct.toFixed(2)}%。`);
    for (const n of sc.notes) bullets.push(n);
  }
  if (v.evSales) {
    const e = v.evSales;
    const bands = [e.p10, e.p25, e.median, e.p75, e.p90];
    const pts = v.points
      .filter((p) => p.salesPerShare !== null && p.netDebtPerShare !== null)
      .map((p) => ({ date: p.date, price: p.price, bands: bands.map((b) => Math.max(b * (p.salesPerShare ?? 0) - (p.netDebtPerShare ?? 0), 0.01)) }));
    charts.push({
      file: 'ev_sales_river',
      title: 'EV/Sales 河流圖',
      svg: riverChart(`${s.caseFile.ticker} EV/Sales 河流圖`, pts, bands.map((b, i) => `${['P10', 'P25', '中位', 'P75', 'P90'][i]} ${b.toFixed(1)}x`), '來源：Yahoo Finance 股價、SEC EDGAR 財報；每個日期只用當天已公布的財報'),
    });
  }
  return {
    heading: '現在的價格算貴還是便宜？',
    lead: v.evSales
      ? `EV/Sales 現在 ${v.evSales.current.toFixed(1)} 倍，在 ${v.since.slice(0, 4)} 年以來排第 ${v.evSales.percentile.toFixed(0)} 百分位（越高越貴）。`
      : '歷史倍數資料不足，無法判斷位置。',
    bullets,
    tables,
    charts,
  };
}

function newsSection(s: Snapshot): Section | null {
  if (!s.news.length) return null;
  return {
    heading: '最近 30 天有哪些新聞？',
    lead: `共 ${s.news.length} 則，依日期由新到舊；只列標題與來源，不做判讀。`,
    bullets: s.news.slice(0, 15).map((n) => `${n.published} ${n.source}：[${n.title}](${n.link})`),
    tables: [],
    charts: [],
  };
}

function ledgerSection(entries: LedgerEntry[], summary: LedgerSummary | null, ticker: string): Section {
  const mine = entries.filter((e) => e.ticker === ticker);
  const tables: Table[] = [];
  if (mine.length) {
    tables.push({
      headers: ['期間', '指標', '我的預測', '市場預期', '實際', '我的誤差', '市場誤差', '反應日', '5 日', '20 日'],
      rows: mine.flatMap((e) => {
        const err = (p: number | null, a: number | null): string => (p !== null && a ? signed((p / a - 1) * 100) : '');
        const ret = (v: number | null | undefined): string => (v === null || v === undefined ? '' : signed(v));
        return [
          [e.period, '營收（百萬美元）', usdM(e.revenue.mine), usdM(e.revenue.market), e.revenue.actual !== null ? usdM(e.revenue.actual) : '未公布', err(e.revenue.mine, e.revenue.actual), err(e.revenue.market, e.revenue.actual), ret(e.returns?.d1), ret(e.returns?.d5), ret(e.returns?.d20)],
          [e.period, `每股盈餘（${e.epsBasis === 'adjusted' ? '調整後' : 'GAAP'}）`, num(e.eps.mine), num(e.eps.market), e.eps.actual !== null ? num(e.eps.actual) : '未公布', err(e.eps.mine, e.eps.actual), err(e.eps.market, e.eps.actual), '', '', ''],
        ];
      }),
    });
  }
  const bullets = mine.map((e) => `${e.period}：${localDay(e.lockedAt)} 鎖定${e.confidence !== null ? `，信心 ${e.confidence} 分` : ''}${e.thesis ? `，論述「${e.thesis}」` : ''}${e.reconciledAt ? `；${localDay(e.reconciledAt)} 對帳` : '；尚未對帳'}。`);
  if (summary) bullets.push(summary.message);
  return {
    heading: '我的預測和實際差多少？',
    lead: mine.length ? `帳本裡有 ${mine.length} 筆 ${ticker} 的預測。` : '帳本裡還沒有這家公司的預測；財報前先鎖定預測，財報後才有東西可以對帳。',
    bullets,
    tables,
    charts: [],
  };
}

/** 把整份文件裡寫死的幣別與資料來源名稱換成這家公司適用的說法 */
function localizeDoc(doc: ReportDoc, isTw: boolean): ReportDoc {
  const fix = (t: string): string => {
    const x = loc(t);
    return isTw ? x.replaceAll('SEC EDGAR 結構化財報', 'FinMind 整理的公開財報').replaceAll('SEC EDGAR 財報', 'FinMind 整理的公開財報').replaceAll('在 SEC 的產業分類', '的產業分類') : x;
  };
  return {
    title: fix(doc.title),
    subtitle: fix(doc.subtitle),
    footer: doc.footer.map(fix),
    sections: doc.sections.map((sec) => ({
      heading: fix(sec.heading),
      lead: fix(sec.lead),
      bullets: sec.bullets.map(fix),
      tables: sec.tables.map((t) => ({ headers: t.headers.map(fix), rows: t.rows.map((r) => r.map(fix)) })),
      charts: sec.charts.map((c) => ({ ...c, title: fix(c.title), svg: fix(c.svg) })),
    })),
  };
}

export function buildReport(s: Snapshot, kind: ReportKind, ledger?: { entries: LedgerEntry[]; summary: LedgerSummary }): ReportDoc {
  useCurrency(s.fundamentals.profile.currency);
  const isTw = s.fundamentals.profile.market === 'TW';
  const sections: Section[] = [];
  const t = s.caseFile.ticker;
  const qs = s.caseFile.questions.map((q) => questionSection(q, t));
  if (kind === 'review') {
    sections.push(ledgerSection(ledger?.entries ?? [], ledger?.summary ?? null, t), summarySection(s), numbersSection(s), ...qs);
  } else if (kind === 'preview') {
    sections.push(summarySection(s), numbersSection(s), ...qs, modelSection(s), ledgerSection(ledger?.entries ?? [], ledger?.summary ?? null, t));
  } else {
    sections.push(summarySection(s), businessSection(s), numbersSection(s), ...qs, modelSection(s));
    const v = valuationSection(s);
    if (v) sections.push(v);
    const n = newsSection(s);
    if (n) sections.push(n);
  }
  if (s.dataGaps.length) {
    sections.push({ heading: '還查不到哪些數字？', lead: `有 ${s.dataGaps.length} 項資料目前是空的；空著比硬填好。`, bullets: s.dataGaps, tables: [], charts: [] });
  }
  const kindName = { deep: '深度研究', preview: '財報前預覽', review: '財報後對帳' }[kind];
  return localizeDoc({
    title: `${s.fundamentals.profile.name}（${t}）${kindName}`,
    subtitle: `產出日期 ${s.model.asOf}；金額單位為百萬美元，每股數字為美元；季別用公司財年。`,
    sections,
    footer: [
      isTw
        ? '資料來源：FinMind（整理自公開資訊觀測站的財報與月營收）、Yahoo Finance（股價）、Google News（新聞標題）；使用者或對話端記錄的數字見「各方的數字」表。'
        : '資料來源：SEC EDGAR（財報）、Nasdaq.com（EPS 共識與歷史驚喜）、Yahoo Finance（股價）、Google News（新聞標題）；使用者或對話端記錄的數字見「各方的數字」表。',
      '標「推論」的數字是由公開數字算出來的；標「假設」的數字沒有可核對的來源。',
      '這是研究工具的輸出，用來整理你自己的判斷，不是投資建議。',
    ],
  }, isTw);
}

const mdEscape = (s: string): string => s.replace(/\|/g, '\\|').replace(/\n/g, ' ');

export function renderMarkdown(doc: ReportDoc, chartPrefix = ''): string {
  const out: string[] = [`# ${doc.title}`, '', doc.subtitle, ''];
  for (const s of doc.sections) {
    out.push(`## ${s.heading}`, '', `**${s.lead}**`, '');
    for (const b of s.bullets) out.push(`- ${b}`);
    if (s.bullets.length) out.push('');
    for (const t of s.tables) {
      out.push(`| ${t.headers.map(mdEscape).join(' | ')} |`, `| ${t.headers.map(() => '---').join(' | ')} |`);
      for (const r of t.rows) out.push(`| ${r.map(mdEscape).join(' | ')} |`);
      out.push('');
    }
    for (const c of s.charts) out.push(`![${c.title}](${chartPrefix}${c.file}.svg)`, '');
  }
  out.push('---', '', ...doc.footer.map((f) => `- ${f}`), '');
  return out.join('\n');
}

const htmlEscape = (s: string): string => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function inline(s: string): string {
  return htmlEscape(s)
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

export function renderHtml(doc: ReportDoc): string {
  const body: string[] = [];
  body.push(`<header><h1>${htmlEscape(doc.title)}</h1><p class="sub">${htmlEscape(doc.subtitle)}</p></header>`);
  for (const s of doc.sections) {
    body.push('<section>', `<h2>${htmlEscape(s.heading)}</h2>`, `<p class="lead">${inline(s.lead)}</p>`);
    if (s.bullets.length) body.push('<ul>', ...s.bullets.map((b) => `<li>${inline(b)}</li>`), '</ul>');
    for (const t of s.tables) {
      body.push('<div class="scroll"><table>', `<thead><tr>${t.headers.map((h) => `<th>${htmlEscape(h)}</th>`).join('')}</tr></thead>`, '<tbody>');
      for (const r of t.rows) body.push(`<tr>${r.map((c, i) => `<td${i === 0 ? ' class="first"' : ''}>${inline(c)}</td>`).join('')}</tr>`);
      body.push('</tbody></table></div>');
    }
    for (const c of s.charts) body.push(`<figure>${c.svg}</figure>`);
    body.push('</section>');
  }
  body.push(`<footer><ul>${doc.footer.map((f) => `<li>${htmlEscape(f)}</li>`).join('')}</ul></footer>`);
  return `<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${htmlEscape(doc.title)}</title>
<style>
:root{--ink:#1c2430;--blue:#1f3a5f;--line:#d9dee6;--soft:#f5f7fa;--accent:#f0a030}
*{box-sizing:border-box}
body{margin:0;background:#fff;color:var(--ink);font-family:'Noto Sans TC','PingFang TC','Microsoft JhengHei',system-ui,sans-serif;line-height:1.7;font-size:16px}
main{max-width:900px;margin:0 auto;padding:24px 16px 64px}
h1{color:var(--blue);font-size:26px;margin:8px 0 4px}
.sub{color:#5b6675;margin:0 0 8px;font-size:14px}
h2{color:var(--blue);font-size:20px;margin:36px 0 8px;padding-top:16px;border-top:3px solid var(--blue)}
.lead{font-weight:700;background:var(--soft);border-left:4px solid var(--accent);padding:10px 14px;margin:8px 0 12px}
ul{padding-left:22px;margin:8px 0}
li{margin:4px 0}
.scroll{overflow-x:auto;margin:14px 0}
table{border-collapse:collapse;font-size:14px;min-width:100%}
th{background:var(--blue);color:#fff;text-align:right;padding:6px 10px;white-space:nowrap}
th:first-child{text-align:left}
td{border-bottom:1px solid var(--line);padding:6px 10px;text-align:right;vertical-align:top}
td.first{text-align:left;white-space:nowrap;font-weight:600}
figure{margin:16px 0;overflow-x:auto}
figure svg{max-width:100%;height:auto}
a{color:#1a5fb4}
footer{margin-top:40px;padding-top:12px;border-top:1px solid var(--line);color:#5b6675;font-size:13px}
@media print{h2{break-after:avoid}figure,table{break-inside:avoid}}
</style>
</head>
<body><main>
${body.join('\n')}
</main></body>
</html>
`;
}

export function chartsOf(doc: ReportDoc): Chart[] {
  return doc.sections.flatMap((s) => s.charts);
}
