import { stdin } from 'node:process';
import { loadCase, newCase, saveCase } from '../vendor/domain-alpha-mcp/dist/core/store.js';
import { createContext, saveAnswer, saveChain, saveQuestion, setAssumptions } from '../vendor/domain-alpha-mcp/dist/core/workflow.js';

const chunks = [];
for await (const chunk of stdin) chunks.push(chunk);
const { home, ticker, step, args } = JSON.parse(Buffer.concat(chunks).toString('utf8'));
const ctx = createContext({ home });
const caseFile = await loadCase(ctx.ws, ticker);
const question = caseFile?.questions[0];

async function run() {
  if (step === 1) {
    if (!caseFile) await saveCase(ctx.ws, newCase(ticker, ticker, 'zh-TW'));
    // A typed answer from a signed browser form is the user's selection.
    process.env.DOMAIN_ALPHA_MIN_REPLY_SECONDS = '0';
    await saveQuestion(ctx, ticker, {
      ...args, chosenBy: 'user_own', userWords: args.question,
      countsAsAnswer: '用可追溯的數字與明確標記的假設回答',
      notAnAnswer: '來源不明的數字',
    });
  } else if (step === 2) {
    const { operator, operands } = args;
    const steps = operands.map((item, index) => ({
      id: index === 0 ? 'a' : 'b',
      label: item.label,
      value: Number(item.value),
      source: item.source,
      kind: item.kind,
    }));
    const result = await saveChain(ctx, ticker, question.id, {
      steps: [...steps, { id: 'result', label: '公式結果', formula: `a ${operator} b` }],
      output: 'result',
    });
    if (!result.result.ok || !Number.isFinite(result.result.output?.value)) {
      throw new Error('公式未算出有效結果。請檢查數值，除法的分母須非零。');
    }
  } else if (step === 3) {
    await setAssumptions(ctx, ticker, [{ ...args, value: Number(args.value) }]);
  } else if (step === 4) {
    await saveAnswer(ctx, ticker, question.id, args.answer, args.falsifier);
  }
}

try {
  await run();
  process.stdout.write(JSON.stringify({ ok: true }));
} catch (error) {
  if (error.message.startsWith('公式未算出')) {
    process.stdout.write(JSON.stringify({ ok: false, message: error.message }));
  } else {
    process.exitCode = 1;
  }
}
