"""#3830 T2: the one same-family reading of a formal verdict.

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

Security verdicts never come here: a same-family security verdict is not
accepted in either mode (Advisor ruling, pending an Owner decision).

The callers load this module where they use it, never at their own import, so
no loading cycle arises with the family modules it builds on.
"""

from . import review_classify
# single_ai_mode loads reviewer_families (and through it task_completion) at
# its own import, never inside a call.
from . import single_ai_mode
from . import reviewer_families
from . import task_completion


FIELD = 'same_family_review'

# The formal verdict marker actor and the Reviewer key it names.
_ACTOR_KEYS = {'Claude': 'claude-reviewer', 'Codex': 'codex-reviewer',
               'AGY': 'agy-reviewer'}


def accepted_label(families, key, body, word):
    """The same-family field of a formal verdict that may count, else None.

    ``families`` is the writer family set llmtool computed for the head
    (``None`` is not known), ``key`` the Reviewer key, ``body`` the verdict's
    raw text and ``word`` its verdict word as classified by review_classify.
    All of these must hold: the word is known; ``same_family_allowed`` answers
    yes (the mode is checked before the label is read); the label stands at
    the place for the word; and it states the Reviewer key's family as both
    reviewer and author, the family llmtool computed as shared. The result is
    ``{'author': family, 'reviewer': family}``.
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


def comment_review(body, families):
    """For ``review_result``: the field of a formal verdict comment, else None.

    The Reviewer key comes from the verdict marker's actor and the word from
    its ``Verdict:`` line, both read as ``review_result`` reads them.
    """
    if type(body) is not str:
        return None
    from . import review_result  # the caller; already loaded
    lines = [line for line in body.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    marker = task_completion._VERDICT_MARKER.fullmatch(lines[0])
    status = review_result._VERDICT_VERSION_HEAD.fullmatch(lines[1])
    if marker is None or status is None:
        return None
    word = review_classify.classify_verdict_word(
        status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
    return accepted_label(families, _ACTOR_KEYS.get(marker.group(1)), body, word)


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
