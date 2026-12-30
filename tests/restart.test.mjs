// The program that restarts something for an agent, with a script that only writes down what it is told.
import assert from 'node:assert/strict'; import { test } from 'node:test';
import { spawnSync, spawn } from 'node:child_process'; import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'; import http from 'node:http'; import { tmpdir } from 'node:os'; import path from 'node:path';
const PROGRAM = path.join(import.meta.dirname, '../app/restart/restart.mjs'), { report } = await import('../app/restart/restart.mjs');
function setUp(script, more = {}) {
  const root = mkdtempSync(path.join(tmpdir(), 'restart-')), job = path.join(root, 'job.json'), result = path.join(root, 'job.result'), log = path.join(root, 'log'), steps = path.join(root, 'service.ps1');
  writeFileSync(steps, `param($Verb, $Service, $Detail)\nAdd-Content '${log}' "$Verb $Service $Detail"\n${script}`);
  writeFileSync(job, JSON.stringify({ id: 'restart-1a2b3c4d', service: 'model', detail: 'muse', note: 'Go on with step 3.', result, ...more }));
  return { root, job, result, env: { ...process.env, RESTART_SCRIPT: steps }, log: () => readFileSync(log, 'utf8').replace(/^\ufeff/, '').trim().split(/\r?\n/), outcome: () => JSON.parse(readFileSync(result, 'utf8')) };
}
const run = ({ job, env }) => spawnSync(process.execPath, [PROGRAM, job], { env, encoding: 'utf8' });
test('stops, starts, and says when and what', t => { const it = setUp(`"$Verb said"; exit 0`); t.after(() => rmSync(it.root, { recursive: true })); run(it); const o = it.outcome(); assert.deepEqual(it.log(), ['stop model muse', 'start model muse']); assert.equal(o.state, 'done'); assert.equal(o.said, 'start said'); assert.ok(o.readyAt >= o.stoppedAt); });
test('starts it even if stopping failed, and tries twice', t => { const it = setUp(`"$Verb is broken"; exit 1`); t.after(() => rmSync(it.root, { recursive: true })); run(it); const o = it.outcome(); assert.deepEqual(it.log().map(l => l.split(' ')[0]), ['stop', 'start', 'start']); assert.equal(o.state, 'failed'); assert.match(o.problem, /start is broken.*stopping: stop is broken/s); });
test('tells the agent in one message, with the id that leads back to its call', () => { const job = { id: 'restart-1a2b3c4d', service: 'dsh', note: 'Check X.' };
  assert.match(report(job, { state: 'done', stoppedAt: Date.now(), readyAt: Date.now() }), /^\[DSH has restarted, as you wanted\. It was away from .*`\$env:TEMP` is a new, empty folder now.*not from the human\. Go on where you were\. \(restart-1a2b3c4d\)\]\nYour note: Check X\.$/);
  assert.match(report(job, { state: 'failed', problem: 'no port.' }), /did not work: no port\./); assert.match(report(job, { state: 'unknown' }), /Nobody knows how that went/); });
test('OpenCode: waits until the session is at rest, restarts, and lets it go on', async t => {
  const seen = []; let busy = 2;
  const server = http.createServer((q, r) => { let d = ''; q.on('data', x => { d += x; }).on('end', () => { seen.push([q.method, q.url, d]); r.writeHead(200, { 'content-type': 'application/json' }); r.end(q.url.startsWith('/session/status') ? JSON.stringify(busy-- > 0 ? { ses_1: { type: 'busy' } } : {}) : '{}'); }); }); await new Promise(done => server.listen(0, '127.0.0.1', done)); t.after(() => server.close());
  const it = setUp('"fine"; exit 0', { service: 'opencode', detail: '', prompt: { url: `http://127.0.0.1:${server.address().port}`, session: 'ses_1', directory: 'C:\\work', agent: 'build', model: { providerID: 'local', modelID: 'muse' } } }); t.after(() => rmSync(it.root, { recursive: true }));
  await new Promise(done => spawn(process.execPath, [PROGRAM, it.job], { env: it.env }).on('exit', done));
  assert.equal(seen.filter(([, url]) => url.startsWith('/session/status')).length, 3); const [method, url, body] = seen.at(-1); assert.deepEqual([method, url], ['POST', '/session/ses_1/prompt_async?directory=C%3A%5Cwork']);
  assert.match(JSON.parse(body).parts[0].text, /^\[OpenCode has restarted.*Go on with step 3\./s); assert.deepEqual(JSON.parse(body).model, { providerID: 'local', modelID: 'muse' }); assert.ok(!existsSync(it.job) && !existsSync(it.result), 'nothing left behind'); });
