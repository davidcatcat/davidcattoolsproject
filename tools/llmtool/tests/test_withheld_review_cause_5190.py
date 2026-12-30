"""#5190: a withheld review keeps the text-free cause of the refusal on its claim.

Test data rule (Owner #763 A): no value here looks like a credential. A plain
marker word stands for refused text: the sensitive detector and the locator of
rule names and lines are replaced by ones that look for that word, and the real
screen, dispatch and Task store run around them.
"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import high_debug, review_dispatch, task_store, task_submission_cli
from llmtool.errors import LLMToolError

# Reused as a module, so that its TestCase classes are not collected here.
import test_review_dispatch as base

_MARK = 'moonmark'
_RULE = 'keyword_assign'
_REFUSED = f'first line\nlantern {_MARK}\nplain\nharbour {_MARK}'
_PLACES = {'kind': 'SENSITIVE_PATTERN', 'places': [[_RULE, 2], [_RULE, 4]], 'total': 2}
_UNKNOWN = {'kind': 'UNKNOWN'}
_INVALID = 'REVIEW_DISPATCH_CLAIM_INVALID'
_FIXED = 'REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID'


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


def _mark_hits(text):
    return [(_RULE, number) for number, line in enumerate(text.split('\n'), 1)
            if _MARK in line]


class _Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self._start(patch.dict(os.environ, {
            'HOME': str(self.root), 'XDG_CONFIG_HOME': str(self.root / '.config'),
            'XDG_STATE_HOME': str(self.root / '.state')}))
        self.store, self.task_id = base._real_store(self.root / 'tasks')

    def _start(self, patcher):
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _claims(self):
        # A new store object reads the record back from disk.
        store = task_store.TaskStore(self.root / 'tasks')
        return store.get(self.task_id)['review_dispatch_claim']


class WithheldCauseDispatchTests(_Case):
    def setUp(self):
        super().setUp()
        self._start(patch.object(task_submission_cli, '_emitted_sensitive',
                                 side_effect=lambda text: _MARK in text))
        self.hits = self._start(patch.object(high_debug, '_screen_hits',
                                             side_effect=_mark_hits))
        self.runs = 0

    def _dispatch(self, text, *, kind='formal', version=1):
        preflight = (self.task_id, SimpleNamespace(root='/repo/executor',
                                                   common_dir='/repo/.git'),
                     base.HEAD, 'e' * 40, 'codex-reviewer')

        def run(**_kwargs):
            self.runs += 1
            return {'thread_id': '0123456789abcdef', 'review_text': text,
                    'verdict': 'PASS'}

        with patch.object(review_dispatch, '_preflight', return_value=preflight), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch('llmtool.review_result.security_required',
                      return_value=kind == 'security'), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root='/repo/reviewer')):
            return review_dispatch.dispatch_review(
                store=self.store, task_id=self.task_id, executor_task='executor-d6',
                pr_number=42, version=version, kind=kind,
                github_get=base._no_rule_files_github_get(),
                create_d6=lambda **_: None, bind_session=lambda **_: None,
                prompt_renderer=lambda *_: 'prompt', codex_runner=run)

    def _assert_withheld(self, answer, cause):
        self.assertEqual(answer['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
        self.assertEqual(answer['verdict'], 'BLOCKED')
        self.assertEqual(answer['withheld_cause'], cause)
        claim = self._claims()[-1]
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['review_result']['verdict'], 'BLOCKED')
        self.assertEqual(claim['review_result']['review_text'], '')
        self.assertEqual(claim['withheld_cause'], cause)

    def test_the_answer_shows_the_cause_fresh_and_on_a_replay(self):
        for count, (kind, version) in enumerate((('security', 91), ('formal', 1)), 1):
            with self.subTest(kind=kind):
                for _ in range(2):
                    self._assert_withheld(
                        self._dispatch(_REFUSED, kind=kind, version=version), _PLACES)
                self.assertEqual(self.runs, count)

    def test_each_other_reason_has_its_own_kind(self):
        for version, (text, kind) in enumerate((
                ('plain\u200btext', 'CONTROL_CHARACTER'),
                ('plain\x07text', 'CONTROL_CHARACTER'),
                ('a' * 65537, 'TEXT_TOO_LARGE'),
                (' \n', 'TEXT_EMPTY'),
                ('plain\ud800text', 'TEXT_INVALID'),
                (None, 'TEXT_INVALID')), 1):
            with self.subTest(kind=kind, version=version):
                self._assert_withheld(self._dispatch(text, version=version),
                                      {'kind': kind})

    def test_places_are_bounded_and_no_place_is_said(self):
        self._assert_withheld(
            self._dispatch('\n'.join([_MARK] * 40)),
            {'kind': 'SENSITIVE_PATTERN', 'total': 40,
             'places': [[_RULE, line] for line in range(1, 33)]})
        self.hits.side_effect = lambda _text: []
        self._assert_withheld(self._dispatch(_REFUSED, version=2),
                              {'kind': 'SENSITIVE_PATTERN', 'places': [], 'total': 0})

    def test_a_failure_while_finding_the_cause_is_kind_unknown(self):
        def fail(text):
            raise RuntimeError(text)

        for version, fake in enumerate((
                fail, lambda _text: None, lambda text: [(text, 1)]), 1):
            with self.subTest(version=version):
                self.hits.side_effect = fake
                self._assert_withheld(self._dispatch(_REFUSED, version=version), _UNKNOWN)

    def _assert_no_refused_text(self, shown):
        digest = hashlib.sha256(_REFUSED.encode('utf-8')).hexdigest()
        for part in (_MARK, 'lantern', 'harbour', 'first line', digest):
            self.assertNotIn(part, shown)

    def test_no_refused_text_is_stored_answered_or_in_an_error(self):
        shown = [json.dumps(self._dispatch(_REFUSED)) for _ in range(2)]
        write = self.store.compare_and_update

        def refuse_result(task_id, **changes):
            if changes['review_dispatch_claim'][-1]['state'] == 'COMPLETED':
                raise LLMToolError('refused write')
            return write(task_id, **changes)

        with patch.object(self.store, 'compare_and_update', side_effect=refuse_result), \
                self.assertRaises(LLMToolError) as raised:
            self._dispatch(_REFUSED, version=2)
        error = raised.exception
        shown += [str(error), repr(error.args), repr(vars(error))]
        self.assertNotIn('withheld_cause', self._claims()[-1])
        files = [path for path in self.root.rglob('*') if path.is_file()]
        self.assertTrue(files)
        shown += [path.read_text(encoding='utf-8') for path in files]
        for text in shown:
            self._assert_no_refused_text(text)


class WithheldCauseStoreTests(_Case):
    def _write(self, claim):
        self.store.compare_and_update(
            self.task_id,
            expected={'record_sha256': self.store.get(self.task_id)['record_sha256']},
            review_dispatch_claim=[claim])

    def _refused(self, claim, code):
        before = self.store.get(self.task_id)
        with self.assertRaises(LLMToolError) as raised:
            self._write(claim)
        self.assertEqual(raised.exception.task_store_error_code, code)
        self.assertEqual(self.store.get(self.task_id), before)

    def _claimed(self):
        claim = dict(base._claim(), account_mode='CODEX_CLI')
        self._write(claim)
        return claim

    def _completed(self, claim, *, verdict='BLOCKED', text='', **extra):
        task = self.store.get(self.task_id)
        return dict(claim, state='COMPLETED', native_session_id='native-1', review_result={
            'task_id': self.task_id, 'run_id': task['run_id'],
            'contract_digest': task['task_binding']['contract_digest'],
            'head': base.HEAD, 'verdict': verdict, 'review_text': text}, **extra)

    def test_any_other_claim_is_refused(self):
        self._refused(dict(base._claim(), withheld_cause=_UNKNOWN), _INVALID)
        claim = self._claimed()
        for other in (
                dict(claim, state='UNKNOWN', withheld_cause=_UNKNOWN),
                dict(claim, state='DISPATCHED', native_session_id='native-1',
                     withheld_cause=_UNKNOWN),
                self._completed(claim, text='a finding', withheld_cause=_UNKNOWN),
                self._completed(claim, verdict='FAIL', withheld_cause=_UNKNOWN)):
            with self.subTest(state=other['state']):
                self._refused(other, _INVALID)

    def test_a_ruling_claim_is_refused(self):
        claim = self._completed(base._claim(), withheld_cause=_UNKNOWN)
        self.assertTrue(task_store._valid_review_withheld_cause(claim))
        self.assertFalse(task_store._valid_review_withheld_cause(
            dict(claim, purpose='dispute_ruling')))

    def test_an_unknown_shape_kind_or_rule_is_refused(self):
        claim = self._claimed()
        for cause in (
                None, {}, {'kind': 'OTHER'}, {'kind': ['UNKNOWN']},
                {'kind': 'UNKNOWN', 'note': 'x'}, {'kind': 'SENSITIVE_PATTERN'},
                dict(_PLACES, bytes=9), dict(_PLACES, total=3), dict(_PLACES, total=2.0),
                dict(_PLACES, places=[['other_rule', 2]], total=1),
                dict(_PLACES, places=[[_RULE, True]], total=1),
                dict(_PLACES, places=[[_RULE, 0]], total=1),
                dict(_PLACES, places=[[_RULE, '2']], total=1),
                dict(_PLACES, places=[[_RULE, 2, 'x']], total=1),
                dict(_PLACES, places=[[_RULE, 2]] * 33, total=33)):
            with self.subTest(cause=cause):
                self._refused(self._completed(claim, withheld_cause=cause), _INVALID)

    def test_the_entry_never_changes_after_the_result(self):
        stored = self._completed(self._claimed(), withheld_cause=_PLACES)
        self._write(stored)
        self.assertEqual(self._claims(), [stored])
        without = {key: value for key, value in stored.items() if key != 'withheld_cause'}
        for later in (dict(stored, withheld_cause=_UNKNOWN), without):
            self._refused(later, _FIXED)

    def test_a_claim_without_the_entry_reads_as_before_and_never_gains_one(self):
        stored = self._completed(self._claimed())
        self._write(stored)
        self.assertEqual(self._claims(), [stored])
        answer = review_dispatch._review_return(stored)
        self.assertEqual(answer['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
        self.assertNotIn('withheld_cause', answer)
        self._refused(dict(stored, withheld_cause=_UNKNOWN), _FIXED)

    def test_every_rule_of_the_helper_is_known(self):
        names = {name for name, _pattern in high_debug._SCREEN_RULES}
        self.assertEqual(task_store.WITHHELD_RULES,
                         names | {'unclassified', 'jwt', 'url_userinfo'})


if __name__ == '__main__':
    unittest.main()
