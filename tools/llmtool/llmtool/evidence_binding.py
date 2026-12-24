"""#2793 A13.2: automated check evidence binding. Pure.

Design: docs/design/a13-test-execution-modes.md, section "Evidence binding".
One automated check's evidence is accepted only when its project or repository
identity, exact full commit, selected execution mode and configured test
selection (with one outcome per selected test) all match the expected values.
Missing, mismatched, ambiguous or unverifiable bindings are refused; a refusal
returns only a fixed upper-case code and never the offending value. The
function does no file, Git, gh or network access.

``github_check_gate``, ``local_check_gate`` and ``remote_check_gate`` call it
for the evidence each of them builds. It only accepts or refuses that one
evidence; it decides no merge and opens nothing by itself.
"""

MODES = frozenset(('local', 'github', 'remote'))
OUTCOMES = frozenset(('PASS', 'FAIL', 'ERROR', 'SKIP'))

EVIDENCE_ARGUMENT_INVALID = 'EVIDENCE_ARGUMENT_INVALID'
EVIDENCE_MISSING = 'EVIDENCE_MISSING'
EVIDENCE_UNVERIFIED = 'EVIDENCE_UNVERIFIED'
EVIDENCE_PROJECT_MISMATCH = 'EVIDENCE_PROJECT_MISMATCH'
EVIDENCE_COMMIT_AMBIGUOUS = 'EVIDENCE_COMMIT_AMBIGUOUS'
EVIDENCE_COMMIT_MISMATCH = 'EVIDENCE_COMMIT_MISMATCH'
EVIDENCE_MODE_MISMATCH = 'EVIDENCE_MODE_MISMATCH'
EVIDENCE_SELECTION_AMBIGUOUS = 'EVIDENCE_SELECTION_AMBIGUOUS'
EVIDENCE_SELECTION_MISMATCH = 'EVIDENCE_SELECTION_MISMATCH'
EVIDENCE_OUTCOME_INVALID = 'EVIDENCE_OUTCOME_INVALID'

_HEX = frozenset('0123456789abcdefABCDEF')
_MISSING = object()


def _full_commit(value):
    """True for a full 40-character hexadecimal object name."""
    return (type(value) is str and len(value) == 40
            and all(character in _HEX for character in value))


def _abbreviated_commit(value):
    """True for a plausible abbreviated hexadecimal object name."""
    return (type(value) is str and 4 <= len(value) < 40
            and all(character in _HEX for character in value))


def _known_mode(value):
    """True for one of the execution mode names; false for anything else."""
    return type(value) is str and value in MODES


def _expected_values(expected):
    """The normalized expected bindings, or None when they cannot be verified."""
    if type(expected) is not dict:
        return None
    project = expected.get('project')
    commit = expected.get('commit')
    mode = expected.get('mode')
    selection = expected.get('selection')
    if type(project) is not str or not project:
        return None
    if not _full_commit(commit) or not _known_mode(mode):
        return None
    if type(selection) not in (list, tuple) or not selection:
        return None
    names = []
    for name in selection:
        if type(name) is not str or not name:
            return None
        names.append(name)
    return project, commit.lower(), mode, tuple(names)


def evidence_binding_status(evidence, *, expected):
    """Return ``(accepted, code)`` for one automated check's evidence.

    ``expected`` is a mapping with ``project`` (the project or repository
    identity), ``commit`` (the exact full object name), ``mode`` (one of
    ``local``, ``github`` or ``remote``) and ``selection`` (the configured test
    names). ``evidence`` carries the same ``project``, ``commit`` and ``mode``
    plus ``results``, a mapping of every selected test name to its outcome.

    Accepted is true and code is None only when all four bindings match and
    every selected test has one known outcome. Every other case returns false
    and a fixed upper-case refusal code; the offending value is never included
    and the result is never ``NOT_TESTED``, a substitute or manual acceptance.
    """
    if type(evidence) is not dict:
        return False, (EVIDENCE_MISSING if evidence is None or evidence is _MISSING
                       else EVIDENCE_ARGUMENT_INVALID)
    values = _expected_values(expected)
    if values is None:
        return False, EVIDENCE_UNVERIFIED
    project, commit, mode, selection = values

    value = evidence.get('project', _MISSING)
    if type(value) is not str or not value:
        return False, EVIDENCE_MISSING
    if value != project:
        return False, EVIDENCE_PROJECT_MISMATCH

    value = evidence.get('commit', _MISSING)
    if type(value) is not str or not value:
        return False, EVIDENCE_MISSING
    if not _full_commit(value):
        if _abbreviated_commit(value):
            return False, EVIDENCE_COMMIT_AMBIGUOUS
        return False, EVIDENCE_UNVERIFIED
    if value.lower() != commit:
        return False, EVIDENCE_COMMIT_MISMATCH

    value = evidence.get('mode', _MISSING)
    if value is _MISSING:
        return False, EVIDENCE_MISSING
    if not _known_mode(value):
        return False, EVIDENCE_UNVERIFIED
    if value != mode:
        return False, EVIDENCE_MODE_MISMATCH

    results = evidence.get('results', _MISSING)
    if type(results) is not dict:
        return False, EVIDENCE_MISSING
    if len(set(selection)) != len(selection):
        return False, EVIDENCE_SELECTION_AMBIGUOUS
    if set(results) != set(selection):
        return False, EVIDENCE_SELECTION_MISMATCH
    for name in selection:
        outcome = results[name]
        if type(outcome) is not str or outcome not in OUTCOMES:
            return False, EVIDENCE_OUTCOME_INVALID
    return True, None
