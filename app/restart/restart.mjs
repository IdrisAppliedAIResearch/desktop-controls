// Restarts one service for an agent, from outside of what is being restarted, and says how it went.
//
//   node restart.mjs <job.json>        what the agents' tool `restart_service` starts, through WMI
//
// The job: { id, service, detail, result, prompt? }. `service.ps1` beside this file knows how each service of this PC is
// stopped and started. Progress and outcome go into the file `result`. DSH prompts its own session when it is back. For
// OpenCode, `prompt` says which session goes on, and this program tells it. Nothing here takes commands from an agent.
import { spawn } from 'node:child_process';
import { readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { uptime } from 'node:os';
import path from 'node:path';

const SCRIPT = process.env.RESTART_SCRIPT ?? path.join(import.meta.dirname, 'service.ps1');
const LIMIT = { check: 30_000, stop: 150_000, start: 900_000 };
export const NAMES = { dsh: 'DSH', opencode: 'OpenCode', model: 'the model', computer: 'the computer' };
/** So long Windows may take until it really goes down. */
const GOING_DOWN = 180_000;
const sleep = ms => new Promise(done => setTimeout(done, ms));
/** OpenCode's password lies where Desktop Controls keeps it, one folder up. */
function signIn() {
  try { return { Authorization: `Basic ${Buffer.from(`opencode:${readFileSync(path.join(import.meta.dirname, '..', '.opencode-server-password'), 'utf8').trim()}`).toString('base64')}` }; } catch { return {}; }
}
const clock = at => new Date(at).toLocaleTimeString('sv-SE');

/** One step of the script: whether it worked, and the last line it said. */
export function step(verb, service, detail = '', { limit = LIMIT[verb] ?? 60_000, job = '' } = {}) {
  return new Promise(done => {
    const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', SCRIPT, verb, service, ...detail ? [detail] : []], { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, RESTART_NODE: process.execPath, RESTART_JOB: job } });
    let text = '', over = false;
    for (const stream of [child.stdout, child.stderr]) stream.on('data', data => { text = (text + data).slice(-4000); });
    const timer = setTimeout(() => { over = true; child.kill(); }, limit);
    const end = ok => { clearTimeout(timer); const line = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean).at(-1) ?? ''; done({ ok: ok && !over, said: over ? `It took longer than ${Math.round(limit / 60_000)} minutes. ${line}`.trim() : line }); };
    child.on('error', error => { text += error.message; end(false); }).on('close', code => end(code === 0));
  });
}

/** Starts this program for a job so that it belongs to nobody: Windows ends everything that a stopped service has started itself. */
export function startOutside(job) {
  const quote = text => `'${text.replaceAll("'", "''")}'`, line = [process.env.RESTART_NODE ?? 'node', path.join(import.meta.dirname, 'restart.mjs'), job].map(part => `"${part}"`).join(' ');
  return new Promise((done, failed) => { const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', `$made = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = ${quote(line)} }; exit [int]$made.ReturnValue`], { windowsHide: true, stdio: 'ignore' }); child.on('error', failed).on('close', code => code === 0 ? done() : failed(new Error(`Windows did not start the program that restarts (${code})`))); });
}

/** What the agent is told afterwards. The id leads back to the call that asked for it. */
export function report({ id, service, note }, { state, stoppedAt, readyAt, said, problem }) {
  const name = NAMES[service], when = stoppedAt && readyAt ? ` It was away from ${clock(stoppedAt)} to ${clock(readyAt)}.` : '';
  // DSH gives every run of itself a temporary folder of its own.
  const lost = ['dsh', 'computer'].includes(service) ? ' `$env:TEMP` is a new, empty folder now, and background jobs from before have ended.' : '';
  const first = state === 'done' ? `${name[0].toUpperCase()}${name.slice(1)} has restarted, as you wanted.${when}${said ? ` ${said}` : ''}${lost}`
    : state === 'failed' ? `The restart of ${name} did not work: ${problem}` : `You wanted ${name} restarted. Nobody knows how that went: ${problem ?? 'the program that did it has ended without a word'}. Check it first.`;
  return `[${first} This message is automatic, not from the human. Go on where you were. (${id})]\nYour note: ${note}`;
}

/** Tells an OpenCode session to go on. The server needs a moment after a start. */
async function promptOpenCode({ url, session, directory, agent, model, headers = signIn() }, text) {
  for (let tries = 0; ; tries += 1) {
    try {
      const answer = await fetch(`${url}/session/${session}/prompt_async${directory ? `?directory=${encodeURIComponent(directory)}` : ''}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, signal: AbortSignal.timeout(30_000),
        body: JSON.stringify({ parts: [{ type: 'text', text }], ...agent ? { agent } : {}, ...model ? { model } : {} }),
      });
      if (answer.ok) return;
      throw new Error(`OpenCode answered ${answer.status}`);
    } catch (error) { if (tries >= 40) throw error; await sleep(3000); }
  }
}

/** Waits until nothing in the session is running any more: the agent still has to finish its last sentence. */
async function untilIdle({ url, session, directory, headers = signIn() }, limit = 15 * 60_000) {
  for (const end = Date.now() + limit; Date.now() < end; await sleep(1000)) {
    try {
      const answer = await fetch(`${url}/session/status${directory ? `?directory=${encodeURIComponent(directory)}` : ''}`, { headers, signal: AbortSignal.timeout(10_000) }), all = await answer.json();
      const type = all?.[session]?.type;
      if (answer.ok && (type === undefined || type === 'idle')) return true;
    } catch { return true; }        // it is gone already
  }
  return false;
}

async function main(file, afterBoot) {
  if (afterBoot) await step('clear', 'computer');       // whatever comes, this was the only time
  const job = JSON.parse(readFileSync(file, 'utf8')), { service, detail, prompt } = job;
  let state = { ...afterBoot ? JSON.parse(readFileSync(job.result, 'utf8')) : {}, state: 'running', pid: process.pid, startedAt: Date.now() };
  const write = more => { state = { ...state, ...more }; const fresh = `${job.result}.${process.pid}`; writeFileSync(fresh, JSON.stringify(state)); for (let i = 0; ; i++) try { renameSync(fresh, job.result); break; } catch (error) { if (i > 20) throw error; Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50); } };
  write({});
  if (afterBoot) {
    const started = await step('start', service, detail);
    write(started.ok ? { state: 'done', readyAt: Date.now(), said: started.said } : { state: 'failed', problem: `it is back, but ${started.said || 'DSH did not start'}` });
    return;
  }
  if (service === 'computer') {
    write({ stoppedAt: Date.now() });
    const going = await step('stop', service, detail, { job: file });
    if (!going.ok) { write({ state: 'failed', problem: going.said }); return; }
    // From here on the PC goes down, and this with it. The task that `stop` has left goes on after the start.
    const before = uptime();
    await sleep(Number(process.env.RESTART_GOING_DOWN ?? GOING_DOWN));
    let mine; try { mine = JSON.parse(readFileSync(job.result, 'utf8')).pid === process.pid; } catch { mine = false; }
    if (!mine || uptime() < before) return;
    await step('clear', service);
    write({ state: 'failed', problem: 'Windows did not go down within three minutes, perhaps because a program held it up. The restart is taken back.' });
    return;
  }
  try {
    if (prompt && !await untilIdle(prompt)) { write({ state: 'failed', problem: 'the session was still at work after a quarter of an hour, so nothing was restarted.' }); }
    else {
      write({ stoppedAt: Date.now() });
      const stopped = await step('stop', service, detail);
      // Whatever happened while stopping, it has to run again afterwards.
      let started = await step('start', service, detail);
      if (!started.ok) { await sleep(5000); started = await step('start', service, detail); }
      write(started.ok ? { state: 'done', readyAt: Date.now(), said: started.said, ...stopped.ok ? {} : { said: `Stopping it had a problem (${stopped.said}). ${started.said}` } } : { state: 'failed', problem: `${started.said || 'it did not start.'}${stopped.ok ? '' : ` Before that, stopping: ${stopped.said}`}` });
    }
  } catch (error) { write({ state: 'failed', problem: error.message }); }
  if (prompt) try { await promptOpenCode(prompt, report(job, state)); write({ prompted: true }); rmSync(file, { force: true }); rmSync(job.result, { force: true }); } catch (error) { write({ prompted: false, promptProblem: error.message }); }
}

if (process.argv[1] && path.resolve(process.argv[1]) === import.meta.filename) await main(process.argv[2], process.argv[3] === '--after-boot');
