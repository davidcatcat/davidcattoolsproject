"""Interactive manual acceptance prompt for llmtool-mediated manual merges."""

from __future__ import annotations

import re
import sys
import unicodedata
from typing import Callable, Optional, TextIO

from .merge_gate_decision import HumanAcceptance
from .project_key import check_key

NON_TERMINAL_REFUSAL = "MANUAL_ACCEPTANCE_NON_TERMINAL"
INVALID_HEAD_REFUSAL = "MANUAL_ACCEPTANCE_HEAD_INVALID"
INVALID_SUMMARY_REFUSAL = "MANUAL_ACCEPTANCE_SUMMARY_INVALID"

_HEAD_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_SHORT_HEAD_LEN = 12
_UNSAFE_SUMMARY_CATEGORIES = frozenset(("Cc", "Cf", "Zl", "Zp"))


class ManualAcceptanceError(ValueError):
    """Sanitized manual-acceptance refusal; ``code`` is the only detail."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _is_interactive_terminal(is_terminal: Optional[bool]) -> bool:
    if is_terminal is None:
        return bool(getattr(sys.stdin, "isatty", lambda: False)())
    return is_terminal is True


def _summary_has_unsafe_chars(summary: str) -> bool:
    """True if ``summary`` can draw extra terminal lines.

    Covers Unicode control characters (Cc), format characters (Cf), and
    line/paragraph separators (Zl/Zp), which a printed summary could use to
    forge another head or expected answer on the human's terminal.
    """
    return any(
        unicodedata.category(ch) in _UNSAFE_SUMMARY_CATEGORIES for ch in summary
    )


def prompt_manual_acceptance(
    project: str,
    head: str,
    summary: str,
    input_fn: Callable[[str], str] = input,
    is_terminal: Optional[bool] = None,
    stdout: Optional[TextIO] = None,
) -> Optional[HumanAcceptance]:
    """Prompt an interactive human for explicit acceptance of ``project`` at ``head``.

    Refuses with :class:`ManualAcceptanceError` and never prompts when input is
    not an interactive terminal, or when ``head`` or ``summary`` is invalid.
    Validates ``project`` via :func:`llmtool.project_key.check_key`.
    Returns a :class:`HumanAcceptance` with ``authorized=True`` only on an exact
    match of ``accept <project> <head[:12]>``; returns ``None`` on any other
    answer, end of input, or interrupt.
    """
    if not _is_interactive_terminal(is_terminal):
        raise ManualAcceptanceError(NON_TERMINAL_REFUSAL)

    check_key(project)
    if type(head) is not str or _HEAD_RE.fullmatch(head) is None:
        raise ManualAcceptanceError(INVALID_HEAD_REFUSAL)
    if (
        type(summary) is not str
        or not summary.strip()
        or _summary_has_unsafe_chars(summary)
    ):
        raise ManualAcceptanceError(INVALID_SUMMARY_REFUSAL)

    out = sys.stdout if stdout is None else stdout
    short_head = head[:_SHORT_HEAD_LEN]
    print(f"Project: {project}", file=out)
    print(f"Head: {short_head}", file=out)
    print(f"Summary: {summary}", file=out)

    expected = f"accept {project} {short_head}"
    prompt = f"Type '{expected}' to accept: "
    try:
        answer = input_fn(prompt)
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError, ValueError):
        return None

    if type(answer) is not str or answer != expected:
        return None

    return HumanAcceptance(
        accepted=True,
        project=project,
        head=head,
        authorized=True,
    )


__all__ = [
    "INVALID_HEAD_REFUSAL",
    "INVALID_SUMMARY_REFUSAL",
    "ManualAcceptanceError",
    "NON_TERMINAL_REFUSAL",
    "prompt_manual_acceptance",
]
