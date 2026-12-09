"""Console output safety.

The machine this tool is developed on runs a console code page of 936
(GB2312). A configuration value in any script the console cannot encode —
an emoji, an arrow, a Cyrillic word — makes ``print`` raise
``UnicodeEncodeError``, and a read-only command like ``daedalia check``
dies with a traceback instead of answering the question.

The fix is at the CLI boundary: the standard streams are reconfigured to
fall back on a replacement character for anything the console cannot
represent. The value still reaches the operator, degraded rather than
lost, and the command does not crash.

Structured output is different. ``daedalia log --json`` writes JSON, and a
JSON document must not contain a replacement character in the middle of a
string without saying so. For that path the streams keep UTF-8.
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

#: The encoding used when the console cannot represent a character.
FALLBACK_ENCODING = "utf-8"

#: What an unrepresentable character becomes.
FALLBACK_ERRORS = "replace"


def _reconfigure(stream: TextIO | None) -> bool:
    """Make one stream survive an unrepresentable character.

    Returns True when the stream was reconfigured.
    """
    if stream is None:
        return False
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return False
    try:
        reconfigure(encoding=FALLBACK_ENCODING, errors=FALLBACK_ERRORS)
    except (ValueError, OSError, AttributeError):
        return False
    return True


def make_output_safe() -> bool:
    """Make stdout and stderr survive a non-UTF-8 console.

    Returns True when both streams were reconfigured.
    """
    ok_out = _reconfigure(sys.stdout)
    ok_err = _reconfigure(sys.stderr)
    return ok_out and ok_err


def ascii_safe(text: str) -> str:
    """Return ``text`` with everything a plain console can show.

    Used for the short one-line summaries, where degrading a character costs
    nothing and crashing costs the whole answer.
    """
    return text.encode("ascii", errors="replace").decode("ascii")


def dumps_json(payload: Any) -> str:
    """Render a payload as JSON that is safe to print anywhere.

    ``ensure_ascii`` keeps the document pure ASCII, so it survives a console
    of any code page and stays byte-identical across machines.
    """
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True)


__all__ = ["FALLBACK_ENCODING", "FALLBACK_ERRORS", "ascii_safe", "dumps_json", "make_output_safe"]
