"""Pushes OpenCode session events to ntfy so the phone is told without Tailscale.

OpenCode alerts carry a session slug, duration, and event kind. Desktop alerts
also include task names and bounded result/error previews, as requested.
"""

import base64
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import zstandard

from phone_settings import SETTINGS

CONTROL = os.path.dirname(os.path.abspath(__file__))
OPENCODE = "http://127.0.0.1:4096"
# Links have to work on the phone: these two are shared in the private network, the services' own ports are not.
CLICK_URL = f"https://{SETTINGS['desktop']['host']}:8443"
DSH_SESSIONS = Path(os.path.expanduser("~/.dsh/sessions"))
DSH_CLICK = f"https://{SETTINGS['desktop']['host']}:8445/"  # its start page: DSH has no address for a single session
CHAT_REGISTRY = Path(os.path.expanduser("~/agent-channel/harness-data/conversations.json"))
DSH_POLL = 3
# Startup seeding is for recently raised actionable requests, not history replay.
PENDING_SEED_MAX_AGE_MS = 5 * 60 * 1000
QUESTION_TOOLS = ("ask_user_question", "request_user_input")
# Approval-gated tools: the call itself is the request, pending until a matching
# tool/result arrives. Older DSH versions persisted a distinct approval/asked
# entry instead; both shapes are handled.
APPROVAL_TOOLS = ("approved_removal",)
HEALTH_INTERVAL = 30
DOWN_AFTER_FAILS = 2
STARTUP_GRACE = 600
ERROR_DEDUPE_WINDOW = 60
DESKTOP = None

ERROR_TEXT = {
    "ContextOverflowError": "Ran out of context",
    "MessageOutputLengthError": "Hit the output limit",
    "ProviderAuthError": "Provider auth failed",
    "APIError": "Model API error",
    "StructuredOutputError": "Bad structured output",
    "ContentFilterError": "Blocked by content filter",
}

SERVICES = (
    # llama-server opens its port seconds after launch but answers /health with 503
    # until the model is loaded, so a TCP check would report "online" too early.
    ("Model", lambda: http_ready("http://127.0.0.1:8000/health")),
    ("OpenCode", lambda: port_up(4096)),
    ("DSH", lambda: port_up(3081)),
)


def read_secret(name):
    with open(os.path.join(CONTROL, name), encoding="ascii") as f:
        return f.read().strip()


PASSWORD = read_secret(".opencode-server-password") if SETTINGS.get("opencode_password", True) else ""
TOPIC = read_secret(".ntfy-topic")
AUTH = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()


def log(msg):
    print(f"{datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def fmt_duration(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def push(title, message, priority=3, click=CLICK_URL):
    body = json.dumps({
        "topic": TOPIC,
        "title": title,
        "message": message,
        "priority": priority,
        "click": click,
    }).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    # Only the network call is retried; anything failing after ntfy accepted the
    # message would otherwise resend it.
    for attempt in range(3):
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            log(f"push failed (attempt {attempt + 1}): {title} | {message}: {e}")
            time.sleep(5 * (attempt + 1))
            continue
        log(f"pushed: {title} | {message} -> {click}")
        return True
    return False


_session_cache = {}


def session_link(sid, directory):
    # Mirrors the web UI's route: /<base64url(directory), unpadded>/session/<id>
    if not directory:
        return CLICK_URL
    enc = base64.urlsafe_b64encode(directory.encode("utf-8")).decode().rstrip("=")
    return f"{CLICK_URL}/{enc}/session/{sid}"


def session_info(sid):
    if sid in _session_cache:
        return _session_cache[sid]
    try:
        req = urllib.request.Request(f"{OPENCODE}/session/{sid}", headers={"Authorization": AUTH})
        data = json.load(urllib.request.urlopen(req, timeout=10))
        info = {"slug": data.get("slug") or sid[-8:], "title": data.get("title"), "child": bool(data.get("parentID")),
                "link": session_link(sid, data.get("directory"))}
    except Exception as e:
        log(f"session lookup failed for {sid}: {e}")
        info = {"slug": sid[-8:], "child": False, "link": CLICK_URL}
    _session_cache[sid] = info
    return info


def turn_duration(sid):
    # session.status "busy" fires at step boundaries rather than turn start, so
    # time the turn from the user message that prompted it.
    try:
        req = urllib.request.Request(f"{OPENCODE}/session/{sid}/message?limit=50", headers={"Authorization": AUTH})
        msgs = json.load(urllib.request.urlopen(req, timeout=10))
    except Exception as e:
        log(f"duration lookup failed for {sid}: {e}")
        return None
    created = [m["info"]["time"]["created"] for m in msgs if m.get("info", {}).get("role") == "user"]
    if not created and msgs:
        created = [msgs[0]["info"]["time"]["created"]]
    if not created:
        return None
    return max(0.0, time.time() - created[-1] / 1000)


_last_error = {}
_errored = set()
_asked = set()


def handle(event):
    etype = event.get("type", "")
    props = event.get("properties") or {}
    sid = props.get("sessionID")
    if not sid:
        return
    now = time.monotonic()
    if DESKTOP and etype in ('permission.asked','permission.v2.asked','question.asked','question.v2.asked'):
        if DESKTOP.attention(event,session_info(sid)):return
    # Desktop task lifecycle notifications are emitted after scheduler cleanup,
    # not from intermediate OpenCode idle events.
    if DESKTOP and sid in DESKTOP.tasks and etype in ('session.idle','session.error'):return

    if etype == "session.error":
        # OpenCode emits session.error more than once for a single failure.
        if sid in _last_error and now - _last_error[sid] < ERROR_DEDUPE_WINDOW:
            return
        _last_error[sid] = now
        _errored.add(sid)
        name = (props.get("error") or {}).get("name", "UnknownError")
        if name == "MessageAbortedError":
            return
        info = session_info(sid)
        if info["child"]:
            return
        push("❌ Failed", f"{info['slug']} · {ERROR_TEXT.get(name, 'Unexpected error')}", priority=4,
             click=info["link"])

    elif etype == "session.idle":
        if sid in _errored:
            _errored.discard(sid)
            return
        info = session_info(sid)
        if info["child"]:
            return
        took = turn_duration(sid)
        msg = info["slug"] if took is None else f"{info['slug']} · {fmt_duration(took)}"
        push("✅ Done", msg, priority=3, click=info["link"])

    elif etype in ("permission.asked", "permission.v2.asked", "question.asked", "question.v2.asked"):
        rid = props.get("id")
        if rid in _asked:
            return
        _asked.add(rid)
        info = session_info(sid)
        title = "✋ Needs approval" if etype.startswith("permission") else "💬 Has a question"
        push(title, info["slug"], priority=4, click=info["link"])


def stream_events():
    backoff = 2
    while True:
        try:
            req = urllib.request.Request(f"{OPENCODE}/global/event",
                                         headers={"Authorization": AUTH, "Accept": "text/event-stream"})
            with urllib.request.urlopen(req, timeout=None) as resp:
                log("event stream connected")
                backoff = 2
                buf = []
                while True:
                    raw = resp.readline()
                    if not raw:
                        raise ConnectionError("stream closed")
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("data:"):
                        buf.append(line[5:].lstrip())
                    elif line == "" and buf:
                        data = "\n".join(buf)
                        buf = []
                        try:
                            msg = json.loads(data)
                            handle(msg.get("payload", msg))
                        except Exception as e:
                            log(f"bad event: {e}")
        except Exception as e:
            log(f"event stream error: {e}; reconnecting in {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


def port_up(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            return True
    except OSError:
        return False


def http_ready(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def watch_health():
    started = time.monotonic()
    state = {name: {"name": name, "seen_up": False, "fails": 0, "down_since": None, "startup_alerted": False}
             for name, _ in SERVICES}

    while True:
        now = time.monotonic()
        for name, check in SERVICES:
            s = state[name]
            if check():
                if s["down_since"] is not None:
                    push(f"🟢 {s['name']} back online", f"Down for {fmt_duration(now - s['down_since'])}", priority=2)
                s.update(seen_up=True, fails=0, down_since=None)
                continue

            s["fails"] += 1
            if s["seen_up"] and s["down_since"] is None and s["fails"] >= DOWN_AFTER_FAILS:
                s["down_since"] = now - HEALTH_INTERVAL * (DOWN_AFTER_FAILS - 1)
                push(f"🔴 {s['name']} offline", "Sessions will fail until it's back", priority=5)
            elif not s["seen_up"] and not s["startup_alerted"] and now - started > STARTUP_GRACE:
                s["startup_alerted"] = True
                s["down_since"] = now
                push(f"🔴 {s['name']} didn't start", "Still down 10 min after login", priority=5)
        time.sleep(HEALTH_INTERVAL)


# --- DSH (DeepSeek Harness) session events ---------------------------------
#
# DSH has no global event stream, so the watcher tails the session persistence
# files (~/.dsh/sessions/<dir>/session-<uuid>/session.vN.jsonl.zstd, multi-frame
# zstd JSONL, one entry per line). Top-level sessions only: subagent files live
# in bare <uuid> sibling directories and are skipped, matching the OpenCode
# child-skip. The session header entry carries the id at the top level and has
# no seq, so the seed pass uses it for the slug and the click link.
#
# Event mapping (DSH session entry kinds):
#   turn/end completed  -> "Done"            turn/end error       -> "Failed"
#   turn/end max-tokens -> "Output limit"     turn/end blocked    -> "Turn blocked"
#   turn/end aborted/interrupted/forked -> no push (user/system stopped it)
#   tool/call ask_user_question / request_user_input -> "Has a question"
#   tool/call approved_removal, no matching tool/result yet -> "Needs approval"
#   approval/asked (older DSH: removal gate, sandbox escalation) -> "Needs approval"

_dsh_state = {}


def _dsh_read_lines(path):
    """All JSONL entries of a zstd session file, or None while it is mid-write.

    A truncated trailing line means the writer is mid-append: return None so the
    stat signature is not marked processed and the read is retried next tick.
    """
    with open(path, "rb") as f:
        data = zstandard.ZstdDecompressor().stream_reader(f).read()
    lines = data.decode("utf-8", "replace").splitlines()
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except (ValueError, TypeError):
            return None  # truncated trailing line: file still being written
    return entries


def _dsh_entry_label(state, entry):
    if entry.get("type") == "session/title":
        state["title"] = (entry.get("data") or {}).get("title")
    return state.get("title") or state.get("slug", "")


def _dsh_question_preview(entry):
    try:
        args = json.loads((entry.get("data") or {}).get("arguments") or "{}")
        questions = args.get("questions") or []
        text = (questions[0] or {}).get("question") or ""
    except (ValueError, TypeError, AttributeError):
        return ""
    return (text[:60] + "…") if len(text) > 60 else text


def _dsh_approval_message(label, data):
    """One-line 'tool: reason' preview for an approval/asked entry (bounded for the phone card)."""
    tool = data.get("toolName") or ""
    reason = (data.get("reason") or "").replace("\n", " ")
    if len(reason) > 140:
        reason = reason[:140] + "…"
    detail = f"{tool}: {reason}" if tool and reason else (reason or tool)
    return f"{label} · {detail}" if detail else label


def _dsh_removal_approval_reason(data):
    """One-line reason preview for an approval-gated tool call (its card reason)."""
    try:
        args = json.loads(data.get("arguments") or "{}")
    except (ValueError, TypeError):
        return ""
    reason = str(args.get("reason") or "").replace("\n", " ")
    return (reason[:140] + "…") if len(reason) > 140 else reason


def _in_a_chat(state):
    """Whether a session belongs to the shared chat. Its permission questions are told by
    desktop-notifications.py, which links to the chat, where they can be answered."""
    try:
        chats = json.loads(CHAT_REGISTRY.read_text(encoding="utf-8"))
        return bool(state.get("sid")) and any(chat.get("sessionId") == state["sid"] for chat in chats)
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _dsh_ask(state, push, message):
    if not _in_a_chat(state):
        push("✋ Needs approval", message, priority=4, click=state.get("click"))


def _dsh_process(path, entry, push):
    etype, data = entry.get("type"), entry.get("data") or {}
    # dsh_tick guarantees the state exists, keyed by the string path.
    state = _dsh_state[str(path)]
    label = state.get("title") or state.get("slug") or "DSH"
    if etype == "session":
        # v4 session headers carry the id at the top level, not in data.
        sid = entry.get("id") or data.get("id")
        state["slug"] = (sid or state.get("slug") or "")[-8:]
        state["sid"] = sid
        state["click"] = DSH_CLICK
        return
    if etype == "session/title":
        state["title"] = data.get("title")
        return
    if etype == "turn/start":
        state.setdefault("turns", {})[data.get("turn")] = entry.get("time")
        return
    if etype == "turn/end":
        turn = data.get("turn")
        started = state.get("turns", {}).pop(turn, None)
        now_ms = entry.get("time") or int(time.time() * 1000)
        took = (now_ms - started) / 1000 if started else None
        reason = (data.get("reason") or {})
        kind = reason.get("kind")
        if kind == "completed":
            msg = label if took is None else f"{label} · {fmt_duration(took)}"
            push("✅ Done", msg, priority=3, click=state.get("click"))
        elif kind == "error":
            # DSH can emit several error entries for one failed turn; dedupe like OpenCode.
            last = state.get("last_error")
            if last and time.monotonic() - last < ERROR_DEDUPE_WINDOW:
                return
            state["last_error"] = time.monotonic()
            error = reason.get("error") or {}
            friendly = error.get("message") or error.get("code") or "Model error"
            push("❌ Failed", f"{label} · {friendly}", priority=4, click=state.get("click"))
        elif kind == "max-tokens":
            push("⚠️ Output limit", f"{label} · hit the output limit", priority=4, click=state.get("click"))
        elif kind == "blocked":
            push("🚫 Turn blocked", label, priority=4, click=state.get("click"))
        # aborted / interrupted / forked: user or system stopped the turn; no push.
        return
    if etype == "approval/asked":
        # The removal-approvals gate (and sandbox escalations) route every
        # approval request through this entry; push so the phone can answer it.
        rid = data.get("id")
        if rid and rid not in state.get("approvals", ()):
            approvals = state.setdefault("approvals", [])
            approvals.append(rid)
            del approvals[:-200]
            _dsh_ask(state, push, _dsh_approval_message(label, data))
        return
    if etype == "approval/decided":
        return
    if etype == "tool/call" and data.get("name") in QUESTION_TOOLS:
        rid = data.get("callId")
        if rid and rid not in state.get("asked", ()):
            asked = state.setdefault("asked", [])
            asked.append(rid)
            del asked[:-200]
            preview = _dsh_question_preview(entry)
            msg = f"{label} · {preview}" if preview else label
            push("💬 Has a question", msg, priority=4, click=state.get("click"))
    if etype == "tool/call" and data.get("name") in APPROVAL_TOOLS:
        # v4 sessions persist the approval request as the tool call itself; it
        # stays pending until a matching tool/result settles it.
        rid = data.get("callId")
        if rid and rid not in state.get("approvals", ()):
            approvals = state.setdefault("approvals", [])
            approvals.append(rid)
            del approvals[:-200]
            reason = _dsh_removal_approval_reason(data)
            msg = f"{label} · {reason}" if reason else label
            _dsh_ask(state, push, msg)


def _dsh_result_call_id(data):
    """Call id of a tool/result entry across formats.

    Older records carry data.callId; v4 records carry it as data.toolCallId and
    inside data.message (message.toolCallId or message.source.callId).
    """
    cid = data.get("callId") or data.get("toolCallId")
    if not cid:
        message = data.get("message") or {}
        source = message.get("source") or {}
        cid = message.get("toolCallId") or source.get("callId")
    return cid


def _dsh_pending(path, entries, push):
    """Seed recently raised actionable requests; consume older history silently."""
    key = str(path)
    if _dsh_state[key].get("seeded"):
        return
    now_ms = time.time() * 1000
    def recent(entry):
        stamp = entry.get("time")
        return (isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                and 0 <= now_ms - stamp <= PENDING_SEED_MAX_AGE_MS)
    open_approvals, decided = [], set()
    open_calls, open_approval_calls, results = [], [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        etype, data = entry.get("type"), entry.get("data") or {}
        if etype == "approval/asked" and data.get("id"):
            open_approvals.append((entry, data))
        elif etype == "approval/decided" and data.get("id"):
            decided.add(data["id"])
        elif etype == "tool/call" and data.get("name") in QUESTION_TOOLS:
            open_calls.append((data.get("callId"), entry, data))
        elif etype == "tool/call" and data.get("name") in APPROVAL_TOOLS:
            open_approval_calls.append((entry, data))
        elif etype == "tool/result":
            cid = _dsh_result_call_id(data)
            if cid:
                results.add(cid)
    label = _dsh_state[key].get("title") or _dsh_state[key].get("slug") or "DSH"
    for entry, data in open_approvals:
        if data["id"] not in decided and recent(entry):
            _dsh_state[key]["approvals"] = [data["id"]]
            _dsh_ask(_dsh_state[key], push, _dsh_approval_message(label, data))
            break
    for entry, data in open_approval_calls:
        cid = data.get("callId")
        if cid and cid not in results and recent(entry):
            _dsh_state[key]["approvals"] = [cid]
            reason = _dsh_removal_approval_reason(data)
            msg = f"{label} · {reason}" if reason else label
            _dsh_ask(_dsh_state[key], push, msg)
            break
    for call_id, entry, data in open_calls:
        if call_id and call_id not in results and recent(entry):
            _dsh_state[key]["asked"] = [call_id]
            preview = _dsh_question_preview({"data": data})
            msg = f"{label} · {preview}" if preview else label
            push("💬 Has a question", msg, priority=4, click=_dsh_state[key].get("click"))
            break


def dsh_tick(dctx_stats):
    # One scan pass over every session directory; the loop below sleeps between
    # ticks. Split out so tests can drive a single tick without the infinite loop.
    for directory in (list(DSH_SESSIONS.iterdir()) if DSH_SESSIONS.is_dir() else []):
        # Current layout nests files one level down in <dir>/session-<uuid>/;
        # the flat <dir>/ layout of older DSH versions still works.
        for path in sorted(set(directory.glob("session.v*.jsonl.zstd"))
                          | set(directory.glob("*/session.v*.jsonl.zstd"))):
            # Subagent files sit in bare <uuid> sibling directories; skip them,
            # matching the OpenCode child-skip.
            if path.parent != directory and not path.parent.name.startswith("session-"):
                continue
            key = str(path)
            try:
                stat = path.stat()
            except OSError:
                continue
            signature = (stat.st_mtime_ns, stat.st_size)
            state = _dsh_state.get(key)
            if state is None:
                # DSH seq numbers start at 0, so the watermark starts below that.
                state = _dsh_state[key] = {"seeded": False, "last_seq": -1}
            if dctx_stats.get(key) == signature:
                continue
            try:
                entries = _dsh_read_lines(path)
            except (OSError, zstandard.ZstdError) as exc:
                log(f"DSH session read failed for {path.name}: {exc}")
                continue
            if entries is None:
                continue  # truncated tail; re-read next tick
            fresh = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                seq = entry.get("seq")
                if not isinstance(seq, int):
                    # The session header has no seq; it is only fresh before any
                    # numbered entry has been consumed (last_seq still -1).
                    if seq is None and state["last_seq"] < 0:
                        fresh.append(entry)
                    continue
                if seq <= state["last_seq"]:
                    continue
                fresh.append(entry)
            if fresh:
                seeded = state["seeded"]
                for entry in fresh:
                    if seeded:
                        _dsh_process(path, entry, push)
                    elif entry.get("type") in ("session", "session/title", "turn/start"):
                        _dsh_process(path, entry, push)  # seed labels/timers without pushing
                if not seeded:
                    _dsh_pending(path, entries, push)
                    state["seeded"] = True
                state["last_seq"] = max(e.get("seq") or 0 for e in fresh)
            dctx_stats[key] = signature


def dsh_watcher():
    dctx_stats = {}
    log("DSH session watcher starting")
    while True:
        dsh_tick(dctx_stats)
        time.sleep(DSH_POLL)


if __name__ == "__main__":
    # Both Desktop Controls and the OpenCode launcher may start this. Only one owns ntfy.
    import ctypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.restype=ctypes.c_void_p
    mutex=kernel.CreateMutexW(None,False,f"Local\\{SETTINGS['instance']}DesktopNotifier")
    if ctypes.get_last_error()==183:sys.exit(0)
    # Redirected stdout on Windows defaults to cp1252, which can't encode the emoji titles.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    log(f"notify-watcher starting, topic suffix ...{TOPIC[-6:]}")
    spec=importlib.util.spec_from_file_location('desktop_notifications',os.path.join(CONTROL,'desktop-notifications.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    DESKTOP=module.DesktopNotifications(os.path.join(CONTROL,'state','desktop-notifications.json'),push)
    try:DESKTOP.schedule_snapshot(module.get('/api/schedules'))
    except Exception:pass
    threading.Thread(target=DESKTOP.poll,daemon=True).start()
    threading.Thread(target=dsh_watcher,daemon=True).start()
    # Model stops are normal with on-demand scheduling; control results and task
    # failures replace the old unconditional model-offline health alarm.
    stream_events()
