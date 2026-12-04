import { createHash } from 'node:crypto';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

export class HttpError extends Error {
  constructor(
    public readonly status: number,
    public readonly url: string,
    message?: string,
  ) {
    super(message ?? `資料來源 ${hostOf(url)} 回應 ${status}，暫時抓不到資料（${url.slice(0, 120)}）`);
    this.name = 'HttpError';
  }
}

export type FetchLike = (
  url: string,
  init: { headers: Record<string, string>; signal: AbortSignal },
) => Promise<{ ok: boolean; status: number; text(): Promise<string> }>;

export interface GetOptions {
  /** 快取有效時間（毫秒）；0 表示不用快取 */
  ttlMs?: number;
  headers?: Record<string, string>;
  timeoutMs?: number;
}

const HOUR = 3_600_000;
export const TTL = { short: HOUR / 2, day: 20 * HOUR, week: 7 * 24 * HOUR } as const;

/** 沒設定時用的通用識別字串。SEC 的 www.sec.gov 需要使用者自己設 SEC_USER_AGENT。 */
export const DEFAULT_USER_AGENT = 'domain-alpha-mcp/0.1 (open-source research tool)';

/** 每個主機兩次請求之間至少隔多久，避免對公開服務造成負擔 */
const MIN_GAP_MS: Record<string, number> = {
  'data.sec.gov': 220,
  'www.sec.gov': 220,
  'efts.sec.gov': 220,
  'api.nasdaq.com': 400,
  'query1.finance.yahoo.com': 400,
  'www.alphavantage.co': 1300,
  'api.finmindtrade.com': 450,
};

export class Http {
  private readonly lastCall = new Map<string, number>();
  private readonly queue = new Map<string, Promise<void>>();

  constructor(
    private readonly cacheDir: string,
    private readonly fetchImpl: FetchLike = globalThis.fetch as unknown as FetchLike,
    private readonly userAgent: string = process.env.DOMAIN_ALPHA_USER_AGENT ?? DEFAULT_USER_AGENT,
  ) {}

  /** SEC 要求自動化工具表明身分；有設 SEC_USER_AGENT 就用使用者自己的。 */
  private agentFor(host: string): string {
    if (host.endsWith('sec.gov') && process.env.SEC_USER_AGENT) return process.env.SEC_USER_AGENT;
    return this.userAgent;
  }

  private cachePath(url: string): string {
    const host = new URL(url).host.replace(/[^a-z0-9.-]/gi, '_');
    const hash = createHash('sha1').update(url).digest('hex').slice(0, 20);
    return path.join(this.cacheDir, host, `${hash}.txt`);
  }

  private async throttle(host: string): Promise<void> {
    const gap = MIN_GAP_MS[host] ?? 150;
    const prev = this.queue.get(host) ?? Promise.resolve();
    const next = prev.then(async () => {
      const wait = (this.lastCall.get(host) ?? 0) + gap - Date.now();
      if (wait > 0) await new Promise<void>((r) => setTimeout(r, wait));
      this.lastCall.set(host, Date.now());
    });
    this.queue.set(host, next);
    await next;
  }

  async getText(url: string, opts: GetOptions = {}): Promise<string> {
    const ttl = opts.ttlMs ?? TTL.day;
    const file = this.cachePath(url);
    if (ttl > 0) {
      try {
        const s = await stat(file);
        if (Date.now() - s.mtimeMs < ttl) return await readFile(file, 'utf8');
      } catch {
        // 沒有快取就往下抓
      }
    }
    const host = new URL(url).host;
    await this.throttle(host);
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), opts.timeoutMs ?? 30_000);
    try {
      const res = await this.fetchImpl(url, {
        headers: {
          'User-Agent': this.agentFor(host),
          Accept: 'application/json, text/xml, text/html;q=0.8, */*;q=0.5',
          ...opts.headers,
        },
        signal: ctrl.signal,
      });
      if (!res.ok) throw new HttpError(res.status, url);
      const body = await res.text();
      if (ttl > 0) {
        await mkdir(path.dirname(file), { recursive: true });
        await writeFile(file, body, 'utf8');
      }
      return body;
    } catch (err) {
      if (err instanceof HttpError) throw err;
      // 網路失敗時，過期的快取比沒有資料好
      try {
        return await readFile(file, 'utf8');
      } catch {
        const reason = err instanceof Error ? err.message : String(err);
        throw new HttpError(0, url, `無法連線 ${host}：${reason}`);
      }
    } finally {
      clearTimeout(timer);
    }
  }

  async getJson(url: string, opts: GetOptions = {}): Promise<unknown> {
    const text = await this.getText(url, opts);
    try {
      return JSON.parse(text) as unknown;
    } catch {
      throw new HttpError(0, url, `回傳的不是 JSON：${url}`);
    }
  }
}

/** 取物件欄位而不使用 any */
/** 使用者所在時區的今天（YYYY-MM-DD） */
export const today = (): string => new Intl.DateTimeFormat('sv-SE').format(new Date());

/** ISO 時間 → 使用者時區的日期 */
export const localDay = (iso: string): string => {
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? new Intl.DateTimeFormat('sv-SE').format(new Date(ms)) : iso.slice(0, 10);
};

export function field(obj: unknown, key: string): unknown {
  if (obj !== null && typeof obj === 'object' && key in obj) {
    return (obj as Record<string, unknown>)[key];
  }
  return undefined;
}

export function pathGet(obj: unknown, ...keys: string[]): unknown {
  let cur: unknown = obj;
  for (const k of keys) cur = field(cur, k);
  return cur;
}

export function asString(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : typeof v === 'number' ? String(v) : fallback;
}

export function asNumber(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string') {
    const n = Number(v.replace(/[$,%\s]/g, ''));
    if (v.trim() !== '' && Number.isFinite(n)) return n;
  }
  return null;
}

export function asArray(v: unknown): unknown[] {
  return Array.isArray(v) ? v : [];
}
