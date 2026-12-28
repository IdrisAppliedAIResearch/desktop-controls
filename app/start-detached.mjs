import { spawn } from "node:child_process";
import { openSync } from "node:fs";

const [log, cwd, command, ...args] = process.argv.slice(2);
if (!log || !cwd || !command) {
  console.error("usage: node start-detached.mjs <log> <cwd> <command> [args...]");
  process.exit(2);
}

const fd = openSync(log, "a");
const child = spawn(command, args, {
  cwd,
  detached: true,
  stdio: ["ignore", fd, fd],
  windowsHide: true,
});
child.unref();
console.log(child.pid);
