"""#3243: high-debug --failed-corrections counts across the continues chain."""
import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import high_debug
from llmtool.errors import LLMToolError

ROOT_TASK = 'a' * 32
PSC_TASK = 'b' * 32
MISSING_TASK = 'f' * 32
HEAD = 'a' * 40
PR = 3232
FAMILY = 'pr-3232'
EC2_FAMILY = 'pr-3232-ec2'
REPORT = ''.join('## ' + heading + '\nDetails.\n'
                 for heading in high_debug.REPORT_SECTIONS) + 'RCA_CONFIRMED'
FINDINGS = 'Finding: F1 [High] synthetic.py:1 synthetic finding\n'


def review_claim(*, task_id=PSC_TASK, head=HEAD, verdict='FAIL',
                 text=FINDINGS, executor='executor', pr=PR):
    """A formal review claim shaped like the recorded dispatch result."""
    return {'review_kind': 'formal', 'executor_task': executor, 'pr': pr, 'version': 1,
            'head_sha': head, 'state': 'COMPLETED',
            'updated_at': '2026-12-03T00:00:00Z',
            'review_result': {'task_id': task_id, 'head': head,
                              'verdict': verdict, 'review_text': text}}


def remote_receipt(result='FAIL', *, task_id=PSC_TASK, head=HEAD, executor='executor'):
    """A stored remote-test receipt: the real fields plus the store's bookkeeping."""
    receipt = {
        'result': result,
        'exit_code': 0 if result == 'PASS' else 1,
        'source_sha': head,
        'tree': 'b' * 40,
        'fetch_head': head,
        'modules': ['test_high_debug_chain_count_3243'],
        'identity': {'uid': 1000},
        'started_at': '2026-12-03T00:00:00Z',
        'ended_at': '2026-12-03T00:01:00Z',
        'elapsed_s': 60.0,
        'ran_total': 1,
        'final': ['OK'] if result == 'PASS' else ['FAILED (failures=1)'],
        'failures': ([] if result == 'PASS' else
                     ['test_high_debug_chain_count_3243']),
        'log_bytes': 10,
        'log_sha256': 'c' * 64,
        'remote_log_path': None,
    }
    if result != 'PASS':
        receipt['failure_excerpt'] = 'FAIL: test_x (synthetic.Case)\nAssertionError\n'
    receipt.update(task_id=task_id, run_id='b' * 32, executor_task=executor,
                   pm_session='c' * 32, command_digest='d' * 64,
                   receipt_digest=hashlib.sha256(
                       json.dumps(receipt, sort_keys=True).encode('utf-8')).hexdigest())
    return receipt


class _ChainStore:
    def __init__(self, records, *, task_ids_error=None):
        self.records = {task_id: dict(record) for task_id, record in records.items()}
        self.task_ids_error = task_ids_error
        self.events = []

    def task_ids(self):
        if self.task_ids_error is not None:
            raise self.task_ids_error
        return sorted(self.records)

    def get(self, task_id):
        if task_id not in self.records:
            raise KeyError(task_id)
        return copy.deepcopy(self.records[task_id])

    @staticmethod
    def _completion_now():
        return '2026-12-03T00:00:00Z'

    def append_high_debug(self, task_id, entry):
        self.records[task_id].setdefault('high_debug', []).append(entry)

    def finalize_high_debug(self, task_id, index, entry):
        self.records[task_id]['high_debug'][index] = entry

    def record_completion_event(self, _task_id, **event):
        self.events.append(event)
        return {'created': True}


def _task_record(task_id, *, repair_claims, continues=None, claims=None, receipts=None):
    record = {
        'task_id': task_id,
        'run_id': 'b' * 32,
        'review_repair_claims': list(repair_claims),
        'high_debug': [],
        'completion': {'executor_task_id': 'executor',
                       'evidence': {'common_dir': '/tmp/ignored'}},
    }
    if continues is not None:
        record['continues'] = continues
    if claims is not None:
        record['review_dispatch_claim'] = claims
    if receipts is not None:
        record['remote_test_receipts'] = receipts
    return record


class ChainCountTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.root = self.tmp / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        patches = (
            patch.object(high_debug, '_post_github_record', return_value=True),
            patch.object(high_debug.task_store, 'default_root',
                         return_value=self.tmp / 'tasks'),
            patch.object(high_debug, '_debug_rules',
                         return_value=('RULES stub\n', 'c' * 64)),
            patch.object(high_debug.worker_dispatch, 'evaluate',
                         return_value=SimpleNamespace(allowed=True)),
            patch.object(high_debug.task_completion, 'collect_git_snapshot',
                         return_value=SimpleNamespace(head=HEAD)),
            patch.object(high_debug, '_d6_taken', return_value=False),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def runner(self, *, prompt, cwd, output_path):
        Path(output_path).write_text(REPORT, encoding='utf-8')
        return subprocess.CompletedProcess([], 0, stdout=b'', stderr=b'')

    def invoke(self, store, *, task_id=PSC_TASK, family=FAMILY,
               failed_corrections=3, runner=None, create=None):
        registration = SimpleNamespace(
            result_sha=HEAD, root=str(self.root), common_dir=str(self.root / '.git'))
        create = create or Mock(return_value=str(self.root))
        runner = runner or self.runner
        with redirect_stdout(StringIO()):
            high_debug.run_high_debug(
                store=store, task_id=task_id, executor_task='executor',
                pr_number=PR, family=family,
                failed_corrections=failed_corrections,
                runner=runner, create_d6=create, repo_root=str(self.root),
                read_registration=lambda *_args, **_kwargs: registration)

    def assert_argument_invalid(self, store, *, task_id=PSC_TASK, family=FAMILY,
                                failed_corrections=4):
        create, runner = Mock(), Mock()
        with self.assertRaises(LLMToolError) as caught:
            self.invoke(store, task_id=task_id, family=family,
                        failed_corrections=failed_corrections,
                        create=create, runner=runner)
        self.assertEqual(caught.exception.high_debug_code, 'HIGH_DEBUG_ARGUMENT_INVALID')
        self.assertEqual(store.records[task_id]['high_debug'], [])
        create.assert_not_called()
        runner.assert_not_called()

    def test_psc_task_admitted_with_chain_total(self):
        store = _ChainStore({
            ROOT_TASK: _task_record(
                ROOT_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2),
            PSC_TASK: _task_record(
                PSC_TASK, continues=ROOT_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}],
                claims=[review_claim(task_id=PSC_TASK)]),
        })
        self.invoke(store, task_id=PSC_TASK, family=FAMILY, failed_corrections=3)
        self.assertEqual(
            [entry['status'] for entry in store.records[PSC_TASK]['high_debug']],
            ['RCA_CONFIRMED'])

    def test_psc_task_refused_above_chain_total(self):
        store = _ChainStore({
            ROOT_TASK: _task_record(
                ROOT_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2),
            PSC_TASK: _task_record(
                PSC_TASK, continues=ROOT_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}],
                claims=[review_claim(task_id=PSC_TASK)]),
        })
        self.assert_argument_invalid(
            store, task_id=PSC_TASK, family=FAMILY, failed_corrections=4)

    def test_alone_task_behaves_as_before(self):
        store = _ChainStore({
            ROOT_TASK: _task_record(
                ROOT_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2 +
                [{'family': 'other-family', 'pr': 99}],
                claims=[review_claim(task_id=ROOT_TASK)]),
        })
        self.assert_argument_invalid(
            store, task_id=ROOT_TASK, family=FAMILY, failed_corrections=3)
        self.invoke(store, task_id=ROOT_TASK, family=FAMILY, failed_corrections=2)
        self.assertEqual(
            [entry['status'] for entry in store.records[ROOT_TASK]['high_debug']],
            ['RCA_CONFIRMED'])

    def test_ec2_family_counts_across_chain(self):
        store = _ChainStore({
            ROOT_TASK: _task_record(
                ROOT_TASK,
                repair_claims=[{'family': EC2_FAMILY, 'pr': PR}] * 2),
            PSC_TASK: _task_record(
                PSC_TASK, continues=ROOT_TASK,
                repair_claims=[{'family': EC2_FAMILY, 'pr': PR}],
                receipts=[remote_receipt('FAIL', task_id=PSC_TASK)]),
        })
        self.assert_argument_invalid(
            store, task_id=PSC_TASK, family=EC2_FAMILY, failed_corrections=4)
        self.invoke(store, task_id=PSC_TASK, family=EC2_FAMILY, failed_corrections=3)
        self.assertEqual(
            [entry['status'] for entry in store.records[PSC_TASK]['high_debug']],
            ['RCA_CONFIRMED'])

    def test_chain_read_doubt_refuses_argument_invalid(self):
        missing_predecessor = _ChainStore({
            PSC_TASK: _task_record(
                PSC_TASK, continues=MISSING_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2,
                claims=[review_claim(task_id=PSC_TASK)]),
        })
        self.assert_argument_invalid(
            missing_predecessor, task_id=PSC_TASK, family=FAMILY,
            failed_corrections=2)

        unreadable_store = _ChainStore({
            PSC_TASK: _task_record(
                PSC_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2,
                claims=[review_claim(task_id=PSC_TASK)]),
        }, task_ids_error=RuntimeError('store unavailable'))
        self.assert_argument_invalid(
            unreadable_store, task_id=PSC_TASK, family=FAMILY,
            failed_corrections=2)

        class _NoTaskIdsStore:
            def __init__(self, records):
                self._inner = _ChainStore(records)
                self.records = self._inner.records

            def get(self, task_id):
                return self._inner.get(task_id)

        without_task_ids = _NoTaskIdsStore({
            PSC_TASK: _task_record(
                PSC_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2,
                claims=[review_claim(task_id=PSC_TASK)]),
        })
        self.assert_argument_invalid(
            without_task_ids, task_id=PSC_TASK, family=FAMILY,
            failed_corrections=2)

        class _NonCallableTaskIdsStore(_ChainStore):
            task_ids = None

        non_callable_task_ids = _NonCallableTaskIdsStore({
            PSC_TASK: _task_record(
                PSC_TASK,
                repair_claims=[{'family': FAMILY, 'pr': PR}] * 2,
                claims=[review_claim(task_id=PSC_TASK)]),
        })
        self.assert_argument_invalid(
            non_callable_task_ids, task_id=PSC_TASK, family=FAMILY,
            failed_corrections=2)


if __name__ == '__main__':
    unittest.main()
