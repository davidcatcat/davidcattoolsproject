"""Read-only classification of a pull request merge against main.

Paths come only from the caller's repository and two full commit ids. Git runs
inside a private bare repository whose object directory is temporary, so the
repository's refs, index, worktree and object database are never changed.
"""

from __future__ import annotations

import os

from . import task_completion as tc
from .errors import LLMToolError
from .task_completion_part3 import _private_git_repository

__all__ = ['classify']

REFUSAL_CODE = 'PR_CONFLICT_REFUSED'


class _Refusal(Exception):
    pass


def _refuse():
    raise _Refusal()


def _paths(raw):
    try:
        text = raw.decode('utf-8', 'strict')
    except UnicodeError:
        _refuse()
    if not text:
        return set()
    if not text.endswith('\x00'):
        _refuse()
    parts = text[:-1].split('\x00')
    if any(not part for part in parts):
        _refuse()
    return set(parts)


def _diff_paths(run, base, commit):
    raw = run(('diff', '--name-only', '-z', '--no-ext-diff', '--no-textconv',
               '--no-renames', base, commit, '--'), limit=1024 * 1024)
    return _paths(raw)


def _merge_conflicts(run, head, main):
    raw, status = run(('merge-tree', '--write-tree', '--name-only', '--no-messages',
                       '-z', head, main),
                      allow_exit_1=True, return_exit_code=True,
                      limit=1024 * 1024)
    if status not in (0, 1):
        _refuse()
    fields = raw.split(b'\x00')
    try:
        tree = fields[0].decode('ascii', 'strict')
        decoded = [field.decode('utf-8', 'strict') for field in fields[1:]]
    except UnicodeError:
        _refuse()
    if (tc._HEX40.fullmatch(tree) is None or not decoded or
            decoded[-1] != '' or any(not path for path in decoded[:-1])):
        _refuse()
    conflicts = set(decoded[:-1])
    if (status == 0) != (not conflicts):
        _refuse()
    return conflicts


def _classify(root, head, main):
    if not isinstance(root, (str, os.PathLike)):
        _refuse()
    root = os.fspath(root)
    if not isinstance(root, str) or not root:
        _refuse()
    if any(type(sha) is not str or tc._HEX40.fullmatch(sha) is None
           for sha in (head, main)):
        _refuse()
    tc._reject_legacy_grafts(root)
    with _private_git_repository(root) as run:
        for sha in (head, main):
            if run(('cat-file', '-t', sha), limit=64) != b'commit\n':
                _refuse()
        raw, status = run(('merge-base', '--all', head, main),
                          allow_exit_1=True, return_exit_code=True, limit=4096)
        if status != 0:
            _refuse()
        try:
            bases = raw.decode('ascii', 'strict').splitlines()
        except UnicodeError:
            _refuse()
        if len(bases) != 1 or tc._HEX40.fullmatch(bases[0]) is None:
            _refuse()
        base = bases[0]
        conflicts = _merge_conflicts(run, head, main)
        head_changed = _diff_paths(run, base, head)
        main_changed = _diff_paths(run, base, main)
    both_changed = head_changed & main_changed
    merged = both_changed - conflicts
    head_only = (head_changed - main_changed) - conflicts
    return sorted(conflicts), sorted(merged), sorted(head_only)


def classify(root, head, main):
    """Return sorted (conflicts, both-changed-and-merged, head-only) paths.

    Every unclear or unreadable case raises one fixed refusal code.
    """
    try:
        return _classify(root, head, main)
    except Exception:
        error = LLMToolError('Pull request conflict classification refused')
        error.code = REFUSAL_CODE
        error.completion_code = REFUSAL_CODE
        raise error from None
