/**
 * 第一步給使用者看的內容：只放事實，讓他自己判斷要研究哪一題。
 * 順序固定：簡明損益表 → 各部門損益 → 上一季法說會分析師問了什麼 → 只問一題（沿用分析師的主題，還是自己提）。
 * 這裡不放任何推論、建議或「值得研究的爭點」；那些是使用者的判斷，不是助理的。
 */
import { loc, money, useCurrency } from '../core/money.js';
import { pctStr, usdM, type Snapshot } from '../core/workflow.js';

export type FirstStepInput = Pick<Snapshot, 'caseFile' | 'fundamentals' | 'model' | 'nextEarnings'>;

export interface FirstStep {
  /** 原樣拿給使用者看的文字 */
  text: string;
  /** 還沒備齊的段落；空陣列代表可以直接拿給使用者 */
  missing: string[];
  /** 分析師問最多的主題（最多三個），給選題用 */
  topTopics: string[];
}

const n2 = (v: number | null | undefined): string => (v === null || v === undefined || !Number.isFinite(v) ? '尚無資料' : v.toFixed(2));
const ratio = (a: number | null | undefined, b: number | null | undefined): number | null => (a === null || a === undefined || !b ? null : a / b);
const table = (headers: string[], rows: string[][]): string =>
  [`| ${headers.join(' | ')} |`, `| ${headers.map(() => '---').join(' | ')} |`, ...rows.map((r) => `| ${r.join(' | ')} |`)].join('\n');

/** 「3Q26」→ 去年同季「3Q25」 */
export function yearAgoLabel(label: string): string | null {
  const m = /^(\d)Q(\d{2})$/.exec(label);
  if (!m) return null;
  const yy = Number(m[2]) - 1;
  return yy < 0 ? null : `${m[1]}Q${String(yy).padStart(2, '0')}`;
}

function incomeStatement(s: FirstStepInput): string[] {
  const f = s.fundamentals;
  const hist = f.quarters.slice(-5);
  const next = s.model.forecast[0];
  const byLabel = new Map(f.quarters.map((q) => [q.label, q]));
  const yoy = (label: string, revenue: number | null): string => {
    const prev = byLabel.get(yearAgoLabel(label) ?? '')?.revenue ?? null;
    return revenue !== null && prev ? pctStr(revenue / prev - 1) : '尚無資料';
  };
  const headers = ['項目', ...hist.map((q) => `${q.label}${q.provisional ? '（暫估）' : ''}`), ...(next ? [`${next.label}（下一季起點）`] : [])];
  const row = (name: string, a: (q: (typeof hist)[number]) => string, b: string): string[] => [name, ...hist.map(a), ...(next ? [b] : [])];
  const rows = [
    row('營收', (q) => usdM(q.revenue), next ? usdM(next.revenue.value) : ''),
    row('營收年增', (q) => yoy(q.label, q.revenue), next ? pctStr(next.yoy) : ''),
    row('毛利率', (q) => pctStr(ratio(q.grossProfit, q.revenue)), '尚無資料'),
    row('營業利益', (q) => usdM(q.opIncome), next ? usdM(next.revenue.value * next.opMargin.value) : ''),
    row('營業利益率', (q) => pctStr(ratio(q.opIncome, q.revenue)), next ? pctStr(next.opMargin.value) : ''),
    row('淨利', (q) => usdM(q.netIncome), '尚無資料'),
    row('每股盈餘（GAAP，美元）', (q) => n2(q.epsDiluted), next ? n2(next.eps.value) : ''),
    row('分析師預期的每股盈餘（美元）', () => '—', next?.consensusEps ? n2(next.consensusEps.value) : '尚無資料'),
  ];
  const out = [`## 1. 財務指標與簡明損益表（金額單位：${money().unit}）`, '', table(headers, rows), ''];
  if (next) out.push(`- 下一季的營收起點來自：${next.revenueBasis}。`);
  if (next?.guidanceRevenue) out.push(`- 公司財測：${next.label} 營收 ${usdM(next.guidanceRevenue.low)}–${usdM(next.guidanceRevenue.high)}（${next.guidanceRevenue.source}）。`);
  if (next?.consensusRevenue) out.push(`- 賣方營收共識：${next.label} ${usdM(next.consensusRevenue.value)}（${next.consensusRevenue.source}）。`);
  if (next?.consensusEps) out.push(`- 分析師預期來源：${next.consensusEps.source}${next.consensusEps.analysts ? `，${next.consensusEps.analysts} 位` : ''}。`);
  if (s.nextEarnings) out.push(`- 下一次財報：約 ${s.nextEarnings.date}（${s.nextEarnings.basis}）。`);
  if (s.model.limitedHistory) out.push(`- 這家公司的季度財報只有 ${f.quarters.length} 季，下一季的數字是沿用最近一季，不是推估。`);
  return out;
}

function segmentSection(s: FirstStepInput): { lines: string[]; ok: boolean } {
  const seg = s.caseFile.segments;
  const head = '## 2. 各部門的營收與獲利';
  if (!seg || seg.names.length === 0) return { lines: [head, '', '尚無資料：公司的部門別數字還沒有記錄。'], ok: false };
  const order = s.fundamentals.quarters.map((q) => q.label);
  const has = (label: string): boolean => seg.names.some((n) => seg.values[n]?.[label] !== undefined);
  const latest = [...order].reverse().find(has) ?? Object.keys(seg.values[seg.names[0]] ?? {}).sort().at(-1);
  if (!latest) return { lines: [head, '', '尚無資料：部門別數字沒有對得上的季別。'], ok: false };
  const total = seg.names.reduce((sum, n) => sum + (seg.values[n]?.[latest] ?? 0), 0);
  const prevLabel = yearAgoLabel(latest);
  const rows = seg.names.map((n) => {
    const rev = seg.values[n]?.[latest] ?? null;
    const prev = prevLabel ? (seg.values[n]?.[prevLabel] ?? null) : null;
    const oi = seg.opIncome?.[n]?.[latest] ?? null;
    return [n, usdM(rev), pctStr(ratio(rev, total)), rev !== null && prev ? pctStr(rev / prev - 1) : '尚無資料', oi === null ? '尚無資料' : usdM(oi), pctStr(ratio(oi, rev))];
  });
  const lines = [head, '', `${latest}（金額單位：${money().unit}）`, '', table(['部門', '營收', '占比', '年增', '營業利益', '營業利益率'], rows), ''];
  for (const n of seg.names) {
    const labels = Object.keys(seg.values[n] ?? {}).sort((a, b) => order.indexOf(a) - order.indexOf(b) || a.localeCompare(b));
    const known = labels.filter((l) => order.includes(l) || labels.length <= 8).slice(-6);
    if (known.length > 1) lines.push(`- ${n} 各季營收：${known.map((l) => `${l} ${usdM(seg.values[n][l])}`).join(' → ')}`);
  }
  lines.push(`- 來源：${seg.source}（${seg.date}）。`);
  return { lines, ok: true };
}

function topicSection(s: FirstStepInput): { lines: string[]; ok: boolean; top: string[] } {
  const head = '## 3. 上一季法說會，分析師問了什麼';
  const topics = [...(s.caseFile.qaTopics ?? [])].sort((a, b) => b.count - a.count);
  if (topics.length === 0) return { lines: [head, '', '尚無資料：上一季法說會的提問還沒有整理。'], ok: false, top: [] };
  const lines = [head, '', '被問越多次的主題，通常就是市場最沒把握的地方。', ''];
  topics.forEach((t, i) => lines.push(`${i + 1}. ${t.topic}（${t.count} 次）${t.examples[0] ? `：${t.examples[0]}` : ''}`));
  return { lines, ok: true, top: topics.slice(0, 3).map((t) => t.topic) };
}

export function firstStep(s: FirstStepInput): FirstStep {
  useCurrency(s.fundamentals.profile.currency);
  const seg = segmentSection(s);
  const topics = topicSection(s);
  const missing = [...(seg.ok ? [] : ['各部門的營收與營業利益']), ...(topics.ok ? [] : ['上一季法說會分析師的提問'])];
  const earlier = s.caseFile.questions.at(-1);
  const ask = [
    '## 4. 你要研究哪一個問題？',
    '',
    ...(topics.top.length
      ? [`A. 沿用分析師問最多的主題：${topics.top.map((t, i) => `（${i + 1}）${t}`).join('、')}，選一個。`, 'B. 你自己注意到、覺得重要的問題：用你自己的話說就可以。']
      : ['分析師的提問還沒有整理出來，所以這一題目前沒有現成的選項。', '請用你自己的話，說一個你注意到、覺得重要的問題。']),
    ...(earlier ? ['', `你上次選的題目是：「${earlier.question}」。要接著做，也可以直接說。`] : []),
    '',
    '選好之後，下一步才是把這個問題定義清楚，並把答案的數字壓成一個區間。',
  ];
  const text = [`# ${s.fundamentals.profile.name}（${s.caseFile.ticker}）第一步：先看數字，再選題`, '', ...incomeStatement(s), '', ...seg.lines, '', ...topics.lines, '', ...ask].join('\n');
  return { text: loc(text), missing, topTopics: topics.top };
}
