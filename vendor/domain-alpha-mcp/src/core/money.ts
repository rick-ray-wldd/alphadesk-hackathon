/**
 * 幣別與顯示單位。美股用「百萬美元」，台股用「億元」。
 *
 * 目前的幣別是模組層級的狀態：每個「組字串」的函式一開始呼叫 useCurrency()，
 * 然後在同一段同步程式裡把字組完（中間不能有 await），所以多個請求交錯時不會互相影響。
 */
export type Currency = 'USD' | 'TWD';

interface MoneyFormat {
  currency: Currency;
  /** 顯示時除以多少 */
  div: number;
  /** 金額單位 */
  unit: string;
  /** 每股數字的單位 */
  perShare: string;
  /** record_evidence、set_assumptions 建議使用的單位代號 */
  inputUnit: string;
}

const FORMATS: Record<Currency, MoneyFormat> = {
  USD: { currency: 'USD', div: 1e6, unit: '百萬美元', perShare: '美元', inputUnit: 'usd_millions' },
  TWD: { currency: 'TWD', div: 1e8, unit: '億元', perShare: '元', inputUnit: 'twd_100m' },
};

let current: MoneyFormat = FORMATS.USD;

export function useCurrency(c: Currency | undefined): void {
  current = FORMATS[c ?? 'USD'];
}

export const money = (): MoneyFormat => current;

/** 把範本裡寫死的「百萬美元／美元」換成目前幣別的說法 */
export function loc(text: string): string {
  if (current.currency === 'USD') return text;
  return text.replaceAll('百萬美元', current.unit).replaceAll('美元', current.perShare).replaceAll('GAAP', 'IFRS');
}

/** 金額 → 目前幣別的顯示數字；小數位數依大小自動決定 */
export function fmtMoney(v: number | null | undefined, digits?: number): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '尚無資料';
  const x = v / current.div;
  const a = Math.abs(x);
  const d = digits ?? (a >= 100 ? 0 : a >= 10 ? 1 : 2);
  return x.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}

/** 股數一律用百萬股 */
export function fmtShares(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '尚無資料';
  return (v / 1e6).toLocaleString('en-US', { maximumFractionDigits: 0 });
}
