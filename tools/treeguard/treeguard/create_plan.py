"""Pure plan for ``git worktree add -b <new branch> <new path> <base>`` (issue #2787 R2).

This module turns plain facts about a requested worktree creation into either
a refusal (every reason that applies) or the ordered list of create steps as
data. It performs no Git, file, process, network or environment access, never
raises on any input, puts no input value into a reason code, and imports
nothing from the other TreeGuard modules.

Input facts
-----------
The single entry point :func:`plan_worktree_creation` accepts:

* ``path``: the requested worktree path. Must be a plain ``str`` (exact
  type, not a string subclass, which could override ``startswith`` or
  ``split`` to raise) that is non-empty and absolute (leading ``/``),
  with no duplicate ``/``, no empty segment, and no ``.`` or ``..``
  segment (no parent step).
* ``branch``: the requested new branch name. Must be a plain ``str`` that
  Git accepts as a branch name: each ``/``-separated component drawn from
  ``[A-Za-z0-9._-]``, no empty component, no ``.`` or ``..`` component,
  no component beginning with ``.`` or ending with ``.lock``, and no
  ``..`` or ``@{`` anywhere.
* ``base_commit``: the base commit to start from. Must be a plain
  ``str`` of exactly 40 lower-case hexadecimal characters.
* ``existing_worktree_paths``: the paths already used by worktrees. Must be
  a plain ``list`` of plain ``str`` values; a non-plain list (tuple, set,
  list subclass, string, ``None``, number, ...) or a non-plain member
  (including a string subclass) is an invalid input.
* ``existing_branch_names``: the branch names that already exist. Same
  plain-``list`` requirement as above.
* ``registry_record_paths``: the paths already named by registry records.
  Same plain-``list`` requirement as above.

Reason codes (fixed order, first to last)
-----------------------------------------
1. ``'invalid-input'`` -- a list input is not a plain ``list`` of plain
   ``str`` values, or a member is not a plain ``str`` (a string subclass
   member is not plain either). A tuple, set, string, ``None``, number or
   list subclass is a non-plain list.
2. ``'path-not-string'`` -- ``path`` is not a plain ``str`` (exact type;
   a string subclass is refused rather than validated, because a subclass
   can override ``startswith``/``split``/``__eq__`` to raise).
3. ``'branch-not-string'`` -- ``branch`` is not a plain ``str``.
4. ``'base-not-string'`` -- ``base_commit`` is not a plain ``str``.
5. ``'path-empty'`` -- ``path`` is the empty string.
6. ``'branch-empty'`` -- ``branch`` is the empty string.
7. ``'base-not-full-40-hex'`` -- ``base_commit`` is not a full 40-character
   lower-case hexadecimal commit id.
8. ``'path-relative'`` -- ``path`` (non-empty) does not start with ``/``.
9. ``'path-malformed'`` -- ``path`` has a duplicate ``/`` or an empty
   segment.
10. ``'path-parent-step'`` -- ``path`` contains a ``.`` or ``..`` segment.
    Reasons 8-10 are independent, so a path can carry several at once (e.g. a
    relative path that also has a parent step).
11. ``'path-used-by-worktree'`` -- ``path`` is already used by a worktree.
12. ``'path-in-registry'`` -- ``path`` is already named by a registry record.
13. ``'branch-exists'`` -- ``branch`` already exists as a branch name.
14. ``'branch-malformed'`` -- ``branch`` does not match the documented
    conservative grammar, a strict subset of the names Git accepts
    (over-refusing a rare valid name is acceptable; the module never
    calls Git): at most 255 characters; ``/``-separated segments where
    every segment consists only of letters, digits, ``.``, ``_`` and
    ``-``; no empty segment (no leading, trailing or doubled ``/``); no
    segment begins with ``.`` or ``-``; no segment ends with ``.`` or
    ``.lock`` (so ``feature.lock/child`` is refused even though the
    whole name does not end in ``.lock``); no ``..`` anywhere. That
    also covers the ``git check-ref-format(1)`` refusals of ``@{``,
    ``~``, ``^``, ``:``, ``?``, ``*``, ``[``, backslash, whitespace and
    control characters, because those are not in the segment alphabet.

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

# The characters of a full 40-character lower-case hexadecimal commit id.
_HEX_DIGITS = '0123456789abcdef'

# The segment alphabet of the documented conservative branch-name
# grammar, the two character sequences Git forbids anywhere in a ref
# name, and the maximum length of an accepted branch name. The grammar
# is a strict subset of what Git accepts, so over-refusing a rare
# valid name is acceptable.
_SEGMENT_CHARS = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
                     '0123456789._-')
_FORBIDDEN_REF_SUBSTRINGS = ('..', '@{')
_MAX_BRANCH_LENGTH = 255


def _plain_string(value):
    """Return True for a plain ``str`` (exact type, not a subclass).

    A string subclass can override ``startswith``, ``split`` or ``__eq__``
    to raise, so plain facts are only ever validated when their exact
    type is ``str``; everything else is refused with a fixed reason.
    """
    return type(value) is str


def _is_malformed_branch(value):
    """Return True when ``value`` is not an accepted branch name.

    Only the documented conservative grammar is accepted; it is a
    strict subset of the names Git accepts (over-refusing a rare
    valid name is acceptable -- the module is pure and never calls
    Git):

    * at most 255 characters (``_MAX_BRANCH_LENGTH``);
    * ``/``-separated segments, none empty (no leading, trailing or
      doubled ``/``);
    * every segment made only of letters, digits, ``.``, ``_`` or
      ``-``;
    * no segment beginning with ``.`` or ``-``;
    * no segment ending with ``.`` or ``.lock`` (so
      ``feature.lock/child`` is refused although the whole name does
      not end in ``.lock``);
    * no ``..`` or ``@{`` anywhere.

    The segment alphabet also rejects the ``git check-ref-format(1)``
    characters ``~``, ``^``, ``:``, ``?``, ``*``, ``[``, backslash,
    whitespace and control characters. Only plain ``str`` values are
    validated; anything else is malformed by definition.
    """
    if not _plain_string(value):
        return True
    if len(value) > _MAX_BRANCH_LENGTH:
        return True
    for substring in _FORBIDDEN_REF_SUBSTRINGS:
        if substring in value:
            return True
    for segment in value.split('/'):
        if not segment:
            return True
        if segment[0] in ('.', '-'):
            return True
        if segment.endswith('.') or segment.endswith('.lock'):
            return True
        if not set(segment) <= _SEGMENT_CHARS:
            return True
    return False


def _is_full_40_hex(value):
    """Return True when ``value`` is a plain 40-char lower-case hex id.

    Reads only the ordinals of the characters (no overridable string
    method) and requires the exact ``str`` type, so it is stable and
    cannot raise.
    """
    if not _plain_string(value) or len(value) != 40:
        return False
    return all(c in _HEX_DIGITS for c in value)


def _path_segments(value):
    """Return the ``/``-separated segments of a plain ``str`` path.

    Reads only the ordinals of the characters, never an overridable
    string method, so the result is stable for plain data. For an
    absolute path the leading ``/`` is dropped, so ``/a/b`` yields
    ``['a', 'b']`` and ``/`` yields ``['']``. For a relative path the
    whole value is split, so ``../x`` yields ``['..', 'x']``. Empty
    segments are preserved so the caller can detect a duplicate ``/`` or
    a trailing ``/``.
    """
    absolute = len(value) > 0 and ord(value[0]) == ord('/')
    body = value[1:] if absolute else value
    segments = []
    current = []
    for ordinal in map(ord, body):
        if ordinal == ord('/'):
            segments.append(''.join(current))
            current = []
        else:
            current.append(chr(ordinal))
    segments.append(''.join(current))
    return segments


def _is_bad_string_list(value):
    """Return True when a list input is not a plain list of strings.

    Only objects whose exact type is ``list`` are accepted; a list
    subclass, tuple, set, string, ``None``, number, ... is a non-plain
    list and is therefore an invalid input. Members must be plain ``str``
    values as well: a string subclass member is not plain (it can override
    ``__eq__`` to raise) and is an invalid member. The exact-type checks
    are what uphold the never-raises guarantee: a plain list's iteration
    can never raise, and a non-plain member is rejected before any
    ``==`` comparison is attempted.
    """
    if type(value) is not list:
        return True
    return any(not _plain_string(member) for member in value)


def _in_string_list(value, items):
    """Return True when ``value`` is in ``items`` (safe on malformed items).

    ``items`` must be a plain list (exact type) and only plain ``str``
    members are compared; a non-plain list is rejected before it is ever
    iterated and a non-plain member before any ``==`` comparison, so a
    malformed list can never cause a raised exception.
    """
    if type(items) is not list:
        return False
    return any(member == value for member in items
               if _plain_string(member))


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

    # 2-4. Non-plain-string scalar inputs. A string subclass is refused
    #      as well: it can override startswith/split/__eq__ to raise, and
    #      plain facts must stay plain.
    path_is_plain = type(path) is str
    branch_is_plain = type(branch) is str
    base_is_plain = type(base_commit) is str
    if not path_is_plain:
        reasons.append('path-not-string')
    if not branch_is_plain:
        reasons.append('branch-not-string')
    if not base_is_plain:
        reasons.append('base-not-string')

    # 5-6. Empty string scalars.
    if path_is_plain and path == '':
        reasons.append('path-empty')
    if branch_is_plain and branch == '':
        reasons.append('branch-empty')

    # 7. Base commit shape (plain str of 40 lower-case hex characters).
    if not _is_full_40_hex(base_commit):
        reasons.append('base-not-full-40-hex')

    # 8-10. Path shape (only for a non-empty plain str path; the empty
    #       path already carries 'path-empty'). Each check is independent,
    #       so a path can carry several of these reasons at once. No
    #       overridable string method is called on the input here.
    if path_is_plain and path:
        segments = _path_segments(path)
        if ord(path[0]) != ord('/'):
            reasons.append('path-relative')
        if any(segment == '' for segment in segments):
            reasons.append('path-malformed')
        if '..' in segments or '.' in segments:
            reasons.append('path-parent-step')

    # 11-13. Facts about existing worktrees, records and branches.
    if path_is_plain and _in_string_list(path, existing_worktree_paths):
        reasons.append('path-used-by-worktree')
    if path_is_plain and _in_string_list(path, registry_record_paths):
        reasons.append('path-in-registry')
    if branch_is_plain and _in_string_list(branch, existing_branch_names):
        reasons.append('branch-exists')

    # 14. Branch shape (only for a non-empty plain str branch): the name
    #     must be one Git accepts, checked per component.
    if branch_is_plain and branch and _is_malformed_branch(branch):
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
