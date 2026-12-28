import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import http from "node:http";
import net from "node:net";

// dsh-phone-proxy: give a remote phone a stable, token-free URL to the dsh Web UI.
//
// dsh's Web UI authenticates with a per-process launch token that rotates on
// every restart, plus a host-bound session cookie. Both are hostile to a phone
// bookmark. This proxy holds ONE valid dsh session itself (exchanging the
// current launch token for a cookie), strips the cookie from responses, and
// injects it into every forwarded request. The phone therefore never sees or
// stores any dsh credential, so its URL never goes stale.
//
// It also self-heals: when the dsh web backend dies, the proxy relaunches it
// with the same flags (the dsh web log gains a fresh token line, which this
// proxy re-reads on its next exchange) and holds incoming requests until the
// port is back (up to 30s).
//
// Usage:
//   node dsh-phone-proxy.mjs <listenPort> <backendHost> <backendPort> <dshWebLog> <dshBin> <workdir> [webFlags...]

const args = process.argv.slice(2);
const [listenPort, backendHost, backendPort, tokenLogPath, dshBin, workdir, ...webFlags] = args;
const PORT = Number(listenPort);
const BHOST = backendHost;
const BPORT = Number(backendPort);
// Per-launch dsh out logs. dsh writes the live backend's own launch token line
// here (one file per launch), so this directory is the source of truth for the
// current token. Scanning it removes dependence on the shared token log being
// kept in sync by the launcher.
const DSH_LOG_DIR = path.join(import.meta.dirname, "logs");

const REFRESH_EVERY_MS = 6 * 60 * 60 * 1000; // proactively re-exchange every 6h

// This proxy signs in on behalf of whoever reaches it, and rewrites Host and Origin
// on the way. So it has to make sure itself that a request comes from the page it
// serves, and not from another site that is open in the same browser: only its own
// names (loopback and the --trusted-host values), and only requests from its own
// origin. A link from elsewhere, such as Desktop Controls or a notification, may
// still open the page.
const OWN_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);
webFlags.forEach((flag, i) => { if (flag === "--trusted-host" && webFlags[i + 1]) OWN_HOSTS.add(webFlags[i + 1].toLowerCase()); });
function isOwnRequest(req, upgrade) {
  const host = String(req.headers.host ?? "").toLowerCase();
  if (!OWN_HOSTS.has(host.replace(/:\d+$/, ""))) return false;
  const { origin, "sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest } = req.headers;
  if (origin !== undefined) {
    try { if (new URL(origin).host.toLowerCase() !== host) return false; } catch { return false; }
  }
  if (site === undefined || site === "same-origin" || site === "none") return true;
  return !upgrade && req.method === "GET" && mode === "navigate" && dest === "document";
}

let child = null;
let childSpawned = false;

let sessionCookie = null; // "dsh-auth-<hash>=<value>"
let sessionIssuedAt = 0;
let sessionInflight = null;

function tokensFromText(text) {
  return text
    .split(/\r?\n/)
    .filter((l) => l.includes("token="))
    .map((l) => l.split("token=")[1].trim());
}

// Token candidates, most-likely-valid first. Two sources:
//   1. The newest per-launch dsh out logs — the live backend's own token line,
//      written by dsh itself. This is the source of truth and removes dependence
//      on the launcher keeping the shared log in sync (the serve-dsh-web publish
//      used to race the redirected-stdout flush and leave the shared log stale,
//      which 502'd the phone URL).
//   2. The shared proxy token log — where this proxy's own relaunchBackend writes
//      a relaunched backend's token (the child's stdout is inherited into it).
// exchange() tries each candidate until one exchanges (303), so a stale entry
// only costs an extra local round-trip, never a wrong session.
function tokenCandidates() {
  const cands = [];
  try {
    const files = readdirSync(DSH_LOG_DIR)
      .filter((n) => n.startsWith("dsh-web-") && n.endsWith(".out.log"))
      .map((n) => {
        const full = path.join(DSH_LOG_DIR, n);
        let m = 0;
        try { m = statSync(full).mtimeMs; } catch {}
        return { full, m };
      })
      .sort((a, b) => b.m - a.m)
      .slice(0, 3);
    for (const f of files) {
      let t;
      try { t = tokensFromText(readFileSync(f.full, "utf8")).pop(); } catch { continue; }
      if (t) cands.push(t);
    }
  } catch {}
  try {
    cands.push(...tokensFromText(readFileSync(tokenLogPath, "utf8")).reverse());
  } catch {}
  return [...new Set(cands)];
}

function exchangeWith(token) {
  return fetch(`http://${BHOST}:${BPORT}/?token=${token}`, { redirect: "manual" })
    .then((res) => {
      const sc = res.headers.get("set-cookie");
      if (res.status === 303 && sc) {
        sessionCookie = sc.split(";")[0];
        sessionIssuedAt = Date.now();
        return;
      }
      throw new Error(`dsh exchange status ${res.status}`);
    });
}

function exchange() {
  const tokens = tokenCandidates();
  let attempt = Promise.reject(new Error("no token line in " + tokenLogPath));
  for (const token of tokens) {
    attempt = attempt.catch(() => exchangeWith(token));
  }
  return attempt.catch((e) => {
    // A failed PROACTIVE refresh must not null a still-valid cookie: doing so
    // makes the next request wait on a doomed exchange (white-top window).
    // Only a never-exchanged session is fatal; a 401 from the backend still
    // forces a fresh exchange through the retry path in forward().
    if (sessionCookie === null) throw e;
    return;
  });
}

function needsRefresh() {
  return !sessionCookie || Date.now() - sessionIssuedAt > REFRESH_EVERY_MS;
}

function ensureSession(force = false) {
  if (!force && !needsRefresh()) return Promise.resolve();
  if (!sessionInflight) {
    sessionInflight = exchange().finally(() => { sessionInflight = null; });
  }
  return sessionInflight;
}

setInterval(() => { ensureSession(false).catch(() => {}); }, REFRESH_EVERY_MS);

// Background backend recovery. Request-driven recovery (the 503 and upgrade
// handlers call recoverBackend()) only fires when phone traffic hits the
// dead port, so a quiet phone leaves a dead backend down indefinitely.
// With this timer the backend comes back ~10-20s after dying, with or
// without traffic. It never runs against an intentional stop: dsh_stop
// kills the proxy itself before the backend, so no timer survives a stop.
const RECOVERY_CHECK_MS = 10000;
setInterval(() => {
  probePort().then((up) => { if (!up) recoverBackend(); }).catch(() => {});
}, RECOVERY_CHECK_MS);

function relaunchBackend() {
  if (childSpawned) return; // one relaunch at a time
  childSpawned = true;
  // stdio 'inherit' keeps the relaunch's output on the proxy's own stdout,
  // which the canonical launcher (serve-dsh-phone-proxy.ps1) points at the
  // tailnet token log itself — so the relaunched backend's fresh token line
  // lands exactly where tokenCandidates() reads tokens from.
  child = spawn(process.execPath, [dshBin, "web", "--no-open", "--port", String(BPORT), ...webFlags], {
    cwd: workdir,
    detached: false,
    stdio: "inherit",
  });
  console.error("dsh web backend relaunch started:", new Date().toISOString());
  child.on("exit", () => { child = null; childSpawned = false; });
  child.on("error", (e) => { child = null; childSpawned = false; console.error("backend relaunch error:", e.message); });
}

function probePort() {
  return new Promise((resolve) => {
    const p = net.connect(BPORT, BHOST);
    p.once("connect", () => { p.destroy(); resolve(true); });
    p.once("error", () => { p.destroy(); resolve(false); });
  });
}

// Requests are NEVER held waiting for a restart: the phone app's status bar
// is transparent, so a held request leaves the webview's default white
// underpaint showing through behind it for the whole wait, as a white strip
// at the top. Answer a dead backend with the dark error page at once and
// keep trying to bring the backend back in the background instead.
const RECOVERY_WINDOW_MS = 120000;
let recovering = false;

function recoverBackend() {
  if (recovering) return;
  recovering = true;
  const start = Date.now();
  (async () => {
    for (;;) {
      if (await probePort()) { childSpawned = false; recovering = false; return; }
      if (Date.now() - start > RECOVERY_WINDOW_MS) { recovering = false; return; }
      relaunchBackend();
      await new Promise((r) => setTimeout(r, 2000));
    }
  })();
}

// Failed-load page. The phone app's status bar is fully transparent
// (black-translucent), so whatever the page paints shows through behind
// the system glyphs: an unstyled text/plain error renders as a mismatched
// strip.
// A themed page keeps a failed load looking like the app itself — light by
// default, dark when the phone is in dark mode, so it matches whichever
// palette is active.
function errorPage(res, status, title, body, autoRetryMs = 0) {
  res.writeHead(status, { "content-type": "text/html; charset=utf-8" });
  const retry = autoRetryMs > 0 ? `<script>setTimeout(function(){location.reload()},${autoRetryMs})</script>` : "";
  res.end(
    `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#151517" media="(prefers-color-scheme: dark)">
<style>html,body{height:100%;margin:0;background:#fff;color:#0f1115;font:16px/1.5 -apple-system,system-ui,sans-serif}
main{min-height:100%;display:grid;place-content:center;text-align:center;padding:32px 24px}
h1{font-size:20px;margin:0 0 8px}p{margin:0;opacity:.6}
@media (prefers-color-scheme: dark){html,body{background:#151517;color:#f5f5f7}p{opacity:.7}}</style>
</head><body><main><h1>${title}</h1><p>${body}</p>${retry}</main></body></html>`,
  );
}

const server = http.createServer((req, res) => {
  if (!isOwnRequest(req, false)) {
    errorPage(res, 403, "Not allowed", "this request did not come from the DSH page itself");
    return;
  }
  (async () => {
    if (!(await probePort())) {
      recoverBackend();
      errorPage(res, 503, "DSH backend is restarting", "this page retries every 5 seconds", 5000);
      return;
    }
    await ensureSession();
    forward(req, res, false);
  })().catch((e) => {
    if (!res.headersSent) errorPage(res, 502, "DSH backend unreachable", String(e));
  });
});

// Phone URLs may carry a stale `?token=` from an earlier dsh-web process; the
// proxy's injected session supersedes it, and a stale token makes dsh 401 the
// request, so strip the param before forwarding.
function cleanUrl(urlPath) {
  const i = urlPath.indexOf("?");
  if (i === -1) return urlPath;
  const path = urlPath.slice(0, i);
  const params = new URLSearchParams(urlPath.slice(i + 1));
  const had = params.has("token");
  if (!had) return urlPath;
  params.delete("token");
  const rest = params.toString();
  return rest ? path + "?" + rest : path;
}

function forward(req, res, retried) {
  const out = http.request(
    {
      host: BHOST,
      port: BPORT,
      method: req.method,
      path: cleanUrl(req.url),
      // dsh trusts a request only when Origin matches Host (api-request-trust).
      // This proxy already rewrites host and injects the session cookie, so the
      // forwarded Origin must be rewritten to the same backend authority.
      headers: { ...req.headers, host: `${BHOST}:${BPORT}`, origin: `http://${BHOST}:${BPORT}`, cookie: sessionCookie },
    },
    (up) => {
      if (up.statusCode === 401 && !retried) {
        sessionCookie = null;
        ensureSession(true)
          .then(() => forward(req, res, true))
          .catch(() => {
            if (!res.headersSent) errorPage(res, 502, "DSH session rejected", "the backend restarted; reopen the app");
          });
        return;
      }
      const h = { ...up.headers };
      delete h["set-cookie"]; // never leak the dsh session cookie to the phone
      h["x-frame-options"] ??= "SAMEORIGIN"; // no other site may show it in a frame and catch taps
      res.writeHead(up.statusCode, h);
      up.pipe(res);
    },
  );
  out.on("error", () => {
    if (!res.headersSent) errorPage(res, 502, "DSH backend unreachable", "it is restarting; reopen the app");
  });
  req.pipe(out);
}

// WebSocket upgrade (the UI's /api/remote.mux stream). Each upgrade is its own
// socket, so a raw bidirectional bridge with the cookie injected is correct.
server.on("upgrade", (req, socket, head) => {
  // From the start: the phone may cut the connection while the backend is still looked for, and that must not end this proxy.
  socket.on("error", () => socket.destroy());
  if (!isOwnRequest(req, true)) { socket.destroy(); return; }
  (async () => {
    if (!(await probePort())) { recoverBackend(); socket.destroy(); return; }
    await ensureSession();
    if (socket.destroyed) return;
    const headers = { ...req.headers, host: `${BHOST}:${BPORT}`, origin: `http://${BHOST}:${BPORT}`, cookie: sessionCookie };
    const raw = [
      `${req.method || "GET"} ${cleanUrl(req.url)} HTTP/1.1`,
      ...Object.entries(headers).map(([k, v]) => `${k}: ${v}`),
      "",
      "",
    ].join("\r\n");
      const upstream = new net.Socket();
      upstream.connect(BPORT, BHOST, () => {
        upstream.write(raw);
        if (head && head.length) upstream.write(head);
      upstream.pipe(socket);
      socket.pipe(upstream);
    });
    upstream.on("error", () => socket.destroy());
    socket.on("close", () => upstream.destroy());
  })().catch(() => socket.destroy());
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`dsh-phone-proxy: 127.0.0.1:${PORT} -> ${BHOST}:${BPORT}`);
  ensureSession().catch((e) => console.error("initial session exchange failed:", e.message));
});

// A racing second launch (e.g. a desktop-UI restart while the old instance
// still holds the port) must not crash-loop: the existing instance keeps
// serving, so the newcomer exits cleanly.
server.on("error", (e) => {
  if (e.code === "EADDRINUSE") {
    console.error(`dsh-phone-proxy: 127.0.0.1:${PORT} is already held by another dsh-phone-proxy instance; leaving it in place and exiting`);
    process.exit(0);
  }
  console.error(e);
  process.exit(1);
});
