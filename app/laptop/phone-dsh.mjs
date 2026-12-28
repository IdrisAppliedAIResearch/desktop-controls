// Starts DSH with the laptop's settings: node phone-dsh.mjs web [options of the web app].
// dsh accepts --patch only in front of those options, and dsh-phone-proxy.mjs, which restarts a
// DSH that died, puts its own first. Used in place of dsh's bin.js by phone-services.ps1.
import { existsSync } from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

// This file is in the folder llm-control of the laptop's home folder.
const bin = path.join(import.meta.dirname, '..', 'AppData', 'Roaming', 'npm', 'node_modules', '@deepseek-ai', 'dsh', 'lib', 'bin.js');
const [app, ...options] = process.argv.slice(2);
// The laptop's end of the shared chat runs in here too, when it is installed (agent-channel\laptop on the desktop).
const patches = [path.join(import.meta.dirname, 'phone-dsh.patch.yml'), path.join(import.meta.dirname, '..', '.dsh', 'chat-agent.patch.yml')].filter(existsSync);
process.argv = [process.argv[0], bin, app, ...patches.flatMap(patch => ['--patch', patch]), ...options];
const { runCli } = await import(pathToFileURL(bin).href);
await runCli();
