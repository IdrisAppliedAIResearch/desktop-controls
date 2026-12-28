"""Shared final-report validation for scheduled runners.

The validator only rejects literal tool-call markup in the reply text: that is
the one case where nothing executed the call, so the run has not really
finished. Reasoning-looking prose is accepted as-is -- substring/regex checks
for it false-fired on ordinary report words (e.g. "self-rewriting" tripping a
"writing " marker) and discarded good reports as "interrupted".
"""
import re

TOOL_MARKS = (
    '<tool_call', '<function=', '</function', '<tool-use', '<antml',
    '<parameter=', '<tool_call_result', '<atem:',
)
FINAL_REPORT_INSTRUCTION = (
    ' Return only the requested final report, clean, simple, and brief. '
    'Do not include reasoning, planning, progress notes, or literal tool-call markup. '
    'Never paste raw tool-call examples into the report: no <atem:> blocks, no <invoke> or '
    '<parameter> tags, no <tool_call> markup, not even as a quoted example. Describe '
    'tool-call formats in words only, with no angle-bracket tags.'
)


def _without_fenced_code(text):
    """Remove fenced examples so code samples are not mistaken for live output."""
    kept = []
    fence = None
    for line in (text or '').splitlines():
        stripped = line.strip()
        if stripped.startswith(('```', '~~~')):
            marker = stripped[:3]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            kept.append('')
            continue
        if fence is None:
            kept.append(line)
    return '\n'.join(kept)


def has_tool_markup(text):
    body = _without_fenced_code(text).lower()
    return any(mark in body for mark in TOOL_MARKS)


def report_is_final(text):
    """Return true only for nonempty report prose without literal tool markup."""
    body = (text or '').strip()
    return bool(body) and not has_tool_markup(body)
