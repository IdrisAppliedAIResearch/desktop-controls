// Takes the pictures in docs/images again, from the demo: npm run pictures
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const chromePath = [process.env.CHROME_PATH, 'C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(file => file && fs.existsSync(file));
if (!chromePath) throw new Error('Chrome was not found. Set CHROME_PATH to its program file.');
const PORT = 4197, out = 'docs/images', profile = fs.mkdtempSync(path.join(os.tmpdir(), 'controls-shots-'));
const sleep = ms => new Promise(done => setTimeout(done, ms));
const demo = spawn('python', ['demo/demo.py', String(PORT)], { stdio: 'ignore' });
const chrome = spawn(chromePath, ['--headless=new', '--no-first-run', '--remote-debugging-pipe', `--user-data-dir=${profile}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
let id = 0, buffer = ''; const waiting = new Map(), problems = [];
chrome.stdio[4].on('data', data => {
  buffer += data;
  for (let at; (at = buffer.indexOf('\0')) >= 0; buffer = buffer.slice(at + 1)) {
    const message = JSON.parse(buffer.slice(0, at));
    if (message.id) { waiting.get(message.id)(message.result ?? message.error); waiting.delete(message.id); }
    else if (message.method === 'Runtime.exceptionThrown') problems.push(message.params.exceptionDetails.exception?.description ?? message.params.exceptionDetails.text);
  }
});
const send = (method, params = {}, sessionId) => new Promise(done => { waiting.set(++id, done); chrome.stdio[3].write(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }) + '\0'); });

async function shoot(name, width, height, script) {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' }), { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId); await send('Runtime.enable', {}, sessionId);
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile: true }, sessionId);
  await send('Emulation.setTimezoneOverride', { timezoneId: 'UTC' }, sessionId);
  await send('Page.navigate', { url: `http://127.0.0.1:${PORT}/` }, sessionId); await sleep(1500);
  const { result } = await send('Runtime.evaluate', { expression: `(async()=>{${script};await new Promise(done=>setTimeout(done,900));document.activeElement.blur();scrollTo(0,0);return document.documentElement.scrollWidth>innerWidth?'WIDER THAN THE SCREEN':'fits'})()`, awaitPromise: true, returnByValue: true }, sessionId);
  const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
  fs.writeFileSync(path.join(out, `${name}.png`), Buffer.from(data, 'base64'));
  console.log(name, result.value);
}
try {
  await sleep(1500);
  await shoot('desktop', 390, 844, `localStorage.setItem('controls-device','desktop')`);
  await shoot('laptop', 390, 844, `document.getElementById('device-switch').click();document.querySelector('[data-device=laptop]').click()`);
  await shoot('metrics', 390, 844, `document.getElementById('metrics-tab').click()`);
  await shoot('tasks', 390, 844, `document.getElementById('schedules-tab').click()`);
  await shoot('files', 390, 844, `document.getElementById('artifacts-tab').click()`);
} finally {
  console.log(problems.join('\n') || 'no page errors');
  demo.kill(); const gone = new Promise(done => chrome.once('exit', done)); chrome.kill(); await gone; await sleep(500);
  fs.rmSync(profile, { recursive: true, force: true, maxRetries: 20, retryDelay: 200 });
}
process.exit(problems.length ? 1 : 0);
