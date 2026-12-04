#!/usr/bin/env node
/** 本機用：Claude Desktop、Claude Code、Cursor 等以 stdio 啟動這支程式。注意：stdout 只能給協定用，不能印其他東西。 */
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { createContext } from '../core/workflow.js';
import { buildServer } from './server.js';

const server = buildServer(createContext());
await server.connect(new StdioServerTransport());
