"""#3560 A13.2: plan the GitHub-mode checks of a validated checks result.

Missing glue item 1 of docs/design/a13-2-check-flow.md: nothing converted a
validated ``project_checks.ProjectCheck`` of GitHub mode into the values the
GitHub-mode merge-gate path needs.  For every GitHub-mode check, in the
configured order, this module gives back one :class:`GithubCheckPlanItem`
holding:

- ``configured_check``: a ``merge_gate_decision.ConfiguredCheck`` that
  ``github_check_gate.build_required_check_evidence`` accepts as it stands.
  It carries the project's own check name and selects exactly that name;
- ``github_check``: the GitHub check name the result reader looks up;
- ``app_id``: the trusted GitHub Actions app id from the CI trust settings;
- ``workflow_path``: the path of the one trusted workflow whose code check or
  docs check is that GitHub check name.

Checks of the ``local`` and ``remote`` modes are not this module's subject:
they produce no item and no refusal.

The CI trust settings are judged by ``project_checks.py`` itself (its
coverage reading of ``ci_trust``); the rules are used here, never restated.
Settings that cover no GitHub check at all can never cover a GitHub-mode
check, so they are refused as not acceptable.  Exactly as in
``project_checks.validate_project_checks``, the settings are only consulted
when at least one GitHub-mode check is present.

The input checks must be the validated ``project_checks.ProjectChecksResult``
value, never a raw configuration mapping.  The CI trust settings are the same
value ``project_checks.validate_project_checks`` takes (a mapping or a
``trust.TrustConfig``).

Pure: no network, file, Git, ``gh``, process or environment access.  The
single public entry, :func:`plan_github_checks`, never raises.  A refusal is
one fixed code for the whole answer with no items, never a partial list, and
never carries an input value.  No other module imports this one yet.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from .merge_gate_decision import ConfiguredCheck
from .project_checks import (
    CONFIGURED,
    NOT_TESTED,
    ProjectCheck,
    ProjectChecksResult,
    _covered_github_checks,
)
from .trust import TrustConfig

__all__ = [
    'GITHUB_CHECK_PLAN_CHECK_UNCOVERED',
    'GITHUB_CHECK_PLAN_CI_TRUST_INVALID',
    'GITHUB_CHECK_PLAN_INVALID',
    'GITHUB_CHECK_PLAN_NAME_UNUSABLE',
    'GITHUB_CHECK_PLAN_READY',
    'GithubCheckPlan',
    'GithubCheckPlanItem',
    'REFUSAL_CODES',
    'plan_github_checks',
]

# The answer holds one item per GitHub-mode check (possibly none).
GITHUB_CHECK_PLAN_READY = 'GITHUB_CHECK_PLAN_READY'

# Input of any other type or shape than a validated checks result.
GITHUB_CHECK_PLAN_INVALID = 'GITHUB_CHECK_PLAN_INVALID'
# The CI trust settings are not acceptable under project_checks.py.
GITHUB_CHECK_PLAN_CI_TRUST_INVALID = 'GITHUB_CHECK_PLAN_CI_TRUST_INVALID'
# A GitHub-mode check names a GitHub check no trusted workflow covers.
GITHUB_CHECK_PLAN_CHECK_UNCOVERED = 'GITHUB_CHECK_PLAN_CHECK_UNCOVERED'
# A GitHub-mode check's own name is not one the merge gate accepts
# (surrounding white space) or repeats another GitHub-mode check's name.
GITHUB_CHECK_PLAN_NAME_UNUSABLE = 'GITHUB_CHECK_PLAN_NAME_UNUSABLE'

REFUSAL_CODES = frozenset((
    GITHUB_CHECK_PLAN_INVALID,
    GITHUB_CHECK_PLAN_CI_TRUST_INVALID,
    GITHUB_CHECK_PLAN_CHECK_UNCOVERED,
    GITHUB_CHECK_PLAN_NAME_UNUSABLE,
))

_GITHUB_MODE = 'github'
_OTHER_MODES = frozenset(('local', 'remote'))
_CHECK_FIELDS = ('code_check', 'docs_check')


@dataclass(frozen=True)
class GithubCheckPlanItem:
    """Everything the GitHub-mode path needs for one configured check."""

    configured_check: ConfiguredCheck
    github_check: str
    app_id: int
    workflow_path: str


@dataclass(frozen=True)
class GithubCheckPlan:
    """Answer: ``GITHUB_CHECK_PLAN_READY`` with items, or a refusal without."""

    code: str
    items: tuple = ()

    @property
    def ready(self):
        return self.code == GITHUB_CHECK_PLAN_READY


class _Refusal(Exception):
    """Internal carrier of one fixed refusal code; never leaves the module."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_exact_name(value):
    # The merge gate and the GitHub check gate accept only exact names.
    return type(value) is str and bool(value) and value == value.strip()


def _github_entries(checks_result):
    """Return the GitHub-mode ``ProjectCheck`` entries, in configured order."""
    if type(checks_result) is not ProjectChecksResult:
        raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
    status = checks_result.status
    checks = checks_result.checks
    if type(status) is not str or type(checks) is not tuple:
        raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
    if status == NOT_TESTED:
        if checks:
            raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
        return ()
    if status != CONFIGURED or not checks:
        raise _Refusal(GITHUB_CHECK_PLAN_INVALID)

    entries = []
    for check in checks:
        if type(check) is not ProjectCheck or type(check.mode) is not str:
            raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
        if check.mode in _OTHER_MODES:
            continue
        if check.mode != _GITHUB_MODE:
            raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
        if (type(check.name) is not str or check.command is not None
                or type(check.github_check) is not str
                or check.required is not True):
            raise _Refusal(GITHUB_CHECK_PLAN_INVALID)
        entries.append(check)

    names = set()
    for check in entries:
        if not _is_exact_name(check.name) or check.name in names:
            raise _Refusal(GITHUB_CHECK_PLAN_NAME_UNUSABLE)
        names.add(check.name)
    return tuple(entries)


def _trusted_workflows(ci_trust):
    """Return ``(app_id, {github check name: workflow path})``.

    Acceptability is decided by ``project_checks._covered_github_checks``; the
    second read only collects values from settings it has accepted, and
    refuses if that read does not agree with it.
    """
    covered = _covered_github_checks(ci_trust)
    if type(covered) is not frozenset or not covered:
        raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)

    settings = ci_trust.ci_trust if isinstance(ci_trust, TrustConfig) else ci_trust
    if not isinstance(settings, Mapping):
        raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)
    app_id = settings['github_actions_app_id']
    if type(app_id) is not int or app_id < 1:
        raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)

    paths = {}
    for workflow in settings['workflows']:
        path = workflow['path']
        if type(path) is not str or not path:
            raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)
        for field in _CHECK_FIELDS:
            name = workflow[field]
            if name is None:
                continue
            if type(name) is not str or name in paths:
                raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)
            paths[name] = path
    if frozenset(paths) != covered:
        raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID)
    return app_id, paths


def _plan(checks_result, ci_trust):
    entries = _github_entries(checks_result)
    if not entries:
        return GithubCheckPlan(code=GITHUB_CHECK_PLAN_READY, items=())

    try:
        app_id, paths = _trusted_workflows(ci_trust)
    except _Refusal:
        raise
    except Exception:  # Settings that cannot even be read are not acceptable.
        raise _Refusal(GITHUB_CHECK_PLAN_CI_TRUST_INVALID) from None
    items = []
    for check in entries:
        workflow_path = paths.get(check.github_check)
        if workflow_path is None:
            raise _Refusal(GITHUB_CHECK_PLAN_CHECK_UNCOVERED)
        items.append(GithubCheckPlanItem(
            configured_check=ConfiguredCheck(
                name=check.name, mode=_GITHUB_MODE, tests=(check.name,)),
            github_check=check.github_check,
            app_id=app_id,
            workflow_path=workflow_path,
        ))
    return GithubCheckPlan(code=GITHUB_CHECK_PLAN_READY, items=tuple(items))


def plan_github_checks(checks_result, ci_trust):
    """Plan every GitHub-mode check of ``checks_result``; never raise.

    ``checks_result`` is the ``project_checks.ProjectChecksResult`` given back
    by ``validate_project_checks``; ``ci_trust`` is the same CI trust settings
    that validation used.  Returns ``GithubCheckPlan(GITHUB_CHECK_PLAN_READY,
    items)`` with one ``GithubCheckPlanItem`` per GitHub-mode check in the
    configured order (no items for an empty result or one holding only
    ``local`` and ``remote`` checks), or ``GithubCheckPlan(<refusal>, ())``
    with one code from ``REFUSAL_CODES`` for the whole answer.
    """
    try:
        answer = _plan(checks_result, ci_trust)
    except _Refusal as refusal:
        code = refusal.code
        if code not in REFUSAL_CODES:
            code = GITHUB_CHECK_PLAN_INVALID
        return GithubCheckPlan(code=code, items=())
    except Exception:  # Fail closed: no other exception leaves the module.
        return GithubCheckPlan(code=GITHUB_CHECK_PLAN_INVALID, items=())
    return answer
