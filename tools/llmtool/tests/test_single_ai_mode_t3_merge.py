"""#3830 T3: the merge gate's same-family check, and the merge and advance results.

Design note docs/design/single-ai-mode-3830.md sections 3.6 and 4.4. Tests set
the mode by replacing its reader (``single_ai_mode.enabled``), never by editing
the repository policy.json. The writer families of the head are injected
(``task_completion._head_writer_families``). The formal review setting (#4139)
is injected too. No credential-shaped string is used. No subprocess, no network.
"""

import unittest
from unittest.mock import Mock, patch

from llmtool import (formal_review_setting, review_repair, same_family_verdict,
                     single_ai_mode, task_advance, task_completion)

import test_task_advance as advance_fixture


HEAD = advance_fixture.HEAD
MAIN_SHA = advance_fixture.MAIN_SHA
CLAUDE = frozenset({'claude'})
CODEX = frozenset({'codex'})
FIELD = same_family_verdict.FIELD
FOUND = {'author': 'claude', 'reviewer': 'claude'}
LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=claude reviewer=claude'
COMMENT_FIELD = 'same_family_review=author:claude,reviewer:claude'
MODE_OFF = task_advance.MERGE_SAME_FAMILY_MODE_OFF
LABEL_MISSING = task_advance.MERGE_SAME_FAMILY_LABEL_MISSING
LINUX = 'check (Linux 3.14)'
MACOS = 'check (macOS 3.13)'


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def _text(label=LABEL, security=False):
    """A Claude PASS text; the label, when given, is line 5 (the PASS place)."""
    kind = 'security_review_verdict' if security else 'review_verdict'
    lines = [f'<!-- activity: type={kind} actor=Claude status=PASS -->',
             'Verdict: PASS placeholder', 'ACCEPT placeholder',
             'LLMTOOL-REVIEW-BINDING placeholder']
    return '\n'.join(lines + ([label] if label else []) + ['Evidence: e'])


def _formal(text=None):
    """A counted formal PASS claim at version 1; no text is a Claude comment-only claim."""
    result = {'verdict': 'PASS'}
    if text is not None:
        result['review_text'] = text
    return {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
            'review_result': result}


FORMAL_EVENT = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                'outcome': 'REVIEW_PASS'}


def _security(text):
    return {'pr': 17, 'head_sha': HEAD, 'version': 91, 'review_kind': 'security',
            'state': 'COMPLETED',
            'review_result': {'verdict': 'PASS', 'head': HEAD, 'review_text': text}}


def _ready_completion():
    return {'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
            'evidence': {'result': {'result_head': HEAD},
                         'review_pr_ci': {'pr_number': 17, 'head_sha': HEAD}}}


def _mode(on):
    return patch.object(single_ai_mode, 'enabled', return_value=on)


def _families(value):
    return patch.object(task_completion, '_head_writer_families', return_value=value)


def _merge(claims, *, events=(FORMAL_EVENT,), plan=False, owner_exception=None,
           required=True, completion=None):
    """Run task_advance._merge_once; return (result, gh calls, store writes)."""
    pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
          'mergeable': True, 'labels': [{'name': 'mac-ci'}]}
    runs = [advance_fixture.check_run(1, name=LINUX),
            advance_fixture.check_run(2, name=MACOS)]
    record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
              'review_dispatch_claim': claims}
    if completion is not None:
        record['completion'] = completion
    calls, updates = [], []

    def github_get(path):
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': len(runs), 'check_runs': runs}
        if path == 'pulls/17/files?per_page=100':
            return [{'filename': 'tools/llmtool/llmtool/module.py'}]
        if path == 'pulls/17':
            return pr
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path == f'compare/{MAIN_SHA}...{HEAD}':
            return {'status': 'ahead'}
        if path.endswith('/comments?per_page=100'):
            return []
        raise AssertionError(f'unexpected read: {path}')

    class Store:
        def compare_and_update(self, *args, **kwargs):
            updates.append((args, kwargs))

    def gh_runner(_root, args):
        calls.append(list(args))
        return type('Result', (), {'returncode': 0})()

    with patch.object(formal_review_setting, 'required', return_value=required), \
         patch.object(formal_review_setting, 'security_gate_code', return_value=None), \
         patch('llmtool.owner_exception.verify', return_value=(None, {'head': HEAD})):
        result = task_advance._merge_once(
            store=Store(), record=record, number=17, head=HEAD, pr=pr,
            events=list(events), github_get=github_get, gh_runner=gh_runner,
            root='/repo', owner_exception=owner_exception,
            **({'plan': True} if plan else {}))
    return result, calls, updates


class _Asserts(unittest.TestCase):
    def assert_refused(self, outcome, code):
        result, calls, updates = outcome
        self.assertEqual((result['step'], result['codes']), ('MERGE_REFUSED', [code]))
        self.assertEqual(calls, [])
        self.assertEqual(updates, [])

    def assert_merged(self, outcome):
        result, calls, _updates = outcome
        self.assertEqual(result['step'], 'MERGED', result)
        self.assertEqual(sum(call[:2] == ['pr', 'merge'] for call in calls), 1)
        return next(call for call in calls if call[:2] == ['pr', 'comment'])[-1]


class ModeOffTests(_Asserts):
    def test_a_labelled_counted_pass_refuses_and_nothing_is_written(self):
        cases = (('formal', [_formal(_text())]),
                 ('security', [_formal(), _security(_text(security=True))]))
        for name, claims in cases:
            with self.subTest(case=name), _mode(False):
                self.assert_refused(_merge(claims), MODE_OFF)

    def test_owner_exception_still_refuses_a_labelled_security_pass(self):
        with _mode(False):
            self.assert_refused(
                _merge([_security(_text(security=True))], events=(),
                       owner_exception='exception-reference'), MODE_OFF)

    def test_formal_review_not_required_still_refuses_a_labelled_security_pass(self):
        with _mode(False):
            self.assert_refused(
                _merge([_security(_text(security=True))], events=(), required=False,
                       completion=_ready_completion()), MODE_OFF)

    def test_formal_review_not_required_and_no_label_merges_as_on_main(self):
        families, reviewer = Mock(), Mock()
        with _mode(False), \
             patch.object(task_completion, '_head_writer_families', families), \
             patch.object(review_repair, 'claim_reviewer', reviewer):
            outcome = _merge([_security(_text(label=None, security=True))], events=(),
                             required=False, completion=_ready_completion())
        comment = self.assert_merged(outcome)
        self.assertIn('formal_review=not_required', comment)
        self.assertNotIn('same_family_review', comment)
        self.assertNotIn(FIELD, outcome[0]['result'])
        families.assert_not_called()
        reviewer.assert_not_called()


class ModeOnTests(_Asserts):
    def test_an_unlabelled_same_family_security_pass_refuses(self):
        with _mode(True), _families(CLAUDE):
            self.assert_refused(
                _merge([_formal(), _security(_text(label=None, security=True))]),
                LABEL_MISSING)

    def test_cross_family_passes_are_as_with_the_mode_off(self):
        claims = [_formal(_text(label=None)), _security(_text(label=None, security=True))]
        with _mode(False):
            off = _merge(claims)
        with _mode(True), _families(CODEX):
            on = _merge(claims)
        self.assert_merged(on)
        self.assertEqual(on[0], off[0])
        self.assertEqual(on[1], off[1])
        self.assertNotIn(FIELD, on[0]['result'])


class PlanTests(_Asserts):
    def test_a_plan_gives_the_real_refusal_or_step_and_writes_nothing(self):
        cases = (
            ('mode off, labelled', False, [_formal(_text())]),
            ('mode on, unlabelled', True, [_formal(_text(label=None))]),
            ('mode on, labelled', True, [_formal(_text())]),
        )
        for name, on, claims in cases:
            with self.subTest(case=name), _mode(on), _families(CLAUDE):
                planned = _merge(claims, plan=True)
                real = _merge(claims)
                self.assertEqual((planned[0]['step'], planned[0]['codes']),
                                 (real[0]['step'], real[0]['codes']))
                self.assertEqual((planned[1], planned[2]), ([], []))


class AdvanceResultTests(unittest.TestCase):
    """The merge result, the provenance comment and the final advance result."""

    LINUX_RUN = advance_fixture.TaskAdvanceMergeCurrentMainTests.LINUX
    MACOS_RUN = advance_fixture.TaskAdvanceMergeCurrentMainTests.MACOS

    def advance(self, families, label=LABEL):
        record = advance_fixture.base_record(
            record_sha256='r' * 64, review_dispatch_claim=[_formal(_text(label=label))],
            completion_events=[dict(FORMAL_EVENT)])
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'mergeable_state': 'clean',
              'labels': [{'name': 'mac-ci'}]}
        check_runs = [self.LINUX_RUN, self.MACOS_RUN]
        calls = []

        class Store:
            def get(self, _task_id):
                return record

            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                pass

        def github_get(path):
            if path == 'branches/main':
                return {'commit': {'sha': MAIN_SHA}}
            if path.startswith('compare/'):
                return {'status': 'ahead'}
            if path.startswith('commits/'):
                return {'total_count': len(check_runs), 'check_runs': check_runs}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path == 'pulls/17':
                return pr
            return []

        def gh_runner(_root, args):
            calls.append(args)
            return type('R', (), {'returncode': 0})()

        with _mode(True), _families(families), \
             patch.object(formal_review_setting, 'required', return_value=True), \
             patch.object(task_advance, '_d6_snapshot', return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17, merge=True,
                github_get=github_get, merge_gh_runner=gh_runner)
        comment = next(call for call in calls if call[:2] == ['pr', 'comment'])[-1]
        return result, comment

    def test_an_accepted_same_family_pass_is_named_in_all_three(self):
        result, comment = self.advance(CLAUDE)
        self.assertEqual(result['step'], 'MERGED', result)
        self.assertEqual(result['result'][FIELD], FOUND)
        self.assertEqual(result[FIELD], FOUND)
        self.assertIn(COMMENT_FIELD, comment)

    def test_a_cross_family_pass_names_none(self):
        result, comment = self.advance(CODEX, label=None)
        self.assertEqual(result['step'], 'MERGED', result)
        self.assertNotIn(FIELD, result['result'])
        self.assertNotIn(FIELD, result)
        self.assertNotIn('same_family_review', comment)


if __name__ == '__main__':
    unittest.main()
