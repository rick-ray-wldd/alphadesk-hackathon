/**
 * 算式鏈：把一個核心問題拆成「幾個數字相加或相乘」，每個數字帶上下緣與來源。
 * 計算全部由程式做（語言模型不擅長算術），並回答三件事：
 * 1. 答案的區間多寬  2. 哪一步最弱（對答案影響最大）  3. 要讓答案等於某個目標（例如市場共識），某一步得是多少
 */
import type { EvidenceKind, Range } from './types.js';

export interface ChainStep {
  /** 英數與底線，供算式引用 */
  id: string;
  label: string;
  unit?: string;
  value?: number;
  low?: number;
  high?: number;
  source?: string;
  date?: string;
  kind?: EvidenceKind;
  /** 例："customers * penetration * price"；有 formula 就不看 value */
  formula?: string;
  /** 邏輯上不可能低於／高於的值（例：占比不可能超過 1） */
  hardMin?: number;
  hardMax?: number;
  note?: string;
}

export interface CrossCheck {
  label: string;
  value?: number;
  low?: number;
  high?: number;
  source: string;
}

export interface ChainSpec {
  steps: ChainStep[];
  /** 最終答案是哪一步 */
  output: string;
  crossChecks?: CrossCheck[];
}

export interface ChainStepResult {
  id: string;
  label: string;
  unit?: string;
  isInput: boolean;
  formula?: string;
  value: number;
  low: number;
  high: number;
  source?: string;
  kind?: EvidenceKind;
}

export interface Sensitivity {
  id: string;
  label: string;
  outputAtLow: number;
  outputAtHigh: number;
  swing: number;
  sharePct: number;
}

export interface ChainResult {
  ok: boolean;
  output: Range | null;
  unit?: string;
  steps: ChainStepResult[];
  sensitivity: Sensitivity[];
  weakest: { id: string; label: string; reason: string } | null;
  crossChecks: { label: string; low: number; high: number; source: string; overlaps: boolean }[];
  /** 和所有對得上的獨立來源取交集後的區間 */
  narrowed: Range | null;
  missing: string[];
  excluded: string[];
  errors: string[];
}

// ───────────── 運算式：遞迴下降解析，不使用 eval ─────────────

type Node =
  | { t: 'num'; v: number }
  | { t: 'var'; name: string }
  | { t: 'bin'; op: '+' | '-' | '*' | '/' | '^'; a: Node; b: Node }
  | { t: 'neg'; a: Node }
  | { t: 'call'; fn: string; args: Node[] };

const FUNCS: Record<string, (a: number[]) => number> = {
  min: (a) => Math.min(...a),
  max: (a) => Math.max(...a),
  abs: (a) => Math.abs(a[0]),
  sqrt: (a) => Math.sqrt(a[0]),
  ln: (a) => Math.log(a[0]),
  exp: (a) => Math.exp(a[0]),
  sum: (a) => a.reduce((s, x) => s + x, 0),
  avg: (a) => a.reduce((s, x) => s + x, 0) / a.length,
};

export function parseExpression(src: string): Node {
  let i = 0;
  const peek = (): string => src[i] ?? '';
  const skip = (): void => {
    while (/\s/.test(peek())) i++;
  };
  const fail = (msg: string): never => {
    throw new Error(`算式「${src}」第 ${i + 1} 個字元：${msg}`);
  };
  function primary(): Node {
    skip();
    const c = peek();
    if (c === '(') {
      i++;
      const e = expr();
      skip();
      if (peek() !== ')') fail('少了右括號');
      i++;
      return e;
    }
    if (c === '-') {
      i++;
      return { t: 'neg', a: power() };
    }
    if (c === '+') {
      i++;
      return power();
    }
    const num = /^(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?/.exec(src.slice(i));
    if (num) {
      i += num[0].length;
      let v = Number(num[0]);
      if (peek() === '%') {
        i++;
        v /= 100;
      }
      return { t: 'num', v };
    }
    const id = /^[A-Za-z_][A-Za-z0-9_]*/.exec(src.slice(i));
    if (id) {
      i += id[0].length;
      skip();
      if (peek() === '(') {
        i++;
        const args: Node[] = [];
        skip();
        if (peek() !== ')') {
          for (;;) {
            args.push(expr());
            skip();
            if (peek() === ',') {
              i++;
              continue;
            }
            break;
          }
        }
        if (peek() !== ')') fail('函式少了右括號');
        i++;
        if (!FUNCS[id[0]]) fail(`不支援的函式 ${id[0]}（可用：${Object.keys(FUNCS).join('、')}）`);
        return { t: 'call', fn: id[0], args };
      }
      return { t: 'var', name: id[0] };
    }
    return fail(c ? `看不懂「${c}」` : '算式不完整');
  }
  function power(): Node {
    const base = primary();
    skip();
    if (peek() === '^') {
      i++;
      return { t: 'bin', op: '^', a: base, b: power() };
    }
    return base;
  }
  function term(): Node {
    let left = power();
    for (;;) {
      skip();
      const c = peek();
      if (c === '*' || c === '/' || c === '×' || c === '÷') {
        i++;
        left = { t: 'bin', op: c === '*' || c === '×' ? '*' : '/', a: left, b: power() };
      } else return left;
    }
  }
  function expr(): Node {
    let left = term();
    for (;;) {
      skip();
      const c = peek();
      if (c === '+' || c === '-' || c === '−') {
        i++;
        left = { t: 'bin', op: c === '+' ? '+' : '-', a: left, b: term() };
      } else return left;
    }
  }
  const out = expr();
  skip();
  if (i < src.length) fail(`多出看不懂的內容「${src.slice(i)}」`);
  return out;
}

function evalNode(n: Node, env: (name: string) => number): number {
  switch (n.t) {
    case 'num':
      return n.v;
    case 'var':
      return env(n.name);
    case 'neg':
      return -evalNode(n.a, env);
    case 'call':
      return FUNCS[n.fn](n.args.map((a) => evalNode(a, env)));
    case 'bin': {
      const a = evalNode(n.a, env);
      const b = evalNode(n.b, env);
      if (n.op === '+') return a + b;
      if (n.op === '-') return a - b;
      if (n.op === '*') return a * b;
      if (n.op === '/') return a / b;
      return Math.pow(a, b);
    }
  }
}

export function evaluateExpression(src: string, vars: Record<string, number>): number {
  return evalNode(parseExpression(src), (name) => {
    const v = vars[name];
    if (v === undefined) throw new Error(`算式用到沒有定義的名稱「${name}」`);
    return v;
  });
}

// ───────────── 算式鏈 ─────────────

interface Compiled {
  step: ChainStep;
  ast: Node | null;
}

function compile(spec: ChainSpec): { byId: Map<string, Compiled>; errors: string[] } {
  const byId = new Map<string, Compiled>();
  const errors: string[] = [];
  for (const s of spec.steps) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(s.id)) {
      errors.push(`步驟代號「${s.id}」只能用英文字母、數字、底線，且不能以數字開頭。`);
      continue;
    }
    if (byId.has(s.id)) errors.push(`步驟代號「${s.id}」重複。`);
    let ast: Node | null = null;
    if (s.formula) {
      try {
        ast = parseExpression(s.formula);
      } catch (e) {
        errors.push(e instanceof Error ? e.message : String(e));
      }
    }
    byId.set(s.id, { step: s, ast });
  }
  if (!byId.has(spec.output)) errors.push(`找不到最終答案的步驟「${spec.output}」。`);
  return { byId, errors };
}

function runOnce(byId: Map<string, Compiled>, inputs: Record<string, number>): Record<string, number> {
  const memo: Record<string, number> = {};
  const visiting = new Set<string>();
  const get = (id: string): number => {
    if (id in memo) return memo[id];
    const c = byId.get(id);
    if (!c) throw new Error(`算式用到沒有定義的步驟「${id}」`);
    if (visiting.has(id)) throw new Error(`步驟「${id}」的算式繞回自己（循環引用）`);
    visiting.add(id);
    let v = c.ast ? evalNode(c.ast, get) : (inputs[id] ?? NaN);
    if (c.step.hardMin !== undefined && v < c.step.hardMin) v = c.step.hardMin;
    if (c.step.hardMax !== undefined && v > c.step.hardMax) v = c.step.hardMax;
    visiting.delete(id);
    memo[id] = v;
    return v;
  };
  for (const id of byId.keys()) get(id);
  return memo;
}

export function evaluateChain(spec: ChainSpec): ChainResult {
  const { byId, errors } = compile(spec);
  const empty: ChainResult = {
    ok: false,
    output: null,
    steps: [],
    sensitivity: [],
    weakest: null,
    crossChecks: [],
    narrowed: null,
    missing: [],
    excluded: [],
    errors,
  };
  if (errors.length) return empty;

  const inputs = [...byId.values()].filter((c) => !c.ast).map((c) => c.step);
  const missing = inputs.filter((s) => s.value === undefined && (s.low === undefined || s.high === undefined)).map((s) => s.label);
  if (missing.length) return { ...empty, missing, errors: [`這幾個數字還沒填：${missing.join('、')}。查不到時請給最接近的參照值並標成假設。`] };

  const excluded: string[] = [];
  const base: Record<string, number> = {};
  const lows: Record<string, number> = {};
  const highs: Record<string, number> = {};
  for (const s of inputs) {
    let lo = s.low ?? s.value ?? 0;
    let hi = s.high ?? s.value ?? 0;
    if (lo > hi) [lo, hi] = [hi, lo];
    if (s.hardMin !== undefined && lo < s.hardMin) {
      excluded.push(`「${s.label}」低於 ${s.hardMin} 的部分在邏輯上不可能，已排除。`);
      lo = s.hardMin;
    }
    if (s.hardMax !== undefined && hi > s.hardMax) {
      excluded.push(`「${s.label}」高於 ${s.hardMax} 的部分在邏輯上不可能，已排除。`);
      hi = s.hardMax;
    }
    lows[s.id] = lo;
    highs[s.id] = hi;
    base[s.id] = Math.min(hi, Math.max(lo, s.value ?? (lo + hi) / 2));
  }

  let baseRun: Record<string, number>;
  try {
    baseRun = runOnce(byId, base);
  } catch (e) {
    return { ...empty, errors: [e instanceof Error ? e.message : String(e)] };
  }

  // 區間：輸入少時跑完所有上下緣組合；多的時候改成一次只動一個
  const varying = inputs.filter((s) => highs[s.id] !== lows[s.id]);
  const stepLow: Record<string, number> = { ...baseRun };
  const stepHigh: Record<string, number> = { ...baseRun };
  const absorb = (run: Record<string, number>): void => {
    for (const id of Object.keys(run)) {
      if (run[id] < stepLow[id]) stepLow[id] = run[id];
      if (run[id] > stepHigh[id]) stepHigh[id] = run[id];
    }
  };
  if (varying.length <= 12) {
    const total = 1 << varying.length;
    for (let mask = 0; mask < total; mask++) {
      const env = { ...base };
      varying.forEach((s, idx) => {
        env[s.id] = mask & (1 << idx) ? highs[s.id] : lows[s.id];
      });
      absorb(runOnce(byId, env));
    }
  }
  const sensitivity: Sensitivity[] = [];
  for (const s of varying) {
    const atLow = runOnce(byId, { ...base, [s.id]: lows[s.id] });
    const atHigh = runOnce(byId, { ...base, [s.id]: highs[s.id] });
    if (varying.length > 12) {
      absorb(atLow);
      absorb(atHigh);
    }
    sensitivity.push({
      id: s.id,
      label: s.label,
      outputAtLow: atLow[spec.output],
      outputAtHigh: atHigh[spec.output],
      swing: Math.abs(atHigh[spec.output] - atLow[spec.output]),
      sharePct: 0,
    });
  }
  const totalSwing = sensitivity.reduce((a, b) => a + b.swing, 0);
  for (const s of sensitivity) s.sharePct = totalSwing > 0 ? (s.swing / totalSwing) * 100 : 0;
  sensitivity.sort((a, b) => b.swing - a.swing);

  const output: Range = { value: baseRun[spec.output], low: stepLow[spec.output], high: stepHigh[spec.output] };
  const steps: ChainStepResult[] = spec.steps.map((s) => ({
    id: s.id,
    label: s.label,
    unit: s.unit,
    isInput: !s.formula,
    formula: s.formula,
    value: baseRun[s.id],
    low: stepLow[s.id],
    high: stepHigh[s.id],
    source: s.source,
    kind: s.formula ? undefined : (s.kind ?? (s.source ? 'fact' : 'assumption')),
  }));

  let weakest: ChainResult['weakest'] = null;
  const top = sensitivity[0];
  if (top) {
    const st = byId.get(top.id)?.step;
    const why = [`它的上下緣讓答案相差 ${fmt(top.swing)}，占整條鏈不確定性的 ${top.sharePct.toFixed(0)}%`];
    if (st && (st.kind === 'assumption' || !st.source)) why.push('而且它是假設，沒有可以核對的來源');
    weakest = { id: top.id, label: top.label, reason: `${why.join('；')}。` };
  }

  const crossChecks = (spec.crossChecks ?? []).map((c) => {
    const low = c.low ?? c.value ?? NaN;
    const high = c.high ?? c.value ?? NaN;
    return { label: c.label, low, high, source: c.source, overlaps: high >= output.low && low <= output.high };
  });
  let narrowed: Range | null = null;
  const agreeing = crossChecks.filter((c) => c.overlaps && Number.isFinite(c.low) && Number.isFinite(c.high));
  if (agreeing.length) {
    const low = Math.max(output.low, ...agreeing.map((c) => c.low));
    const high = Math.min(output.high, ...agreeing.map((c) => c.high));
    if (low <= high) narrowed = { low, high, value: Math.min(high, Math.max(low, output.value)) };
  }

  const bad = Object.entries(baseRun).find(([, v]) => !Number.isFinite(v));
  return {
    ok: !bad,
    output,
    unit: byId.get(spec.output)?.step.unit,
    steps,
    sensitivity,
    weakest,
    crossChecks,
    narrowed,
    missing: [],
    excluded,
    errors: bad ? [`步驟「${bad[0]}」算不出有限的數字（可能除以 0）。`] : [],
  };
}

/**
 * 反推：要讓最終答案等於 target，某一個輸入得是多少？
 * 用途：「市場共識隱含你的那個數字是多少」，再和使用者從現場看到的比。
 */
export function solveImplied(spec: ChainSpec, inputId: string, target: number): number | null {
  const { byId, errors } = compile(spec);
  if (errors.length) return null;
  const c = byId.get(inputId);
  if (!c || c.ast) return null;
  const base: Record<string, number> = {};
  for (const x of byId.values()) {
    if (!x.ast) base[x.step.id] = x.step.value ?? ((x.step.low ?? 0) + (x.step.high ?? 0)) / 2;
  }
  // 反推時不套用這個輸入自己的邏輯上下限，才能看出共識是否隱含不可能的數字
  const free = new Map(byId);
  free.set(inputId, { step: { ...c.step, hardMin: undefined, hardMax: undefined }, ast: null });
  const f = (x: number): number => runOnce(free, { ...base, [inputId]: x })[spec.output] - target;
  const x0 = base[inputId];
  const span = Math.max(Math.abs(x0), 1e-6);
  let a = x0 - span;
  let b = x0 + span;
  let fa = f(a);
  let fb = f(b);
  for (let k = 0; k < 40 && !(fa * fb <= 0); k++) {
    a -= (b - a) * 0.8;
    b += (b - a) * 0.8;
    fa = f(a);
    fb = f(b);
  }
  if (!Number.isFinite(fa) || !Number.isFinite(fb) || fa * fb > 0) return null;
  for (let k = 0; k < 80; k++) {
    const m = (a + b) / 2;
    const fm = f(m);
    if (fa * fm <= 0) {
      b = m;
      fb = fm;
    } else {
      a = m;
      fa = fm;
    }
  }
  return (a + b) / 2;
}

function fmt(x: number): string {
  const a = Math.abs(x);
  if (a >= 1e9) return `${(x / 1e9).toFixed(2)} 十億`;
  if (a >= 1e6) return `${(x / 1e6).toFixed(1)} 百萬`;
  if (a >= 100) return x.toFixed(0);
  if (a >= 1) return x.toFixed(2);
  return x.toFixed(4);
}
