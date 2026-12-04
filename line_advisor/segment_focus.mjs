import { loadCase, resolveWorkspace } from '../vendor/domain-alpha-mcp/dist/core/store.js';

const [ticker, home, kind] = process.argv.slice(2);
const research = await loadCase(resolveWorkspace(home), ticker);
const matches = research?.ticker === ticker;
const data = kind === 'consensus' ? (matches ? research.evidence : []) : (matches ? research.segments ?? null : null);
process.stdout.write(JSON.stringify(data));
