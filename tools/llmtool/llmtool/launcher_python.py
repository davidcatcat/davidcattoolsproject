"""Select the user-supplied Python interpreter for the npm launcher.

Setup wizard v1 bundles no runtime. The launcher requires Python 3.9 or later
(matching the package ``requires-python``) and selects the first supported
interpreter from a preferred order. This module is pure: each candidate
carries its own version observation, and selection starts no process and
performs no I/O. Refusals carry a fixed code and a plain remediation text and
never include a candidate path.
"""

from dataclasses import dataclass
from typing import Iterable, Optional

MINIMUM_VERSION = (3, 9)
REMEDIATION = "Install Python 3.9 or later."

NO_CANDIDATE = "NO_PYTHON_CANDIDATE"
VERSION_UNREADABLE = "PYTHON_VERSION_UNREADABLE"
TOO_OLD = "PYTHON_TOO_OLD"


@dataclass(frozen=True)
class Candidate:
    """An absolute interpreter path and its injected version observation."""

    path: str
    version: Optional[str]


class PythonSelectionError(Exception):
    """A refusal with a fixed code and path-free remediation text."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.remediation = REMEDIATION
        super().__init__("%s: %s" % (code, REMEDIATION))


def _major_minor(version: Optional[str]):
    """Return ``(major, minor)`` for a readable observation, else ``None``."""
    if not isinstance(version, str):
        return None
    text = version.strip()
    if text.lower().startswith("python"):
        text = text[len("python"):].strip()
    parts = text.split(".")
    if len(parts) < 2:
        return None
    if not all(part.isdigit() for part in parts):
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    return numbers[0], numbers[1]


def select_interpreter(candidates: Iterable[Candidate]) -> Candidate:
    """Return the first candidate at Python 3.9 or later.

    Candidates are checked in preference order. An unreadable observation
    refuses rather than being skipped, so an unknown interpreter is never
    treated as supported.
    """
    ordered = tuple(candidates)
    if not ordered:
        raise PythonSelectionError(NO_CANDIDATE)
    for candidate in ordered:
        parsed = _major_minor(candidate.version)
        if parsed is None:
            raise PythonSelectionError(VERSION_UNREADABLE)
        if parsed >= MINIMUM_VERSION:
            return candidate
    raise PythonSelectionError(TOO_OLD)
