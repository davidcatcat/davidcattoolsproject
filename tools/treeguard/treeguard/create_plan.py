"""Pure plan for ``git worktree add -b <new branch> <new path> <base>`` (issue #2787 R2).

This module turns plain facts about a requested worktree creation into either
a refusal (every reason that applies) or the ordered list of create steps as
data. It performs no Git, file, process, network or environment access, never
raises on any input, puts no input value into a reason code, and imports
nothing from the other TreeGuard modules.

Input facts
-----------
The single entry point :func:`plan_worktree_creation` accepts:

* ``path``: the requested worktree path. Must be a non-empty ``str`` with a
  leading ``/`` (absolute), no duplicate ``/``, no empty segment, and no
  ``.`` or ``..`` segment (no parent step).
* ``branch``: the requested new branch name. Must be a non-empty ``str`` with
  no ``/`` (no ref namespace) and no whitespace.
* ``base_commit``: the base commit to start from. Must be a full
  40-character lower-case hexadecimal string.
* ``existing_worktree_paths``: the paths already used by worktrees. Must be a
  ``list`` (or ``tuple``) of strings; anything else, or a non-string member,
  is an invalid input.
* ``existing_branch_names``: the branch names that already exist. Must be a
  ``list`` (or ``tuple``) of strings; anything else, or a non-string member,
  is an invalid input.
* ``registry_record_paths``: the paths already named by registry records.
  Must be a ``list`` (or ``tuple``) of strings; anything else, or a
  non-string member, is an invalid input.

Reason codes (fixed order, first to last)
-----------------------------------------
1. ``'invalid-input'`` -- a list input is not a list/tuple of strings, or a
   member is not a string.
2. ``'path-not-string'`` -- ``path`` is not a ``str``.
3. ``'branch-not-string'`` -- ``branch`` is not a ``str``.
4. ``'base-not-string'`` -- ``base_commit`` is not a ``str``.
5. ``'path-empty'`` -- ``path`` is the empty string.
6. ``'branch-empty'`` -- ``branch`` is the empty string.
7. ``'base-not-full-40-hex'`` -- ``base_commit`` is not a full 40-character
   lower-case hexadecimal commit id.
8. ``'path-relative'`` -- ``path`` (non-empty) does not start with ``/``.
9. ``'path-malformed'`` -- ``path`` has a duplicate ``/`` or an empty
   segment.
10. ``'path-parent-step'`` -- ``path`` contains a ``.`` or ``..`` segment.
11. ``'path-used-by-worktree'`` -- ``path`` is already used by a worktree.
12. ``'path-in-registry'`` -- ``path`` is already named by a registry record.
13. ``'branch-exists'`` -- ``branch`` already exists as a branch name.
14. ``'branch-malformed'`` -- ``branch`` contains ``/`` or whitespace.

All reasons that apply are returned together, in the fixed order above, and
no step is returned whenever any reason applies. Reason codes never contain
an input value.

Create steps (returned only when no reason applies, in this exact order)
------------------------------------------------------------------------
1. ``'add-worktree'`` -- add the worktree on a new branch at the base commit.
2. ``'verify-head-branch'`` -- verify the worktree HEAD and the new branch.
3. ``'write-record'`` -- write the registry record.
4. ``'lock-worktree'`` -- ``git worktree lock`` the new worktree.
5. ``'mark-usable'`` -- mark the worktree usable; always the last step.

Each step carries the ``path``, ``branch`` and ``base_commit`` it applies to.
A crash at any point leaves a state that reconcile reports, which is why
``mark-usable`` is always last.
"""

import re

__all__ = (
    'plan_worktree_creation',
    'STEP_ADD_WORKTREE',
    'STEP_VERIFY_HEAD_BRANCH',
    'STEP_WRITE_RECORD',
    'STEP_LOCK_WORKTREE',
    'STEP_MARK_USABLE',
    'CREATE_STEP_ORDER',
)

# Step names, in the order the create steps are returned.
STEP_ADD_WORKTREE = 'add-worktree'
STEP_VERIFY_HEAD_BRANCH = 'verify-head-branch'
STEP_WRITE_RECORD = 'write-record'
STEP_LOCK_WORKTREE = 'lock-worktree'
STEP_MARK_USABLE = 'mark-usable'

CREATE_STEP_ORDER = (
    STEP_ADD_WORKTREE,
    STEP_VERIFY_HEAD_BRANCH,
    STEP_WRITE_RECORD,
    STEP_LOCK_WORKTREE,
    STEP_MARK_USABLE,
)

# Full 40-character lower-case hexadecimal commit id.
_BASE_COMMIT_RE = re.compile(r'[0-9a-f]{40}')

# Branch names must not contain a ref namespace slash or whitespace.
_BRANCH_MALFORMED_RE = re.compile(r'/|\s')


def _is_full_40_hex(value):
    """Return True when ``value`` is a full 40-hex lower-case commit id."""
    if not isinstance(value, str) or len(value) != 40:
        return False
    return _BASE_COMMIT_RE.fullmatch(value) is not None


def _path_segments(value):
    """Return the path segments of ``value``, or None when malformed.

    A valid absolute path has exactly the form ``/seg/seg/...``: it starts
    with ``/``, has no duplicate ``/`` and no empty segment.
    """
    if not value.startswith('/'):
        return None
    if value.endswith('/'):
        return None
    segments = value[1:].split('/')
    if any(segment == '' for segment in segments):
        return None
    return segments


def _is_bad_string_list(value):
    """Return True when a list input is not a list/tuple of strings."""
    if not isinstance(value, (list, tuple)):
        return True
    return any(not isinstance(member, str) for member in value)


def _in_string_list(value, items):
    """Return True when ``value`` is in ``items`` (safe on malformed items).

    Only string members are compared, so a malformed list can never cause a
    raised exception.
    """
    if not isinstance(items, (list, tuple)):
        return False
    return any(member == value for member in items
               if isinstance(member, str))


def plan_worktree_creation(path, branch, base_commit,
                           existing_worktree_paths, existing_branch_names,
                           registry_record_paths):
    """Plan one ``git worktree add -b`` operation from plain facts.

    Returns a dict with:

    * ``'reasons'``: the list of reason codes that apply (module docstring
      order). Always a list; empty only when the plan is accepted.
    * ``'steps'``: the ordered create steps, each a dict with ``'step'``
      (a step name from :data:`CREATE_STEP_ORDER`), ``'path'``, ``'branch'``
      and ``'base_commit'``; empty when any reason applies.

    Never raises, regardless of input.
    """
    reasons = []

    # 1. Invalid list inputs (fixed reason, no input value in the code).
    lists = (existing_worktree_paths, existing_branch_names,
             registry_record_paths)
    if any(_is_bad_string_list(items) for items in lists):
        reasons.append('invalid-input')

    # 2-4. Non-string scalar inputs.
    path_is_str = isinstance(path, str)
    branch_is_str = isinstance(branch, str)
    base_is_str = isinstance(base_commit, str)
    if not path_is_str:
        reasons.append('path-not-string')
    if not branch_is_str:
        reasons.append('branch-not-string')
    if not base_is_str:
        reasons.append('base-not-string')

    # 5-6. Empty string scalars.
    if path_is_str and path == '':
        reasons.append('path-empty')
    if branch_is_str and branch == '':
        reasons.append('branch-empty')

    # 7. Base commit shape.
    if not _is_full_40_hex(base_commit):
        reasons.append('base-not-full-40-hex')

    # 8-10. Path shape (only for a non-empty string path; the empty path
    #       already carries 'path-empty').
    if path_is_str and path:
        segments = _path_segments(path)
        if segments is None:
            if not path.startswith('/'):
                reasons.append('path-relative')
            else:
                reasons.append('path-malformed')
        elif any(segment in ('.', '..') for segment in segments):
            reasons.append('path-parent-step')

    # 11-13. Facts about existing worktrees, records and branches.
    if path_is_str and _in_string_list(path, existing_worktree_paths):
        reasons.append('path-used-by-worktree')
    if path_is_str and _in_string_list(path, registry_record_paths):
        reasons.append('path-in-registry')
    if branch_is_str and _in_string_list(branch, existing_branch_names):
        reasons.append('branch-exists')

    # 14. Branch shape (only for a non-empty string branch).
    if branch_is_str and branch and _BRANCH_MALFORMED_RE.search(branch):
        reasons.append('branch-malformed')

    if reasons:
        return {'reasons': reasons, 'steps': []}

    steps = []
    for step_name in CREATE_STEP_ORDER:
        steps.append({
            'step': step_name,
            'path': path,
            'branch': branch,
            'base_commit': base_commit,
        })
    return {'reasons': [], 'steps': steps}
