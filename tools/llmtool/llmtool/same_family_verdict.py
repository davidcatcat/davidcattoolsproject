"""#3830 T2: the one same-family reading of a review verdict.

Design note: docs/design/single-ai-mode-3830.md sections 3.2, 4.3 and 4.5.

Both modules that decide whether a formal verdict counts call this module:
``review_result`` (recording a verdict) and
``task_completion.collect_github_evidence`` (completion evidence). It holds,
once, the three parts they share:

* the mode question: ``single_ai_mode.same_family_allowed`` (mode read now,
  known writer families, Reviewer key of a family that wrote the head);
* the label check: the label line read from the verdict's raw text by
  ``review_classify.read_same_family_label`` at the place it defines for the
  verdict's kind (PASS place for a PASS, other-verdict place for any other
  word), and the families the label states must be exactly the ones llmtool
  computes. The label never proves a family; a label that disagrees is no
  label;
* the field that reports an accepted same-family verdict (``FIELD``), added
  only when it applies so every other report keeps its bytes.

A same-family security verdict comes here only for a Task of a user's own
project (#2793, Owner decision of 2026-12-23). ``security_allowed`` is the one
answer to whether it may count; the Reviewer selection, the label line of the
prompt and the reading of the verdict (``security_review``) all ask it. It
needs all of these: the Task belongs to a user's own project
(``own_project_of_user``); single-AI mode is on; and no allowed Reviewer of
another family exists. The verdict must also carry the label of a formal
verdict, at the same place.

A Task belongs to a user's own project when its record names the selected
project and that project is not llmtool's own repository. llmtool's own trust
file says which repository that is, in every layout. An installed copy usually
has no such file: when the dispatch gate (``worker_dispatch``) finds both an
installed copy and a missing file, the project counts as the user's own unless
its folder is, holds or lies in the folder of the running llmtool. In a source
checkout a missing file is a no. A file that exists but cannot be used, or
that lies in an unsafe folder, is a no everywhere. So for a Task of llmtool's
own repository, also when that repository is registered as a project where the
file exists, a same-family security verdict is refused in either mode, as is
anything that cannot be read.

The callers load this module where they use it, never at their own import, so
no loading cycle arises with the family modules it builds on.
"""

import os

from . import review_classify
# single_ai_mode loads reviewer_families (and through it task_completion) at
# its own import, never inside a call.
from . import single_ai_mode
from . import reviewer_families
from . import task_completion


FIELD = 'same_family_review'

# The verdict marker actor and the Reviewer key it names.
_ACTOR_KEYS = {'Claude': 'claude-reviewer', 'Codex': 'codex-reviewer',
               'AGY': 'agy-reviewer'}

# Dispatch decisions that say the policy was not read, so they do not show
# that a Reviewer is not allowed.
_POLICY_UNREAD = frozenset((
    'WORKER_REPOSITORY_CONFIG_INVALID', 'WORKER_POLICY_AMBIGUOUS',
    'WORKER_POLICY_CHANGED', 'WORKER_POLICY_INVALID', 'WORKER_POLICY_MISSING'))


def _apart_from_running_copy(project):
    """True when the installed copy has no own trust file and ``project`` lies apart from it.

    The dispatch gate answers both questions, installed copy and missing file:
    only then has it no reference patterns. For a source checkout or a trust
    file that cannot be used it raises.
    """
    from . import trust, worker_dispatch
    if worker_dispatch._reference_patterns_for_layout() is not None:
        return False
    running = os.path.dirname(os.path.realpath(worker_dispatch.__file__))
    return not trust._overlap(os.path.realpath(project.canonical_root), running)


def own_project_of_user(task):
    """The one answer: does ``task`` belong to a user's own project.

    True when it names the selected project and that is not llmtool's
    repository, as the module text says. The project's identity is its
    registered trust and llmtool's is its own trust.json, never the Task or a
    worktree. GitHub compares names without case. Anything that cannot be read
    is False.
    """
    key = task.get('project_id') if type(task) is dict else None
    if type(key) is not str or not key:
        return False
    from . import own_repository_trust, trust
    try:
        project = trust.load_trust()
        if project.project_id != key:
            return False
        try:
            own = own_repository_trust.load_own_repository_trust()
        except trust.TrustError:
            return _apart_from_running_copy(project)
        return (project.repository['slug'].lower() != own.repository['slug'].lower() and
                os.path.realpath(project.canonical_root) != os.path.realpath(own.canonical_root))
    except Exception:
        return False


def _no_other_family_allowed(task, families):
    """True when the policy, read now, allows no security Reviewer of another family.

    The pool is the user's own choice, else every Reviewer. A quota hold does
    not remove an allowed Reviewer, as for a formal review.
    """
    from . import review_dispatch, reviewer_setting
    for key in reviewer_setting.reviewers('security') or review_dispatch._FORMAL_REVIEWERS:
        if not reviewer_families.reviewer_allowed_for_families(families, key):
            continue
        decision = review_dispatch._policy(task, key)
        if decision.allowed or decision.reason_code in _POLICY_UNREAD:
            return False
    return True


def security_allowed(task, families, key):
    """The one answer: may Reviewer ``key`` of a writer's family do this security review.

    The conditions are those of the module text. Everything is read now; any
    condition that fails or cannot be read is False.
    """
    try:
        return (single_ai_mode.same_family_allowed(families, key) and
                own_project_of_user(task) and
                _no_other_family_allowed(task, families))
    except Exception:
        return False


def security_review(body, task, store=None):
    """For ``review_result``: the field of a same-family security verdict, else None.

    The Reviewer key and the word are read as for ``comment_review``, from the
    security verdict marker. With the mode off nothing is read.
    """
    if type(body) is not str or not single_ai_mode.enabled():
        return None
    from . import review_result  # the caller; already loaded
    key, word = _key_and_word(body, review_result._SECURITY_VERDICT_MARKER)
    families = task_completion._head_writer_families(task, store)
    if not security_allowed(task, families, key):
        return None
    return accepted_label(families, key, body, word)


def accepted_label(families, key, body, word):
    """The same-family field of a verdict that may count, else None.

    ``families`` is the writer family set llmtool computed for the head
    (``None`` is not known), ``key`` the Reviewer key, ``body`` the verdict's
    raw text and ``word`` its verdict word as classified by review_classify.
    All of these must hold: the word is known; ``same_family_allowed`` answers
    yes (the mode is checked before the label is read); the label stands at
    the place for the word; and it states the Reviewer key's family as both
    reviewer and author, the family llmtool computed as shared. The result is
    ``{'author': family, 'reviewer': family}``. For a security verdict the
    caller asks ``security_allowed`` first.
    """
    if type(body) is not str or not review_classify.is_known(word):
        return None
    if not single_ai_mode.same_family_allowed(families, key):
        return None
    family = reviewer_families.REVIEWER_FAMILIES.get(key)
    if type(family) is not str:
        return None
    place = (review_classify.LABEL_PLACE_PASS if review_classify.eligible_to_pass(word)
             else review_classify.LABEL_PLACE_OTHER_VERDICT)
    expected = {'author': family, 'reviewer': family}
    if review_classify.read_same_family_label(body, place) != expected:
        return None
    return expected


def _key_and_word(body, marker_pattern):
    """The Reviewer key and verdict word of the first two lines, else (None, None)."""
    from . import review_result  # the caller; already loaded
    lines = [line for line in body.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None
    marker = marker_pattern.fullmatch(lines[0])
    status = review_result._VERDICT_VERSION_HEAD.fullmatch(lines[1])
    if marker is None or status is None:
        return None, None
    return _ACTOR_KEYS.get(marker.group(1)), review_classify.classify_verdict_word(
        status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)


def comment_review(body, families):
    """For ``review_result``: the field of a formal verdict comment, else None.

    The Reviewer key comes from the verdict marker's actor and the word from
    its ``Verdict:`` line, both read as ``review_result`` reads them.
    """
    if type(body) is not str:
        return None
    key, word = _key_and_word(body, task_completion._VERDICT_MARKER)
    return None if key is None else accepted_label(families, key, body, word)


def task_review(body, task):
    """For ``review_result``: as ``comment_review``, with the Task's writer families.

    With the mode off nothing is read, so the answer is None as on main.
    """
    if not single_ai_mode.enabled() or type(task) is not dict:
        return None
    return comment_review(body, task_completion._head_writer_families(task))


def evidence_review(load_task, key, body, word):
    """For ``task_completion``: the field of the Reviewer D6's verdict, else None.

    ``load_task`` returns the Task record; it is called only with the mode on,
    so with the mode off nothing new is read and every answer is main's.
    """
    if not review_classify.is_known(word) or not single_ai_mode.enabled():
        return None
    task = load_task()
    if type(task) is not dict:
        return None
    return accepted_label(task_completion._head_writer_families(task), key, body, word)


def completion_family(load_task, key, body, word, comment=True):
    """For ``task_completion``: ``(counts, field)`` of a formal verdict's family.

    The Task record is always loaded first, as main loads it. ``counts`` is
    True when the Reviewer key's family wrote no part of the head (main's
    answer, field None), or when ``comment`` is true and a same-family label
    counts (``evidence_review``); then ``field`` is that label's field. Any
    other case is ``(False, None)``: REVIEW_DEVELOPER_FAMILY_UNSUPPORTED.
    """
    if task_completion._review_task_family_compatible(load_task(), key):
        return True, None
    field = evidence_review(load_task, key, body, word) if comment else None
    return field is not None, field


def add_field(report, field):
    """Add ``FIELD`` to ``report`` only when a same-family verdict counted."""
    if field is not None:
        report[FIELD] = field
    return report
