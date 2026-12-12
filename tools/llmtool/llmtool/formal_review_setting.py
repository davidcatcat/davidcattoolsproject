"""#4139: the one setting that says whether a formal review PASS is required.

Source: Owner decision of 2026-12-12 (#4139, relay c7648178479, decision 3,
a relayed record): "no formal review on every PR; a QA review before an
integrated delivery stage". It changes the earlier decision 023:A for every PR.

The setting is a user-level settings file of the machine that runs llmtool,
beside that user's other llmtool settings files (``claude-route.json``,
``opencode-route.json``): ``~/.config/llmtool/formal-review.json``. It is not a
value in the repository; the shipped policy.json does not hold it.

The file has exactly one of two allowed values:

* ``{"formal_review": "required"}``: the formal PASS is required (as on main);
* ``{"formal_review": "not_required"}``: the formal PASS is not required.

``required()`` reads the file at every call and never caches the answer, so a
changed file changes it with no restart. It is False only for the exact
``not_required`` file. A file that is absent, unreadable, not a regular file
owned by this user, too large, not JSON, of another shape or with another value
keeps the formal PASS required, every gate as before #4139. Turning it back on
is the ``required`` value or removing the file.

With the requirement off, the security review gate stays as it was: a PR that
needs a security review (a path of the sensitive list, a rule file, or an
earlier security claim; ``review_result.security_required``) still needs its
security PASS at the exact head. ``security_gate_code`` answers that question
with the codes the formal dispatch gate uses (#3628): ``SECURITY_REVIEW_REQUIRED``
and ``SECURITY_REVIEW_REQUIRED_UNKNOWN``.

``completion_ready_without_formal_review`` reads a stored completion record made
without a formal review (``formal_review_state`` ``NOT_REQUIRED``).
"""

import json
import os
from pathlib import Path
import stat

# The completion evidence value of a completion made without a formal review.
NOT_REQUIRED = 'NOT_REQUIRED'

SECURITY_REVIEW_REQUIRED = 'SECURITY_REVIEW_REQUIRED'
SECURITY_REVIEW_REQUIRED_UNKNOWN = 'SECURITY_REVIEW_REQUIRED_UNKNOWN'

# Beside the other llmtool user settings files (developer_routes.claude
# CLAUDE_ROUTE_SETTING_RELATIVE, task_submission_cli OPENCODE_ROUTE_SETTING_RELATIVE).
SETTING_RELATIVE = '.config/llmtool/formal-review.json'
SETTING_KEY = 'formal_review'
VALUE_REQUIRED = 'required'
VALUE_NOT_REQUIRED = 'not_required'
MAX_SETTING_BYTES = 4096


def setting_path(home=None):
    """The user settings file that says whether a formal review PASS is required."""
    return (Path(home) if home is not None else Path.home()) / SETTING_RELATIVE


def _read_bytes(path):
    """The file bytes, or None for anything that is not a small regular file of this user."""
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or
                (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino) or
                info.st_uid != os.getuid() or info.st_size > MAX_SETTING_BYTES):
            return None
        raw = os.read(fd, MAX_SETTING_BYTES + 1)
        return raw if len(raw) <= MAX_SETTING_BYTES else None
    except OSError:
        return None
    finally:
        os.close(fd)


def required(path=None):
    """True unless the settings file, read now, is exactly the ``not_required`` value.

    ``path`` is the settings file to read (tests pass one in a temporary
    place); None reads ``setting_path()``. Absent, unreadable, another shape or
    another value keeps the formal PASS required. Read at each call; never cached.
    """
    try:
        raw = _read_bytes(str(setting_path() if path is None else path))
        if raw is None:
            return True
        data = json.loads(raw.decode('utf-8'))
    except Exception:
        return True
    if (type(data) is dict and set(data) == {SETTING_KEY} and
            type(data[SETTING_KEY]) is str and data[SETTING_KEY] == VALUE_NOT_REQUIRED):
        return False
    return True


def security_gate_code(record, number, head, github_get=None):
    """The security refusal code for (number, head), or None when it may go on.

    The same two checks the formal dispatch gate makes (#3628): the head needs a
    security review (``review_result.security_required``) and has no security
    PASS (``review_dispatch._head_has_security_pass``). An unknown requirement
    refuses ``SECURITY_REVIEW_REQUIRED_UNKNOWN``; any doubt refuses too.
    """
    from . import review_dispatch, review_result
    try:
        needed = review_result.security_required(
            record, number, head, github_get=github_get)
        if needed is None:
            return SECURITY_REVIEW_REQUIRED_UNKNOWN
        if needed is not True:
            return None
        raw = record.get('review_dispatch_claim')
        claims = [raw] if type(raw) is dict else raw if type(raw) is list else []
        if review_dispatch._head_has_security_pass(record, claims, number, head):
            return None
        return SECURITY_REVIEW_REQUIRED
    except Exception:
        return SECURITY_REVIEW_REQUIRED_UNKNOWN


def completion_ready_without_formal_review(record, head):
    """True when the stored completion is ready at ``head`` and had no formal review."""
    completion = record.get('completion') if type(record) is dict else None
    evidence = completion.get('evidence') if type(completion) is dict else None
    review_ci = evidence.get('review_pr_ci') if type(evidence) is dict else None
    result = evidence.get('result') if type(evidence) is dict else None
    return (type(completion) is dict and completion.get('state') == 'PM_EVIDENCE_READY' and
            type(review_ci) is dict and type(result) is dict and
            review_ci.get('formal_review_state') == NOT_REQUIRED and
            type(head) is str and result.get('result_head') == head and
            review_ci.get('head_sha') == head)
