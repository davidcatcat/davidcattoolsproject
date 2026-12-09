"""The user's own choice of which AI reviews (Owner 2026-12-10).

``~/.config/llmtool/reviewers.json`` holds, per kind of review, the Reviewers
that may do it, first choice first::

    {"schema_version": 1,
     "security": ["claude-reviewer", "codex-reviewer"],
     "formal": ["codex-reviewer"]}

Both kinds are optional, and so is the file: an absent one leaves llmtool's own
order. The setting only chooses. A Reviewer of a family that wrote the code, or
one worker-dispatch.json does not allow, is still never used.
"""

import json
import os
from pathlib import Path

from .errors import LLMToolError
from .repair_policy import FORMAL_REVIEWER_KEYS

KINDS = ('security', 'formal')
MAX_BYTES = 4096
SETTING_INVALID = 'REVIEWER_SETTING_INVALID'


def setting_path():
    return Path.home() / '.config' / 'llmtool' / 'reviewers.json'


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate key')
    return value


def reviewers(kind, path=None):
    """The user's Reviewer keys for ``kind``, in order, or None when not chosen.

    A file that cannot be read or is not exactly this shape refuses
    REVIEWER_SETTING_INVALID: the user's choice is never guessed.
    """
    try:
        fd = os.open(path or setting_path(), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        _invalid()
    try:
        with os.fdopen(fd, 'rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    except (OSError, ValueError, TypeError, RecursionError):
        _invalid()
    if (len(raw) > MAX_BYTES or type(value) is not dict or
            type(value.get('schema_version')) is not int or value['schema_version'] != 1 or
            set(value) - {'schema_version', *KINDS}):
        _invalid()
    for name in KINDS:
        keys = value.get(name)
        if name in value and (
                type(keys) is not list or not keys or
                any(type(key) is not str or key not in FORMAL_REVIEWER_KEYS for key in keys) or
                len(set(keys)) != len(keys)):
            _invalid()
    return tuple(value[kind]) if kind in value else None


def _invalid():
    error = LLMToolError('~/.config/llmtool/reviewers.json is not a valid Reviewer setting')
    error.review_dispatch_code = SETTING_INVALID
    raise error from None
