"""Tests for the DSH session tailer in notify-watcher.py.

Drives a single dsh_tick against a temp ~/.dsh/sessions tree: the current nested
layout (<cwd>/session-<uuid>/session.vN.jsonl.zstd), the flat legacy layout,
and subagent directories that must be skipped.
"""

import base64
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path

from unittest.mock import mock_open, patch

import zstandard
from under_test import APP

SID = "session-11112222-aaaa-bbbb-cccc-ddddeeeeffff"
SUB_SID = "99998888-7777-6666-5555-444433332222"
CWD_DIR = "--Test-Cwd--"


def load_module():
    spec = importlib.util.spec_from_file_location("notify_watcher", APP / "notify-watcher.py")
    module = importlib.util.module_from_spec(spec)
    with patch("builtins.open", mock_open(read_data="made-up")):     # the push topic and the password
        spec.loader.exec_module(module)
    return module


def write_session(base, subdir, entries):
    """entries -> base/subdir/session.v1.jsonl.zstd (zstd-compressed JSONL)."""
    target = base / subdir
    target.mkdir(parents=True, exist_ok=True)
    path = target / "session.v1.jsonl.zstd"
    data = zstandard.ZstdCompressor().compress(
        "".join(json.dumps(e) + "\n" for e in entries).encode("utf-8"))
    path.write_bytes(data)
    return path


class LinkTests(unittest.TestCase):
    """A notification is opened on the phone, so its link has to lead to an address that other devices can reach."""

    def test_links_use_the_shared_secure_ports_not_the_services_own(self):
        module = load_module()
        self.assertRegex(module.CLICK_URL, r"^https://[^/:]+\.ts\.net:8443$")
        self.assertRegex(module.DSH_CLICK, r"^https://[^/:]+\.ts\.net:8445/$")

    def test_opencode_link_leads_to_the_session(self):
        module = load_module()
        link = module.session_link("ses_1", "C:\\work")
        self.assertEqual(link, module.CLICK_URL + "/" + base64.urlsafe_b64encode(b"C:\\work").decode().rstrip("=") + "/session/ses_1")
        self.assertEqual(module.session_link("ses_1", None), module.CLICK_URL)


class DshTickTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.module._dsh_state.clear()
        self.pushes = []
        self.module.push = self.record_push
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.module.DSH_SESSIONS = self.base
        self.stats = {}

    def tearDown(self):
        self.temp.cleanup()

    def record_push(self, title, message, **kwargs):
        self.pushes.append((title, message, kwargs.get("click")))

    def tick(self):
        self.module.dsh_tick(self.stats)

    def header(self):
        return {"type": "session", "version": 4, "id": SID, "createdAt": 1}

    # ------------------------------------------------------------------

    def test_nested_main_session_turn_end_pushes_done(self):
        path = write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "sandbox/mode", "time": 1000, "data": {"mode": "workspace-write"}},
            {"seq": 1, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 2, "type": "turn/start", "time": 2000, "data": {"turn": 1}},
        ])
        self.tick()  # seed pass: labels/timers only, no push
        self.assertEqual(self.pushes, [])

        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "sandbox/mode", "time": 1000, "data": {"mode": "workspace-write"}},
            {"seq": 1, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 2, "type": "turn/start", "time": 2000, "data": {"turn": 1}},
            {"seq": 3, "type": "turn/end", "time": 3000, "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)
        title, message, click = self.pushes[0]
        self.assertEqual(title, "\u2705 Done")
        self.assertEqual(message, "Greeting \u00b7 1s")
        self.assertEqual(click, self.module.DSH_CLICK)
        # A repeat tick with an unchanged file must not re-push.
        self.tick()
        self.assertEqual(len(self.pushes), 1)

    def test_subagent_file_is_skipped(self):
        write_session(self.base, f"{CWD_DIR}/{SUB_SID}", [
            {"type": "session", "version": 4, "id": SUB_SID, "createdAt": 1},
            {"seq": 0, "type": "turn/start", "time": 1000, "data": {"turn": 1}},
            {"seq": 1, "type": "turn/end", "time": 2000, "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ])
        self.tick()
        self.tick()
        self.assertEqual(self.pushes, [])

    def test_flat_layout_still_works(self):
        write_session(self.base, CWD_DIR, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Flat"}},
            {"seq": 1, "type": "turn/start", "time": 2000, "data": {"turn": 1}},
            {"seq": 2, "type": "turn/end", "time": 3000, "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ])
        self.tick()  # seed
        self.assertEqual(self.pushes, [])
        self.tick()  # nothing changed -> no push
        self.assertEqual(self.pushes, [])
        # The seed pass consumed turn/end? No: the seed pass only processes
        # session/title/turn-start; turn/end is pushed on the next tick where
        # it is fresh. Force a change by appending an error turn.
        write_session(self.base, CWD_DIR, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Flat"}},
            {"seq": 1, "type": "turn/start", "time": 2000, "data": {"turn": 1}},
            {"seq": 2, "type": "turn/end", "time": 3000, "data": {"turn": 1, "reason": {"kind": "completed"}}},
            {"seq": 3, "type": "turn/start", "time": 4000, "data": {"turn": 2}},
            {"seq": 4, "type": "turn/end", "time": 5000, "data": {"turn": 2, "reason": {"kind": "error", "error": {"message": "boom"}}}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)
        title, message, _ = self.pushes[0]
        self.assertEqual(title, "\u274c Failed")
        self.assertEqual(message, "Flat \u00b7 boom")

    def test_pending_question_seeds_once(self):
        question = json.dumps({"questions": [{"question": "Pick a color?"}]})
        path = f"{CWD_DIR}/{SID}"
        stamp = int(time.time() * 1000)
        write_session(self.base, path, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": stamp, "data": {"callId": "c1", "name": "ask_user_question", "arguments": question}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)
        title, message, _ = self.pushes[0]
        self.assertEqual(title, "\U0001f4ac Has a question")
        self.assertEqual(message, "Greeting \u00b7 Pick a color?")
        # Rewriting the identical file must not re-push (deduped by callId + seq).
        write_session(self.base, path, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": stamp, "data": {"callId": "c1", "name": "ask_user_question", "arguments": question}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)

    def test_stale_pending_question_stays_quiet_after_restart(self):
        question = json.dumps({"questions": [{"question": "Old question?"}]})
        path = f"{CWD_DIR}/{SID}"
        stale = int(time.time() * 1000) - self.module.PENDING_SEED_MAX_AGE_MS - 1
        write_session(self.base, path, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": stale, "data": {"callId": "old", "name": "ask_user_question", "arguments": question}},
        ])
        self.tick()
        self.assertEqual(self.pushes, [])
        self.module._dsh_state.clear()
        self.stats.clear()
        self.tick()
        self.assertEqual(self.pushes, [], 'startup seed must not replay old history')

    def test_answered_question_does_not_notify(self):
        question = json.dumps({"questions": [{"question": "Pick a color?"}]})
        # Older format: the result carries data.callId.
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": 2000, "data": {"callId": "c1", "name": "ask_user_question", "arguments": question}},
            {"seq": 2, "type": "tool/result", "time": 3000, "data": {"callId": "c1"}},
        ])
        self.tick()
        self.tick()
        self.assertEqual(self.pushes, [])

    def test_v4_answered_question_does_not_notify(self):
        question = json.dumps({"questions": [{"question": "Pick a color?"}]})
        # v4 results carry no data.callId: the id lives in data.toolCallId and
        # inside data.message (toolCallId or source.callId).
        variants = [
            {"callId": "c1"},
            {"toolCallId": "c2", "message": {"toolCallId": "c2"}},
            {"message": {"toolCallId": "c3", "source": {"callId": "c3"}}},
        ]
        entries = [self.header(),
                   {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}}]
        seq = 1
        for cid, result_data in zip(("c1", "c2", "c3"), variants):
            entries.append({"seq": seq, "type": "tool/call", "time": 2000, "data": {"callId": cid, "name": "ask_user_question", "arguments": question}})
            seq += 1
            entries.append({"seq": seq, "type": "tool/result", "time": 3000, "data": result_data})
            seq += 1
        write_session(self.base, f"{CWD_DIR}/{SID}", entries)
        self.tick()
        self.tick()
        self.assertEqual(self.pushes, [])

    # ------------------------- approval/asked -------------------------

    def test_pending_approval_pushes_needs_approval(self):
        stamp = int(time.time() * 1000)
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "approval/asked", "time": stamp, "data": {
                "id": "a1", "toolName": "edit",
                "reason": "escalate sandbox to danger-full-access: " + ("x" * 300)}},
        ])
        self.tick()  # seed pass: an already-pending approval is pushed
        self.assertEqual(len(self.pushes), 1)
        title, message, click = self.pushes[0]
        self.assertEqual(title, "\u270b Needs approval")
        self.assertTrue(message.startswith("Greeting \u00b7 edit: escalate sandbox"))
        self.assertLessEqual(len(message), 160)  # reason preview is bounded for the card
        self.assertEqual(click, self.module.DSH_CLICK)
        self.tick()
        self.assertEqual(len(self.pushes), 1)  # deduped

    def test_decided_approval_does_not_notify(self):
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "approval/asked", "time": 2000,
             "data": {"id": "a1", "toolName": "edit", "reason": "escalate sandbox"}},
            {"seq": 2, "type": "approval/decided", "time": 3000,
             "data": {"id": "a1", "outcome": "allowed-once"}},
        ])
        self.tick()
        self.tick()
        self.assertEqual(self.pushes, [])

    def test_late_approval_pushed_once(self):
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
        ])
        self.tick()
        self.assertEqual(self.pushes, [])
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "approval/asked", "time": 2000, "data": {
                "id": "a1", "toolName": "pwsh", "reason": "remove scratch file at end of session"}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0][0], "\u270b Needs approval")
        self.tick()
        self.assertEqual(len(self.pushes), 1)

    # ---- v4 approval as tool/call (current DSH writes no approval/asked) ----

    def test_pending_removal_approval_pushes_needs_approval(self):
        arguments = json.dumps({"command": "Remove-Item 'C:\\scratch\\x.txt'",
                                 "reason": "delete the scratch file: " + ("y" * 300)})
        path = f"{CWD_DIR}/{SID}"
        stamp = int(time.time() * 1000)
        write_session(self.base, path, [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": stamp,
             "data": {"callId": "r1", "name": "approved_removal", "arguments": arguments}},
        ])
        self.tick()  # seed pass: an already-pending approval call is pushed
        self.assertEqual(len(self.pushes), 1)
        title, message, click = self.pushes[0]
        self.assertEqual(title, "\u270b Needs approval")
        self.assertTrue(message.startswith("Greeting \u00b7 delete the scratch file"))
        self.assertLessEqual(len(message), 160)  # reason preview is bounded for the card
        self.assertEqual(click, self.module.DSH_CLICK)
        self.tick()
        self.assertEqual(len(self.pushes), 1)  # deduped by callId

    def test_settled_removal_approval_does_not_notify(self):
        arguments = json.dumps({"command": "Remove-Item x", "reason": "cleanup"})
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": 2000,
             "data": {"callId": "r1", "name": "approved_removal", "arguments": arguments}},
            {"seq": 2, "type": "tool/result", "time": 3000, "data": {"toolCallId": "r1"}},
        ])
        self.tick()
        self.tick()
        self.assertEqual(self.pushes, [])

    def test_late_removal_approval_pushed_once(self):
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
        ])
        self.tick()
        self.assertEqual(self.pushes, [])
        write_session(self.base, f"{CWD_DIR}/{SID}", [
            self.header(),
            {"seq": 0, "type": "session/title", "time": 1000, "data": {"title": "Greeting"}},
            {"seq": 1, "type": "tool/call", "time": 2000, "data": {
                "callId": "r1", "name": "approved_removal",
                "arguments": json.dumps({"command": "Remove-Item x", "reason": "remove scratch file"})}},
        ])
        self.tick()
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0][0], "\u270b Needs approval")
        self.tick()
        self.assertEqual(len(self.pushes), 1)

    def test_the_chat_tells_of_its_own_permission_questions(self):
        self.module.CHAT_REGISTRY = self.base / "conversations.json"
        self.module.CHAT_REGISTRY.write_text(json.dumps([{"id": "chat", "sessionId": SID}]), encoding="utf-8")
        call = {"seq": 1, "type": "tool/call", "time": int(time.time() * 1000), "data": {
            "callId": "r1", "name": "approved_removal", "arguments": json.dumps({"command": "Remove-Item x", "reason": "scratch"})}}
        write_session(self.base, f"{CWD_DIR}/{SID}", [self.header(), call])
        self.tick()  # already waiting when the watcher starts
        write_session(self.base, f"{CWD_DIR}/{SID}", [self.header(), call, {**call, "seq": 2, "data": {**call["data"], "callId": "r2"}}])
        self.tick()  # and one that comes later
        self.assertEqual(self.pushes, [])
        self.module.CHAT_REGISTRY.write_text("[]", encoding="utf-8")
        write_session(self.base, f"{CWD_DIR}/{SID}", [self.header(), call, *({**call, "seq": int(which[1]), "data": {**call["data"], "callId": which}} for which in ("r2", "r3"))])
        self.tick()
        self.assertEqual(len(self.pushes), 1)


if __name__ == "__main__":
    unittest.main()
