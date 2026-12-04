/** 共用型別。金額一律用原始美元（不是百萬），顯示時才換單位。 */

import type { Currency } from './money.js';

export type Lang = 'zh-TW' | 'en';

export interface CompanyProfile {
  ticker: string;
  cik: string;
  name: string;
  sic: string;
  sicDescription: string;
  /** 會計年度結束月份 1–12 */
  fiscalYearEndMonth: number;
  /** 公司自己的財年標示 − 財年結束日所在的西元年（多數公司是 0） */
  fiscalYearOffset: number;
  exchanges: string[];
  /** 財報與股價的幣別 */
  currency: Currency;
  market: 'US' | 'TW';
  /** 抓股價用的代號（台股是 2330.TW 這種） */
  priceSymbol: string;
  website?: string;
  description?: string;
}

export interface FilingRef {
  form: string;
  filingDate: string;
  reportDate: string;
  items: string;
  accession: string;
  url: string;
}

/** 一季的財務數字。查不到的欄位是 null，不補零。 */
export interface QuarterRow {
  /** 期間結束日 YYYY-MM-DD */
  end: string;
  /** 對齊到月底後的 YYYY-MM，用來和外部資料（共識、驚喜）對期 */
  ym: string;
  fy: number;
  fq: number;
  /** 例：3Q26 */
  label: string;
  /** 這一季數字第一次公開的日期（回測用，避免偷看未來） */
  filed: string;
  /** 這一季營收是不是用「全年 − 前三季」推出來的 */
  derived: boolean;
  /** 財報已公布、但結構化資料還沒更新：營收等數字是暫時的推估值 */
  provisional?: boolean;
  revenue: number | null;
  grossProfit: number | null;
  opIncome: number | null;
  netIncome: number | null;
  epsDiluted: number | null;
  sharesDiluted: number | null;
  sbc: number | null;
  amortIntangibles: number | null;
  rnd: number | null;
  sga: number | null;
  cash: number | null;
  debt: number | null;
}

export interface Fundamentals {
  profile: CompanyProfile;
  quarters: QuarterRow[];
  /** 封面頁揭露的流通股數（最新一筆） */
  sharesOutstanding: number | null;
  filings: FilingRef[];
  /** 抓不到或有疑慮的地方，原樣交給使用者看 */
  warnings: string[];
  /** 每月公布的營收（台股才有） */
  monthlyRevenue?: MonthlyRevenue[];
}

export interface MonthlyRevenue {
  /** YYYY-MM */
  ym: string;
  revenue: number;
  published: string;
}

export interface PricePoint {
  date: string;
  close: number;
}

export interface PriceHistory {
  ticker: string;
  currency: string;
  name?: string;
  last: number | null;
  points: PricePoint[];
}

export interface EpsForecastRow {
  /** YYYY-MM（季末月份） */
  ym: string;
  mean: number;
  high: number | null;
  low: number | null;
  analysts: number | null;
  revisionsUp: number | null;
  revisionsDown: number | null;
}

export interface EpsSurpriseRow {
  ym: string;
  dateReported: string;
  actual: number;
  consensus: number | null;
  surprisePct: number | null;
}

export interface ConsensusData {
  source: string;
  fetchedAt: string;
  quarterlyEps: EpsForecastRow[];
  yearlyEps: EpsForecastRow[];
  surprises: EpsSurpriseRow[];
  /** 營收共識只有在設定 Alpha Vantage key、或由對話端記錄時才有 */
  quarterlyRevenue: RevenueEstimateRow[];
  yearlyRevenue: RevenueEstimateRow[];
}

export interface RevenueEstimateRow {
  ym: string;
  mean: number;
  high: number | null;
  low: number | null;
  analysts: number | null;
  source: string;
}

export interface NewsItem {
  title: string;
  link: string;
  published: string;
  source: string;
}

export type EvidenceKind = 'fact' | 'inference' | 'assumption';
export type SourceType = 'company' | 'sellside' | 'buyside' | 'own_experience' | 'news' | 'other';

/** 各方數字並列用：每個數字都記是誰說的、哪一天、在哪裡。 */
export interface Evidence {
  id: string;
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
  kind: EvidenceKind;
}

export interface Range {
  value: number;
  low: number;
  high: number;
}

export interface Assumption extends Range {
  key: string;
  label: string;
  unit: 'USD' | 'pct' | 'ratio' | 'shares' | 'USD/share';
  period: string;
  basis: string;
  kind: EvidenceKind;
  /** 需要使用者親自看：沒有數據、來源差很多、或對結果影響最大 */
  needsReview: boolean;
  reviewReason?: string;
  overridden?: boolean;
}

export interface AssumptionOverride {
  key: string;
  period: string;
  value: number;
  low?: number;
  high?: number;
  basis: string;
  setAt: string;
}

export interface SegmentHistory {
  /** 例：['Data Center', 'Gaming'] */
  names: string[];
  /** 每個業務在各季的營收（原始美元），鍵是季別標籤（例 3Q26） */
  values: Record<string, Record<string, number>>;
  /** 每個業務在各季的營業利益（有揭露才有） */
  opIncome?: Record<string, Record<string, number>>;
  keySegments: string[];
  source: string;
  date: string;
}
