"""#2787 B1: ignored files are counted, never silently dropped.

Issue #2787 B1, verbatim: "Ignored files are listed by count and never
silently dropped: the backup report states they are excluded, and any
operation that would lose them refuses."

This module is pure: it does no Git, file, process, network or
environment access, imports nothing (in particular nothing from the
other TreeGuard modules), and ``evaluate`` never raises.

Input
-----
``evaluate(ignored_files, operation)`` takes two plain facts:

* ``ignored_files``: the list of ignored file paths inside a worktree.
  The forward slash is the primary path separator; the backslash is
  accepted as an alternative separator inside an entry. Every entry
  must be a non-empty string and a relative path: no leading slash or
  backslash (absolute), no drive-letter prefix (the second character
  is a colon, e.g. ``C:``), and no parent (``..``) step under either
  separator.
* ``operation``: the name of the planned operation, drawn from the fixed
  documented set

  - ``'backup only'`` -- copies the worktree without removing it;
  - ``'retire'``      -- removes the worktree at the end of its life;
  - ``'discard'``     -- removes the worktree immediately.

Answer
------
One dict with two keys:

* ``'report'``: a ``BackupReport`` (``None`` for invalid input) with the
  report fields
  - ``ignored_file_count``   -- the number of ignored files (>= 0);
  - ``excluded_from_backup`` -- ``True`` exactly when the count is above
    zero, i.e. the backup report must state that the ignored files are
    excluded from the backup; ``False`` when the count is zero.
* ``'decision'``: a ``Decision`` with
  - ``allowed`` -- a boolean;
  - ``reason``  -- one of the fixed strings below. No reason ever
    contains a path or any other caller-supplied value.

Reasons
-------
Each decision's ``reason`` is one of these exact strings. No reason ever
contains a path or any other caller-supplied value.

* ``invalid input: unknown operation or malformed ignored file list``
  (``REASON_INVALID_INPUT``): the operation name is not one of the
  documented names, ``ignored_files`` is not a list, or an entry is not
  a string, is empty, is absolute or contains a parent step. The
  decision is refused and the report is ``None``.
* ``backup only is allowed: no ignored files are present``
  (``REASON_BACKUP_ALLOWED``): the count is zero.
* ``backup only is allowed: ignored files are excluded from the backup``
  (``REASON_BACKUP_ALLOWED_EXCLUDED``): the count is above zero; the
  backup report lists the count and states the exclusion.
* ``retire is allowed: no ignored files are present``
  (``REASON_RETIRE_ALLOWED``): the count is zero.
* ``retire is refused: it would remove the worktree and lose ignored files``
  (``REASON_RETIRE_REJECTED``): the count is above zero.
* ``discard is allowed: no ignored files are present``
  (``REASON_DISCARD_ALLOWED``): the count is zero.
* ``discard is refused: it would remove the worktree and lose ignored files``
  (``REASON_DISCARD_REJECTED``): the count is above zero.
"""

BS = chr(92)  # the backslash character (written without an escape)

OPERATION_BACKUP_ONLY = 'backup only'
OPERATION_RETIRE = 'retire'
OPERATION_DISCARD = 'discard'

#: The fixed documented set of operation names.
VALID_OPERATIONS = (OPERATION_BACKUP_ONLY, OPERATION_RETIRE, OPERATION_DISCARD)

REASON_INVALID_INPUT = (
    'invalid input: unknown operation or malformed ignored file list')
REASON_BACKUP_ALLOWED = 'backup only is allowed: no ignored files are present'
REASON_BACKUP_ALLOWED_EXCLUDED = (
    'backup only is allowed: ignored files are excluded from the backup')
REASON_RETIRE_ALLOWED = 'retire is allowed: no ignored files are present'
REASON_DISCARD_ALLOWED = 'discard is allowed: no ignored files are present'
REASON_RETIRE_REJECTED = (
    'retire is refused: it would remove the worktree and lose ignored files')
REASON_DISCARD_REJECTED = (
    'discard is refused: it would remove the worktree and lose ignored files')


class BackupReport:
    """The backup report: the count of ignored files and the excluded flag.

    Fields: ``ignored_file_count`` (int >= 0) and ``excluded_from_backup``
    (bool, True exactly when the count is above zero).
    """

    __slots__ = ('ignored_file_count', 'excluded_from_backup')

    def __init__(self, ignored_file_count, excluded_from_backup):
        self.ignored_file_count = ignored_file_count
        self.excluded_from_backup = excluded_from_backup

    def __eq__(self, other):
        if not isinstance(other, BackupReport):
            return NotImplemented
        return (self.ignored_file_count == other.ignored_file_count
                and self.excluded_from_backup == other.excluded_from_backup)

    def __hash__(self):
        return hash((self.ignored_file_count, self.excluded_from_backup))

    def __repr__(self):
        return 'BackupReport(%r, %r)' % (self.ignored_file_count,
                                         self.excluded_from_backup)


class Decision:
    """The decision: ``allowed`` (bool) and ``reason`` (a fixed string)."""

    __slots__ = ('allowed', 'reason')

    def __init__(self, allowed, reason):
        self.allowed = allowed
        self.reason = reason

    def __eq__(self, other):
        if not isinstance(other, Decision):
            return NotImplemented
        return (self.allowed == other.allowed
                and self.reason == other.reason)

    def __hash__(self):
        return hash((self.allowed, self.reason))

    def __repr__(self):
        return 'Decision(%r, %r)' % (self.allowed, self.reason)


def _is_valid_relative_path(path):
    """Return True when ``path`` is a non-empty relative path string."""
    if not isinstance(path, str) or not path:
        return False
    if path[0:1] in ('/', BS):
        return False
    if path[1:2] == ':':  # drive-letter root, e.g. 'C:\\x'
        return False
    if '..' in path.replace(BS, '/').split('/'):
        return False
    return True


def _invalid_answer():
    return {'report': None,
            'decision': Decision(False, REASON_INVALID_INPUT)}


def evaluate(ignored_files, operation):
    """Return the answer for ``operation`` over ``ignored_files``.

    See the module docstring for the input contract, the answer shape and
    the reasons. This function never raises: any invalid fact (or any
    unexpected error from a hostile input) yields the answer with
    ``REASON_INVALID_INPUT``.
    """
    try:
        if (not isinstance(ignored_files, list)
                or operation not in VALID_OPERATIONS):
            return _invalid_answer()
        for path in ignored_files:
            if not _is_valid_relative_path(path):
                return _invalid_answer()
        count = len(ignored_files)
        report = BackupReport(count, count > 0)
        if operation == OPERATION_BACKUP_ONLY:
            reason = (REASON_BACKUP_ALLOWED_EXCLUDED if count
                      else REASON_BACKUP_ALLOWED)
            return {'report': report, 'decision': Decision(True, reason)}
        if operation == OPERATION_RETIRE:
            if count:
                return {'report': report,
                        'decision': Decision(False, REASON_RETIRE_REJECTED)}
            return {'report': report,
                    'decision': Decision(True, REASON_RETIRE_ALLOWED)}
        if count:
            return {'report': report,
                    'decision': Decision(False, REASON_DISCARD_REJECTED)}
        return {'report': report,
                'decision': Decision(True, REASON_DISCARD_ALLOWED)}
    except Exception:
        return _invalid_answer()
