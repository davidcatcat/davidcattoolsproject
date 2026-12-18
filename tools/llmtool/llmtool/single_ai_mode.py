"""#3830 T1: the single-AI mode setting and the one same-family question.

Design note: docs/design/single-ai-mode-3830.md, sections 2 and 3.1.

The mode is on when either of two sources says so:

* ``tools/llmtool/policy.json`` holds ``"single_ai_mode": true``.
  ``repair_policy_limits.load_policy`` checks the value strictly (exactly
  JSON ``true`` or ``false``; anything else refuses ``POLICY_INVALID``). This
  module reads it through ``repair_policy.load_policy()``.
* The user-level settings file of the machine that runs llmtool,
  ``~/.config/llmtool/single-ai-mode.json``
  (``single_ai_mode.setting_path``), beside the formal review settings file
  (``formal_review_setting.setting_path``), is exactly
  ``{"single_ai_mode": true}``. A file that is absent, unreadable, not a
  regular file owned by this user, too large, not JSON, of another shape or
  with another value leaves the answer to the policy value alone and never
  turns the mode on.

Both sources are read at every call (``single_ai_mode.enabled``) and never
cached, so a changed policy or settings file changes the answer with no
restart. Nothing else turns the mode on: no command option, environment
variable, Task field, specification field, dispatch entry or label.

A policy that cannot be loaded never turns the mode on. Every caller that
loads the policy for its own work still refuses as it does for any bad policy.

``same_family_allowed(families, key)`` is the one question later Tasks ask:
may a Reviewer of a writer's own family be accepted. It is a policy answer.
``reviewer_families.reviewer_allowed_for_families`` stays the cross-family fact
and is not changed.
"""

import json
import os
from pathlib import Path
import stat

from . import repair_policy
from .errors import LLMToolError
# After repair_policy: repair_policy_limits reads that module object on import.
from .repair_policy_limits import SINGLE_AI_MODE_KEY
# Imported at module load, never inside a call: a call may run while the
# policy source is replaced, and reviewer_families' import chain must never
# load under a replaced (or refusing) policy reader.
from . import reviewer_families

# Beside the formal review user settings file
# (formal_review_setting.SETTING_RELATIVE).
SETTING_RELATIVE = '.config/llmtool/single-ai-mode.json'
MAX_SETTING_BYTES = 4096


def setting_path(home=None):
    """The user-level settings file that may turn single-AI mode on."""
    return (Path(home) if home is not None else Path.home()) / SETTING_RELATIVE


def _read_setting(path):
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


def user_setting_enabled(path=None):
    """True only when the settings file, read now, is exactly the allowed on value.

    ``path`` is the settings file to read (tests pass one in a temporary
    place); None reads ``setting_path()``. Absent, unreadable, another shape or
    another value is False. Read at each call; never cached.
    """
    try:
        raw = _read_setting(str(setting_path() if path is None else path))
        if raw is None:
            return False
        data = json.loads(raw.decode('utf-8'))
    except Exception:
        return False
    return (type(data) is dict and set(data) == {SINGLE_AI_MODE_KEY} and
            data[SINGLE_AI_MODE_KEY] is True)


def enabled():
    """True when either the policy or the user settings file says the mode is on.

    Both sources are read at each call; never cached. A missing or malformed
    settings file never turns the mode on, and a policy that refuses to load
    never turns it on either.
    """
    policy_on = False
    try:
        policy = repair_policy.load_policy()
        policy_on = type(policy) is dict and policy.get(SINGLE_AI_MODE_KEY) is True
    except LLMToolError:
        pass
    setting_on = user_setting_enabled()
    return policy_on or setting_on


def _known_families(families):
    """True for a non-empty set or frozenset of non-empty str families."""
    return (isinstance(families, (set, frozenset)) and bool(families) and
            all(type(item) is str and item for item in families))


def same_family_allowed(families, key):
    """True only when a same-family Reviewer may be accepted for this head.

    All of these must hold: the mode is on (read now), ``families`` is the
    known, non-empty set of writer families (``None`` means not known), the
    Reviewer ``key`` has a known family (``reviewer_families.REVIEWER_FAMILIES``)
    and that family is among ``families``. Every other case is False.
    """
    if not _known_families(families) or type(key) is not str:
        return False
    family = reviewer_families.REVIEWER_FAMILIES.get(key)
    if type(family) is not str or family not in families:
        return False
    return enabled()
