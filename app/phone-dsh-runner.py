"""DSH runner for scheduled tasks: drives DSH sessions through the web API.

Unlike OpenCodeRunner, DSH does not own a model gateway: the DSH web server
routes every session through the local llama-swap endpoint, so a run only
needs the DSH server up. Sessions are durable; a task keeps its session id
and can continue across DSH restarts and desktop reboots. Conversation view
and run outcomes are read with unary Remote calls (session/list, projections,
page); no WebSocket streams are involved.
"""
import json
import os
import re
import threading
import time
from pathlib import Path
from report_validation import FINAL_REPORT_INSTRUCTION, report_is_final

# Unattended auto-resolve (same stance as the OpenCode runner in phone-schedules.py):
# a DSH task blocked on a human answer must not stall the queue. After this many
# seconds with no answer, the scheduler cancels the DSH turn, which settles every
# pending removal approval as "cancelled" (targets left untouched) and lets the
# model report the blocked steps and finish. Override per task with auto_resolve_seconds.
AUTO_RESOLVE_SECONDS = 600

# The scheduled prompt is the only text this runner sends, so the run's model identity has
# to ride at the head of it (added 2026-11-17, with MODEL_BANNER in phone-schedules.py: a
# task prompt must never have to guess which backend it is sitting on). Kept short because
# ~/.dsh/AGENTS.md already carries the worker budget and delegation rules for DSH sessions.
MODEL_BANNER = {  # 'next' (qwen3.8-flash-next) banner deleted 2026-12-23; unlisted keys get no banner.
    # 2026-12-14: dsv41/dsv41u banners retired with the 1017 routes.
    'dsv411214': ('RUN MODEL: this scheduled run is on deepseek-v4.1-flash-1214, the '
                'DeepSeek-V4.1-Flash-1214 card (AtomicChat IQ2_XS build, repo rev b2a70d8f: '
                'GSQ-RCO 2.632 bpw backbone + IQ4_NL Engram, on strata-dsv41 0.1.59 + the fork '
                'serve layer). 1M context (native ceiling 1,048,576; DSH compaction ratio 0.85); '
                'native vision tower (BF16 mmproj). Rollback verdict 2026-12-17: deep decode '
                '11.6-13.4 tok/s @ ~73K, short 12.2-17.7; DSpark auto-disabled by the engine on '
                'this pack (175 GB experts vs 32 GB VRAM -- verify rounds lose). (History: '
                'IQ2_XXS era 2026-12-14..17, retired; the stock-1017 rollback does not exist.)\n\n'),
    'qwen4': ('RUN MODEL: this scheduled run is on qwen4-35b-a3b, the Qwen4 route on the '
              'official Basalt 0.7.1 + 34G pack (answers differ from the other routes; quality is '
              'publisher-measured only). The worker pool is '
              'delegate_muse: ONE batch of up to five self-contained assignments on Muse '
              'Glimmer (300,000-token ceiling); the relay card-stops the stack and restores this '
              'route afterwards. Issue no '
              'request from this chat until the batch settles.\n\n'),
    'muse': ('RUN MODEL: this scheduled run is on muse-glimmer (Muse Glimmer 1.5 30B NVFP4, '
             'Meta Superintelligence Labs, Apache 2.0, official Basalt 0.10.0 + the official '
             'jesdga pack with the DFlash-2 drafter). Window 1,048,576 -- the engine HARD cap '
             'for this architecture (no 1.2M ladder); DSH compaction 0.85 fires ~891K. Dense '
             'model: no expert tiers. Worker work belongs in ONE delegate_muse batch '
             '(5 lanes at 300,000). Reasoning is '
             'always on (effort low/medium/high/xhigh, default xhigh).\n\n'),
    'mistral': ('RUN MODEL: this scheduled run is on mistral-5-nano (Mistral 5 Nano, '
                'NemoChonk-95B-A7B-Preview, 95.2B / 6.7B active MoE, MXFP4 + MTP drafter, '
                'official Basalt 0.11.0). Window 1,048,576 (training length). Reasoning '
                'always on (low/high/max, default high). Main route only: worker work '
                'goes through ONE delegate_muse batch.\n\n'),
}

# Stage-5 scheduled-session tagging (2026-12-12) — DUPLICATED from
# phone-schedules.py (house pattern: AUTO_RESOLVE_SECONDS/MODEL_BANNER are
# duplicated the same way). Keep the registry format in sync with the canonical
# copy there: sessionId keys, epoch-SECOND timestamps, atomic temp+replace
# writes, file = browser-tools\scheduled-sessions.json. WHY per-session: DSH
# scheduled runs share the web server (web profile mount = interactive
# posture), so the unattended ratchet for scheduled runs must come from the
# tag — the DSH browser-tools adapter reads this registry and ratchets tagged
# sessions to posture:unattended. Fail-open: an untagged/unreadable session
# keeps its mount posture; tagging only ever ADDS restriction.
SCHEDULED_SESSION_REGISTRY = str(Path(__file__).parent / 'browser-tools' / 'scheduled-sessions.json')
SCHEDULED_TAG_TTL_SECONDS = 6 * 3600  # safety net for crashed runs; the finally clears its own tag

def _read_scheduled_registry(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def _write_scheduled_registry(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(tmp, path)

def tag_scheduled_session(session, task_id, title, registry_path=SCHEDULED_SESSION_REGISTRY, ttl=SCHEDULED_TAG_TTL_SECONDS):
    data = _read_scheduled_registry(registry_path)
    data[str(session)] = {'taskId': str(task_id), 'title': str(title), 'startedAt': time.time(), 'expiresAt': time.time() + ttl}
    _write_scheduled_registry(registry_path, data)

def untag_scheduled_session(session, registry_path=SCHEDULED_SESSION_REGISTRY):
    data = _read_scheduled_registry(registry_path)
    if str(session) in data:
        del data[str(session)]
        _write_scheduled_registry(registry_path, data)

class DshRunner:
    def __init__(self, controller, rpc, models, provider, sleep=time.sleep):
        self.controller = controller
        self.rpc = rpc
        self.models = models
        self.provider = provider
        self.sleep = sleep
        self.monitor_poll = 15
        self.lock = threading.Lock()
        # A run is only over after this many consecutive idle polls: DSH ends a
        # turn to await delegated workers and then continues the same run, so one
        # idle observation alone is not proof that the task finished.
        self.quiet_polls = 2
        self.runtime = getattr(controller, 'runtime', None)
        self.start_lock = threading.Lock()
        self.start_attempt = None
        self.start_window = 60

    # --- DSH server liveness --------------------------------------------
    def _online(self):
        try:
            self.rpc.ping()
            return True
        except Exception:
            return False

    def _start_server(self):
        """Start the DSH web server once per start window; True if a start was attempted."""
        if self.runtime is None:
            return False
        with self.start_lock:
            now = time.monotonic()
            if self.start_attempt is not None and now - self.start_attempt < self.start_window:
                return False
            self.start_attempt = now
        try:
            self.runtime.start_dsh()
        except Exception:
            return False
        return True

    def _start_server_async(self):
        threading.Thread(target=self._start_server, daemon=True).start()

    # --- Schedules loop interface -------------------------------------
    def ready(self, run):
        with self.controller.lock:
            if self.controller.current: return False
        if self._online(): return True
        # The scheduled task is the reason DSH must be up: start it here instead
        # of failing the run with a "server unreachable" message.
        self._start_server()
        if self._online(): return True
        raise RuntimeError('Cannot reach the DSH web server on 127.0.0.1:3081 and it did not start; see the latest phone-launch log.')

    def idle(self):
        return True

    def global_sessions(self):
        return []

    def ensure_chat(self):
        return None

    # --- execution ------------------------------------------------------
    def execute(self, store, run):
        ident = run['id']
        task = run['task']
        result, message, report, session = 'failed', '', None, None
        with self.controller.lock:
            if self.controller.current: return
            with store.lock:
                row = store.db.execute('SELECT state FROM runs WHERE id=?', (ident,)).fetchone()
                if not row or row['state'] != 'queued': return
                store.update_run(ident, state='starting', started=store.clock(), message='Preparing the DSH session.')
                self.controller.current = 'dsh-schedule:' + ident
        try:
            session = store.task(task['id']).get('session_id')
            model = task.get('model')
            if not session:
                created = self.rpc.rpc('session/create', {'request': {'cwd': task['directory']}})
                session = created.get('sessionId')
                store.save_session(task['id'], session)
            if model in self.models:
                self.rpc.rpc('session/selectModel', {'request': {'sessionId': session, 'provider': self.provider, 'model': self.models[model]}})
            store.update_run(ident, session_id=session, model=model, state='dispatching', message='Sending the scheduled prompt to DSH.')
            # Stage-5 tagging: register this session as an unattended scheduled
            # run for the DSH browser-tools adapter (posture ratchet — the web
            # profile's mount is interactive). Best-effort: a failed tag write
            # leaves the run on its mount posture.
            try: tag_scheduled_session(session, task['id'], task.get('title', ''))
            except OSError: pass
            # DSH has no per-request system field, so the model banner rides at the head
            # of the scheduled prompt itself (a manual reply from the user is sent as typed).
            text = run.get('input') or task['prompt']
            if not run.get('input'):
                text = (MODEL_BANNER.get(model) or '') + text + FINAL_REPORT_INSTRUCTION
            self.rpc.rpc('session/prompt', {'request': {'requestId': ident, 'sessionId': session, 'mode': 'queue', 'content': [{'type': 'text', 'text': text}]}})
            store.update_run(ident, state='running', message='Running in DSH.')
            idle = 0
            waited = None
            auto_resolved = []
            limit = int(task.get('auto_resolve_seconds') or AUTO_RESOLVE_SECONDS)
            while True:
                if store.run(ident).get('cancel_requested'):
                    self.rpc.rpc('session/cancel', {'request': {'sessionId': session}})
                    result, message, report = 'cancelled', 'Stopped by you.', None
                    break
                try:
                    rows = self._rows()
                    row = rows.get(session) or {}
                    pending = self._pending(row, rows)
                    if row.get('running') or pending:
                        idle = 0
                        if pending in ('question', 'approval'):
                            # A human answer (question card or removal approval) blocks
                            # the turn, and the DSH API cannot answer either one from
                            # here: both are one-shot remote events held by the client
                            # that received them. So mirror the OpenCode runner's
                            # unattended auto-resolve: after the limit with no answer,
                            # cancel the turn. That is the safe resolution - a pending
                            # removal approval settles as cancelled (targets left
                            # untouched) and a question ends unanswered - and the model
                            # reports the blocked steps and the run finishes.
                            waited, resolved = self._auto_resolve(store, session, limit, waited)
                            if resolved:
                                if pending == 'approval':
                                    auto_resolved.append('after %ds: removal approval(s) denied (turn cancelled, targets left untouched)' % limit)
                                    store.update_run(ident, state='running', message='Nobody answered the pending removal approval within %d s, so the scheduler resolved it itself and the task continues.' % limit, monitor_error=None)
                                else:
                                    auto_resolved.append('after %ds: question(s) left unanswered (turn cancelled)' % limit)
                                    store.update_run(ident, state='running', message='Nobody answered the pending question within %d s, so the scheduler resolved it itself and the task continues.' % limit, monitor_error=None)
                            elif pending == 'approval':
                                store.update_run(ident, state='needs_approval', message='Waiting for the removal approval in the DSH web UI (auto-resolves after %d s).' % limit, monitor_error=None)
                            else:
                                store.update_run(ident, state='needs_approval', message='Waiting for your answer. Open the DSH web UI and answer this task’s session to continue. (Auto-resolves after %d s.)' % limit, monitor_error=None)
                        elif pending == 'subagent':
                            store.update_run(ident, state='running', message='Waiting for delegated workers to finish.', monitor_error=None)
                        elif pending == 'turn':
                            store.update_run(ident, state='running', message='Waiting for DSH to start the next step.', monitor_error=None)
                        else:
                            store.update_run(ident, state='running', message='Running in DSH.', monitor_error=None)
                    else:
                        # DSH is idle: only a quiet stretch with no queued turn and
                        # no running worker proves the run is finished.
                        idle += 1
                        waited = None
                        if idle >= self.quiet_polls:
                            result, message, report = self._read_outcome(session, ident)
                            if auto_resolved:
                                message = (message + ' Unattended auto-resolve: ' + '; '.join(auto_resolved) + '.')
                            break
                except Exception as exc:
                    store.update_run(ident, state='running', message='Reconnecting to DSH. The task may still be running; its prompt will not be resent.', monitor_error=str(exc)[:500])
                self.sleep(self.monitor_poll)
        except Exception as exc:
            if not session and not message:
                result, message = 'failed', str(exc)[:2000]
            elif result == 'failed' and 'interrupted' not in message:
                message = (message + ' Inspect the DSH session; the prompt was not resent. ' + str(exc)[:300]).strip()
        finally:
            # Stage-5: clear the scheduled-session tag (browser-tools posture
            # ratchet) — the run is over, whatever its outcome. A manual reply
            # after this point goes through the web UI untagged (interactive).
            if session:
                try: untag_scheduled_session(session)
                except OSError: pass
            cleanup = 'DSH session kept open; open the DSH web UI to continue it.' if session else 'No DSH session was created.'
            store.update_run(ident, state=result, finished=store.clock(), message=message, report=report if result == 'succeeded' else None, cleanup=cleanup)
            with self.controller.lock:
                self.controller.current = None

    def _rows(self):
        value = self.rpc.rpc('session/list', {'_request': {}})
        return {s.get('sessionId'): s for s in (value or {}).get('items', []) if s.get('sessionId')}

    def _row(self, session):
        return self._rows().get(session) or {}

    def _pending(self, row, rows):
        """Why the session still has work in flight, or None.

        DSH reports `running` false between a turn and the follow-up that carries
        a delegated worker's result, so an idle parent is not a finished run.
        Only signals the harness itself consumes count: a running parent, a
        running catalog child, an active question, or a queued next turn. The
        inbox's next-step bucket is deliberately ignored: it can hold a stale
        subagent notice from an earlier failed run and would hang every retry.
        """
        values = (row.get('projections') or {}).get('values') or {}
        questions = (values.get('userQuestions') or {}).get('active') or []
        if questions: return 'question'
        for child in values.get('subagentCatalog') or []:
            if not isinstance(child, dict): continue
            child_row = rows.get(child.get('id'))
            if child_row and child_row.get('running'): return 'subagent'
        if self._pending_approvals(row.get('sessionId')): return 'approval'
        if (values.get('inbox') or {}).get('next-turn'): return 'turn'
        return None

    def _pending_approvals(self, session):
        """Count DSH approval requests that were asked but never decided (unanswered cards).

        Read from the session event log: an `approval/asked` event with no matching
        `approval/decided`. A blocked turn emits nothing after its asked event, so a
        pending card is always near the end of the log. Returns 0 on any read failure -
        a failed read must never fail the run; the next poll retries.
        """
        if not session: return 0
        try:
            value = self.rpc.rpc('session/projections', {'request': {'sessionId': session}})
            baseline = (value or {}).get('asOfSeq')
            if baseline is None: return 0
            page = self.rpc.rpc('session/page', {'request': {'address': {'kind': 'session', 'sessionId': session}, 'throughSeq': baseline, 'maxMessages': 120}})
            asked, decided = set(), set()
            for record in page.get('records', []):
                ev = record.get('event') or {}
                data = ev.get('data') or {}
                if ev.get('type') == 'approval/asked' and data.get('id'): asked.add(data['id'])
                elif ev.get('type') == 'approval/decided' and data.get('id'): decided.add(data['id'])
            return len(asked - decided)
        except Exception:
            return 0

    def _auto_resolve(self, store, session, limit, waited):
        """Track the unattended auto-resolve timer for a blocked DSH turn.

        Returns (waited, resolved): `resolved` is True exactly when the limit elapsed
        without an answer and the turn was cancelled this poll. Cancelling is the safe
        unattended resolution - pending removal approvals settle as cancelled (targets
        left untouched) and the model reports the blocked steps - so a DSH task can
        never stall the queue the way a question-only monitor would.
        """
        now = store.clock()
        if waited is None: return now, False
        if now - waited < limit: return waited, False
        try:
            self.rpc.rpc('session/cancel', {'request': {'sessionId': session}})
        except Exception:
            pass
        return None, True

    def _read_outcome(self, session, request_id):
        """Read the final turn result for one run: (state, message, report)."""
        value = self.rpc.rpc('session/projections', {'request': {'sessionId': session}})
        baseline = value.get('asOfSeq') if isinstance(value, dict) else None
        if baseline is None:
            return 'interrupted', 'The DSH session could not be read; open the DSH web UI to inspect it.', None
        page = self.rpc.rpc('session/page', {'request': {'address': {'kind': 'session', 'sessionId': session}, 'throughSeq': baseline, 'maxMessages': 300}})
        records = page.get('records', [])
        events = [r.get('event') or {} for r in records]
        my_seq, my = None, None
        for ev in events:
            if ev.get('type') == 'user/message':
                source = ev.get('data', {}).get('source')
                if isinstance(source, dict) and source.get('rpcId') == request_id:
                    my_seq, my = ev.get('seq'), ev
        after = [ev for ev in events if (my_seq is None or (ev.get('seq') or 0) > my_seq)]
        end = next((ev for ev in reversed(after) if ev.get('type') == 'turn/end'), None)
        last_assistant = next((ev for ev in reversed(after) if ev.get('type') == 'assistant/message'), None)
        report = None
        if last_assistant is not None:
            content = (last_assistant.get('data') or {}).get('message', {}).get('content') or []
            report = '\n'.join(b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text' and b.get('text')).strip() or None
        valid_report = bool(report and report_is_final(report))
        if end is None:
            if valid_report:
                return 'succeeded', 'DSH finished the turn without a final event.', report
            return 'interrupted', 'The DSH turn ended before a valid final report; open the DSH web UI to inspect it.', None
        reason = (end.get('data') or {}).get('reason') or {}
        kind = reason.get('kind') if isinstance(reason, dict) else None
        if kind == 'completed':
            if valid_report:
                return 'succeeded', 'Task completed.', report
            return 'interrupted', 'DSH completed the turn without a valid final report; literal tool-call markup was present.', None
        if kind == 'error':
            return 'failed', 'DSH model error: ' + json.dumps(reason.get('error') or reason)[:400], report
        if kind == 'max-tokens':
            return 'failed', 'The model ran out of output tokens before finishing.', report
        if kind == 'blocked':
            return 'failed', 'The DSH turn was blocked (session archived or gated).', report
        if kind == 'aborted':
            return 'cancelled', 'The DSH turn was aborted.', report
        return 'interrupted', f'The DSH turn ended as {kind or "unknown"}; open the DSH web UI to inspect it.', report

    # --- conversation view for the Tasks tab ---------------------------
    def conversation_view(self, task, limit, before):
        session = task.get('session_id')
        if not session:
            return {'messages': [], 'session_state': 'idle', 'permissions': [], 'questions': []}
        # Subagent session logs only page through their durable parent address.
        subagent = task.get('subagent')
        if subagent:
            address = {'kind': 'subagent', 'parentSessionId': subagent['parentSessionId'],
                       'childSessionId': subagent['childSessionId'], 'mode': subagent.get('mode') or 'unknown'}
        else:
            address = {'kind': 'session', 'sessionId': session}
        try:
            value = self.rpc.rpc('session/projections', {'request': {'sessionId': session}})
        except Exception:
            # Opening a DSH task's chat is also a reason for the server to be up;
            # start it in the background so this 15-second phone poll still fails
            # fast and the next one finds a live server.
            self._start_server_async()
            raise
        baseline = value.get('asOfSeq') if isinstance(value, dict) else None
        if baseline is None:
            return {'messages': [], 'session_state': 'idle', 'permissions': [], 'questions': []}
        through = baseline
        if before is not None:
            # Page cursors arrive as message ids like 'a123'; the digits are the event seq.
            digits = re.sub(r'\D', '', str(before))
            if digits: through = max(0, int(digits) - 1)
        page = self.rpc.rpc('session/page', {'request': {'address': address, 'throughSeq': through, 'maxMessages': limit}})
        rows = self._rows()
        row = rows.get(session) or {}
        # "busy" keeps interim prose in the activity pill while a turn is between
        # rounds or waiting for delegated workers; only the final output is shown.
        state = 'busy' if row.get('running') or self._pending(row, rows) else 'idle'
        return {'messages': self._messages(page.get('records', [])), 'session_state': state, 'permissions': [], 'questions': []}

    def _messages(self, records):
        events = [r.get('event') or {} for r in records]
        tool_states = {}
        for ev in events:
            if ev.get('type') != 'tool/result': continue
            data = ev.get('data') or {}
            msg = data.get('message') or {}
            text = '\n'.join(b.get('text', '') for b in (msg.get('content') or []) if isinstance(b, dict) and b.get('type') == 'text' and b.get('text'))
            tool_states[msg.get('toolCallId')] = {
                'status': 'error' if data.get('error') or msg.get('isError') else 'completed',
                'output': text or None,
                'error': (data.get('error') or {}).get('reason') if isinstance(data.get('error'), dict) else (data.get('error') if isinstance(data.get('error'), str) else None),
            }
        messages = []
        for ev in events:
            etype = ev.get('type')
            seq = ev.get('seq', 0)
            ts = ev.get('time', 0)
            if etype == 'user/message':
                source = (ev.get('data') or {}).get('source')
                if isinstance(source, dict) and source.get('kind') not in (None, 'user'):
                    # DSH context injections (agent instructions, runtime
                    # context, skill catalog, time context) arrive as
                    # user-role messages; they are not task conversation.
                    continue
                parts = []
                for block in ev.get('data', {}).get('content') or []:
                    if not isinstance(block, dict): continue
                    if block.get('type') == 'text' and block.get('text'): parts.append({'type': 'text', 'text': block['text']})
                    elif block.get('type') in ('image', 'file'): parts.append({'type': 'file', 'filename': block.get('name') or block.get('filename') or 'attachment'})
                if not parts: continue
                messages.append({'info': {'role': 'user', 'id': 'u' + str(seq), 'time': {'created': ts}}, 'parts': parts})
            elif etype == 'assistant/message':
                msg = (ev.get('data') or {}).get('message') or {}
                parts = []
                for block in msg.get('content') or []:
                    if not isinstance(block, dict): continue
                    btype = block.get('type')
                    if btype == 'text' and block.get('text'): parts.append({'type': 'text', 'text': block['text']})
                    elif btype == 'reasoning' and block.get('text'): parts.append({'type': 'reasoning', 'text': block['text']})
                    elif btype == 'tool-call':
                        state = tool_states.get(block.get('id')) or {'status': 'running'}
                        part = {'type': 'tool', 'tool': block.get('name') or 'Tool', 'id': block.get('id'), 'state': {'status': state.get('status'), 'input': block.get('arguments')}}
                        if state.get('output'): part['state']['output'] = state['output']
                        if state.get('error'): part['state']['error'] = state['error']
                        parts.append(part)
                    elif btype in ('image', 'file'): parts.append({'type': 'file', 'filename': block.get('name') or block.get('filename') or 'attachment'})
                if not parts: continue
                messages.append({'info': {'role': 'assistant', 'id': 'a' + str(seq), 'finish': 'stop', 'time': {'created': ts, 'completed': ts}, 'summary': False}, 'parts': parts})
        messages.sort(key=lambda m: (m['info']['time'].get('created') or 0, m['info']['id']))
        return messages

    # --- chat actions ---------------------------------------------------
    def stop(self, session, directory=None):
        self.rpc.rpc('session/cancel', {'request': {'sessionId': session}})

    def compact(self, task, session=None):
        raise ValueError('Chat compaction is not available for DSH tasks; DSH compacts long conversations automatically.')

    def answer_permission(self, task, session, body):
        raise ValueError('Approvals for DSH tasks are answered in the DSH web UI.')

    def answer_question(self, task, session, body):
        raise ValueError('Questions for DSH tasks are answered in the DSH web UI.')

    # --- task deletion ---------------------------------------------------
    def deletion_sessions(self, sessions):
        return sessions

    def delete_sessions(self, sessions):
        for session in sessions:
            try:
                self.rpc.rpc('workspace/archiveSession', {'request': {'sessionId': session, 'stopActivity': True}})
            except Exception:
                # Already archived, unknown, or mid-mutation: the session data
                # stays safe on disk and can be unarchived from the DSH UI.
                pass
