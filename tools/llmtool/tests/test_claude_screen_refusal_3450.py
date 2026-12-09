"""#3450: a Claude result the store refuses as sensitive is recorded like AGY's.

Every case drives the real path: a fake Claude CLI process goes through the
real run_route and ClaudeRoute parser in a real temporary Git D6, then the real
run_task_claude_delegate and a real TaskStore in a temporary directory, and the
record is read back. The harness is the one of test_claude_failure_evidence.

Test data rule (Owner #763 A): no value here looks like a credential. The diff
is plain code. The store's output check and the rule-and-line locator are
injected (mocked) to report one hit, and the plain marker word in the added
line stands for the refused text; the tests check that it is stored nowhere.
"""

import contextlib
import hashlib
import json
import sys
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import high_debug
from llmtool import task_completion
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import new_id

try:
    import review_trust_fixture
    import test_claude_failure_evidence as evidence
    import worker_policy_fixture
except ImportError:
    from tests import review_trust_fixture
    from tests import test_claude_failure_evidence as evidence
    from tests import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


_MARK = 'lantern'
_OUTSIDE_TARGET = '../synthetic-outside-note.txt'
_DIFF = (
    'diff --git a/src.py b/src.py\n'
    '--- a/src.py\n'
    '+++ b/src.py\n'
    '@@ -1 +1 @@\n'
    '-before\n'
    '+colour = ' + _MARK + '\n'
)
# Output line 6 of _DIFF is its only added line.
_HIT_LINE = 6
_RULE = 'keyword_assign'
_REF = 'https://github.com/example/project/issues/3450#issuecomment-1'
_RECORD_KEYS = {'code', 'source', 'hits', 'omitted', 'bytes', 'recorded_at',
                'disposition', 'total', 'hits_sha256', 'source_sha256', 'd6',
                'refusal_id'}


class ClaudeScreenRefusalTests(unittest.TestCase):
    # The real harness of the Claude failure-evidence tests (not its tests).
    _d6 = evidence.ClaudeFailureEvidenceTests._d6
    _store = evidence.ClaudeFailureEvidenceTests._store
    _run = evidence.ClaudeFailureEvidenceTests._run

    def _diff_patch(self):
        return patch.object(task_completion, '_worktree_diff',
                            return_value=(['src.py'], _DIFF.encode('utf-8')))

    def _refused_run(self, **options):
        """One real run whose diff the store's output check refuses."""
        real = task_store_module._emitted_sensitive

        def screen(text):
            return _MARK in text or real(text)

        with patch.object(task_store_module, '_emitted_sensitive', side_effect=screen), \
                patch.object(high_debug, '_screen_hits', return_value=[(_RULE, 1)]):
            return self._run(evidence._process(0, evidence._cli(), write='src.py'),
                             after_result=(self._diff_patch(),), **options)

    def _record(self, store):
        path = high_debug._screen_location(evidence._TASK_ID, 'developer-output', store.root)
        raw = path.read_text(encoding='utf-8')
        return path, raw, json.loads(raw)

    def test_refused_diff_ends_like_the_agy_route(self):
        status, store, printed = self._refused_run()
        self.assertEqual(status, 1)
        developer = store.get(evidence._TASK_ID)['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE'))
        self.assertEqual(developer['provider_type'], 'claude-cli')
        self.assertEqual(developer['model'], evidence._MODEL)
        self.assertIsNone(developer['artifact'])
        self.assertIsNone(developer['artifact_sha256'])
        view = json.loads(printed.strip().splitlines()[-1])
        self.assertEqual((view['developer']['state'], view['developer']['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE'))

        _path, _raw, record = self._record(store)
        self.assertEqual(set(record), _RECORD_KEYS)
        self.assertEqual((record['code'], record['source']),
                         ('DEVELOPER_OUTPUT_SENSITIVE', 'DEVELOPER_OUTPUT'))
        self.assertEqual(record['hits'], [[_RULE, _HIT_LINE]])
        self.assertEqual((record['total'], record['omitted']), (1, 0))
        self.assertEqual(record['d6'], evidence._EXECUTOR_ID)
        self.assertEqual(record['source_sha256'],
                         hashlib.sha256(_DIFF.encode('utf-8')).hexdigest())
        self.assertIsNone(record['disposition'])

    def test_refused_text_is_stored_nowhere(self):
        status, store, printed = self._refused_run()
        self.assertEqual(status, 1)
        self.assertFalse((Path(store.root) / 'rejected-developer-output').exists())
        record = store.get(evidence._TASK_ID)
        self.assertNotIn('rejected_output_capture', record['developer'])
        shown = [json.dumps(record), printed]
        # Every file the run left beside the D6 (Task record, screen record and
        # its history, any capture) and the printed view.
        base = Path(store.root).parent
        files = [path for path in base.rglob('*')
                 if path.is_file() and 'd6' not in path.relative_to(base).parts[:1]]
        self.assertTrue(files)
        for path in files:
            shown.append(path.read_bytes().decode('utf-8', 'replace'))
        for text in shown:
            self.assertNotIn(_MARK, text)
            self.assertNotIn('colour', text)

    @staticmethod
    def _inject_outside_reads(developer, _value):
        """Stand in for the route's metadata attach so the refusal has one to drop."""
        developer['outside_reads'] = {'count': 1, 'targets': [_OUTSIDE_TARGET]}

    def _assert_outside_reads_absent(self, store, printed):
        record = store.get(evidence._TASK_ID)
        self.assertNotIn('outside_reads', record['developer'])
        shown = [json.dumps(record), printed]
        base = Path(store.root).parent
        files = [path for path in base.rglob('*')
                 if path.is_file() and 'd6' not in path.relative_to(base).parts[:1]]
        self.assertTrue(files)
        for path in files:
            shown.append(path.read_bytes().decode('utf-8', 'replace'))
        for text in shown:
            self.assertNotIn(_OUTSIDE_TARGET, text)

    def test_refused_diff_drops_outside_reads(self):
        with patch.object(submission_cli, '_attach_outside_reads',
                          side_effect=self._inject_outside_reads) as attach:
            status, store, printed = self._refused_run()
        self.assertEqual(status, 1)
        attach.assert_called()
        developer = store.get(evidence._TASK_ID)['developer']
        self.assertEqual(developer['error_code'], 'DEVELOPER_OUTPUT_SENSITIVE')
        self._assert_outside_reads_absent(store, printed)

    def test_unsaved_sensitive_refusal_drops_outside_reads(self):
        with patch.object(submission_cli, '_attach_outside_reads',
                          side_effect=self._inject_outside_reads) as attach, \
                patch.object(submission_cli, '_persist_developer_output_rejection',
                             side_effect=evidence._InjectedFailure('injected')):
            status, store, printed = self._refused_run()
        self.assertEqual(status, 1)
        attach.assert_called()
        developer = store.get(evidence._TASK_ID)['developer']
        self.assertEqual(developer['error_code'], 'CLAUDE_RESULT_PERSISTENCE_REJECTED')
        self._assert_outside_reads_absent(store, printed)

    def test_new_assignment_is_refused_until_the_disposition_is_recorded(self):
        _status, store, _printed = self._refused_run()
        args = Namespace(task_id=new_id(), executor_task=evidence._EXECUTOR_ID)
        with self.assertRaises(LLMToolError) as raised:
            submission_cli._check_delegate_repair_cap(args, store)
        self.assertEqual(
            str(raised.exception),
            'DELEGATE_SCREEN_DISPOSITION_REQUIRED: Task ' + evidence._TASK_ID +
            ' family=developer-output rules=' + _RULE + ' lines=' + str(_HIT_LINE))
        # The refused Task itself cannot be assigned again either.
        with self.assertRaises(LLMToolError):
            submission_cli._check_developer_screen_disposition(
                store, evidence._TASK_ID, store.get(evidence._TASK_ID)['developer'])

        high_debug.record_screen_disposition(
            evidence._TASK_ID, 'developer-output', [(_RULE, _HIT_LINE)],
            'FALSE_POSITIVE', _REF, root=store.root)
        self.assertIsNone(submission_cli._check_developer_screen_disposition(
            store, evidence._TASK_ID, store.get(evidence._TASK_ID)['developer']))

    def test_store_refusal_for_another_reason_is_unchanged(self):
        # The refused write names a store code other than the sensitive one.
        for code in ('TASK_STORE_INVALID', None):
            with self.subTest(code=code):
                named = (contextlib.nullcontext() if code is None else
                         patch.object(evidence._InjectedFailure, 'task_store_error_code',
                                      code, create=True))
                with named:
                    status, store, _printed = self._run(
                        evidence._process(0, evidence._cli(), write='src.py'),
                        refuse_responded=True)
                self.assertEqual(status, 1)
                developer = store.get(evidence._TASK_ID)['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('DEVELOPER_OUTCOME_UNKNOWN',
                                  'CLAUDE_RESULT_PERSISTENCE_REJECTED'))
                self.assertEqual(developer['execution']['status'], 'UNKNOWN')
                self.assertIsNone(developer['artifact'])
                path = high_debug._screen_location(
                    evidence._TASK_ID, 'developer-output', store.root)
                self.assertFalse(path.exists())

    def test_unsaved_refusal_keeps_the_outcome_unknown_record(self):
        # The sensitive refusal itself cannot be written: the old outcome stays.
        with patch.object(submission_cli, '_persist_developer_output_rejection',
                          side_effect=evidence._InjectedFailure('injected')):
            status, store, _printed = self._refused_run()
        self.assertEqual(status, 1)
        developer = store.get(evidence._TASK_ID)['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTCOME_UNKNOWN', 'CLAUDE_RESULT_PERSISTENCE_REJECTED'))
        self.assertEqual(developer['execution']['status'], 'UNKNOWN')
        self.assertIsNone(developer['artifact'])

    def test_accepted_result_is_recorded_as_before(self):
        real = task_store_module._emitted_sensitive

        def screen(text):
            return _MARK in text or real(text)

        with patch.object(task_store_module, '_emitted_sensitive', side_effect=screen):
            status, store, _printed = self._run(
                evidence._process(0, evidence._cli(), write='src.py'))
        self.assertEqual(status, 0)
        developer = store.get(evidence._TASK_ID)['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertIsNone(developer['error_code'])
        self.assertIsNotNone(developer['artifact'])
        path = high_debug._screen_location(evidence._TASK_ID, 'developer-output', store.root)
        self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
