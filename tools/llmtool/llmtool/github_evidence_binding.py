"""#2793 A13.2: bind one GitHub check result to the evidence contract.

Design: docs/design/a13-test-execution-modes.md, section "Evidence binding".
A github-mode check result reaches the merge gate only after it is bound to the
project identity, the exact head, the github mode and the configured test
selection, with one outcome per selected test. This module builds that evidence
mapping from the configured check and the existing GitHub check result reader
output, then returns ``evidence_binding.evidence_binding_status`` unchanged.

Only PASS and FAIL name a per-test outcome. PENDING and NOT_RUN carry no
outcome, so they produce missing evidence and never PASS. A check-level result
never invents per-test outcomes: for a selection with more than one test it is
refused with the evidence binding selection mismatch code.

This is a pure module: it performs no file, Git, ``gh`` or network access and is
not called by any other module.
"""

from . import evidence_binding
from . import github_check_result

__all__ = ['GITHUB_MODE', 'github_evidence_binding_status']

GITHUB_MODE = 'github'

_MISSING = object()

# Reader results that name one outcome for a single selected test.
_OUTCOMES = {
    github_check_result.CHECK_RESULT_PASS: 'PASS',
    github_check_result.CHECK_RESULT_FAIL: 'FAIL',
}


def _check_value(check, name, default=None):
    """Read one configured-check field from a mapping or an object."""
    if isinstance(check, dict):
        return check.get(name, default)
    return getattr(check, name, default)


def _selected_names(selection):
    """Return the selected test names, or None when the selection is invalid."""
    if type(selection) not in (list, tuple) or not selection:
        return None
    names = []
    for name in selection:
        if type(name) is not str or not name:
            return None
        names.append(name)
    return tuple(names)


def _result_status(result):
    """Return the status of the existing reader's output, or the missing mark."""
    if isinstance(result, dict):
        return result.get('status', _MISSING)
    return getattr(result, 'status', _MISSING)


def _results(names, result):
    """Return the per-test outcomes, ``{}``, or the missing mark.

    ``{}`` is used for a check-level result over a multi-test selection: the
    evidence binding function then refuses it as a selection mismatch. The
    missing mark omits ``results`` entirely, so PENDING and NOT_RUN become
    missing evidence instead of an invented outcome.
    """
    if names is None:
        return {}
    if len(names) > 1:
        return {}
    status = _result_status(result)
    outcome = None
    if type(status) is str:
        outcome = _OUTCOMES.get(status)
    if outcome is None:
        return _MISSING
    return {names[0]: outcome}


def _evidence(check, project, head, names, result):
    """Build the mapping shape expected by the evidence binding status function."""
    evidence = {
        'project': _check_value(check, 'project', project),
        'commit': _check_value(check, 'head', _check_value(check, 'commit', head)),
        'mode': _check_value(check, 'mode', GITHUB_MODE),
    }
    results = _results(names, result)
    if results is not _MISSING:
        evidence['results'] = results
    return evidence


def github_evidence_binding_status(project, head, check, result):
    """Return the evidence binding status for one GitHub check result.

    ``project`` is the expected project or repository identity and ``head`` the
    exact expected commit. ``check`` is the configured check: ``name``,
    ``mode`` (the github mode it was run in) and ``selection`` (the configured
    test names). It may also carry the ``project`` and ``head`` (or ``commit``)
    recorded with the result; when absent the expected identity is assumed.
    ``result`` is the output of ``github_check_result.check_result``.

    The return value is ``evidence_binding.evidence_binding_status`` untouched:
    ``(True, None)`` for a fully bound PASS or FAIL, otherwise ``(False, code)``.
    PENDING and NOT_RUN never yield PASS, and no per-test outcome is invented.
    """
    selection = _check_value(check, 'selection', _MISSING)
    if selection is _MISSING:
        selection = None
    names = _selected_names(selection)
    expected = {
        'project': project,
        'commit': head,
        'mode': GITHUB_MODE,
        'selection': selection,
    }
    return evidence_binding.evidence_binding_status(
        _evidence(check, project, head, names, result), expected=expected)
