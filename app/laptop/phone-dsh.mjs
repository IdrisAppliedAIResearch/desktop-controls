// Starts DSH with the laptop's settings: node phone-dsh.mjs web [options of the web app].
// dsh accepts --patch only in front of those options, and dsh-phone-proxy.mjs, which restarts a
// DSH that died, puts its own first. Used in place of dsh's bin.js by phone-services.ps1.
import path from 'node:path';
import { pathToFileURL } from 'node:url';

// This file is in the folder llm-control of the laptop's home folder.
const bin = path.join(import.meta.dirname, '..', 'AppData', 'Roaming', 'npm', 'node_modules', '@deepseek-ai', 'dsh', 'lib', 'bin.js');
const [app, ...options] = process.argv.slice(2);
process.argv = [process.argv[0], bin, app, '--patch', path.join(import.meta.dirname, 'phone-dsh.patch.yml'), ...options];
const { runCli } = await import(pathToFileURL(bin).href);
await runCli();
