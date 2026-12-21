"""#2680: three review_dispatch readers classify through review_classify.

The match-posted reader (``_match_posted``), the replays-bound-verdict reader
(``_replays_bound_verdict``) and the review-return-value reader
(``_review_return``) take every claim kind, version and verdict-word decision
from ``llmtool.review_classify``. For each reader this module shows both:

* a claim review_classify recognises (kind ``formal``, ``security`` or
  ``ruling`` with a version it returns, and a listed stored word) behaves as
  before;
* a claim it answers ``unknown`` for builds no result from its kind, version
  or word, and is skipped by itself: it does not change the result built from
  other, recognised claims.

Visible changes (old result -> new result), for inputs the Task store refuses
on write, so only a hand-edited or foreign record can hold them:

* ``_replays_bound_verdict``: a COMPLETED claim whose stored result is empty,
  has no ``verdict`` or an unlisted word -> was a bound verdict (the CLI test
  gate was skipped), now is not (the gate applies). A claim of unknown kind
  (``review_kind`` other than formal or security, no kind at version 91 or
  above, a non-int version) -> was a bound verdict, now is not. A claim of a
  recognised kind at a version outside 1..9999 (0, -1, 10000) -> was a bound
  verdict at that dispatch version, now is not.
* ``_review_return``: an unlisted stored word -> was returned as it was with
  the text, now ``BLOCKED`` with ``REVIEW_TEXT_WITHHELD`` and no text. A
  missing or non-dict stored result -> was an ``AttributeError``, now
  ``BLOCKED`` with ``REVIEW_TEXT_WITHHELD``. A claim of a recognised kind at a
  version outside 1..9999 (0, -1, 10000) -> was returned with its stored word
  and the text, now ``BLOCKED`` with ``REVIEW_TEXT_WITHHELD`` and no text.
  A claim that is not a dict (``None``, a list, a tuple, a str, a number, a
  list of key/value pairs) -> raised an error while the claim was copied or
  read, now ``BLOCKED`` with ``REVIEW_TEXT_WITHHELD``, without an error. For
  every claim review_classify answers
  ``unknown`` for, the returned value is now exactly those two fields: no
  field of the claim is copied into it (before, the claim's other fields were
  copied).
* ``_match_posted``: a claim of unknown kind or version (another ``purpose``
  value, a broken ruling shape, an unknown ``review_kind``, no kind at version
  91 or above, a version outside 1..9999, a non-dict claim) -> was searched as
  a formal verdict (or, for a broken ruling with a dict ``dispute``, as a
  ruling), now matches nothing and is a conflict.

No test here holds a credential-shaped string. The screen refusal is injected
by patching the screen function; the real reader still runs. Hash-shaped
values are built at run time and are synthetic claim shapes, not real hashes.
"""

import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import review_dispatch, task_completion, task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError


OWNER = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
TASK = 'a' * 32
RUN = 'b' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
PR = 17
LOGIN = 'fixture-poster'
BINDING = 'Binding: fixture line'
TEXT = 'Verdict: FAIL\nFixture review text\n' + BINDING
STORED_WORDS = ('PASS', 'FIX', 'FAIL', 'BLOCKED')
# Built at run time: a synthetic claim shape, not a real hash.
DISPUTE_HASH = '0123456789abcdef' * 4


def _claim(**changes):
    claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
             'version': 1, 'state': 'COMPLETED',
             'review_result': {'verdict': 'FAIL', 'review_text': TEXT}}
    for key, value in changes.items():
        if value is _DROP:
            claim.pop(key, None)
        else:
            claim[key] = value
    return claim


_DROP = object()


def _ruling(**changes):
    claim = {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
             'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
             'version': 2, 'state': 'COMPLETED',
             'dispute': {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 1,
                         'dispute_text_sha256': DISPUTE_HASH},
             'review_result': {'verdict': 'RULING', 'review_text': TEXT}}
    claim.update(changes)
    return claim


def _broken_ruling():
    claim = _ruling()
    claim['dispute'] = dict(claim['dispute'])
    del claim['dispute']['dispute_text_sha256']
    return claim


# Claims review_classify answers unknown for (kind or version).
UNKNOWN_KIND_CLAIMS = {
    'another purpose value': lambda: _claim(purpose='ruling'),
    'broken ruling shape': _broken_ruling,
    'review_kind other': lambda: _claim(review_kind='other'),
    'review_kind upper case': lambda: _claim(review_kind='FORMAL'),
    'no kind at version 91': lambda: _claim(version=91),
    'bool version': lambda: _claim(version=True),
    'float version': lambda: _claim(version=1.0),
}


# Claims of a recognised kind whose version review_classify answers unknown for.
OUT_OF_RANGE_VERSION_CLAIMS = {
    'formal version 0': lambda: _claim(review_kind='formal', version=0),
    'formal version 10000': lambda: _claim(review_kind='formal', version=10000),
    'unkinded version 0': lambda: _claim(version=0),
    'unkinded version -1': lambda: _claim(version=-1),
    'security version 10000': lambda: _claim(review_kind='security',
                                             version=10000),
}


def _dispatch_version(claim):
    """The dispatch version the claim's raw version equalled before #2680."""
    version = claim.get('version') if type(claim) is dict else None
    return version if type(version) is int and not isinstance(version, bool) else 1


def _known_at(version):
    """A recognised claim at a dispatch version."""
    return _claim(version=version,
                  review_kind='formal' if version < 91 else 'security')

# A recognised claim whose stored result review_classify answers unknown for.
UNKNOWN_RESULT_CLAIMS = {
    'empty result': lambda: _claim(review_result={}),
    'missing verdict': lambda: _claim(review_result={'review_text': TEXT}),
    'lower case word': lambda: _claim(
        review_result={'verdict': 'fail', 'review_text': TEXT}),
    'event outcome word': lambda: _claim(
        review_result={'verdict': 'REVIEW_PASS', 'review_text': TEXT}),
    'ruling word on a formal claim': lambda: _claim(
        review_result={'verdict': 'RULING', 'review_text': TEXT}),
    'padded word': lambda: _claim(
        review_result={'verdict': ' FAIL', 'review_text': TEXT}),
    'non-str word': lambda: _claim(
        review_result={'verdict': 1, 'review_text': TEXT}),
    'list result': lambda: _claim(review_result=['FAIL']),
    'str result': lambda: _claim(review_result='FAIL'),
}


# Claims that are not a dict: review_classify answers unknown for every one.
NON_DICT_CLAIMS = {
    'None': lambda: None,
    'empty list': lambda: [],
    'empty tuple': lambda: (),
    'empty str': lambda: '',
    'str': lambda: 'formal',
    'int': lambda: 1,
    'zero': lambda: 0,
    'bool': lambda: True,
    'float': lambda: 1.0,
    'list holding a claim': lambda: [_claim()],
    'key/value pair list': lambda: [('version', 1)],
    'key/value pair tuple': lambda: (('version', 1), ('review_kind', 'formal')),
    'key/value pairs of a whole claim': lambda: list(_claim().items()),
}


class _ClaimDict(dict):
    """A dict subclass: review_classify reads it as a claim."""


WITHHELD = {'verdict': 'BLOCKED', 'review_dispatch_code': 'REVIEW_TEXT_WITHHELD'}


def _replays(claims, version=1):
    record = {'review_dispatch_claim': claims}
    return review_dispatch._replays_bound_verdict(
        record, EXECUTOR, PR, HEAD, version)


class ReplaysBoundVerdictTests(unittest.TestCase):
    def test_every_recognised_stored_word_counts(self):
        # Replay eligibility is not PASS eligibility: FAIL, FIX and BLOCKED
        # still count, exactly as before.
        for word in STORED_WORDS:
            for name, claim in (
                    ('unkinded', _claim()),
                    ('formal', _claim(review_kind='formal'))):
                claim['review_result'] = {'verdict': word, 'review_text': TEXT}
                with self.subTest(word=word, kind=name):
                    self.assertIs(_replays([claim]), True)
                    self.assertIs(_replays(claim), True)

    def test_security_claim_counts_at_its_version(self):
        claim = _claim(review_kind='security', version=91)
        self.assertIs(_replays([claim], version=91), True)
        self.assertIs(_replays([claim], version=1), False)

    def test_ruling_claim_does_not_count(self):
        self.assertIs(_replays([_ruling(version=1)]), False)

    def test_identity_and_state_still_decide(self):
        for name, claim in (
                ('other head', _claim(head_sha='e' * 40)),
                ('other pr', _claim(pr=PR + 1)),
                ('other executor', _claim(executor_task='5' * 32)),
                ('other version', _claim(version=2)),
                ('dispatched', _claim(state='DISPATCHED')),
                ('no result', _claim(review_result=_DROP))):
            with self.subTest(name):
                self.assertIs(_replays([claim]), False)

    def test_unknown_kind_or_version_does_not_count(self):
        for name, build in UNKNOWN_KIND_CLAIMS.items():
            with self.subTest(name):
                claim = build()
                self.assertIs(
                    _replays([claim], version=_dispatch_version(claim)), False)

    def test_out_of_range_version_does_not_count(self):
        for name, build in OUT_OF_RANGE_VERSION_CLAIMS.items():
            with self.subTest(name):
                claim = build()
                self.assertIs(_replays([claim], version=claim['version']),
                              False)

    def test_unknown_stored_result_does_not_count(self):
        for name, build in UNKNOWN_RESULT_CLAIMS.items():
            with self.subTest(name):
                self.assertIs(_replays([build()]), False)

    def test_unknown_claim_is_skipped_by_itself(self):
        unknown = (list(UNKNOWN_KIND_CLAIMS.items()) +
                   list(UNKNOWN_RESULT_CLAIMS.items()))
        for name, build in unknown:
            with self.subTest(name):
                version = _dispatch_version(build())
                known = _known_at(version)
                self.assertIs(_replays([build(), known], version=version), True)
                self.assertIs(_replays([known, build()], version=version), True)
                self.assertIs(_replays([build(), build()], version=version),
                              False)

    def test_non_dict_claim_is_skipped_by_itself(self):
        for name, build in NON_DICT_CLAIMS.items():
            with self.subTest(name):
                self.assertIs(_replays([build()]), False)
                self.assertIs(_replays([build(), _claim()]), True)
                self.assertIs(_replays([_claim(), build()]), True)
                self.assertIs(_replays([build(), build()]), False)

    def test_dict_subclass_claim_counts(self):
        self.assertIs(_replays([_ClaimDict(_claim())]), True)

    def test_cli_gate_applies_the_test_gate_to_an_unknown_result(self):
        for name, build in UNKNOWN_RESULT_CLAIMS.items():
            with self.subTest(name):
                record = {'review_dispatch_claim': [build()]}
                store = Mock(get=Mock(return_value=record))
                gate = Mock(return_value=False)
                with patch.object(review_dispatch, '_registered_head',
                                  return_value=HEAD), \
                        patch.object(review_dispatch, '_head_passes_test_gate',
                                     gate):
                    allowed = review_dispatch.cli_test_gate_allows(
                        store=store, task_id=TASK, executor_task=EXECUTOR,
                        pr_number=PR, version=1)
                self.assertIs(allowed, False)
                gate.assert_called_once_with(store, record, PR, HEAD)

    def test_cli_gate_skips_the_test_gate_for_a_recognised_result(self):
        for word in STORED_WORDS:
            with self.subTest(word):
                claim = _claim(review_result={'verdict': word,
                                              'review_text': TEXT})
                record = {'review_dispatch_claim': [claim]}
                gate = Mock(side_effect=AssertionError('test gate read'))
                with patch.object(review_dispatch, '_registered_head',
                                  return_value=HEAD), \
                        patch.object(review_dispatch, '_head_passes_test_gate',
                                     gate):
                    allowed = review_dispatch.cli_test_gate_allows(
                        store=Mock(get=Mock(return_value=record)),
                        task_id=TASK, executor_task=EXECUTOR,
                        pr_number=PR, version=1)
                self.assertIs(allowed, True)
                gate.assert_not_called()


class _Store:
    """A read-only Task record that remembers every attempted write."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, task_id):
        if task_id != TASK:
            raise LLMToolError('fixture task not found')
        return dict(self.record)

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))

    def update(self, *args, **kwargs):
        self.writes.append((args, kwargs))


def _github(path):
    files = [{'filename': 'tools/llmtool/llmtool/gate_fixture.py',
              'status': 'modified'}]
    if path == f'pulls/{PR}':
        return {'number': PR, 'head': {'sha': HEAD}, 'state': 'open',
                'merged': False, 'changed_files': len(files)}
    if path == f'pulls/{PR}/files?per_page=100':
        return [dict(item) for item in files]
    if path == f'git/trees/{HEAD}?recursive=1':
        return {'truncated': False, 'tree': []}
    return []


class CommandLineRefusalTests(unittest.TestCase):
    """Without admissible test evidence an unknown stored result dispatches nothing."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        environment = patch.dict(os.environ, {
            'HOME': str(Path(temp.name).resolve()),
            'CLAUDE_CODE_SESSION_ID': '', 'CODEX_THREAD_ID': ''})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)

    def _run(self, claim):
        record = {
            'task_id': TASK, 'run_id': RUN, 'pm_session_id': 'pm-' + OWNER,
            'developer': {
                'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
                'write_paths': ['tools/llmtool/tests/test_gate_fixture_alpha.py'],
            },
            'completion': {
                'executor_task_id': EXECUTOR,
                'evidence': {'common_dir': '/fixture/.git'},
            },
            'remote_test_receipts': [], 'remote_test_outcomes': [],
            'review_dispatch_claim': [claim],
        }
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', TASK, '--executor-task', EXECUTOR,
            '--pr', str(PR), '--pm-session', OWNER])
        store = _Store(record)
        output, errors = io.StringIO(), io.StringIO()
        registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get', side_effect=_github), \
                patch.object(review_dispatch, 'dispatch_review',
                             return_value={'state': 'DISPATCHED'}) as dispatch, \
                redirect_stdout(output), redirect_stderr(errors):
            code = task_submission_cli.run_task_review_dispatch(args, store=store)
        self.assertEqual(store.writes, [])
        self.assertEqual(errors.getvalue(), '')
        return code, output.getvalue(), dispatch

    def test_unknown_stored_result_is_refused_and_not_dispatched(self):
        for name, build in UNKNOWN_RESULT_CLAIMS.items():
            with self.subTest(name):
                code, output, dispatch = self._run(build())
                self.assertEqual(code, 1)
                dispatch.assert_not_called()
                lines = output.splitlines()
                self.assertEqual(len(lines), 1)
                self.assertEqual(json.loads(lines[0]), {
                    'task_id': TASK, 'step': 'REFUSED', 'result': None,
                    'next': 'REFUSED', 'codes': ['REVIEW_REMOTE_TEST_REQUIRED'],
                    'acked': []})

    def test_recognised_stored_result_still_replays(self):
        for word in STORED_WORDS:
            with self.subTest(word):
                code, output, dispatch = self._run(_claim(
                    review_result={'verdict': word, 'review_text': TEXT}))
                self.assertIsNone(code)
                dispatch.assert_called_once()
                self.assertEqual(json.loads(output), {'state': 'DISPATCHED'})


class ReviewReturnTests(unittest.TestCase):
    def test_recognised_word_is_returned_with_screened_text(self):
        for word in STORED_WORDS:
            for name, claim in (
                    ('unkinded', _claim()),
                    ('formal', _claim(review_kind='formal')),
                    ('security', _claim(review_kind='security', version=91))):
                claim['review_result'] = {'verdict': word, 'review_text': TEXT}
                with self.subTest(word=word, kind=name):
                    output = review_dispatch._review_return(claim)
                    self.assertEqual(output['verdict'], word)
                    self.assertEqual(output['review_text'], TEXT)
                    self.assertNotIn('review_result', output)
                    self.assertNotIn('review_dispatch_code', output)
                    self.assertEqual(output['head_sha'], HEAD)
                    # The input claim is not changed.
                    self.assertIn('review_result', claim)

    def test_ruling_word_of_a_ruling_claim_is_returned_as_before(self):
        output = review_dispatch._review_return(_ruling())
        self.assertEqual(output['verdict'], 'RULING')
        self.assertEqual(output['review_text'], TEXT)

    def test_blocked_with_empty_text_is_withheld(self):
        claim = _claim(review_result={'verdict': 'BLOCKED', 'review_text': ''})
        output = review_dispatch._review_return(claim)
        self.assertEqual(output['verdict'], 'BLOCKED')
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
        self.assertNotIn('review_text', output)

    def test_screen_refusal_is_withheld(self):
        # Refusal flow: the screen function is injected; the reader still runs.
        refuse = Mock(side_effect=LLMToolError('fixture screen refusal'))
        with patch.object(task_submission_cli, '_screen_text', refuse):
            output = review_dispatch._review_return(
                _claim(review_result={'verdict': 'PASS', 'review_text': TEXT}))
        refuse.assert_called_once_with(TEXT, 65536)
        self.assertEqual(output['verdict'], 'BLOCKED')
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
        self.assertNotIn('review_text', output)

    def test_unknown_claim_or_word_builds_no_result(self):
        unknown = dict(UNKNOWN_RESULT_CLAIMS)
        unknown.update(UNKNOWN_KIND_CLAIMS)
        unknown.update(OUT_OF_RANGE_VERSION_CLAIMS)
        unknown['no result'] = lambda: _claim(review_result=_DROP)
        unknown['None result'] = lambda: _claim(review_result=None)
        for name, build in unknown.items():
            with self.subTest(name):
                screen = Mock(side_effect=AssertionError('screened'))
                with patch.object(task_submission_cli, '_screen_text', screen):
                    output = review_dispatch._review_return(build())
                screen.assert_not_called()
                self.assertEqual(output['verdict'], 'BLOCKED')
                self.assertEqual(output['review_dispatch_code'],
                                 'REVIEW_TEXT_WITHHELD')
                self.assertNotIn('review_text', output)
                self.assertNotIn('review_result', output)
                # Nothing is built from the unknown claim.
                self.assertEqual(output, WITHHELD)

    def test_non_dict_claim_is_withheld_without_an_error(self):
        for name, build in NON_DICT_CLAIMS.items():
            with self.subTest(name):
                claim = build()
                before = copy.deepcopy(claim)
                screen = Mock(side_effect=AssertionError('screened'))
                with patch.object(task_submission_cli, '_screen_text', screen):
                    output = review_dispatch._review_return(claim)
                screen.assert_not_called()
                self.assertEqual(output, WITHHELD)
                self.assertNotIn('review_text', output)
                self.assertNotIn('review_result', output)
                # The input is not changed.
                self.assertEqual(claim, before)
                self.assertIs(type(claim), type(before))

    def test_dict_subclass_claim_is_returned_as_a_claim(self):
        claim = _ClaimDict(_claim(review_kind='formal'))
        output = review_dispatch._review_return(claim)
        self.assertEqual(output['verdict'], 'FAIL')
        self.assertEqual(output['review_text'], TEXT)
        self.assertEqual(output['head_sha'], HEAD)
        self.assertNotIn('review_result', output)
        self.assertNotIn('review_dispatch_code', output)
        self.assertIn('review_result', claim)


def _comment(body, login=LOGIN, comment_id=5):
    return {'id': comment_id, 'user': {'login': login}, 'body': body}


class MatchPostedTests(unittest.TestCase):
    def test_formal_claim_matches_its_exact_comment(self):
        for name, claim in (
                ('unkinded', _claim()),
                ('formal', _claim(review_kind='formal')),
                ('security', _claim(review_kind='security', version=91))):
            with self.subTest(name):
                comment = _comment(TEXT)
                self.assertEqual(
                    review_dispatch._match_posted(
                        [comment], LOGIN, TEXT, BINDING, claim),
                    (comment, False, False))
                self.assertEqual(
                    review_dispatch._match_posted(
                        [comment, _comment(TEXT, comment_id=6)], LOGIN, TEXT,
                        BINDING, claim),
                    (comment, False, True))
                self.assertEqual(
                    review_dispatch._match_posted([], LOGIN, TEXT, BINDING, claim),
                    (None, False, False))

    def test_verdict_path_gets_the_classified_version_and_head(self):
        for kind, claim, expected_version in (
                ('security', _claim(review_kind='security', version=91), 91),
                ('formal', _claim(review_kind='formal', version=1), 1),
                ('formal', _claim(version=2), 2)):
            with self.subTest(kind=kind, version=expected_version):
                finder = Mock(return_value=('found', False, False))
                ruling = Mock(side_effect=AssertionError('ruling path'))
                with patch.object(review_dispatch, '_find_posted_verdict', finder), \
                        patch.object(review_dispatch, '_find_posted_ruling', ruling):
                    result = review_dispatch._match_posted(
                        ['c'], LOGIN, TEXT, BINDING, claim)
                self.assertEqual(result, ('found', False, False))
                finder.assert_called_once_with(
                    ['c'], LOGIN, TEXT, BINDING,
                    version=expected_version, head=HEAD, kind=kind)

    def test_ruling_claim_takes_the_ruling_path(self):
        finder = Mock(return_value=('ruling', False, False))
        verdict = Mock(side_effect=AssertionError('verdict path'))
        with patch.object(review_dispatch, '_find_posted_ruling', finder), \
                patch.object(review_dispatch, '_find_posted_verdict', verdict):
            result = review_dispatch._match_posted(
                ['c'], LOGIN, TEXT, BINDING, _ruling())
        self.assertEqual(result, ('ruling', False, False))
        finder.assert_called_once_with(
            ['c'], LOGIN, TEXT, BINDING, finding_id='F1', pr=PR, head=HEAD,
            review_version=1)

    def test_unknown_kind_or_version_matches_nothing_and_is_a_conflict(self):
        unknown = dict(UNKNOWN_KIND_CLAIMS)
        unknown['version 0'] = lambda: _claim(review_kind='formal', version=0)
        unknown['version 10000'] = lambda: _claim(review_kind='formal',
                                                  version=10000)
        unknown['not a dict'] = lambda: None
        unknown['a list'] = lambda: [_claim()]
        unknown.update(('non-dict ' + name, build)
                       for name, build in NON_DICT_CLAIMS.items())
        for name, build in unknown.items():
            with self.subTest(name):
                verdict = Mock(side_effect=AssertionError('verdict path'))
                ruling = Mock(side_effect=AssertionError('ruling path'))
                with patch.object(review_dispatch, '_find_posted_verdict',
                                  verdict), \
                        patch.object(review_dispatch, '_find_posted_ruling',
                                     ruling):
                    result = review_dispatch._match_posted(
                        [_comment(TEXT)], LOGIN, TEXT, BINDING, build())
                self.assertEqual(result, (None, True, False))

    def test_unknown_claim_never_counts_as_already_posted(self):
        # The exact comment is there, but an unknown claim is never matched.
        comment = _comment(TEXT)
        for name, build in UNKNOWN_KIND_CLAIMS.items():
            with self.subTest(name):
                match, conflict, duplicate = review_dispatch._match_posted(
                    [comment], LOGIN, TEXT, BINDING, build())
                self.assertIsNone(match)
                self.assertIs(conflict, True)
                self.assertIs(duplicate, False)

    def test_each_claim_is_classified_by_itself(self):
        # An unknown claim's answer does not change a recognised claim's answer.
        comment = _comment(TEXT)
        before = review_dispatch._match_posted(
            [comment], LOGIN, TEXT, BINDING, _claim())
        for build in UNKNOWN_KIND_CLAIMS.values():
            review_dispatch._match_posted([comment], LOGIN, TEXT, BINDING, build())
        self.assertEqual(
            review_dispatch._match_posted([comment], LOGIN, TEXT, BINDING, _claim()),
            before)
        self.assertEqual(before, (comment, False, False))


if __name__ == '__main__':
    unittest.main()
