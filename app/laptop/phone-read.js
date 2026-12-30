// Reads the laptop for Desktop Controls. The desktop sends this file over SSH (phone-laptop.py),
// with `const input = {...}` in front, and it runs only as long as that connection is open.
// Nothing is installed or left on the laptop, and nothing is written there.
const fs = require('node:fs'), net = require('node:net'), os = require('node:os'), path = require('node:path');
const { execFile } = require('node:child_process');
const { setTimeout: sleep } = require('node:timers/promises');

const home = os.homedir();
const gb = bytes => Math.round(bytes / 2 ** 30 * 10) / 10;
process.stdout.on('error', () => process.exit());

function listening(port) {
  return new Promise(resolve => {
    const socket = net.connect({ port, host: '127.0.0.1', timeout: 500 });
    const done = value => { socket.destroy(); resolve(value); };
    socket.once('connect', () => done(true)).once('error', () => done(false)).once('timeout', () => done(false));
  });
}

async function get(url) {
  const response = await fetch(url, { signal: AbortSignal.timeout(2500) });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

// One model at a time, behind llama-swap (llama-swap.yaml). Each has its own port behind that, for looking only.
const SWAP = input.swap ?? 'http://127.0.0.1:8000', MODELS = [['muse', 'muse-glimmer', 'glimmer-gsq-rco-iq3_xxs', 8081], ['qwen4', 'qwen4-35b-a3b', 'qwen4-35b-a3b-ud-q4_k_xl', 8080]];

async function model() {
  const { running } = await get(SWAP + '/running').catch(() => ({ running: [] }));
  for (const [key, , id, port] of MODELS) {
    if (running.some(item => item.model === id && item.state === 'starting')) return { model: key, state: 'loading', busy: false };
    if (!await listening(port)) continue;
    try { await get(`http://127.0.0.1:${port}/health`); } catch { return { model: key, state: 'loading', busy: false }; }
    const slots = await get(`http://127.0.0.1:${port}/slots`).catch(() => []);
    return { model: key, state: 'ready', busy: slots.some(slot => slot.is_processing), context: slots[0]?.n_ctx ?? null };
  }
  return null;
}

function gpu() {
  return new Promise(resolve => {
    execFile('nvidia-smi', ['--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw', '--format=csv,noheader,nounits'],
      { timeout: 4000, windowsHide: true }, (error, text) => {
        if (error) return resolve({ vram: null, gpu: null });
        const [used, total, utilization, temperature, watts] = text.split('\n')[0].split(',').map(value => {
          const number = Number.parseFloat(value);
          return Number.isFinite(number) ? number : null;
        });
        resolve({ vram: { used_gb: gb(used * 2 ** 20), total_gb: gb(total * 2 ** 20) }, gpu: { utilization, temperature, watts } });
      });
  });
}

function cpuTimes() {
  let idle = 0, total = 0;
  for (const { times } of os.cpus()) { idle += times.idle; total += times.user + times.nice + times.sys + times.idle + times.irq; }
  return { idle, total };
}

let last = cpuTimes();
async function sample() {
  const [running, card, dsh, dshBackend, chat] = await Promise.all([model(), gpu(), listening(3092), listening(3091), listening(4096)]);
  const now = cpuTimes(), spent = now.total - last.total;
  const cpu_percent = spent ? Math.round((1 - (now.idle - last.idle) / spent) * 1000) / 10 : 0;
  last = now;
  return { running, dsh: dsh && dshBackend, chat, cpu_percent, ...card, up_s: os.uptime(),
    ram: { used_gb: gb(os.totalmem() - os.freemem()), total_gb: gb(os.totalmem()) } };
}

// The engine's own timing of its latest requests, as llama-swap noted it. Gone when llama-swap ends.
async function engine() {
  const { data } = await get(SWAP + '/api/metrics/activity?limit=100').catch(() => ({ data: [] }));
  return data.filter(({ tokens }) => tokens?.output_tokens > 0 && tokens.prompt_ms >= 0 && tokens.decode_ms > 0).reverse().flatMap(({ model: id, tokens }) => {
    const known = MODELS.find(entry => entry[2] === id);
    const prompt = tokens.input_tokens - Math.max(0, tokens.cache_tokens);
    return known ? [{ model: known[1], prompt, prompt_ms: tokens.prompt_ms, output: tokens.output_tokens, output_ms: tokens.decode_ms }] : [];
  });
}

// Session files and OpenCode answers that changed since the desktop last counted them.
async function usage() {
  const files = [];
  let room = 24 * 2 ** 20, more = false;
  // The second one is from the time when the chat had a harness of its own on the laptop.
  for (const store of ['.dsh', '.dsh-bridge']) {
    const root = path.join(home, store, 'sessions');
    const sessions = fs.existsSync(root) ? fs.globSync('*/*/session.v4.jsonl.zstd', { cwd: root }) : [];
    for (const name of sessions) {
      const file = path.join(root, name);
      try {
        const { mtimeMs, size } = fs.statSync(file);
        const seen = input.files[file];
        if (seen && seen[0] === mtimeMs && seen[1] === size) continue;
        if (files.length && size > room) { more = true; continue; }
        room -= size;
        files.push({ path: file, session: path.basename(path.dirname(file)), mtime: mtimeMs, size, data: fs.readFileSync(file).toString('base64') });
      } catch { /* deleted or being replaced: the next read sees it */ }
    }
  }
  const database = path.join(home, '.local', 'share', 'opencode', 'opencode.db');
  let answers = [];
  if (fs.existsSync(database)) {
    const { DatabaseSync } = require('node:sqlite');
    const db = new DatabaseSync(database, { readOnly: true });
    try {
      answers = db.prepare(`SELECT id, json_extract(data,'$.modelID') model, time_created, json_extract(data,'$.time.completed') completed,
        json_extract(data,'$.tokens') tokens FROM message WHERE json_extract(data,'$.role')='assistant'
        AND json_extract(data,'$.time.completed') IS NOT NULL AND time_created >= ? ORDER BY time_created, id LIMIT 2000`).all(input.since);
    } finally { db.close(); }
  }
  return { files, answers, engine: await engine(), more: more || answers.length === 2000, gone: Object.keys(input.files).filter(file => !fs.existsSync(file)),
    loaded: await listening(8081) || await listening(8080) };
}

(async () => {
  if (input.mode === 'usage') return console.log(JSON.stringify(await usage()));
  await sleep(300);                                       // the first CPU reading needs two moments
  if (input.mode === 'once') return console.log(JSON.stringify(await sample()));
  for (;;) {
    const started = Date.now();
    console.log(JSON.stringify(await sample()));
    await sleep(Math.max(0, input.every_ms - (Date.now() - started)));
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
