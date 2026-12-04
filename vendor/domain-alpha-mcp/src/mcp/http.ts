#!/usr/bin/env node
/**
 * 遠端用：Streamable HTTP。ChatGPT 與 claude.ai 的自訂連接器只吃網址，所以要用這個模式部署。
 *   POST /mcp                 單一工作區（本機自用）
 *   POST /u/<金鑰>/mcp         每個金鑰一個獨立工作區（家人或朋友各用一把）
 *   GET  /files/...           報告檔（HTML、Excel），讓對話裡的連結打得開
 * 環境變數：PORT（預設 3333）、HOST（預設 127.0.0.1）、PUBLIC_URL、DOMAIN_ALPHA_KEYS（逗號分隔；設了就只接受這些金鑰）
 */
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import express, { type Request, type Response } from 'express';
import path from 'node:path';
import { createContext, type Ctx } from '../core/workflow.js';
import { SERVER_VERSION, buildServer } from './server.js';

const PORT = Number(process.env.PORT ?? 3333);
const HOST = process.env.HOST ?? '127.0.0.1';
// RENDER_EXTERNAL_URL：Render 會自動帶入服務的對外網址，省掉手動設定 PUBLIC_URL
const PUBLIC_URL = (process.env.PUBLIC_URL ?? process.env.RENDER_EXTERNAL_URL ?? `http://localhost:${PORT}`).replace(/\/$/, '');
const KEYS = (process.env.DOMAIN_ALPHA_KEYS ?? '')
  .split(',')
  .map((k) => k.trim())
  .filter(Boolean);

const validKey = (key: string): boolean => /^[A-Za-z0-9_-]{8,64}$/.test(key) && (KEYS.length === 0 || KEYS.includes(key));

function contextFor(key: string | undefined): Ctx {
  const ctx = createContext({ userKey: key });
  const prefix = key ? `${PUBLIC_URL}/u/${key}/files` : `${PUBLIC_URL}/files`;
  ctx.linkFor = (abs) => {
    const rel = path.relative(ctx.ws.root, abs);
    return rel.startsWith('..') ? abs : `${prefix}/${rel.split(path.sep).map(encodeURIComponent).join('/')}`;
  };
  return ctx;
}

async function handleMcp(req: Request, res: Response, key: string | undefined): Promise<void> {
  // 無狀態：每個請求建一組伺服器與傳輸，研究進度存在工作區的檔案裡，不靠連線記憶
  const server = buildServer(contextFor(key));
  const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined });
  res.on('close', () => {
    void transport.close();
    void server.close();
  });
  await server.connect(transport);
  await transport.handleRequest(req, res, req.body);
}

const methodNotAllowed = (_req: Request, res: Response): void => {
  res.status(405).json({ jsonrpc: '2.0', error: { code: -32000, message: 'Method not allowed. Use POST.' }, id: null });
};

function sendFile(res: Response, ctx: Ctx, parts: string[]): void {
  const file = path.resolve(ctx.ws.root, ...parts);
  const rel = path.relative(ctx.ws.root, file);
  if (rel.startsWith('..') || path.isAbsolute(rel) || !/\.(html|md|svg|xlsx)$/.test(file) || parts.some((p) => p.startsWith('.'))) {
    res.status(404).send('Not found');
    return;
  }
  res.sendFile(file, (err) => {
    if (err && !res.headersSent) res.status(404).send('Not found');
  });
}

const app = express();
app.use(express.json({ limit: '2mb' }));

app.get('/healthz', (_req, res) => {
  res.json({ ok: true, name: 'domain-alpha', version: SERVER_VERSION });
});

app.post('/mcp', (req, res) => {
  if (KEYS.length) {
    res.status(401).json({ jsonrpc: '2.0', error: { code: -32001, message: 'This server requires a personal URL: /u/<key>/mcp' }, id: null });
    return;
  }
  handleMcp(req, res, undefined).catch(() => {
    if (!res.headersSent) res.status(500).json({ jsonrpc: '2.0', error: { code: -32603, message: 'Internal error' }, id: null });
  });
});
app.get('/mcp', methodNotAllowed);
app.delete('/mcp', methodNotAllowed);

app.post('/u/:key/mcp', (req, res) => {
  const key = String(req.params.key);
  if (!validKey(key)) {
    res.status(401).json({ jsonrpc: '2.0', error: { code: -32001, message: 'Unknown key' }, id: null });
    return;
  }
  handleMcp(req, res, key).catch(() => {
    if (!res.headersSent) res.status(500).json({ jsonrpc: '2.0', error: { code: -32603, message: 'Internal error' }, id: null });
  });
});
app.get('/u/:key/mcp', methodNotAllowed);
app.delete('/u/:key/mcp', methodNotAllowed);

app.get('/files/:ticker/:file', (req, res) => {
  if (KEYS.length) {
    res.status(404).send('Not found');
    return;
  }
  sendFile(res, contextFor(undefined), [String(req.params.ticker), String(req.params.file)]);
});
app.get('/u/:key/files/:ticker/:file', (req, res) => {
  const key = String(req.params.key);
  if (!validKey(key)) {
    res.status(404).send('Not found');
    return;
  }
  sendFile(res, contextFor(key), [String(req.params.ticker), String(req.params.file)]);
});

app.get('/', (_req, res) => {
  res.type('html').send(`<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Domain Alpha</title>
<style>body{font-family:'Noto Sans TC','PingFang TC',system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;line-height:1.8;color:#1c2430}h1{color:#1f3a5f}code{background:#f5f7fa;padding:2px 6px;border-radius:4px;word-break:break-all}li{margin:6px 0}</style></head><body>
<h1>Domain Alpha</h1>
<p><strong>把你的產業經驗變成一個可以用數字回答、可以和財報對帳的投資問題。</strong></p>
<p>這是一個 MCP 伺服器。把下面的網址加進 Claude 或 ChatGPT 的自訂連接器，然後對它說「幫我研究 NVDA」或「幫我研究 2330」（支援美股與台股）。</p>
<ul>
<li>連接器網址：<code>${PUBLIC_URL}${KEYS.length ? '/u/你的金鑰/mcp' : '/mcp'}</code></li>
<li>它會做的事：抓財報與市場預期、算出不加看法的基準數字、用白話問你問題、把你的答案算成數字、財報後對帳。</li>
<li>它不會做的事：給買賣建議。</li>
</ul>
<p>版本 ${SERVER_VERSION}</p>
</body></html>`);
});

app.listen(PORT, HOST, () => {
  console.error(`Domain Alpha MCP（HTTP）已啟動：${PUBLIC_URL}${KEYS.length ? '/u/<金鑰>/mcp' : '/mcp'}（綁定 ${HOST}:${PORT}）`);
});
