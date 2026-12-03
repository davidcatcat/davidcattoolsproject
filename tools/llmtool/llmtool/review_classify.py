"""Fail-closed classifiers for review claim item kinds and verdict words (#2680).

P1 package 2 of #2680. The vocabulary is section 3 of
docs/design/review-reader-inventory-2680.md. This module is new and nothing
imports it yet; later slices migrate the readers listed in section 7 of that
file onto it one at a time.

Two classifiers, one rule: any shape, key, word or place not recognised gives
``UNKNOWN``, and ``UNKNOWN`` is never eligible to pass or to count (see
``is_known``, ``eligible_to_count`` and ``eligible_to_pass``).

``classify_item_kind(item)`` returns ``'formal'``, ``'security'``, ``'ruling'``
or ``'unknown'``:

- not a dict: unknown.
- the dict has a ``purpose`` key: ruling only when ``purpose`` is exactly
  ``'dispute_ruling'`` and the stored ruling shape holds (a ``dispute`` dict, a
  ``reviewer`` that is one of the two known Reviewer ids, and no
  ``review_kind`` key); every other ``purpose`` shape or value is unknown.
- otherwise, a ``review_kind`` key decides: ``'formal'`` or ``'security'``;
  any other value is unknown (version is not read).
- otherwise the version decides: an int (not bool) below 91 is formal; 91 or
  above is unknown; a missing, bool or non-int version is unknown.

``classify_verdict_word(word, place)`` returns the accepted word's category or
``'unknown'``. ``place`` is one of the ``PLACE_*`` names below, one per row of
the section 3 place table. A word is accepted only when it is a ``str`` and
exactly equals a word listed for that place: no case folding, no stripping.
The result is ``'PASS'``, ``'FAIL'``, ``'FIX'`` or ``'BLOCKED'``; in a ruling
place it is also ``'RULING'``, ``'UPHELD'`` or ``'WITHDRAWN'``. The derived
event outcomes ``REVIEW_PASS``, ``REVIEW_FAIL`` and ``REVIEW_BLOCKED`` give the
categories ``'PASS'``, ``'FAIL'`` and ``'BLOCKED'``.

Differences from ``review_result.review_kind`` (the difference list; the test
module test_review_classify_2680 asserts both values side by side for each).
``review_result.review_kind`` returns ``None`` where this module returns
``'unknown'``; that is the same answer and is not listed. These inputs differ:

- DIFF-K1: a stored ruling claim (no ``review_kind``). The current function
  returns ``'formal'`` below version 91 and ``None`` from 91; this module
  returns ``'ruling'``.
- DIFF-K2: a ``purpose`` key with any other value or a broken ruling shape,
  and no ``review_kind`` key. The current function ignores ``purpose`` and
  returns ``'formal'`` below version 91 (``None`` from 91); this module
  returns ``'unknown'``.
- DIFF-K3: a ``purpose`` key together with a ``review_kind`` key. The current
  function returns that kind; this module returns ``'unknown'``.
- DIFF-K4: no ``review_kind`` key and a version that is missing, a bool or not
  an int. The current function returns ``'formal'``; this module returns
  ``'unknown'``.
- DIFF-K5: a ``review_kind`` value that is a ``str`` subclass equal to
  ``'formal'`` or ``'security'``. The current function accepts it; this module
  requires an exact ``str`` and returns ``'unknown'``.

The module is pure: it reads its arguments and module constants only. It does
no I/O, Git, subprocess, network or store access, imports nothing, and never
changes its input. The two Reviewer ids below mirror ``REVIEW_DISPUTE_REVIEWERS``
in task_store; a change there needs the same change here.
"""

UNKNOWN = 'unknown'

KIND_FORMAL = 'formal'
KIND_SECURITY = 'security'
KIND_RULING = 'ruling'

WORD_PASS = 'PASS'
WORD_FAIL = 'FAIL'
WORD_FIX = 'FIX'
WORD_BLOCKED = 'BLOCKED'
WORD_RULING = 'RULING'
WORD_UPHELD = 'UPHELD'
WORD_WITHDRAWN = 'WITHDRAWN'

PLACE_STORED_FORMAL_RESULT = 'stored_formal_result'
PLACE_STORED_RULING_RESULT = 'stored_ruling_result'
PLACE_COMMENT_RESULT = 'comment_result'
PLACE_MARKER_STATUS = 'marker_status'
PLACE_STATUS_LINE_VERSION_HEAD = 'status_line_version_head'
PLACE_STATUS_LINE_COMPLETION = 'status_line_completion'
PLACE_EVENT_OUTCOME = 'event_outcome'
PLACE_RULING_COMMENT = 'ruling_comment'

_FIRST_SECURITY_VERSION = 91
_RULING_PURPOSE = 'dispute_ruling'
_RULING_REVIEWERS = ('claude-reviewer', 'codex-reviewer')

# Section 3 place table: place -> {accepted word: category}.
_PLACE_WORDS = {
    PLACE_STORED_FORMAL_RESULT: {
        'PASS': WORD_PASS, 'FIX': WORD_FIX, 'FAIL': WORD_FAIL, 'BLOCKED': WORD_BLOCKED},
    PLACE_STORED_RULING_RESULT: {'RULING': WORD_RULING, 'BLOCKED': WORD_BLOCKED},
    PLACE_COMMENT_RESULT: {'FAIL': WORD_FAIL, 'FIX': WORD_FIX},
    PLACE_MARKER_STATUS: {'PASS': WORD_PASS, 'FIX': WORD_FIX, 'FAIL': WORD_FAIL},
    PLACE_STATUS_LINE_VERSION_HEAD: {
        'PASS': WORD_PASS, 'FIX': WORD_FIX, 'FAIL': WORD_FAIL, 'BLOCKED': WORD_BLOCKED},
    PLACE_STATUS_LINE_COMPLETION: {'PASS': WORD_PASS, 'FIX': WORD_FIX, 'FAIL': WORD_FAIL},
    PLACE_EVENT_OUTCOME: {
        'REVIEW_PASS': WORD_PASS, 'REVIEW_FAIL': WORD_FAIL, 'REVIEW_BLOCKED': WORD_BLOCKED},
    PLACE_RULING_COMMENT: {'UPHELD': WORD_UPHELD, 'WITHDRAWN': WORD_WITHDRAWN},
}

PLACES = tuple(_PLACE_WORDS)
ITEM_KINDS = (KIND_FORMAL, KIND_SECURITY, KIND_RULING)
VERDICT_CATEGORIES = (WORD_PASS, WORD_FAIL, WORD_FIX, WORD_BLOCKED,
                      WORD_RULING, WORD_UPHELD, WORD_WITHDRAWN)

_KNOWN = frozenset(ITEM_KINDS) | frozenset(VERDICT_CATEGORIES)


def _is_stored_ruling(item):
    """True when a dict that has a purpose key holds the stored ruling shape."""
    reviewer = item.get('reviewer')
    return (type(item['purpose']) is str and
            item['purpose'] == _RULING_PURPOSE and
            'review_kind' not in item and
            type(item.get('dispute')) is dict and
            type(reviewer) is str and
            reviewer in _RULING_REVIEWERS)


def classify_item_kind(item):
    """Return 'formal', 'security', 'ruling' or 'unknown' for a claim item."""
    if not isinstance(item, dict):
        return UNKNOWN
    if 'purpose' in item:
        return KIND_RULING if _is_stored_ruling(item) else UNKNOWN
    if 'review_kind' in item:
        kind = item['review_kind']
        if type(kind) is str and kind == KIND_FORMAL:
            return KIND_FORMAL
        if type(kind) is str and kind == KIND_SECURITY:
            return KIND_SECURITY
        return UNKNOWN
    version = item.get('version')
    if type(version) is int and version < _FIRST_SECURITY_VERSION:
        return KIND_FORMAL
    return UNKNOWN


def classify_verdict_word(word, place):
    """Return the category of word at place, or 'unknown'.

    Only an exact str (not a subclass) that equals a word listed for a known
    place is accepted. Case variants, surrounding whitespace, non-str values, a word listed only
    for another place (for example RULING outside a ruling place) and an
    unknown or non-str place all give 'unknown'.
    """
    if type(place) is not str or type(word) is not str:
        return UNKNOWN
    words = _PLACE_WORDS.get(place)
    if words is None:
        return UNKNOWN
    return words.get(word, UNKNOWN)


def is_known(value):
    """True only for a recognised kind or verdict category; 'unknown' is never known."""
    return type(value) is str and value in _KNOWN


def eligible_to_count(value):
    """Whether a classifier result may be counted. 'unknown' is never eligible."""
    return is_known(value)


def eligible_to_pass(value):
    """Whether a classifier result may pass. Only the PASS category; 'unknown' never."""
    return type(value) is str and value == WORD_PASS
