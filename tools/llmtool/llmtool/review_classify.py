"""Fail-closed classifiers for review claim item kinds and verdict words (#2680).

P1 package 2 of #2680. The vocabulary is section 3 of
docs/design/review-reader-inventory-2680.md. Every reader that file lists takes
its decisions from here; the guard test test_review_classify_guard_2680 keeps it
so.

Two classifiers, one rule: any shape, key, word or place not recognised gives
``UNKNOWN``, and ``UNKNOWN`` is never eligible to pass or to count (see
``is_known``, ``eligible_to_count`` and ``eligible_to_pass``).

``classify_item_kind(item)`` returns ``'formal'``, ``'security'``, ``'ruling'``
or ``'unknown'``:

- not a dict: unknown.
- the dict has a ``purpose`` key: ruling only when ``purpose`` is exactly
  ``'dispute_ruling'`` and the stored ruling shape holds, and otherwise
  unknown. The stored ruling shape mirrors the claim check in
  ``task_store._validate``: no ``review_kind`` key; ``reviewer`` is one of the
  two known Reviewer ids; ``pr`` is an int (not bool) from 1 to 999999999;
  ``version`` is an int (not bool) from 1 to 9999 (a missing, bool, non-int or
  out-of-range ``pr`` or ``version`` is unknown, as the Task store rejects it);
  ``head_sha`` is 40 lower-case hex characters; ``dispute`` is a dict with exactly the keys
  ``pr``, ``finding_id``, ``head_sha``, ``review_version`` and
  ``dispute_text_sha256``, where ``pr`` is an int (not bool) equal to the
  item's ``pr``, ``finding_id`` is ``F`` and one to four digits without a
  leading zero, ``head_sha`` equals the item's ``head_sha``,
  ``review_version`` is an int (not bool) from 1 to 9999, and
  ``dispute_text_sha256`` is 64 lower-case hex characters. The check that a
  matching dispute entry exists in the Task record needs the record and is not
  made here. Every other ``purpose`` shape or value is unknown.
- otherwise, a ``review_kind`` key decides: ``'formal'`` or ``'security'``;
  any other value is unknown (version is not read).
- otherwise the version decides: an int (not bool) below 91 is formal; 91 or
  above is unknown; a missing, bool or non-int version is unknown.

``classify_verdict_word(word, place)`` returns ``'PASS'``, ``'FAIL'``,
``'FIX'``, ``'BLOCKED'``, ``'RULING'``, ``'UPHELD'``, ``'WITHDRAWN'`` or
``'unknown'``, and nothing else. ``place`` is one of the ``PLACE_*`` names
below, one per row of the section 3 place table. A word is accepted only when
it is a ``str`` and exactly equals a word listed for that place: no case
folding, no stripping. The derived event outcomes ``REVIEW_PASS``,
``REVIEW_FAIL`` and ``REVIEW_BLOCKED`` give the categories ``'PASS'``,
``'FAIL'`` and ``'BLOCKED'``. The ruling words are accepted only where section
3 lists them: ``RULING`` at ``stored_ruling_result`` and ``UPHELD`` and
``WITHDRAWN`` at ``ruling_comment``; each returns its own word. Only the
``'PASS'`` category is eligible to pass, so a ruling word can never pass.
``classify_ruling_word(word, place)`` returns only the ruling words (``'unknown'``
for every verdict category), and ``is_listed_word(word, place)`` is True exactly
for the words section 3 lists for the place, ruling words included.

``classify_repair_packet_version(packet)`` returns the review version (an int
from 1 to 9999) that a review repair packet names, or ``'unknown'``. A packet
is not a claim item and carries no kind.

``classify_stored_verdict(item)`` returns the category of a claim item's stored
``review_result['verdict']``: at ``stored_formal_result`` for a ``formal`` or
``security`` item and at ``stored_ruling_result`` for a ``ruling`` item. An
item of unknown kind or a ``review_result`` that is not exactly a dict gives
``'unknown'``.

``classify_held_verdict(item, field, place)`` returns the category of the
verdict word a claim item holds in ``field`` (``review_result`` or
``comment_result``, ``HELD_RESULT_FIELDS``), read at the ``place`` the caller
names rather than the place the item's kind chooses. An item of unknown kind,
another field, a held value that is not a dict (a dict subclass is read, as
``classify_item_kind`` reads the item) and a word not listed for the place give
``'unknown'``.

``is_withheld_security_review(item)`` is True exactly for a security claim
that is ``COMPLETED``, whose stored ``review_result`` verdict is ``BLOCKED``
and whose stored ``review_text`` is the empty string (#3891). Every other
claim, including a formal claim, a non-COMPLETED security claim and a
``BLOCKED`` security claim with text, is not withheld. The stored claim carries
no other withheld marker.

``classify_version_space(item)`` returns ``'formal'`` for a version from 1 to
90 and ``'security'`` for 91 to 9999 (section 3), for the version
``classify_item_version`` returns, and ``'unknown'`` where it returns
``'unknown'``. It reads the version, not the kind: a ruling item has a version
space too.

``read_same_family_label(text, place)`` reads the same-family review label
(#3830, docs/design/single-ai-mode-3830.md section 4.1) at the one place the
note fixes for ``place``: ``LABEL_PLACE_PASS`` (line 5 of a PASS verdict),
``LABEL_PLACE_OTHER_VERDICT`` (line 4 of any other verdict) or
``LABEL_PLACE_RULING`` (the fourth non-empty line of a ruling). It returns
``{'author': family, 'reviewer': family}`` or ``None``. A missing, malformed,
repeated or misplaced label, a non-str text and an unknown place all give
``None``; it never raises. The label is never proof of family: callers work
the family out again from the Task. It is the only reader of the label.

Differences from ``review_result.review_kind`` as it was before it read this
module (the difference list; the test module test_review_classify_2680 asserts
both values side by side for each, with a frozen copy of the old function).
The old function returned ``None`` where this module returns
``'unknown'``; that is the same answer and is not listed. These inputs differ:

- DIFF-K1: a stored ruling claim (no ``review_kind``). The current function
  returns ``'formal'`` below version 91 and ``None`` from 91; this module
  returns ``'ruling'``.
- DIFF-K2: a ``purpose`` key with any other value or a broken ruling shape
  (including a ``pr`` outside 1..999999999 and a missing, bool, non-int or
  out-of-range ``version``), and no ``review_kind`` key. The current function
  ignores ``purpose`` and returns ``'formal'`` below version 91 (``None`` from
  91); this module returns ``'unknown'``.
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

# Review-fail counting (#2680): the repair policy counts FAILs from a derived
# ``heads`` map. These are its outcome words; only ``FAIL`` is counted.
FAIL_COUNT_NOT_COUNTED = 'not_counted'

PLACE_STORED_FORMAL_RESULT = 'stored_formal_result'
PLACE_STORED_RULING_RESULT = 'stored_ruling_result'
PLACE_COMMENT_RESULT = 'comment_result'
PLACE_MARKER_STATUS = 'marker_status'
PLACE_STATUS_LINE_VERSION_HEAD = 'status_line_version_head'
PLACE_STATUS_LINE_COMPLETION = 'status_line_completion'
PLACE_EVENT_OUTCOME = 'event_outcome'
PLACE_RULING_COMMENT = 'ruling_comment'

_FIRST_SECURITY_VERSION = 91
_MAX_PR = 999999999
_MAX_VERSION = 9999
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

# The derived outcomes the repair-fail-count reader reads (#2680). PASS and
# FAIL_NO_BLOCKING are recognised outcomes that are not a counted FAIL.
_FAIL_COUNT_OUTCOMES = {
    'PASS': FAIL_COUNT_NOT_COUNTED,
    'FAIL': WORD_FAIL,
    'FAIL_NO_BLOCKING': FAIL_COUNT_NOT_COUNTED,
}

PLACES = tuple(_PLACE_WORDS)
ITEM_KINDS = (KIND_FORMAL, KIND_SECURITY, KIND_RULING)
VERDICT_CATEGORIES = (WORD_PASS, WORD_FAIL, WORD_FIX, WORD_BLOCKED)
RULING_WORDS = (WORD_RULING, WORD_UPHELD, WORD_WITHDRAWN)

_KNOWN = frozenset(ITEM_KINDS) | frozenset(VERDICT_CATEGORIES) | frozenset(RULING_WORDS)

_DISPUTE_KEYS = frozenset(('pr', 'finding_id', 'head_sha', 'review_version',
                           'dispute_text_sha256'))
_HEX_DIGITS = frozenset('0123456789abcdef')
_DIGITS = frozenset('0123456789')


def _is_hex(value, length):
    return (type(value) is str and len(value) == length and
            all(char in _HEX_DIGITS for char in value))


def _is_finding_id(value):
    """F followed by one to four digits, the first not zero."""
    return (type(value) is str and 2 <= len(value) <= 5 and value[0] == 'F' and
            value[1] != '0' and all(char in _DIGITS for char in value[1:]))


def _is_int(value):
    return type(value) is int


def _is_stored_ruling(item):
    """True when a dict that has a purpose key holds the stored ruling shape."""
    reviewer = item.get('reviewer')
    dispute = item.get('dispute')
    if not (type(item['purpose']) is str and
            item['purpose'] == _RULING_PURPOSE and
            'review_kind' not in item and
            type(reviewer) is str and
            reviewer in _RULING_REVIEWERS and
            _is_int(item.get('pr')) and
            1 <= item['pr'] <= _MAX_PR and
            _is_int(item.get('version')) and
            1 <= item['version'] <= _MAX_VERSION and
            _is_hex(item.get('head_sha'), 40) and
            type(dispute) is dict):
        return False
    try:
        keys = frozenset(dispute)
    except TypeError:
        return False
    if keys != _DISPUTE_KEYS:
        return False
    review_version = dispute['review_version']
    return (_is_int(dispute['pr']) and dispute['pr'] == item['pr'] and
            _is_finding_id(dispute['finding_id']) and
            dispute['head_sha'] == item['head_sha'] and
            _is_int(review_version) and 1 <= review_version <= 9999 and
            _is_hex(dispute['dispute_text_sha256'], 64))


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


def classify_review_kind(item):
    """classify_item_kind, and 'formal' for a legacy REVIEWER event.

    An older REVIEWER event names no kind, no purpose and no version; section 3
    reads it as formal. The Task store refuses a claim of that shape, so no
    claim is read as formal by this rule.
    """
    if (isinstance(item, dict) and 'purpose' not in item and
            'review_kind' not in item and 'version' not in item):
        return KIND_FORMAL
    return classify_item_kind(item)


def recorded_version(item, default=None):
    """The ``version`` a claim, event or packet holds, unchanged, else default.

    An identity read: the caller carries the value or compares it with another
    recorded value. It answers no kind, range or eligibility question.
    """
    return item.get('version', default) if isinstance(item, dict) else default


def has_version(item):
    """True when a claim or event holds a ``version`` key."""
    return isinstance(item, dict) and 'version' in item


def has_purpose(item):
    """True when a claim holds a ``purpose`` key: it is never a formal verdict."""
    return isinstance(item, dict) and 'purpose' in item


def names_ruling(item):
    """True when a claim's ``purpose`` is exactly the ruling purpose.

    The word only. The Task store and the dispute readers that use it check the
    rest of the ruling shape themselves.
    """
    return isinstance(item, dict) and item.get('purpose') == _RULING_PURPOSE


def names_security(item):
    """True when a claim's ``review_kind`` is exactly 'security' (the word only)."""
    return isinstance(item, dict) and item.get('review_kind') == KIND_SECURITY


def recorded_kind(item):
    """The ``review_kind`` a REVIEWER event holds; a missing one is 'formal'."""
    return item.get('review_kind', KIND_FORMAL)


def classify_kind_word(word):
    """Return 'formal' or 'security' for exactly that word, else 'unknown'."""
    if type(word) is str and word in (KIND_FORMAL, KIND_SECURITY):
        return word
    return UNKNOWN


def valid_recorded_kind(item):
    """True when a claim or event holds no ``review_kind``, or a recognised one."""
    return 'review_kind' not in item or classify_kind_word(item['review_kind']) != UNKNOWN


def is_security_version(version):
    """True when an int version is in the security space (91 and above)."""
    return version >= _FIRST_SECURITY_VERSION


def version_fits_kind(version, kind):
    """True when version is in the space of kind: formal 1..90, security 91..9999."""
    if kind == KIND_FORMAL:
        return 1 <= version < _FIRST_SECURITY_VERSION
    if kind == KIND_SECURITY:
        return _FIRST_SECURITY_VERSION <= version <= _MAX_VERSION
    return False


def classify_item_version(item):
    """Return the int version (1..9999) for a claim item of a recognised kind, else 'unknown'."""
    if classify_item_kind(item) == UNKNOWN:
        return UNKNOWN
    version = item.get('version')
    if _is_int(version) and 1 <= version <= _MAX_VERSION:
        return version
    return UNKNOWN


def classify_repair_packet_version(packet):
    """Return the review version (1..9999) a review repair packet names, else 'unknown'.

    #2680 P1-4l: a review repair packet (``review_repair._failed_event``) is
    not a claim item and carries no kind; its ``version`` is the version of
    the failed review claim it was built from. A non-dict packet, a missing,
    bool or non-int ``version``, or one outside 1..9999 (a test-failure packet
    carries 0) gives 'unknown'. Readers that bind a packet to a claim compare
    this value with ``classify_item_version`` of the claim, and an 'unknown'
    on either side never matches.
    """
    if not isinstance(packet, dict):
        return UNKNOWN
    version = packet.get('version')
    if _is_int(version) and 1 <= version <= _MAX_VERSION:
        return version
    return UNKNOWN


def is_test_failure_repair_packet(packet):
    """True when a repair packet is a test-failure packet (version 0 and comment id 0).

    #2680: CI, completion-test and remote-test repair packets carry version 0
    and verdict_comment_id 0. A non-dict packet, a bool value (False == 0),
    or any other combination returns False.
    """
    if not isinstance(packet, dict):
        return False
    version = packet.get('version')
    comment_id = packet.get('verdict_comment_id')
    return (_is_int(version) and version == 0 and
            _is_int(comment_id) and comment_id == 0)


def classify_fail_count_outcome(value):
    """Return ``WORD_FAIL`` (counted), ``FAIL_COUNT_NOT_COUNTED`` or 'unknown'.

    #2680: the repair-fail-count reader (#2793 keeps it in
    ``repair_policy_lineage``) reads a derived ``heads`` map built from review
    repair claims. ``PASS`` and ``FAIL_NO_BLOCKING`` are known outcomes that
    are not a counted FAIL; ``FAIL`` is the one counted word. Any other value,
    including a non-str, is 'unknown'. A ``str`` subclass that equals a listed
    word is classified as that word, so it keeps the result the old
    tuple-membership check gave.
    """
    if not isinstance(value, str):
        return UNKNOWN
    return _FAIL_COUNT_OUTCOMES.get(value, UNKNOWN)


def _listed_category(word, place):
    """The section 3 category of an exactly listed word at a place, else 'unknown'."""
    if type(place) is not str or type(word) is not str:
        return UNKNOWN
    words = _PLACE_WORDS.get(place)
    if words is None:
        return UNKNOWN
    return words.get(word, UNKNOWN)


def classify_verdict_word(word, place):
    """Return the section 3 category of word at place, or 'unknown'.

    The result is 'PASS', 'FAIL', 'FIX', 'BLOCKED', 'RULING', 'UPHELD',
    'WITHDRAWN' or 'unknown'. Only an exact str (not a subclass) that equals a
    word listed for a known place is accepted. Case variants, surrounding
    whitespace, non-str values, a word not listed for that place (RULING outside
    stored_ruling_result, UPHELD and WITHDRAWN outside ruling_comment), and an
    unknown or non-str place all give 'unknown'.
    """
    return _listed_category(word, place)


def classify_result_word(result, place):
    """Return the category of the ``verdict`` word a result dict holds, read at place."""
    if not isinstance(result, dict):
        return UNKNOWN
    return _listed_category(result.get('verdict'), place)


def formal_result_word(result):
    """The category of a stored formal or security result's verdict word."""
    return classify_result_word(result, PLACE_STORED_FORMAL_RESULT)


def ruling_result_word(result):
    """The category of a stored ruling result's verdict word."""
    return classify_result_word(result, PLACE_STORED_RULING_RESULT)


def classify_event_outcome(outcome):
    """The category of a derived REVIEWER event outcome (``REVIEW_PASS`` and so on)."""
    return _listed_category(outcome, PLACE_EVENT_OUTCOME)


def classify_ruling_word(word, place):
    """Return 'RULING', 'UPHELD', 'WITHDRAWN' or 'unknown' for word at place.

    Same exact-match rule as classify_verdict_word, narrowed to the ruling
    words. A ruling word is never the PASS category, so it is never eligible
    to pass.
    """
    category = _listed_category(word, place)
    return category if category in RULING_WORDS else UNKNOWN


def classify_stored_verdict(item):
    """Return the category of a claim item's stored ``review_result`` verdict word.

    The item's kind (``classify_item_kind``) chooses the section 3 place:
    ``formal`` and ``security`` read at ``stored_formal_result``, ``ruling`` at
    ``stored_ruling_result``. An item of unknown kind, a ``review_result`` that
    is missing or not exactly a dict, and a word not listed for that place give
    'unknown'. The word follows the exact-match rule of classify_verdict_word.
    """
    kind = classify_item_kind(item)
    if kind == UNKNOWN:
        return UNKNOWN
    result = item.get('review_result')
    if type(result) is not dict:
        return UNKNOWN
    place = (PLACE_STORED_RULING_RESULT if kind == KIND_RULING
             else PLACE_STORED_FORMAL_RESULT)
    return _listed_category(result.get('verdict'), place)


def is_withheld_security_review(item):
    """True only for a COMPLETED security claim whose verdict is a withheld BLOCKED.

    #3891: a security review whose text was withheld (#981) is stored as a
    COMPLETED security claim whose ``review_result`` verdict is ``BLOCKED`` and
    whose ``review_text`` is the empty string. The stored claim carries no other
    withheld marker. A formal claim, a non-COMPLETED security claim, a security
    claim whose verdict is not ``BLOCKED`` and a ``BLOCKED`` security claim with
    text are not withheld. The verdict is read through the shared classifier.
    """
    if classify_item_kind(item) != KIND_SECURITY:
        return False
    if item.get('state') != 'COMPLETED':
        return False
    if classify_stored_verdict(item) != WORD_BLOCKED:
        return False
    result = item.get('review_result')
    return type(result) is dict and result.get('review_text') == ''


HELD_RESULT_FIELDS = ('review_result', 'comment_result')


def classify_held_verdict(item, field, place):
    """Return the category of the verdict word held in ``item[field]``, read at place.

    ``field`` is one of ``HELD_RESULT_FIELDS``. The caller names the section 3
    place (``classify_stored_verdict`` instead chooses it from the item's
    kind). An item of unknown kind, another field, a held value that is
    missing or not a dict (a dict subclass is read), and a word not listed for
    place give 'unknown'. The word follows the exact-match rule of
    classify_verdict_word.
    """
    if classify_item_kind(item) == UNKNOWN:
        return UNKNOWN
    if type(field) is not str or field not in HELD_RESULT_FIELDS:
        return UNKNOWN
    held = item.get(field)
    if not isinstance(held, dict):
        return UNKNOWN
    return _listed_category(held.get('verdict'), place)


def classify_version_space(item):
    """Return 'formal' (versions 1..90), 'security' (91..9999) or 'unknown'.

    The version is the one classify_item_version returns, so an item of
    unknown kind or with a version it does not return gives 'unknown'. The
    space is not the item's kind: a ruling item has a version space, and a
    ``review_kind`` 'formal' item may sit in the security space.
    """
    version = classify_item_version(item)
    if version == UNKNOWN:
        return UNKNOWN
    return KIND_FORMAL if version < _FIRST_SECURITY_VERSION else KIND_SECURITY


def is_listed_word(word, place):
    """True exactly when section 3 lists word for place (ruling words included)."""
    return _listed_category(word, place) != UNKNOWN


# #3830 T1: the same-family review label (design note section 4.1). One line:
#   LLMTOOL-SAME-FAMILY-REVIEW v1 author=<family> reviewer=<family>
# A verdict carries it as the first line after the whole header: line 5 of a
# PASS (marker, Verdict line, ACCEPT line, binding line, label) and line 4 of
# any other verdict (marker, Verdict line, binding line, label). A ruling
# carries it as its fourth non-empty line.
SAME_FAMILY_LABEL_PREFIX = 'LLMTOOL-SAME-FAMILY-REVIEW'
_SAME_FAMILY_LABEL_VERSION = 'v1'
LABEL_PLACE_PASS = 'pass_verdict'
LABEL_PLACE_OTHER_VERDICT = 'other_verdict'
LABEL_PLACE_RULING = 'ruling'
LABEL_PLACES = (LABEL_PLACE_PASS, LABEL_PLACE_OTHER_VERDICT, LABEL_PLACE_RULING)
# Zero-based index of the label line in the lines each place counts.
_LABEL_LINE_INDEX = {LABEL_PLACE_PASS: 4, LABEL_PLACE_OTHER_VERDICT: 3,
                     LABEL_PLACE_RULING: 3}
_FAMILY_FIRST = frozenset('abcdefghijklmnopqrstuvwxyz')
_FAMILY_CHARS = _FAMILY_FIRST | _DIGITS | frozenset('-')
_FAMILY_MAX_CHARS = 32


def _is_family_token(value):
    """A lower-case family name: a letter, then letters, digits or '-'."""
    return (1 <= len(value) <= _FAMILY_MAX_CHARS and value[0] in _FAMILY_FIRST and
            all(char in _FAMILY_CHARS for char in value))


def _label_fields(line):
    """Return ``(author, reviewer)`` of an exact label line, else None."""
    parts = line.split(' ')
    if (len(parts) != 4 or parts[0] != SAME_FAMILY_LABEL_PREFIX or
            parts[1] != _SAME_FAMILY_LABEL_VERSION or
            not parts[2].startswith('author=') or
            not parts[3].startswith('reviewer=')):
        return None
    author = parts[2][len('author='):]
    reviewer = parts[3][len('reviewer='):]
    if not (_is_family_token(author) and _is_family_token(reviewer)):
        return None
    return author, reviewer


def read_same_family_label(text, place):
    """Return ``{'author': family, 'reviewer': family}`` of the label, or None.

    ``place`` is one of ``LABEL_PLACES``. The verdict places count every line
    of the text (split on LF); the ruling place counts non-empty lines only.
    CRLF pairs are read as LF. The label is read only when exactly one line of
    the text starts with the label prefix, that line stands at the place's
    line, and it has the exact form. Anything else, including a non-str text or
    an unknown place, is no label (None). Never raises. The label states what
    the Reviewer wrote; it is never proof of family.
    """
    if type(text) is not str or type(place) is not str or place not in _LABEL_LINE_INDEX:
        return None
    lines = text.replace('\r\n', '\n').split('\n')
    if place == LABEL_PLACE_RULING:
        lines = [line for line in lines if line.strip()]
    if sum(line.lstrip().startswith(SAME_FAMILY_LABEL_PREFIX) for line in lines) != 1:
        return None
    index = _LABEL_LINE_INDEX[place]
    if len(lines) <= index:
        return None
    fields = _label_fields(lines[index])
    if fields is None:
        return None
    return {'author': fields[0], 'reviewer': fields[1]}


def is_known(value):
    """True only for a recognised kind or verdict category; 'unknown' is never known."""
    return type(value) is str and value in _KNOWN


def eligible_to_count(value):
    """Whether a classifier result may be counted. 'unknown' is never eligible."""
    return is_known(value)


def eligible_to_pass(value):
    """Whether a classifier result may pass. Only the PASS category; 'unknown' never."""
    return type(value) is str and value == WORD_PASS
