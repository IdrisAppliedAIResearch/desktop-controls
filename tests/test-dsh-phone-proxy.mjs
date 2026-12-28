// node test-dsh-phone-proxy.mjs: who the DSH phone proxy lets in. Uses a made-up backend, token and ports; the live proxy is not touched.
import assert from 'node:assert/strict'; import fs from 'node:fs'; import http from 'node:http'; import net from 'node:net'; import os from 'node:os'; import path from 'node:path'; import { spawn } from 'node:child_process';
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-proxy-test-')); const logs = path.join(folder, 'logs'); fs.mkdirSync(logs);
fs.writeFileSync(path.join(logs, 'dsh-web-1.out.log'), 'dsh web: http://x/?token=made-up\n');
const source = fs.readFileSync(new URL('../app/dsh-phone-proxy.mjs', import.meta.url), 'utf8'); const line = /const DSH_LOG_DIR = .*;/; assert.match(source, line);
fs.writeFileSync(path.join(folder, 'proxy.mjs'), source.replace(line, () => `const DSH_LOG_DIR = ${JSON.stringify(logs)};`));
const free = () => new Promise(done => { const s = net.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => done(port)); }); });
const [front, back] = [await free(), await free()];
const backend = http.createServer((request, response) => {
  if (request.url.startsWith('/?token=')) { response.writeHead(303, { 'set-cookie': 'dsh-auth-x=1; Path=/', location: '/' }).end(); return; }
  assert.equal(request.headers.cookie, 'dsh-auth-x=1'); response.writeHead(200, { 'content-type': 'text/html' }).end('page');
});
const live = new Set();
backend.on('upgrade', (_request, socket) => { live.add(socket); socket.on('error', () => undefined).on('end', () => socket.destroy()).on('close', () => live.delete(socket)).resume(); socket.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n'); });
await new Promise(done => { backend.listen(back, '127.0.0.1', done); });
const proxy = spawn(process.execPath, [path.join(folder, 'proxy.mjs'), front, '127.0.0.1', back, path.join(logs, 'proxy.log'), 'none.js', folder, '--trusted-host', 'pc.example.ts.net'], { stdio: 'ignore' });
const ask = (headers, method = 'GET') => new Promise(done => { const call = http.request({ host: '127.0.0.1', port: front, path: '/api/x', method, headers }, answer => { answer.resume(); done([answer.statusCode, answer.headers['x-frame-options']]); }); call.on('error', error => done([error.code])); call.end(); });
const connect = headers => new Promise(done => { let text = ''; const socket = net.connect(front, '127.0.0.1', () => { socket.write(['GET /api/remote.mux HTTP/1.1', ...Object.entries({ Upgrade: 'websocket', Connection: 'Upgrade', ...headers }).map(([name, value]) => `${name}: ${value}`), '', ''].join('\r\n')); });
  socket.on('data', data => { text += data; socket.destroy(); }).on('close', () => { done([text.slice(9, 12) || 'refused']); }).on('error', () => undefined); });
const own = { Host: 'pc.example.ts.net:8445' }; const site = (from, mode, dest) => ({ 'Sec-Fetch-Site': from, 'Sec-Fetch-Mode': mode, 'Sec-Fetch-Dest': dest }); const page = { ...own, Origin: 'https://pc.example.ts.net:8445', ...site('same-origin', 'cors', 'empty') };
try {
  for (let i = 0; i < 50 && (await ask(own))[0] !== 200; i += 1) await new Promise(done => { setTimeout(done, 100); });
  const cases = [
    ['the page itself reads', 200, ask({ ...own, ...site('same-origin', 'cors', 'empty') })], ['the page itself sends', 200, ask(page, 'POST')], ['opened from the home screen', 200, ask({ ...own, ...site('none', 'navigate', 'document') })],
    ['opened by a link from another page', 200, ask({ ...own, ...site('cross-site', 'navigate', 'document') })], ['on this computer', 200, ask({ Host: '127.0.0.1:8445' })], ['the page\'s live connection', '101', connect(page)],
    ['another site sends', 403, ask({ ...own, Origin: 'https://evil.example', ...site('cross-site', 'cors', 'empty') }, 'POST')], ['another site sends, old browser', 403, ask({ ...own, Origin: 'https://evil.example' }, 'POST')], ['a sandboxed frame sends', 403, ask({ ...own, Origin: 'null' }, 'POST')],
    ['another site shows it in a frame', 403, ask({ ...own, ...site('cross-site', 'navigate', 'iframe') })], ['a foreign name that points here', 403, ask({ Host: 'rebound.evil.example', ...site('same-origin', 'cors', 'empty') })],
    ['another page of this computer sends', 403, ask({ ...own, Origin: 'https://pc.example.ts.net:8446', ...site('same-site', 'cors', 'empty') }, 'POST')], ['another site\'s live connection', 'refused', connect({ ...own, Origin: 'https://evil.example', ...site('cross-site', 'websocket', 'websocket') })],
  ];
  for (const [name, expected, result] of cases) { const [got, frames] = await result; assert.equal(got, expected, name); if (got === 200) assert.equal(frames, 'SAMEORIGIN', name); console.log('ok', name); }
  // The phone may cut its live connection at any moment, for example in a tunnel.
  const cut = wait => new Promise(done => { const socket = net.connect(front, '127.0.0.1', () => { socket.write(['GET /api/remote.mux HTTP/1.1', ...Object.entries({ Upgrade: 'websocket', Connection: 'Upgrade', ...page }).map(([name, value]) => `${name}: ${value}`), '', ''].join('\r\n')); setTimeout(() => { socket.resetAndDestroy(); done(); }, wait); }).on('error', () => done()); });
  for (let i = 0; i < 60; i += 1) await cut(i % 6);
  assert.equal((await ask(own))[0], 200, 'the proxy survives cut connections');
  for (let i = 0; i < 50 && live.size > 0; i += 1) await new Promise(done => { setTimeout(done, 100); });
  assert.equal(live.size, 0, 'and leaves none open behind it'); console.log('ok cut connections');
} finally { proxy.kill(); backend.closeAllConnections(); backend.close(); await new Promise(done => { setTimeout(done, 200); }); fs.rmSync(folder, { recursive: true, force: true }); }
