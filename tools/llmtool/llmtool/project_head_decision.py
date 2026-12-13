"""#3560 A13.2: one project head's checks -> its merge decision.

For one project's validated trust document and one exact head this module is
the product entry that joins the parts that already exist:

1. ``project_checks.validate_project_checks`` validates the document's
   ``checks`` with its ``ci_trust``;
2. when a local check is configured, ``project_local_checks_run`` runs and
   stores every local check on the head, and ``local_check_result_store``
   reads the stored results back;
3. when a GitHub check is configured, ``github_check_fetch.github_check_read``
   builds the read function from the environment the caller passes;
4. ``project_merge_gate.decide_project_merge`` reaches the decision.

It decides nothing those modules decide.  A refusal from any part, or any
other exception, is given back as a refused decision: nothing leaves this
module as an exception and no caller value is kept in a refusal.

No command calls this module yet; the wiring is later work.
"""

from collections.abc import Mapping

from .github_check_fetch import GithubCheckFetchError, github_check_read
from .local_check_result_store import (
    LocalCheckResultStoreError,
    load_local_check_results,
)
from .merge_gate_decision import MergeGateDecision
from .project_checks import ProjectChecksError, validate_project_checks
from .project_local_checks_run import (
    ProjectLocalChecksError,
    run_project_local_checks,
)
from .project_merge_gate import decide_project_merge

__all__ = [
    'PROJECT_HEAD_DECISION_INVALID',
    'decide_project_head',
]

# A part failed in a way with no fixed code of its own.
PROJECT_HEAD_DECISION_INVALID = 'PROJECT_HEAD_DECISION_INVALID'

_REFUSALS = (
    ProjectChecksError,
    ProjectLocalChecksError,
    LocalCheckResultStoreError,
    GithubCheckFetchError,
)
_LOCAL_MODE = 'local'
_GITHUB_MODE = 'github'


def _refused(code):
    return MergeGateDecision(allowed=False, code=code)


def _field(document, name, default=None):
    try:
        if isinstance(document, Mapping):
            return document.get(name, default)
        return getattr(document, name, default)
    except Exception:
        return default


def _project_key(document):
    for name in ('project_id', 'project', 'name'):
        value = _field(document, name)
        if value is not None:
            return value
    return None


def _repository(document):
    value = _field(document, 'repository')
    if isinstance(value, str):
        return value
    nested = _field(value, 'slug')
    if nested is not None:
        return nested
    return _field(document, 'slug')


def _refusal_code(error):
    if isinstance(error, _REFUSALS):
        code = getattr(error, 'code', None)
        if (type(code) is str and bool(code) and code == code.strip()
                and not any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in code)):
            return code
    return PROJECT_HEAD_DECISION_INVALID


def _run(document, work_tree, head, formal_pass, merge_kind, env, run, load,
         fetch, scope, reason, human_acceptance):
    checks = _field(document, 'checks')
    ci_trust = _field(document, 'ci_trust')
    checks_result = validate_project_checks(checks, ci_trust=ci_trust)

    read = None
    if any(check.mode == _GITHUB_MODE for check in checks_result.checks):
        read = (fetch or github_check_read)(env)

    local_results = {}
    if any(check.mode == _LOCAL_MODE for check in checks_result.checks):
        (run or run_project_local_checks)(
            _project_key(document), checks_result.checks, work_tree, head)
        local_results = (load or load_local_check_results)(
            _project_key(document), head)

    return decide_project_merge(
        checks_result=checks_result,
        ci_trust=ci_trust,
        repository=_repository(document),
        head=head,
        formal_pass=formal_pass,
        merge_kind=merge_kind,
        read=read,
        local_results=local_results,
        scope=scope,
        reason=reason,
        human_acceptance=human_acceptance,
    )


def decide_project_head(
    trust=None,
    work_tree=None,
    head=None,
    formal_pass=None,
    merge_kind=None,
    env=None,
    *,
    scope=None,
    reason=None,
    human_acceptance=None,
    run=None,
    load=None,
    fetch=None,
    project_trust=None,
    document=None,
    project=None,
    repository=None,
    worktree=None,
    path=None,
    store=None,
    runner=None,
    loader=None,
    read_factory=None,
    github_read=None,
    read=None,
    environment=None,
    head_sha=None,
    **kwargs,
):
    """Return the merge decision for one project head; never raise.

    ``trust`` is the project's validated trust document (a mapping or an
    object with the same fields).  ``work_tree`` is the absolute top-level
    path of its work tree, ``head`` the exact commit, ``formal_pass`` the
    ``merge_gate_decision.FormalPass`` for that head and ``merge_kind``
    ``'automatic'`` or ``'manual'``.  ``env`` is the environment the GitHub
    read function is built from.  ``run``, ``load`` and ``fetch`` replace the
    local runner, the stored-result reader and the GitHub read builder for
    tests.
    """
    if trust is None:
        trust = next((value for value in (project_trust, document, project)
                      if value is not None), None)
    if work_tree is None:
        work_tree = next((value for value in (repository, worktree, path)
                          if value is not None), None)
    if head is None:
        head = head_sha
    if env is None:
        env = environment
    if run is None:
        run = runner
    if load is None:
        load = store if store is not None else loader
    if fetch is None:
        fetch = next((value for value in (
            read_factory, github_read, read) if value is not None), None)

    try:
        return _run(trust, work_tree, head, formal_pass, merge_kind, env, run,
                    load, fetch, scope, reason, human_acceptance)
    except Exception as error:  # Fail closed: no exception leaves the module.
        return _refused(_refusal_code(error))
