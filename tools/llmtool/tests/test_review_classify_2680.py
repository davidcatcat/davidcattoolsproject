"""Table-driven tests for the #2680 P1 package 2 classifiers.

Section numbers refer to docs/design/review-reader-inventory-2680.md. The
tables are written out in this file on purpose: they do not read the vocabulary
from the module under test.

No test here holds a credential-shaped string; the words are review verdict
words and claim shapes only.
"""

import ast
import copy
from pathlib import Path
import re
import unittest

from llmtool import review_classify, review_result
from llmtool.review_classify import (
    UNKNOWN, classify_item_kind, classify_item_version, classify_verdict_word)


MODULE_PATH = Path(review_classify.__file__)

# One tag per row of section 7 (readers that are not fail-closed).
S7_READERS = frozenset((
    'task_advance_head_review_claim_group',
    'review_result_review_kind',
    'task_advance_record_completed_codex_result',
    'task_advance_claims',
    'task_advance_merged_review_target',
    'formal_reviewed_heads_and_higher_formal_claim',
    'dispute_fail_verdict_group',
    'claude_review_claim_matches_and_post_caller_verdict',
    'review_repair_failed_event_and_no_code_finding',
    'review_dispatch_match_posted',
    'review_dispatch_replays_bound_verdict',
    'review_dispatch_review_return',
    'display_and_monitor_readers',
))
G_HEAD = 'task_advance_head_review_claim_group'
G_KIND = 'review_result_review_kind'
G_RECORD = 'task_advance_record_completed_codex_result'
G_CLAIMS = 'task_advance_claims'
G_MERGED = 'task_advance_merged_review_target'
G_HEADS = 'formal_reviewed_heads_and_higher_formal_claim'
G_DISPUTE = 'dispute_fail_verdict_group'
G_CLAUDE = 'claude_review_claim_matches_and_post_caller_verdict'
G_REPAIR = 'review_repair_failed_event_and_no_code_finding'
G_POSTED = 'review_dispatch_match_posted'
G_REPLAYS = 'review_dispatch_replays_bound_verdict'
G_RETURN = 'review_dispatch_review_return'
G_DISPLAY = 'display_and_monitor_readers'

DIFF_IDS = frozenset(('DIFF-K1', 'DIFF-K2', 'DIFF-K3', 'DIFF-K4', 'DIFF-K5'))


class _FormalStr(str):
    pass


class _FrozenDict(dict):
    """A dict that fails the test if the classifier changes it."""

    def _no(self, *args, **kwargs):
        raise AssertionError('the classifier changed its input')

    __setitem__ = __delitem__ = pop = popitem = update = setdefault = clear = _no


_DROP = object()

# Built at run time: synthetic claim shapes, not real hashes.
HEAD = 'ab' * 20
TEXT_HASH = '0123456789abcdef' * 4


def _dispute(**changes):
    dispute = {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD, 'review_version': 1,
               'dispute_text_sha256': TEXT_HASH}
    for key, value in changes.items():
        if value is _DROP:
            dispute.pop(key, None)
        else:
            dispute[key] = value
    return dispute


def _ruling(**changes):
    item = {'purpose': 'dispute_ruling', 'dispute': _dispute(), 'pr': 7,
            'head_sha': HEAD, 'reviewer': 'claude-reviewer', 'version': 1}
    for key, value in changes.items():
        if value is _DROP:
            item.pop(key, None)
        else:
            item[key] = value
    return item


def _kind_rows():
    """(case, readers, item, new, old, diff id). old is review_result.review_kind."""
    rows = []

    def add(case, item, new, old, readers=(), diff=None):
        rows.append((case, frozenset(readers), item, new, old, diff))

    # Section 3: formal.
    add('formal key, version 1', {'version': 1, 'review_kind': 'formal'}, 'formal', 'formal')
    add('formal key, version 95', {'version': 95, 'review_kind': 'formal'}, 'formal', 'formal')
    add('formal key, no version', {'review_kind': 'formal'}, 'formal', 'formal')
    add('formal key, bad version', {'version': 'x', 'review_kind': 'formal'}, 'formal', 'formal')
    for version in (-1, 0, 1, 90):
        add('unkinded int version %d' % version, {'version': version}, 'formal', 'formal')
    # Section 3: security.
    for version in (1, 91, 9999):
        add('security key, version %d' % version,
            {'version': version, 'review_kind': 'security'}, 'security', 'security',
            (G_HEAD, G_DISPUTE, G_REPAIR, G_DISPLAY, G_MERGED, G_REPLAYS))
    add('security key, no version', {'review_kind': 'security'}, 'security', 'security')
    # Section 3: ruling (DIFF-K1).
    add('stored ruling, version 1', _ruling(), 'ruling', 'formal',
        (G_RECORD, G_KIND, G_CLAIMS), 'DIFF-K1')
    add('stored ruling, version 95', _ruling(version=95), 'ruling', 'unknown',
        (G_RECORD, G_KIND), 'DIFF-K1')
    add('stored ruling, codex reviewer', _ruling(reviewer='codex-reviewer'), 'ruling',
        'formal', (G_RECORD,), 'DIFF-K1')
    add('stored ruling, version 9999', _ruling(version=9999), 'ruling',
        'unknown', (G_KIND,), 'DIFF-K1')
    add('stored ruling, pr 1', _ruling(pr=1, dispute=_dispute(pr=1)), 'ruling', 'formal',
        (G_KIND,), 'DIFF-K1')
    add('stored ruling, pr 999999999', _ruling(pr=999999999, dispute=_dispute(pr=999999999)),
        'ruling', 'formal', (G_KIND,), 'DIFF-K1')
    # Section 3: unknown. Unkinded at version 91 or above.
    for version in (91, 92, 9999, 10 ** 6):
        add('unkinded version %d' % version, {'version': version}, 'unknown', 'unknown',
            (G_HEAD, G_HEADS, G_DISPLAY))
    # A review_kind other than formal or security (kind X).
    for value in ('other', 'Formal', 'FORMAL', 'Security', ' formal', 'formal ', 'formal\n',
                  '', 'ruling', 'unknown', 'dispute_ruling', None, 1, 0, True, False,
                  ['formal'], ('security',), {'formal': 1}, b'formal'):
        add('review_kind %r, version 1' % (value,), {'version': 1, 'review_kind': value},
            'unknown', 'unknown',
            (G_HEAD, G_MERGED, G_HEADS, G_DISPUTE, G_CLAUDE, G_REPAIR, G_REPLAYS, G_DISPLAY))
    add('review_kind other, version 95', {'version': 95, 'review_kind': 'other'},
        'unknown', 'unknown', (G_HEAD, G_HEADS))
    # A str subclass equal to a kind (DIFF-K5).
    add('formal str subclass', {'version': 1, 'review_kind': _FormalStr('formal')},
        'unknown', 'formal', (), 'DIFF-K5')
    add('security str subclass', {'version': 91, 'review_kind': _FormalStr('security')},
        'unknown', 'security', (), 'DIFF-K5')
    # Another purpose value, no review_kind (DIFF-K2); version 91 and above are
    # unknown in both.
    for value in ('future_purpose', 'Dispute_Ruling', 'DISPUTE_RULING', ' dispute_ruling',
                  'dispute_ruling ', 'dispute-ruling', '', None, 1, True, False,
                  ['dispute_ruling'], {'purpose': 'dispute_ruling'}):
        add('purpose %r, version 1' % (value,), {'version': 1, 'purpose': value},
            'unknown', 'formal', (G_KIND, G_POSTED, G_HEAD, G_DISPLAY), 'DIFF-K2')
    add('purpose other, version 95', {'version': 95, 'purpose': 'future_purpose'},
        'unknown', 'unknown', (G_POSTED,))
    add('purpose other, no version', {'purpose': 'future_purpose'}, 'unknown', 'formal',
        (G_POSTED,), 'DIFF-K2')
    # A broken stored ruling shape (DIFF-K2).
    add('ruling without dispute', _ruling(dispute=_DROP), 'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    for value in (None, [], 'x', 1, ('pr',)):
        add('ruling, dispute %r' % (value,), _ruling(dispute=value), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    add('ruling, empty dispute', _ruling(dispute={}), 'unknown', 'formal',
        (G_KIND, G_RECORD), 'DIFF-K2')
    add('ruling, old incomplete dispute', _ruling(dispute={'pr': 7}), 'unknown', 'formal',
        (G_KIND,), 'DIFF-K2')
    for key in ('pr', 'finding_id', 'head_sha', 'review_version', 'dispute_text_sha256'):
        add('ruling, dispute without %s' % key, _ruling(dispute=_dispute(**{key: _DROP})),
            'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    add('ruling, dispute with extra key', _ruling(dispute=_dispute(extra=1)), 'unknown',
        'formal', (G_KIND,), 'DIFF-K2')
    for value in (8, True, '7', None, 7.0):
        add('ruling, dispute pr %r' % (value,), _ruling(dispute=_dispute(pr=value)),
            'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    for value in (True, '7', None, 7.0, _DROP):
        add('ruling, item pr %r' % (value,), _ruling(pr=value), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    for value in ('', 'f1', 'F0', 'F01', 'F12345', 'F', 'F1 ', ' F1', 'F1a', 'G1', 1, None):
        add('ruling, finding_id %r' % (value,), _ruling(dispute=_dispute(finding_id=value)),
            'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    for value in ('cd' * 20, HEAD[:39], HEAD + 'a', HEAD.upper(), '', None, 1):
        add('ruling, dispute head_sha %r' % (value,),
            _ruling(dispute=_dispute(head_sha=value)), 'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    for value in (HEAD[:39], HEAD.upper(), 'xy' * 20, '', None, 1, _DROP):
        add('ruling, item head_sha %r' % (value,), _ruling(head_sha=value), 'unknown',
            'formal', (G_KIND,), 'DIFF-K2')
    for value in (0, 10000, -1, True, '1', None, 1.0):
        add('ruling, review_version %r' % (value,),
            _ruling(dispute=_dispute(review_version=value)), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    for value in (TEXT_HASH[:63], TEXT_HASH + '0', TEXT_HASH.upper(), 'g' * 64, '', None, 1):
        add('ruling, dispute_text_sha256 %r' % (value,),
            _ruling(dispute=_dispute(dispute_text_sha256=value)), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    add('ruling, review_version 9999 is accepted', _ruling(
        dispute=_dispute(review_version=9999)), 'ruling', 'formal', (G_KIND,), 'DIFF-K1')
    # A ruling-shaped item the Task store validation rejects: pr outside
    # 1..999999999 (the dispute pr is kept equal so only the range fails).
    for value in (0, -1, 1000000000, 10 ** 12):
        add('ruling, pr %r outside the store range' % (value,),
            _ruling(pr=value, dispute=_dispute(pr=value)), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    # Version missing, bool, non-int or outside 1..9999.
    for value in (_DROP, None, True, False, '1', 1.0, [], b'1'):
        add('ruling, version %r' % (value,), _ruling(version=value), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    for value in (0, -1):
        add('ruling, version %r below the store range' % (value,), _ruling(version=value),
            'unknown', 'formal', (G_KIND,), 'DIFF-K2')
    for value in (10000, 10 ** 6):
        add('ruling, version %r above the store range' % (value,), _ruling(version=value),
            'unknown', 'unknown', (G_KIND,))
    add('ruling without reviewer', _ruling(reviewer=_DROP), 'unknown', 'formal',
        (G_KIND,), 'DIFF-K2')
    for value in ('other-reviewer', 'Claude-Reviewer', 'claude-reviewer ', '', None, 1,
                  ['claude-reviewer']):
        add('ruling, reviewer %r' % (value,), _ruling(reviewer=value), 'unknown', 'formal',
            (G_KIND,), 'DIFF-K2')
    # A purpose key together with a review_kind key (DIFF-K3).
    add('ruling shape with formal key', _ruling(review_kind='formal'), 'unknown', 'formal',
        (G_KIND, G_POSTED), 'DIFF-K3')
    add('ruling shape with security key', _ruling(review_kind='security'), 'unknown',
        'security', (G_KIND,), 'DIFF-K3')
    add('ruling shape with other key', _ruling(review_kind='other'), 'unknown', 'unknown')
    add('other purpose with formal key', {'purpose': 'future_purpose', 'review_kind': 'formal',
                                          'version': 1}, 'unknown', 'formal', (G_POSTED,),
        'DIFF-K3')
    # No review_kind and a version that is missing, bool or not an int (DIFF-K4).
    add('empty dict', {}, 'unknown', 'formal', (G_KIND,), 'DIFF-K4')
    add('version missing, other keys', {'pr': 1, 'state': 'COMPLETED'}, 'unknown', 'formal',
        (G_KIND,), 'DIFF-K4')
    for value in (None, True, False, '1', '91', 1.0, 90.5, [], {}, (1,), b'1'):
        add('unkinded version %r' % (value,), {'version': value}, 'unknown', 'formal',
            (G_KIND,), 'DIFF-K4')
    # Not a dict.
    for value in (None, [], (), '', 'formal', 'security', 'ruling', 7, 1.5, True, b'{}',
                  [{'version': 1}], ({'version': 1},), frozenset(('version',))):
        add('non-dict %r' % (value,), value, 'unknown', 'unknown', (G_CLAIMS,))
    return rows


KIND_ROWS = _kind_rows()


# Section 3 place table, written out independently of the module.
EXPECTED_WORDS = {
    'stored_formal_result': {'PASS': 'PASS', 'FIX': 'FIX', 'FAIL': 'FAIL',
                             'BLOCKED': 'BLOCKED'},
    'stored_ruling_result': {'RULING': 'RULING', 'BLOCKED': 'BLOCKED'},
    'comment_result': {'FAIL': 'FAIL', 'FIX': 'FIX'},
    'marker_status': {'PASS': 'PASS', 'FIX': 'FIX', 'FAIL': 'FAIL'},
    'status_line_version_head': {'PASS': 'PASS', 'FIX': 'FIX', 'FAIL': 'FAIL',
                                 'BLOCKED': 'BLOCKED'},
    'status_line_completion': {'PASS': 'PASS', 'FIX': 'FIX', 'FAIL': 'FAIL'},
    'event_outcome': {'REVIEW_PASS': 'PASS', 'REVIEW_FAIL': 'FAIL',
                      'REVIEW_BLOCKED': 'BLOCKED'},
    'ruling_comment': {'UPHELD': 'UPHELD', 'WITHDRAWN': 'WITHDRAWN'},
}

VERDICT_SET = frozenset(('PASS', 'FAIL', 'FIX', 'BLOCKED'))
RULING_SET = frozenset(('RULING', 'UPHELD', 'WITHDRAWN'))

_BASE_WORDS = ('PASS', 'FIX', 'FAIL', 'BLOCKED', 'RULING', 'UPHELD', 'WITHDRAWN',
               'REVIEW_PASS', 'REVIEW_FAIL', 'REVIEW_BLOCKED')
_OTHER_WORDS = ('REVIEW_FIX', 'APPROVE', 'CHANGES_REQUIRED', 'SUCCESS', 'FAILED', 'OK',
                'MAYBE', 'UNKNOWN', 'unknown', 'formal', 'ruling', '', ' ', 'PASS FAIL',
                'PASS|FAIL', 'REVIEW PASS', 'REVIEW-PASS', 'PASSED', 'PAS', 'FAIL_NO_BLOCKING')


def _word_universe():
    words = []
    for base in _BASE_WORDS:
        words.extend((base, base.lower(), base.capitalize(), base.swapcase(),
                      ' ' + base, base + ' ', base + '\n', '\t' + base, base + '\r\n',
                      ' ' + base, base + '​', base + '\x00'))
    words.extend(_OTHER_WORDS)
    return words


NON_STR_VALUES = (None, True, False, 0, 1, 1.5, b'PASS', bytearray(b'PASS'), ['PASS'],
                  ('PASS',), {'PASS'}, {'PASS': 'PASS'}, frozenset(('PASS',)), object())


def _word_rows():
    """(case, readers, word, place, expected): the section 7 word cases."""
    rows = []

    def add(case, readers, word, place, expected=UNKNOWN):
        rows.append((case, frozenset(readers), word, place, expected))

    for word in ('MAYBE', '', 'pass', ' PASS', 'PASS ', 'REVIEW_PASS', None, 3):
        add('review_return passes %r through' % (word,), (G_RETURN,), word,
            'stored_formal_result')
    for word in ('MAYBE', 'RULING', 'UPHELD', 'WITHDRAWN', 'REVIEW_PASS', None, ['PASS']):
        add('replays_bound_verdict takes any word: %r' % (word,), (G_REPLAYS,), word,
            'stored_formal_result')
    for word in ('UPHELD', 'WITHDRAWN', 'RULING'):
        add('match_posted verdict path: ruling word %s' % word, (G_POSTED,), word,
            'status_line_version_head')
    for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED', 'RULING'):
        add('match_posted ruling path: verdict word %s' % word, (G_POSTED,), word,
            'ruling_comment')
    for word in ('BLOCKED', 'PASS', 'RULING', 'pass'):
        add('dispute and diagnosis words: %s is not a disputable FAIL' % word,
            (G_DISPUTE, G_REPAIR), word, 'comment_result')
    for word in ('BLOCKED', 'RULING'):
        add('marker status: no %s' % word, (G_CLAUDE,), word, 'marker_status')
        add('completion status line: no %s' % word, (G_CLAUDE,), word,
            'status_line_completion')
    for word in ('PASS', 'FAIL', 'BLOCKED', 'FIX'):
        add('bare %s is not an event outcome' % word, (G_REPAIR, G_DISPLAY, G_HEAD), word,
            'event_outcome')
    for word in (None, 3, ['PASS'], b'PASS'):
        add('claims with a malformed word %r' % (word,), (G_CLAIMS, G_RECORD, G_MERGED),
            word, 'stored_formal_result')
    for word in ('PASS', 'FIX', 'FAIL', 'REVIEW_PASS'):
        add('ruling result has no formal word %s' % word, (G_RECORD,), word,
            'stored_ruling_result')
    for word in ('REVIEW_FIX', 'REVIEW_PASS '):
        add('derived outcome %r' % word, (G_HEAD,), word, 'event_outcome')
    for word in ('FIX', 'PASS', 'BLOCKED'):
        add('a missing kind must not widen %s' % word, (G_HEADS, G_KIND), word,
            'ruling_comment')
    # The accepted words next to the rows above.
    add('accepted: stored formal PASS', (), 'PASS', 'stored_formal_result', 'PASS')
    add('accepted: derived outcome', (), 'REVIEW_BLOCKED', 'event_outcome', 'BLOCKED')
    add('accepted: stored ruling BLOCKED', (), 'BLOCKED', 'stored_ruling_result', 'BLOCKED')
    # The ruling words are accepted at the places section 3 lists them for.
    add('accepted: stored ruling RULING', (), 'RULING', 'stored_ruling_result', 'RULING')
    add('accepted: ruling comment UPHELD', (), 'UPHELD', 'ruling_comment', 'UPHELD')
    add('accepted: ruling comment WITHDRAWN', (), 'WITHDRAWN', 'ruling_comment', 'WITHDRAWN')
    # ... and nowhere else.
    for word in ('RULING', 'UPHELD', 'WITHDRAWN'):
        for place in EXPECTED_WORDS:
            if EXPECTED_WORDS[place].get(word) is None:
                add('ruling word %s is unknown at %s' % (word, place), (), word, place)
    return rows


WORD_ROWS = _word_rows()


class ItemKindTableTest(unittest.TestCase):
    def test_every_row_new_and_current_side_by_side(self):
        self.assertGreater(len(KIND_ROWS), 80)
        for case, _readers, item, new, old, diff in KIND_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                got = classify_item_kind(item)
                self.assertEqual(got, new)
                self.assertEqual(copy.deepcopy(item), before)
                current = review_result.review_kind(item)
                current = UNKNOWN if current is None else current
                self.assertEqual(current, old)
                if diff is None:
                    self.assertEqual(got, current)
                else:
                    self.assertNotEqual(got, current)

    def test_module_docstring_names_the_difference_list(self):
        doc = review_classify.__doc__
        self.assertIn('Differences from ``review_result.review_kind``', doc)
        used = {diff for *_rest, diff in KIND_ROWS if diff is not None}
        self.assertEqual(used, DIFF_IDS)
        self.assertEqual(set(re.findall(r'DIFF-K[0-9]+', doc)), DIFF_IDS)

    def test_every_section_3_kind_and_every_difference_is_covered(self):
        results = {new for _c, _r, _i, new, _o, _d in KIND_ROWS}
        self.assertEqual(results, {'formal', 'security', 'ruling', 'unknown'})
        for case in ('formal key, version 1', 'unkinded int version 90',
                     'security key, version 91', 'stored ruling, version 1',
                     'unkinded version 91', 'non-dict None'):
            self.assertIn(case, {row[0] for row in KIND_ROWS})

    def test_every_section_7_reader_has_an_unrecognised_input_case(self):
        covered = set()
        for _case, readers, *_rest in KIND_ROWS:
            covered |= readers
        for _case, readers, *_rest in WORD_ROWS:
            covered |= readers
        self.assertEqual(covered, S7_READERS)

    def test_fail_closed_rules_from_the_task(self):
        # A dict with a purpose key is ruling only for dispute_ruling with the
        # stored shape; every other purpose value is unknown.
        self.assertEqual(classify_item_kind(_ruling()), 'ruling')
        self.assertEqual(classify_item_kind(_ruling(purpose='x')), UNKNOWN)
        # A review_kind other than formal or security is unknown.
        self.assertEqual(classify_item_kind({'version': 1, 'review_kind': 'x'}), UNKNOWN)
        # An unkinded item at version 91 or above is unknown.
        self.assertEqual(classify_item_kind({'version': 91}), UNKNOWN)
        self.assertEqual(classify_item_kind({'version': 90}), 'formal')
        # A missing, bool or non-int version with no review_kind is unknown.
        for version in (_DROP, True, '1', 1.0, None):
            item = {} if version is _DROP else {'version': version}
            self.assertEqual(classify_item_kind(item), UNKNOWN)
        # A non-dict is unknown.
        self.assertEqual(classify_item_kind([_ruling()]), UNKNOWN)

    def test_a_dict_subclass_is_read_without_change(self):
        for case, _readers, item, new, _old, _diff in KIND_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(classify_item_kind(_FrozenDict(item)), new)


def _version_rows():
    """(case, item, expected): each recognised kind and each broken shape."""
    rows = []

    def add(case, item, expected):
        rows.append((case, item, expected))

    # Recognised kinds with valid stored versions (1..9999).
    for version in (1, 90, 91, 95, 9999):
        add('formal key, version %d' % version,
            {'version': version, 'review_kind': 'formal'}, version)
        add('security key, version %d' % version,
            {'version': version, 'review_kind': 'security'}, version)
        add('ruling, version %d' % version, _ruling(version=version), version)
    for version in (1, 2, 90):
        add('unkinded formal, version %d' % version, {'version': version}, version)

    # Unrecognised kinds: version is always unknown, even when version is 1..9999.
    for version in (91, 92, 9999, 10 ** 6):
        add('unkinded version %d' % version, {'version': version}, UNKNOWN)
    for value in ('other', 'Formal', 'Security', '', None, True, 1,
                  _FormalStr('formal'), _FormalStr('security')):
        add('invalid review_kind %r with version 1' % (value,),
            {'version': 1, 'review_kind': value}, UNKNOWN)
    for value in ('other', 'DISPUTE_RULING', '', None, True, 1):
        add('invalid purpose %r with version 1' % (value,),
            {'version': 1, 'purpose': value}, UNKNOWN)
    add('ruling without dispute, version 1', _ruling(dispute=_DROP, version=1), UNKNOWN)
    add('ruling with extra dispute key, version 1',
        _ruling(dispute=_dispute(extra=1), version=1), UNKNOWN)
    add('ruling with review_kind formal, version 1',
        _ruling(review_kind='formal', version=1), UNKNOWN)
    add('ruling with review_kind security, version 91',
        _ruling(review_kind='security', version=91), UNKNOWN)
    add('ruling with pr 0, version 1',
        _ruling(pr=0, dispute=_dispute(pr=0), version=1), UNKNOWN)
    add('ruling with unknown reviewer, version 1',
        _ruling(reviewer='other-reviewer', version=1), UNKNOWN)

    # Recognised kind with missing, bool, non-int or out-of-range version.
    for kind in ('formal', 'security'):
        add('%s key, no version' % kind, {'review_kind': kind}, UNKNOWN)
        for value in (None, True, False, '1', 1.0, [], {}, (1,), b'1', 0, -1, 10000, 10 ** 6):
            add('%s key, broken version %r' % (kind, value),
                {'review_kind': kind, 'version': value}, UNKNOWN)
    for value in (None, True, False, '1', 1.0, [], {}, (1,), b'1', 0, -1):
        add('unkinded, broken version %r' % (value,), {'version': value}, UNKNOWN)
    add('empty dict', {}, UNKNOWN)
    for value in (_DROP, None, True, False, '1', 1.0, 0, -1, 10000, 10 ** 6):
        add('ruling, broken version %r' % (value,), _ruling(version=value), UNKNOWN)

    # Non-dict items.
    for value in (None, [], (), '', '1', 1, True, [{'version': 1}]):
        add('non-dict %r' % (value,), value, UNKNOWN)
    return rows


VERSION_ROWS = _version_rows()


class ItemVersionTableTest(unittest.TestCase):
    def test_every_kind_and_broken_shape(self):
        for case, item, expected in VERSION_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                got = classify_item_version(item)
                self.assertEqual(got, expected)
                self.assertEqual(copy.deepcopy(item), before)
                if expected != UNKNOWN:
                    self.assertNotEqual(classify_item_kind(item), UNKNOWN)
                if classify_item_kind(item) == UNKNOWN:
                    self.assertEqual(got, UNKNOWN)

    def test_every_recognised_kind_and_unknown_are_covered(self):
        kinds = {classify_item_kind(item) for _c, item, expected in VERSION_ROWS
                 if expected != UNKNOWN}
        self.assertEqual(kinds, {'formal', 'security', 'ruling'})
        self.assertIn(UNKNOWN, {expected for _c, _i, expected in VERSION_ROWS})

    def test_a_dict_subclass_is_read_without_change(self):
        for case, item, expected in VERSION_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(classify_item_version(_FrozenDict(item)), expected)


def _packet_version_rows():
    """(case, packet, expected) for classify_repair_packet_version (#2680 P1-4l)."""
    rows = []

    def packet(**changes):
        value = {'task': 'b' * 32, 'pr': 7, 'executor_task': 'd6', 'failed_head': HEAD,
                 'version': 1, 'verdict_comment_id': 5, 'findings_count': 0,
                 'reviewer_text_excerpt_untrusted_data': 'x'}
        for key, change in changes.items():
            if change is _DROP:
                value.pop(key, None)
            else:
                value[key] = change
        return value

    for version in (1, 2, 90, 91, 95, 9999):
        rows.append(('packet version %d' % version, packet(version=version), version))
    # A packet carries no kind: review_kind or purpose keys do not change the version.
    rows.append(('packet with security key, version 95',
                 packet(version=95, review_kind='security'), 95))
    for value in (_DROP, None, True, False, '1', 1.0, [], {}, (1,), b'1', 0, -1, 10000,
                  10 ** 6):
        rows.append(('packet, broken version %r' % (value,), packet(version=value), UNKNOWN))
    for value in (None, [], (), '', '1', 1, True, [{'version': 1}]):
        rows.append(('non-dict packet %r' % (value,), value, UNKNOWN))
    return rows


PACKET_VERSION_ROWS = _packet_version_rows()


class RepairPacketVersionTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, packet, expected in PACKET_VERSION_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(packet)
                got = review_classify.classify_repair_packet_version(packet)
                self.assertEqual(got, expected)
                self.assertIs(type(got), int if expected != UNKNOWN else str)
                self.assertEqual(copy.deepcopy(packet), before)

    def test_unknown_is_never_a_version_and_never_eligible(self):
        results = {review_classify.classify_repair_packet_version(packet)
                   for _c, packet, _e in PACKET_VERSION_ROWS}
        self.assertIn(UNKNOWN, results)
        self.assertFalse(review_classify.eligible_to_count(UNKNOWN))
        self.assertFalse(review_classify.eligible_to_pass(UNKNOWN))

    def test_a_dict_subclass_is_read_without_change(self):
        for case, packet, expected in PACKET_VERSION_ROWS:
            if type(packet) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(
                    review_classify.classify_repair_packet_version(_FrozenDict(packet)),
                    expected)


def _fail_count_outcome_rows():
    """(case, value, expected) for classify_fail_count_outcome (#2680)."""
    rows = [
        ('counted FAIL', 'FAIL', review_classify.WORD_FAIL),
        ('PASS is not counted', 'PASS', review_classify.FAIL_COUNT_NOT_COUNTED),
        ('FAIL_NO_BLOCKING is not counted', 'FAIL_NO_BLOCKING',
         review_classify.FAIL_COUNT_NOT_COUNTED),
    ]
    for value in ('FAILED', 'FAIL_NO_BLOCK', 'fail', ' FAIL', 'FAIL ', 'REVIEW_FAIL',
                  '', None, True, False, 1, 1.0, ['FAIL'], ('FAIL',), b'FAIL'):
        rows.append(('unknown outcome %r' % (value,), value, UNKNOWN))
    # A str subclass equal to a listed word keeps the result the old
    # tuple-membership check gave (#2680 repair of review verdict comment
    # 7444857302, F2).
    for value, expected in (
            (_FormalStr('FAIL'), review_classify.WORD_FAIL),
            (_FormalStr('PASS'), review_classify.FAIL_COUNT_NOT_COUNTED),
            (_FormalStr('FAIL_NO_BLOCKING'), review_classify.FAIL_COUNT_NOT_COUNTED),
            (_FormalStr('MAYBE'), UNKNOWN)):
        rows.append(('str subclass %r' % (value,), value, expected))
    return rows


FAIL_COUNT_OUTCOME_ROWS = _fail_count_outcome_rows()


class FailCountOutcomeTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, value, expected in FAIL_COUNT_OUTCOME_ROWS:
            with self.subTest(case=case):
                self.assertEqual(
                    review_classify.classify_fail_count_outcome(value), expected)

    def test_only_fail_is_counted(self):
        counted = {expected for _c, _v, expected in FAIL_COUNT_OUTCOME_ROWS
                   if expected != UNKNOWN}
        self.assertEqual(counted, {review_classify.WORD_FAIL,
                                   review_classify.FAIL_COUNT_NOT_COUNTED})
        self.assertNotEqual(review_classify.FAIL_COUNT_NOT_COUNTED,
                            review_classify.WORD_FAIL)

    def test_unknown_is_never_counted_or_eligible_to_pass(self):
        for _case, _value, expected in FAIL_COUNT_OUTCOME_ROWS:
            if expected == UNKNOWN:
                self.assertFalse(review_classify.eligible_to_count(expected))
                self.assertFalse(review_classify.eligible_to_pass(expected))


class _DictSubclass(dict):
    """A stored review_result that is not exactly a dict."""


def _with_result(item, verdict=_DROP, result=_DROP):
    """A copy of item with review_result set to result, or to {'verdict': verdict}."""
    item = dict(item)
    if result is not _DROP:
        item['review_result'] = result
    elif verdict is not _DROP:
        item['review_result'] = {'verdict': verdict}
    else:
        item['review_result'] = {}
    return item


def _stored_verdict_rows():
    """(case, item, expected) for classify_stored_verdict (#2680 P1-4k)."""
    rows = []

    def add(case, item, expected):
        rows.append((case, item, expected))

    formal_items = (('unkinded v1', {'version': 1}),
                    ('unkinded v90', {'version': 90}),
                    ('formal key v1', {'version': 1, 'review_kind': 'formal'}),
                    ('formal key v95', {'version': 95, 'review_kind': 'formal'}),
                    ('security key v91', {'version': 91, 'review_kind': 'security'}))
    for name, item in formal_items:
        for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED'):
            add('%s, stored %s' % (name, word), _with_result(item, word), word)
        for word in ('RULING', 'UPHELD', 'WITHDRAWN', 'REVIEW_PASS', 'pass', ' PASS',
                     'PASS ', '', _FormalStr('PASS'), None, True, 1, ['PASS']):
            add('%s, stored %r' % (name, word), _with_result(item, word), UNKNOWN)
        add('%s, no verdict key' % name, _with_result(item), UNKNOWN)
        for result in (None, 'PASS', ['PASS'], _DictSubclass(verdict='PASS')):
            add('%s, review_result %r' % (name, result),
                _with_result(item, result=result), UNKNOWN)
        add('%s, no review_result' % name, dict(item), UNKNOWN)

    # A ruling item reads at the stored ruling place.
    add('ruling, stored RULING', _with_result(_ruling(), 'RULING'), 'RULING')
    add('ruling, stored BLOCKED', _with_result(_ruling(), 'BLOCKED'), 'BLOCKED')
    for word in ('PASS', 'FIX', 'FAIL', 'UPHELD', 'WITHDRAWN', 'ruling', None):
        add('ruling, stored %r' % (word,), _with_result(_ruling(), word), UNKNOWN)

    # An item of unknown kind never gives a word, even a listed one.
    unknown_items = (('unkinded v91', {'version': 91}),
                     ('unkinded bool version', {'version': True}),
                     ('unkinded float version', {'version': 1.0}),
                     ('other purpose', {'version': 1, 'purpose': 'other'}),
                     ('ruling with review_kind', _ruling(review_kind='formal')),
                     ('str subclass kind', {'version': 1, 'review_kind': _FormalStr('formal')}),
                     ('unknown review_kind', {'version': 1, 'review_kind': 'other'}))
    for name, item in unknown_items:
        for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED', 'RULING'):
            add('%s, stored %s' % (name, word), _with_result(item, word), UNKNOWN)
    for value in (None, [], 'PASS', 1, [{'version': 1, 'review_result': {'verdict': 'PASS'}}]):
        add('non-dict %r' % (value,), value, UNKNOWN)
    return rows


STORED_VERDICT_ROWS = _stored_verdict_rows()


class StoredVerdictTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, item, expected in STORED_VERDICT_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                got = review_classify.classify_stored_verdict(item)
                self.assertEqual(got, expected)
                self.assertEqual(copy.deepcopy(item), before)
                if classify_item_kind(item) == UNKNOWN:
                    self.assertEqual(got, UNKNOWN)

    def test_only_a_stored_pass_may_pass(self):
        for case, item, expected in STORED_VERDICT_ROWS:
            with self.subTest(case=case):
                got = review_classify.classify_stored_verdict(item)
                self.assertEqual(review_classify.eligible_to_pass(got), expected == 'PASS')

    def test_rows_cover_every_kind_and_result(self):
        kinds = {classify_item_kind(item) for _c, item, _e in STORED_VERDICT_ROWS}
        self.assertEqual(kinds, {'formal', 'security', 'ruling', UNKNOWN})
        self.assertEqual({expected for _c, _i, expected in STORED_VERDICT_ROWS},
                         {'PASS', 'FIX', 'FAIL', 'BLOCKED', 'RULING', UNKNOWN})

    def test_a_dict_subclass_item_is_read_without_change(self):
        for case, item, expected in STORED_VERDICT_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(
                    review_classify.classify_stored_verdict(_FrozenDict(item)), expected)


def _held_verdict_rows():
    """(case, item, field, place, expected) for classify_held_verdict (#2680 P1-4 J2)."""
    rows = []

    def add(case, item, field, place, expected):
        rows.append((case, item, field, place, expected))

    known_items = (('unkinded v1', {'version': 1}),
                   ('formal key v95', {'version': 95, 'review_kind': 'formal'}),
                   ('security key v91', {'version': 91, 'review_kind': 'security'}),
                   ('ruling v1', _ruling()),
                   ('ruling v95', _ruling(version=95)))
    for name, item in known_items:
        for field in ('review_result', 'comment_result'):
            # The caller's place decides, not the item's kind: a ruling item
            # read at the stored formal place gives its FAIL or FIX word.
            for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED'):
                add('%s, %s %s at stored_formal_result' % (name, field, word),
                    dict(item, **{field: {'verdict': word}}), field,
                    'stored_formal_result', word)
            for word in ('FAIL', 'FIX'):
                add('%s, %s %s at comment_result' % (name, field, word),
                    dict(item, **{field: {'verdict': word}}), field, 'comment_result', word)
            for word in ('PASS', 'BLOCKED', 'RULING', 'fail', ' FAIL', _FormalStr('FAIL'),
                         None, 1, ['FAIL']):
                add('%s, %s %r at comment_result' % (name, field, word),
                    dict(item, **{field: {'verdict': word}}), field, 'comment_result',
                    UNKNOWN)
            add('%s, %s RULING at stored_ruling_result' % (name, field),
                dict(item, **{field: {'verdict': 'RULING'}}), field,
                'stored_ruling_result', 'RULING')
            add('%s, %s FAIL at an unknown place' % (name, field),
                dict(item, **{field: {'verdict': 'FAIL'}}), field, 'nope', UNKNOWN)
            add('%s, %s without a verdict key' % (name, field),
                dict(item, **{field: {}}), field, 'stored_formal_result', UNKNOWN)
            # A dict subclass is read, as the item itself may be one.
            add('%s, %s dict subclass' % (name, field),
                dict(item, **{field: _DictSubclass(verdict='FAIL')}), field,
                'stored_formal_result', 'FAIL')
            for held in (None, 'FAIL', ['FAIL'], ({'verdict': 'FAIL'},)):
                add('%s, %s %r' % (name, field, held), dict(item, **{field: held}), field,
                    'stored_formal_result', UNKNOWN)
            add('%s, no %s' % (name, field), dict(item), field, 'stored_formal_result',
                UNKNOWN)
        # Only the two held-result fields are read.
        for field in ('review_text', 'dispute', 'verdict', '', None, 1, _FormalStr('review_result'),
                      ('review_result',)):
            add('%s, field %r' % (name, field),
                dict(item, review_result={'verdict': 'FAIL'}, **(
                    {field: {'verdict': 'FAIL'}} if type(field) is str and field else {})),
                field, 'stored_formal_result', UNKNOWN)

    # An item of unknown kind never gives a word, even a listed one.
    unknown_items = (('unkinded v91', {'version': 91}),
                     ('unkinded no version', {}),
                     ('other purpose', {'version': 1, 'purpose': 'other'}),
                     ('ruling with review_kind', _ruling(review_kind='formal')),
                     ('str subclass kind', {'version': 1, 'review_kind': _FormalStr('formal')}))
    for name, item in unknown_items:
        for field in ('review_result', 'comment_result'):
            for word in ('FAIL', 'FIX', 'PASS'):
                add('%s, %s %s' % (name, field, word),
                    dict(item, **{field: {'verdict': word}}), field,
                    'stored_formal_result', UNKNOWN)
    for value in (None, [], 'FAIL', 1, [{'version': 1, 'review_result': {'verdict': 'FAIL'}}]):
        add('non-dict %r' % (value,), value, 'review_result', 'stored_formal_result', UNKNOWN)
    return rows


HELD_VERDICT_ROWS = _held_verdict_rows()


class HeldVerdictTableTest(unittest.TestCase):
    def test_every_row(self):
        self.assertEqual(review_classify.HELD_RESULT_FIELDS,
                         ('review_result', 'comment_result'))
        for case, item, field, place, expected in HELD_VERDICT_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                got = review_classify.classify_held_verdict(item, field, place)
                self.assertEqual(got, expected)
                self.assertEqual(copy.deepcopy(item), before)
                if classify_item_kind(item) == UNKNOWN:
                    self.assertEqual(got, UNKNOWN)

    def test_rows_cover_every_kind_and_result(self):
        kinds = {classify_item_kind(item) for _c, item, _f, _p, _e in HELD_VERDICT_ROWS}
        self.assertEqual(kinds, {'formal', 'security', 'ruling', UNKNOWN})
        self.assertEqual({expected for *_rest, expected in HELD_VERDICT_ROWS},
                         {'PASS', 'FIX', 'FAIL', 'BLOCKED', 'RULING', UNKNOWN})

    def test_a_dict_subclass_item_is_read_without_change(self):
        for case, item, field, place, expected in HELD_VERDICT_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(review_classify.classify_held_verdict(
                    _FrozenDict(item), field, place), expected)

    def test_only_a_held_pass_may_pass(self):
        for case, item, field, place, expected in HELD_VERDICT_ROWS:
            with self.subTest(case=case):
                got = review_classify.classify_held_verdict(item, field, place)
                self.assertEqual(review_classify.eligible_to_pass(got), expected == 'PASS')


def _version_space_rows():
    """(case, item, expected) for classify_version_space (#2680 P1-4 J2)."""
    rows = []

    def add(case, item, expected):
        rows.append((case, item, expected))

    for version in (1, 2, 90):
        add('unkinded v%d' % version, {'version': version}, 'formal')
        add('formal key v%d' % version, {'version': version, 'review_kind': 'formal'}, 'formal')
        add('security key v%d' % version, {'version': version, 'review_kind': 'security'},
            'formal')
        add('ruling v%d' % version, _ruling(version=version), 'formal')
    for version in (91, 92, 9999):
        add('formal key v%d' % version, {'version': version, 'review_kind': 'formal'},
            'security')
        add('security key v%d' % version, {'version': version, 'review_kind': 'security'},
            'security')
        add('ruling v%d' % version, _ruling(version=version), 'security')
        # An unkinded item at 91 or above has an unknown kind, so no space.
        add('unkinded v%d' % version, {'version': version}, UNKNOWN)
    # A version classify_item_version does not return.
    for value in (_DROP, None, True, False, '1', 1.0, 0, -1, 10000, 10 ** 6):
        for kind in ('formal', 'security'):
            item = {'review_kind': kind}
            if value is not _DROP:
                item['version'] = value
            add('%s key, version %r' % (kind, value), item, UNKNOWN)
        add('ruling, version %r' % (value,), _ruling(version=value), UNKNOWN)
    # An item of unknown kind.
    for name, item in (('other purpose v1', {'version': 1, 'purpose': 'other'}),
                       ('ruling with review_kind v1', _ruling(review_kind='formal')),
                       ('str subclass kind v1',
                        {'version': 1, 'review_kind': _FormalStr('formal')}),
                       ('unknown review_kind v1', {'version': 1, 'review_kind': 'other'})):
        add(name, item, UNKNOWN)
    for value in (None, [], 'formal', 1, [{'version': 1}]):
        add('non-dict %r' % (value,), value, UNKNOWN)
    return rows


VERSION_SPACE_ROWS = _version_space_rows()


class VersionSpaceTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, item, expected in VERSION_SPACE_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                self.assertEqual(review_classify.classify_version_space(item), expected)
                self.assertEqual(copy.deepcopy(item), before)
                if classify_item_version(item) == UNKNOWN:
                    self.assertEqual(expected, UNKNOWN)

    def test_rows_cover_every_kind_and_space(self):
        self.assertEqual({classify_item_kind(item) for _c, item, _e in VERSION_SPACE_ROWS},
                         {'formal', 'security', 'ruling', UNKNOWN})
        self.assertEqual({expected for _c, _i, expected in VERSION_SPACE_ROWS},
                         {'formal', 'security', UNKNOWN})

    def test_a_dict_subclass_item_is_read_without_change(self):
        for case, item, expected in VERSION_SPACE_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertEqual(
                    review_classify.classify_version_space(_FrozenDict(item)), expected)


TEST_FAILURE_PACKET_ROWS = (
    ('version 0 and comment_id 0', {'version': 0, 'verdict_comment_id': 0}, True),
    ('version 0, comment_id 0, extra keys',
     {'version': 0, 'verdict_comment_id': 0, 'failed_head': HEAD}, True),
    ('review version 1 and comment_id 0', {'version': 1, 'verdict_comment_id': 0}, False),
    ('version 0 and comment_id 9', {'version': 0, 'verdict_comment_id': 9}, False),
    ('review version 1 and comment_id 9', {'version': 1, 'verdict_comment_id': 9}, False),
    ('bool version False and comment_id 0',
     {'version': False, 'verdict_comment_id': 0}, False),
    ('version 0 and bool comment_id False',
     {'version': 0, 'verdict_comment_id': False}, False),
    ('string version 0 and comment_id 0', {'version': '0', 'verdict_comment_id': 0}, False),
    ('version 0 and string comment_id 0', {'version': 0, 'verdict_comment_id': '0'}, False),
    ('missing comment_id', {'version': 0}, False),
    ('missing version', {'verdict_comment_id': 0}, False),
    ('empty dict', {}, False),
    ('non-dict None', None, False),
    ('non-dict list', [], False),
    ('non-dict int 0', 0, False),
)


class TestFailurePacketTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, packet, expected in TEST_FAILURE_PACKET_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(packet)
                self.assertIs(review_classify.is_test_failure_repair_packet(packet), expected)
                self.assertEqual(packet, before)

    def test_a_dict_subclass_packet_is_read_without_change(self):
        for case, packet, expected in TEST_FAILURE_PACKET_ROWS:
            if type(packet) is not dict:
                continue
            with self.subTest(case=case):
                self.assertIs(
                    review_classify.is_test_failure_repair_packet(_FrozenDict(packet)),
                    expected)


RULING_MARKER_ROWS = (
    ('stored ruling', _ruling(), True),
    ('stored ruling, version 95', _ruling(version=95), True),
    ('ruling without dispute', _ruling(dispute=_DROP), True),
    ('ruling, version missing', _ruling(version=_DROP), True),
    ('ruling shape with formal key', _ruling(review_kind='formal'), True),
    ('purpose other, version 1', {'version': 1, 'purpose': 'future_purpose'}, True),
    ('purpose None', {'purpose': None}, True),
    ('purpose empty string', {'purpose': ''}, True),
    ('purpose only', {'purpose': 'dispute_ruling'}, True),
    ('formal key, version 1', {'version': 1, 'review_kind': 'formal'}, False),
    ('security key, version 91', {'version': 91, 'review_kind': 'security'}, False),
    ('unkinded version 1', {'version': 1}, False),
    ('unkinded version 91', {'version': 91}, False),
    ('unkinded version missing', {'pr': 1, 'state': 'COMPLETED'}, False),
    ('review_kind other', {'version': 1, 'review_kind': 'other'}, False),
    ('purpose only as a value', {'review_kind': 'purpose', 'version': 1}, False),
    ('purpose only nested', {'version': 1, 'dispute': {'purpose': 'dispute_ruling'}}, False),
    ('empty dict', {}, False),
    ('non-dict None', None, False),
    ('non-dict list of purpose', ['purpose'], False),
    ('non-dict str purpose', 'purpose', False),
    ('non-dict tuple', (('purpose', 'dispute_ruling'),), False),
    ('non-dict frozenset', frozenset(('purpose',)), False),
)


class RulingMarkerTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, item, expected in RULING_MARKER_ROWS:
            with self.subTest(case=case):
                before = copy.deepcopy(item)
                self.assertIs(review_classify.has_ruling_marker(item), expected)
                self.assertEqual(item, before)

    def test_a_dict_subclass_item_is_read_without_change(self):
        for case, item, expected in RULING_MARKER_ROWS:
            if type(item) is not dict:
                continue
            with self.subTest(case=case):
                self.assertIs(review_classify.has_ruling_marker(_FrozenDict(item)), expected)

    def test_a_marked_item_is_never_formal_or_security(self):
        rows = [(case, item) for case, item, _e in RULING_MARKER_ROWS] + [
            (case, item) for case, _r, item, *_rest in KIND_ROWS]
        for case, item in rows:
            if review_classify.has_ruling_marker(item):
                with self.subTest(case=case):
                    self.assertIn(classify_item_kind(item), ('ruling', UNKNOWN))

    def test_every_ruling_row_carries_the_marker(self):
        for case, _readers, item, new, *_rest in KIND_ROWS:
            if new == 'ruling':
                with self.subTest(case=case):
                    self.assertIs(review_classify.has_ruling_marker(item), True)


class VerdictWordTableTest(unittest.TestCase):
    def test_every_place_accepts_exactly_its_words(self):
        self.assertEqual(set(review_classify.PLACES), set(EXPECTED_WORDS))
        universe = _word_universe()
        for place, expected in EXPECTED_WORDS.items():
            accepted = set()
            for word in universe:
                with self.subTest(place=place, word=word):
                    category = expected.get(word, UNKNOWN)
                    want_ruling = category if category in RULING_SET else UNKNOWN
                    self.assertEqual(classify_verdict_word(word, place), category)
                    self.assertEqual(review_classify.classify_ruling_word(word, place),
                                     want_ruling)
                    listed = review_classify.is_listed_word(word, place)
                    self.assertEqual(listed, category != UNKNOWN)
                    if listed:
                        accepted.add(word)
            self.assertEqual(accepted, set(expected), place)

    def test_every_section_3_row(self):
        for place, expected in EXPECTED_WORDS.items():
            for word, category in expected.items():
                with self.subTest(place=place, word=word):
                    self.assertTrue(review_classify.is_listed_word(word, place))
                    self.assertEqual(classify_verdict_word(word, place), category)
                    if category in VERDICT_SET:
                        self.assertEqual(
                            review_classify.classify_ruling_word(word, place), UNKNOWN)
                    else:
                        self.assertEqual(
                            review_classify.classify_ruling_word(word, place), category)

    def test_verdict_result_set_is_the_section_3_words_or_unknown(self):
        allowed = VERDICT_SET | RULING_SET | {UNKNOWN}
        universe = _word_universe() + list(NON_STR_VALUES)
        places = list(EXPECTED_WORDS) + ['nope', None]
        for place in places:
            for word in universe:
                with self.subTest(place=place, word=word):
                    self.assertIn(classify_verdict_word(word, place), allowed)
        for _case, _readers, word, place, expected in WORD_ROWS:
            self.assertIn(expected, allowed)
            self.assertIn(classify_verdict_word(word, place), allowed)

    def test_section_7_word_cases(self):
        for case, _readers, word, place, expected in WORD_ROWS:
            with self.subTest(case=case):
                self.assertEqual(classify_verdict_word(word, place), expected)

    def test_case_variants_and_whitespace_are_unknown(self):
        for place, expected in EXPECTED_WORDS.items():
            for word in expected:
                for variant in (word.lower(), word.capitalize(), ' ' + word, word + ' ',
                                word + '\n', '\t' + word):
                    with self.subTest(place=place, word=variant):
                        self.assertEqual(classify_verdict_word(variant, place), UNKNOWN)

    def test_ruling_is_listed_only_in_a_ruling_place(self):
        for place in EXPECTED_WORDS:
            with self.subTest(place=place):
                want = 'RULING' if place == 'stored_ruling_result' else UNKNOWN
                self.assertEqual(review_classify.classify_ruling_word('RULING', place), want)
                self.assertEqual(review_classify.is_listed_word('RULING', place),
                                 place == 'stored_ruling_result')
                self.assertEqual(classify_verdict_word('RULING', place), want)

    def test_non_str_words_are_unknown_in_every_place(self):
        for place in EXPECTED_WORDS:
            for word in NON_STR_VALUES:
                with self.subTest(place=place, word=word):
                    self.assertEqual(classify_verdict_word(word, place), UNKNOWN)
                    self.assertEqual(review_classify.classify_ruling_word(word, place),
                                     UNKNOWN)
                    self.assertFalse(review_classify.is_listed_word(word, place))

    def test_unknown_or_non_str_places_are_unknown(self):
        places = (None, True, 0, 1, '', ' ', 'nope', 'STORED_FORMAL_RESULT',
                  ' stored_formal_result', 'stored_formal_result ', 'stored formal result',
                  b'stored_formal_result', ['stored_formal_result'], {}, [], object())
        for place in places:
            for word in ('PASS', 'RULING', 'REVIEW_PASS', 'UPHELD', None):
                with self.subTest(place=place, word=word):
                    self.assertEqual(classify_verdict_word(word, place), UNKNOWN)

    def test_a_place_is_required_in_the_call(self):
        with self.assertRaises(TypeError):
            classify_verdict_word('PASS')


class UnknownIsNeverEligibleTest(unittest.TestCase):
    def test_unknown_is_never_eligible_to_pass_or_to_count(self):
        for value in (UNKNOWN, 'UNKNOWN', None, '', 0, True, [], {}, object()):
            with self.subTest(value=value):
                self.assertFalse(review_classify.is_known(value))
                self.assertFalse(review_classify.eligible_to_count(value))
                self.assertFalse(review_classify.eligible_to_pass(value))

    def test_classifier_results_that_may_count(self):
        for value in ('formal', 'security', 'ruling', 'PASS', 'FAIL', 'FIX', 'BLOCKED',
                      'RULING', 'UPHELD', 'WITHDRAWN'):
            with self.subTest(value=value):
                self.assertTrue(review_classify.is_known(value))
                self.assertTrue(review_classify.eligible_to_count(value))

    def test_only_the_pass_category_may_pass(self):
        for value in ('formal', 'security', 'ruling', 'FAIL', 'FIX', 'BLOCKED', 'RULING',
                      'UPHELD', 'WITHDRAWN', 'pass', 'REVIEW_PASS', ' PASS', None, True):
            with self.subTest(value=value):
                self.assertFalse(review_classify.eligible_to_pass(value))
        self.assertTrue(review_classify.eligible_to_pass('PASS'))

    def test_an_unrecognised_row_can_never_pass_or_count(self):
        for case, _readers, item, new, _old, _diff in KIND_ROWS:
            if new == UNKNOWN:
                with self.subTest(case=case):
                    result = classify_item_kind(item)
                    self.assertFalse(review_classify.eligible_to_count(result))
                    self.assertFalse(review_classify.eligible_to_pass(result))
        for case, _readers, word, place, expected in WORD_ROWS:
            if expected == UNKNOWN:
                with self.subTest(case=case):
                    result = classify_verdict_word(word, place)
                    self.assertFalse(review_classify.eligible_to_count(result))
                    self.assertFalse(review_classify.eligible_to_pass(result))


class PureModuleTest(unittest.TestCase):
    def test_module_imports_nothing_and_calls_no_io(self):
        tree = ast.parse(MODULE_PATH.read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree)
                   if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertEqual(imports, [])
        forbidden = {'open', 'print', 'exec', 'eval', 'compile', '__import__', 'input',
                     'globals', 'setattr', 'delattr'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, forbidden)
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, {'write', 'read', 'popen', 'system', 'run'})

    def test_calls_change_neither_input_nor_module_tables(self):
        tables = (copy.deepcopy(review_classify._PLACE_WORDS),
                  review_classify._RULING_REVIEWERS, review_classify._KNOWN)
        for _case, _readers, item, *_rest in KIND_ROWS:
            classify_item_kind(item)
            classify_item_version(item)
        for _case, _readers, word, place, _expected in WORD_ROWS:
            classify_verdict_word(word, place)
        self.assertEqual(review_classify._PLACE_WORDS, tables[0])
        self.assertEqual(review_classify._RULING_REVIEWERS, tables[1])
        self.assertEqual(review_classify._KNOWN, tables[2])

    def test_nested_input_is_not_changed(self):
        item = _ruling()
        before = copy.deepcopy(item)
        self.assertEqual(classify_item_kind(item), 'ruling')
        self.assertEqual(item, before)
        self.assertEqual(item['dispute'], _dispute())


if __name__ == '__main__':
    unittest.main()
