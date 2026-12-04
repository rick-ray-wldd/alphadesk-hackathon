import { mkdir, readFile, readdir, rename, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import type { ChainResult, ChainSpec } from './chain.js';
import type { Ledger } from './ledger.js';
import type { ScenarioInput } from './valuation.js';
import type { AssumptionOverride, Evidence, Lang, SegmentHistory } from './types.js';

export interface CoreQuestion {
  id: string;
  /** 使用者的原話，不改題目 */
  question: string;
  /** 第一性原理的定義：關鍵詞最基本的意思 */
  definition: string;
  /** 量得到的量法，以及為什麼這個量法等於那個意思 */
  metric: string;
  unit: string;
  countsAsAnswer: string;
  notAnAnswer: string;
  /** 這題的答案接到模型的哪個假設（例 revenue、segment:Data Center、op_margin） */
  linkedAssumption?: { key: string; period: string };
  /** 題目怎麼來的：沿用分析師問最多的主題，或使用者自己提 */
  chosenBy?: 'analyst_topic' | 'user_own';
  /** 使用者選題時說的原話 */
  userWords?: string;
  analystTopic?: string;
  chain?: ChainSpec;
  result?: ChainResult;
  /** 使用者的回答：一句話，含是或否、原因、量化數字 */
  answer?: string;
  /** 看到什麼就代表這個答案錯了 */
  falsifier?: string;
  createdAt: string;
  updatedAt: string;
}

export interface QaTopic {
  topic: string;
  count: number;
  examples: string[];
}

/** 新公司的基本功課：由對話端的 AI 查資料後寫下來，報告會用到 */
export interface CompanyPrimer {
  /** 這家公司靠什麼賺錢 */
  business: string;
  /** 在產業鏈的哪個位置、主要對手與客戶 */
  industryPosition: string;
  glossary: { term: string; english?: string; meaning: string }[];
  sources: string[];
  updatedAt: string;
}

export interface CaseFile {
  version: 1;
  ticker: string;
  name: string;
  language: Lang;
  createdAt: string;
  updatedAt: string;
  /** 使用者和這家公司、這個產業的關係，以及他親眼看到的事 */
  edge?: { relationship: string; observations: string[] };
  segments?: SegmentHistory;
  evidence: Evidence[];
  questions: CoreQuestion[];
  overrides: AssumptionOverride[];
  scenarios?: ScenarioInput;
  qaTopics?: QaTopic[];
  /** 最近一次把「第一步」內容產出給使用者的時間；用來擋住助理沒等使用者選題就往下做 */
  firstStepShownAt?: string;
  primer?: CompanyPrimer;
  /** 最近一次備料時推算的下一次財報日 */
  nextEarnings?: { date: string; basis: string };
  /** 上一次例行更新時的數字，用來說明「和上次比變了什麼」 */
  lastRun?: { at: string; period: string; revenue: number; eps: number | null; consensusEps: number | null };
}

export interface Workspace {
  root: string;
  cacheDir: string;
}

/**
 * 工作區：預設在使用者家目錄的 DomainAlpha 資料夾，全部是一般檔案（JSON、Markdown、HTML、Excel）。
 * 想放進自己的筆記軟體（例如 Obsidian）就把 DOMAIN_ALPHA_HOME 指到那個資料夾，不需要任何外掛。
 */
export function resolveWorkspace(root?: string, userKey?: string): Workspace {
  // 空字串視為沒設定（安裝包沒填設定值時會傳空字串）
  const base = root || process.env.DOMAIN_ALPHA_HOME || path.join(os.homedir(), 'DomainAlpha');
  const safeKey = userKey ? userKey.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64) : '';
  return {
    root: safeKey ? path.join(base, 'users', safeKey) : base,
    cacheDir: path.join(base, '.cache'),
  };
}

export function caseDir(ws: Workspace, ticker: string): string {
  return path.join(ws.root, ticker.toUpperCase().replace(/[^A-Z0-9-]/g, ''));
}

async function writeAtomic(file: string, body: string): Promise<void> {
  await mkdir(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.tmp`;
  await writeFile(tmp, body, 'utf8');
  await rename(tmp, file);
}

async function readJson(file: string): Promise<unknown> {
  try {
    return JSON.parse(await readFile(file, 'utf8')) as unknown;
  } catch {
    return null;
  }
}

export async function loadCase(ws: Workspace, ticker: string): Promise<CaseFile | null> {
  const raw = await readJson(path.join(caseDir(ws, ticker), 'case.json'));
  if (raw && typeof raw === 'object' && 'ticker' in raw && 'evidence' in raw) return raw as CaseFile;
  return null;
}

export function newCase(ticker: string, name: string, language: Lang): CaseFile {
  const now = new Date().toISOString();
  return { version: 1, ticker, name, language, createdAt: now, updatedAt: now, evidence: [], questions: [], overrides: [] };
}

export async function saveCase(ws: Workspace, c: CaseFile): Promise<void> {
  c.updatedAt = new Date().toISOString();
  await writeAtomic(path.join(caseDir(ws, c.ticker), 'case.json'), JSON.stringify(c, null, 2));
}

export async function listCases(ws: Workspace): Promise<CaseFile[]> {
  let names: string[];
  try {
    names = await readdir(ws.root);
  } catch {
    return [];
  }
  const out: CaseFile[] = [];
  for (const n of names) {
    if (n.startsWith('.') || n === 'users') continue;
    const c = await loadCase(ws, n);
    if (c) out.push(c);
  }
  return out.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

export async function loadLedger(ws: Workspace): Promise<Ledger> {
  const raw = await readJson(path.join(ws.root, 'ledger.json'));
  if (raw && typeof raw === 'object' && 'entries' in raw && Array.isArray((raw as Ledger).entries)) return raw as Ledger;
  return { version: 1, entries: [] };
}

export async function saveLedger(ws: Workspace, ledger: Ledger): Promise<void> {
  await writeAtomic(path.join(ws.root, 'ledger.json'), JSON.stringify(ledger, null, 2));
}

export async function writeArtifact(ws: Workspace, ticker: string, name: string, body: string | Uint8Array): Promise<string> {
  // ticker 給 '.' 表示寫在工作區根目錄（例如每日摘要）
  const file = ticker === '.' ? path.join(ws.root, name) : path.join(caseDir(ws, ticker), name);
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, body);
  return file;
}

let idCounter = 0;
export function newId(prefix: string): string {
  idCounter += 1;
  return `${prefix}_${Date.now().toString(36)}${idCounter.toString(36)}`;
}
