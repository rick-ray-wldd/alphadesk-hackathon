/** 不依賴任何繪圖套件的 SVG 圖：深藍是實際值，橘黃是預估，數值直接標在圖上，圖下一行寫來源。 */

const BLUE = '#1f3a5f';
const ORANGE = '#f0a030';
const GREY = '#8a94a3';
const FONT = `'Noto Sans TC','PingFang TC','Microsoft JhengHei','Heiti TC',sans-serif`;
const W = 760;
const H = 400;

const esc = (s: string): string => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

function frame(title: string, source: string, body: string, height = H): string {
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${height}" width="${W}" height="${height}" font-family="${FONT}" role="img" aria-label="${esc(title)}">`,
    `<rect width="${W}" height="${height}" fill="#ffffff"/>`,
    `<text x="24" y="32" font-size="18" font-weight="700" fill="${BLUE}">${esc(title)}</text>`,
    body,
    `<text x="24" y="${height - 12}" font-size="11" fill="${GREY}">${esc(source)}</text>`,
    '</svg>',
  ].join('\n');
}

export interface Bar {
  label: string;
  value: number;
  forecast?: boolean;
  low?: number;
  high?: number;
  /** 標在柱子上方的文字；不給就用 value */
  text?: string;
}

export function barChart(title: string, bars: Bar[], source: string, opts: { note?: string; unit?: string } = {}): string {
  const left = 40;
  const right = W - 24;
  const top = 70;
  const bottom = H - 70;
  const max = Math.max(...bars.map((b) => Math.max(b.value, b.high ?? 0)), 1e-9);
  const min = Math.min(0, ...bars.map((b) => Math.min(b.value, b.low ?? b.value)));
  const span = max - min || 1;
  const y = (v: number): number => bottom - ((v - min) / span) * (bottom - top);
  const slot = (right - left) / Math.max(bars.length, 1);
  const bw = Math.min(slot * 0.62, 64);
  const parts: string[] = [];
  parts.push(`<line x1="${left}" y1="${y(0)}" x2="${right}" y2="${y(0)}" stroke="${GREY}" stroke-width="1"/>`);
  bars.forEach((b, i) => {
    const cx = left + slot * (i + 0.5);
    const y0 = y(Math.max(b.value, 0));
    const h = Math.abs(y(b.value) - y(0));
    const fill = b.forecast ? ORANGE : BLUE;
    parts.push(`<rect x="${(cx - bw / 2).toFixed(1)}" y="${y0.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(h, 0.5).toFixed(1)}" fill="${fill}" rx="2"/>`);
    if (b.low !== undefined && b.high !== undefined) {
      parts.push(`<line x1="${cx}" y1="${y(b.low).toFixed(1)}" x2="${cx}" y2="${y(b.high).toFixed(1)}" stroke="#7a4b00" stroke-width="1.5"/>`);
      parts.push(`<line x1="${cx - 6}" y1="${y(b.low).toFixed(1)}" x2="${cx + 6}" y2="${y(b.low).toFixed(1)}" stroke="#7a4b00" stroke-width="1.5"/>`);
      parts.push(`<line x1="${cx - 6}" y1="${y(b.high).toFixed(1)}" x2="${cx + 6}" y2="${y(b.high).toFixed(1)}" stroke="#7a4b00" stroke-width="1.5"/>`);
    }
    const labelY = (b.high !== undefined ? y(b.high) : y0) - 6;
    parts.push(`<text x="${cx}" y="${labelY.toFixed(1)}" font-size="11" text-anchor="middle" fill="#222">${esc(b.text ?? fmtNum(b.value))}</text>`);
    parts.push(`<text x="${cx}" y="${bottom + 18}" font-size="11" text-anchor="middle" fill="#444">${esc(b.label)}</text>`);
  });
  const legendY = 54;
  parts.push(`<rect x="24" y="${legendY - 10}" width="12" height="12" fill="${BLUE}"/><text x="42" y="${legendY}" font-size="11" fill="#444">實際</text>`);
  parts.push(`<rect x="84" y="${legendY - 10}" width="12" height="12" fill="${ORANGE}"/><text x="102" y="${legendY}" font-size="11" fill="#444">預估（細線是 80% 區間）</text>`);
  if (opts.unit) parts.push(`<text x="${right}" y="${legendY}" font-size="11" text-anchor="end" fill="#444">單位：${esc(opts.unit)}</text>`);
  if (opts.note) parts.push(`<text x="24" y="${H - 34}" font-size="12" fill="${BLUE}" font-weight="600">${esc(opts.note)}</text>`);
  return frame(title, source, parts.join('\n'));
}

export function donutChart(title: string, slices: { label: string; value: number }[], source: string): string {
  const total = slices.reduce((s, x) => s + x.value, 0) || 1;
  const cx = W / 2;
  const cy = 215;
  const r1 = 130;
  const r0 = 72;
  const palette = [BLUE, '#3d6a9e', '#6f9bc8', '#a9c4e2', ORANGE, '#f6c777', GREY, '#c5cbd3'];
  let a = -Math.PI / 2;
  const parts: string[] = [];
  slices.forEach((s, i) => {
    const frac = s.value / total;
    const b = a + frac * Math.PI * 2;
    const large = frac > 0.5 ? 1 : 0;
    const p = (r: number, ang: number): string => `${(cx + r * Math.cos(ang)).toFixed(1)} ${(cy + r * Math.sin(ang)).toFixed(1)}`;
    parts.push(`<path d="M ${p(r1, a)} A ${r1} ${r1} 0 ${large} 1 ${p(r1, b)} L ${p(r0, b)} A ${r0} ${r0} 0 ${large} 0 ${p(r0, a)} Z" fill="${palette[i % palette.length]}" stroke="#fff" stroke-width="1.5"/>`);
    const midA = (a + b) / 2;
    if (frac >= 0.04) {
      // 數字放環內，名稱放環外
      parts.push(`<text x="${(cx + ((r0 + r1) / 2) * Math.cos(midA)).toFixed(1)}" y="${(cy + ((r0 + r1) / 2) * Math.sin(midA) + 4).toFixed(1)}" font-size="12" text-anchor="middle" fill="#fff" font-weight="700">${(frac * 100).toFixed(0)}%</text>`);
    }
    const lx = cx + (r1 + 18) * Math.cos(midA);
    const ly = cy + (r1 + 18) * Math.sin(midA) + 4;
    parts.push(`<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" font-size="12" text-anchor="${Math.cos(midA) >= 0 ? 'start' : 'end'}" fill="#222">${esc(s.label)}</text>`);
    a = b;
  });
  return frame(title, source, parts.join('\n'));
}

export interface RiverPoint {
  date: string;
  price: number;
  bands: number[];
}

/** 河流圖：股價線，加上「歷史各分位倍數 × 當時的每股營收」畫出的帶狀區間 */
export function riverChart(title: string, points: RiverPoint[], bandLabels: string[], source: string): string {
  const left = 52;
  const right = W - 96;
  const top = 60;
  const bottom = H - 56;
  if (points.length < 2) return frame(title, source, `<text x="24" y="120" font-size="13" fill="#444">資料不足，無法畫圖</text>`);
  const all = points.flatMap((p) => [p.price, ...p.bands]).filter((v) => Number.isFinite(v) && v > 0);
  const max = Math.max(...all);
  const min = Math.min(...all);
  const x = (i: number): number => left + (i / (points.length - 1)) * (right - left);
  const y = (v: number): number => bottom - ((v - min) / (max - min || 1)) * (bottom - top);
  const parts: string[] = [];
  const shades = ['#dbe6f3', '#bcd1e8', '#bcd1e8', '#dbe6f3'];
  const nb = bandLabels.length;
  for (let b = 0; b < nb - 1; b++) {
    const up = points.map((p, i) => `${x(i).toFixed(1)},${y(p.bands[b + 1]).toFixed(1)}`);
    const down = points.map((p, i) => `${x(i).toFixed(1)},${y(p.bands[b]).toFixed(1)}`).reverse();
    parts.push(`<polygon points="${[...up, ...down].join(' ')}" fill="${shades[b % shades.length]}" opacity="0.9"/>`);
  }
  for (let b = 0; b < nb; b++) {
    const lastP = points[points.length - 1];
    parts.push(`<text x="${right + 6}" y="${(y(lastP.bands[b]) + 4).toFixed(1)}" font-size="10" fill="${BLUE}">${esc(bandLabels[b])}</text>`);
  }
  parts.push(`<polyline points="${points.map((p, i) => `${x(i).toFixed(1)},${y(p.price).toFixed(1)}`).join(' ')}" fill="none" stroke="${ORANGE}" stroke-width="2.2"/>`);
  const lastP = points[points.length - 1];
  parts.push(`<circle cx="${x(points.length - 1).toFixed(1)}" cy="${y(lastP.price).toFixed(1)}" r="3.5" fill="${ORANGE}"/>`);
  parts.push(`<text x="${(x(points.length - 1) - 6).toFixed(1)}" y="${(y(lastP.price) - 8).toFixed(1)}" font-size="11" text-anchor="end" fill="#7a4b00" font-weight="700">股價 ${lastP.price.toFixed(2)}</text>`);
  for (const frac of [0, 0.5, 1]) {
    const idx = Math.round(frac * (points.length - 1));
    parts.push(`<text x="${x(idx).toFixed(1)}" y="${bottom + 16}" font-size="10" text-anchor="middle" fill="#444">${points[idx].date}</text>`);
  }
  for (const v of [min, (min + max) / 2, max]) {
    parts.push(`<text x="${left - 6}" y="${(y(v) + 4).toFixed(1)}" font-size="10" text-anchor="end" fill="#444">${v.toFixed(0)}</text>`);
    parts.push(`<line x1="${left}" y1="${y(v).toFixed(1)}" x2="${right}" y2="${y(v).toFixed(1)}" stroke="#eef1f5" stroke-width="1"/>`);
  }
  return frame(title, source, parts.join('\n'));
}

/** 龍捲風圖：每個輸入從下緣到上緣，答案會動多少 */
export function tornadoChart(title: string, rows: { label: string; low: number; high: number }[], base: number, source: string): string {
  const shown = rows.slice(0, 8);
  const height = 110 + shown.length * 34;
  const left = 230;
  const right = W - 60;
  const vals = shown.flatMap((r) => [r.low, r.high]).concat(base);
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const x = (v: number): number => left + ((v - min) / (max - min || 1)) * (right - left);
  const parts: string[] = [];
  shown.forEach((r, i) => {
    const yy = 64 + i * 34;
    const a = x(Math.min(r.low, r.high));
    const b = x(Math.max(r.low, r.high));
    parts.push(`<text x="${left - 10}" y="${yy + 15}" font-size="12" text-anchor="end" fill="#222">${esc(r.label.length > 18 ? `${r.label.slice(0, 17)}…` : r.label)}</text>`);
    parts.push(`<rect x="${a.toFixed(1)}" y="${yy}" width="${Math.max(b - a, 1).toFixed(1)}" height="22" fill="${i === 0 ? ORANGE : BLUE}" rx="2"/>`);
    parts.push(`<text x="${(a - 4).toFixed(1)}" y="${yy + 15}" font-size="10" text-anchor="end" fill="#444">${fmtNum(Math.min(r.low, r.high))}</text>`);
    parts.push(`<text x="${(b + 4).toFixed(1)}" y="${yy + 15}" font-size="10" fill="#444">${fmtNum(Math.max(r.low, r.high))}</text>`);
  });
  parts.push(`<line x1="${x(base).toFixed(1)}" y1="56" x2="${x(base).toFixed(1)}" y2="${64 + shown.length * 34}" stroke="#222" stroke-dasharray="4 3"/>`);
  parts.push(`<text x="${x(base).toFixed(1)}" y="52" font-size="11" text-anchor="middle" fill="#222">取用值 ${fmtNum(base)}</text>`);
  return frame(title, source, parts.join('\n'), height);
}

export function fmtNum(v: number): string {
  const a = Math.abs(v);
  if (a >= 1000) return v.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (a >= 100) return v.toFixed(0);
  if (a >= 10) return v.toFixed(1);
  return v.toFixed(2);
}
