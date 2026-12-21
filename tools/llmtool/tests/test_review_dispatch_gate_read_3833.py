"""#3833: a raising read in the CLI pre-review test gate has its own refusal."""

import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import review_dispatch, task_advance, task_completion, task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError

OWNER = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
TASK = 'a' * 32
RUN = 'b' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
OLD_HEAD = 'e' * 40
PR = 17
FILES_PATH = f'pulls/{PR}/files?per_page=100'
CODE = [{'filename': 'tools/llmtool/llmtool/gate_fixture.py', 'status': 'modified'}]
DETAIL = 'synthetic-detail /fixture/private/location'
UNREADABLE = review_dispatch.REVIEW_REMOTE_TEST_INPUT_UNREADABLE
REQUIRED = review_dispatch.REVIEW_REMOTE_TEST_REQUIRED
ALPHA = 'test_gate_fixture_alpha'
REPAIR_TASK = 'd' * 32


def _receipt():
    """A passing exact-head receipt for the declared module."""
    value = {
        'task_id': TASK, 'run_id': RUN, 'executor_task': EXECUTOR,
        'source_sha': HEAD, 'result': 'PASS', 'modules': [ALPHA],
        'final': ['OK'], 'failures': [], 'ran_total': 1, 'elapsed_s': 1.0,
    }
    value['receipt_digest'] = hashlib.sha256(
        task_advance._json_bytes(value)).hexdigest()
    return value


def _repair_claim():
    return {'repair_task_id': REPAIR_TASK, 'executor_task': EXECUTOR,
            'pr': PR, 'head_sha': HEAD, 'version': 1}


def _record(**changes):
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
        'remote_test_receipts': [],
        'remote_test_outcomes': [],
    }
    record.update(changes)
    return record


def _github(files, **pr_fields):
    pr = dict({'number': PR, 'head': {'sha': HEAD}, 'state': 'open',
               'merged': False, 'changed_files': len(files)}, **pr_fields)

    def get(path):
        if path == f'pulls/{PR}':
            return dict(pr)
        if path == FILES_PATH:
            return [dict(item) for item in files]
        if path == f'git/trees/{HEAD}?recursive=1':
            return {'truncated': False, 'tree': []}
        return []

    return get


class _Store:
    """A read-only Task record that fails selected reads and remembers writes."""

    def __init__(self, record, fail_reads=()):
        self.record = record
        self.fail_reads = set(fail_reads)
        self.reads = 0
        self.writes = []

    def get(self, task_id):
        self.reads += 1
        if task_id != TASK or self.reads in self.fail_reads:
            raise LLMToolError(DETAIL)
        return dict(self.record)

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))

    def update(self, *args, **kwargs):
        self.writes.append((args, kwargs))


class GateReadRefusalTests(unittest.TestCase):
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

    def _run(self, record, get, *, registration=None, fail_reads=(), extra=()):
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', TASK, '--executor-task', EXECUTOR,
            '--pr', str(PR), '--pm-session', OWNER, *extra])
        store = _Store(record, fail_reads)
        if registration is None:
            registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get', side_effect=get), \
                patch.object(review_dispatch, 'dispatch_review',
                             return_value={'state': 'DISPATCHED'}) as dispatch, \
                redirect_stdout(output), redirect_stderr(errors):
            code = task_submission_cli.run_task_review_dispatch(args, store=store)
        self.assertEqual(store.writes, [])
        self.assertEqual(errors.getvalue(), '')
        return SimpleNamespace(code=code, output=output.getvalue(), store=store,
                               dispatch=dispatch, registration=registration)

    def _assert_refused(self, run, code):
        self.assertEqual(run.code, 1)
        run.dispatch.assert_not_called()
        lines = run.output.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {
            'task_id': TASK, 'step': 'REFUSED', 'result': None, 'next': 'REFUSED',
            'codes': [code], 'acked': []})

    def test_new_code_is_defined_once_beside_the_existing_refusal(self):
        self.assertEqual(UNREADABLE, 'REVIEW_REMOTE_TEST_INPUT_UNREADABLE')
        self.assertNotEqual(UNREADABLE, REQUIRED)

    def test_task_record_read_raises(self):
        # The caller check reads the record once; the gate's own read raises.
        run = self._run(_record(), _github(CODE), fail_reads={2})
        self._assert_refused(run, UNREADABLE)

    def test_passing_receipt_alone_is_admitted(self):
        # Control for the repair record case below: these inputs admit the head.
        run = self._run(_record(remote_test_receipts=[_receipt()]), _github(CODE))
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once()

    def test_repair_task_record_read_raises_with_a_passing_receipt(self):
        # Review F1: the gate's repair record read raises (the store raises for
        # any Task ID other than TASK); it must not count as RECORD_UNAVAILABLE.
        record = _record(remote_test_receipts=[_receipt()],
                         review_repair_claims=[_repair_claim()])
        run = self._run(record, _github(CODE))
        self._assert_refused(run, UNREADABLE)
        # Caller check, gate record read, then the raising repair record read.
        self.assertEqual(run.store.reads, 3)
        for fragment in ('synthetic-detail', '/fixture', REPAIR_TASK):
            self.assertNotIn(fragment, run.output)

    def test_repair_task_record_read_raises_at_the_gate(self):
        refusals = []
        record = _record(remote_test_receipts=[_receipt()],
                         review_repair_claims=[_repair_claim()])
        registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get',
                             side_effect=_github(CODE)):
            allowed = review_dispatch.cli_test_gate_allows(
                store=_Store(record), task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=1, refusals=refusals)
        self.assertIs(allowed, False)
        self.assertEqual(refusals, [UNREADABLE])

    def test_d6_registration_read_raises(self):
        registration = Mock(side_effect=LLMToolError(DETAIL))
        run = self._run(_record(), _github(CODE), registration=registration)
        self._assert_refused(run, UNREADABLE)
        registration.assert_called_once()

    def test_github_read_raises(self):
        run = self._run(_record(), Mock(side_effect=LLMToolError(DETAIL)))
        self._assert_refused(run, UNREADABLE)

    def test_one_raising_github_read_among_good_reads(self):
        good = _github(CODE)

        def files_raise(path):
            if path == FILES_PATH:
                raise LLMToolError(DETAIL)
            return good(path)

        run = self._run(_record(), files_raise)
        self._assert_refused(run, UNREADABLE)

    def test_gate_reports_the_code_to_a_refusals_list(self):
        refusals = []
        registration = Mock(side_effect=LLMToolError(DETAIL))
        with patch.object(task_completion, 'read_d6_registration', registration):
            allowed = review_dispatch.cli_test_gate_allows(
                store=_Store(_record()), task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=1, refusals=refusals)
        self.assertIs(allowed, False)
        self.assertEqual(refusals, [UNREADABLE])

    def test_unreadable_refusal_carries_no_detail(self):
        run = self._run(_record(), Mock(side_effect=LLMToolError(DETAIL)))
        self._assert_refused(run, UNREADABLE)
        for fragment in ('synthetic-detail', '/fixture', 'gate_fixture'):
            self.assertNotIn(fragment, run.output)

    def test_readable_inputs_still_refuse_the_existing_code(self):
        cases = {
            'no passing test evidence': (_record(), _github(CODE), {}),
            'missing record': (_record(completion=None), _github(CODE), {}),
            'malformed record': (
                _record(completion={'executor_task_id': EXECUTOR,
                                    'evidence': 'malformed'}),
                _github(CODE), {}),
            'moved PR head': (_record(), _github(CODE, head={'sha': OLD_HEAD}), {}),
            'file count mismatch': (_record(), _github(CODE, changed_files=2), {}),
        }
        for name, (record, get, options) in cases.items():
            with self.subTest(name):
                run = self._run(record, get, **options)
                self._assert_refused(run, REQUIRED)

    def test_bound_verdict_replay_needs_no_reads(self):
        claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                 'version': 1, 'state': 'COMPLETED',
                 'review_result': {'verdict': 'FAIL'}}
        get = Mock(side_effect=AssertionError('GitHub read'))
        run = self._run(_record(review_dispatch_claim=[claim]), get)
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once()
        get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
