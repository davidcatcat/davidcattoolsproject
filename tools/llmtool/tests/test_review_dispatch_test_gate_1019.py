"""#1019: the direct CLI review dispatch applies the pre-review test gate."""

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

from llmtool import (remote_test, review_dispatch, task_advance, task_completion,
                     task_submission_cli)
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError

OWNER = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
OTHER = '7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d'
TASK = 'a' * 32
RUN = 'b' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
OLD_HEAD = 'e' * 40
PR = 17
ALPHA = 'test_gate_fixture_alpha'
BETA = 'test_gate_fixture_beta'
FILES_PATH = f'pulls/{PR}/files?per_page=100'
CODE = [{'filename': 'tools/llmtool/llmtool/gate_fixture.py', 'status': 'modified'}]
DOCS = [{'filename': 'docs/guide.md', 'status': 'modified'}]
ADDS_BETA = CODE + [{'filename': f'tools/llmtool/tests/{BETA}.py', 'status': 'added'}]
DETAIL = 'synthetic-detail /fixture/private/location'


def _receipt(result='PASS', module=ALPHA, *, head=HEAD, ran=1):
    passed = result == 'PASS'
    value = {
        'task_id': TASK, 'run_id': RUN, 'executor_task': EXECUTOR,
        'source_sha': head, 'result': result, 'modules': [module],
        'final': ['OK' if passed else 'FAILED (failures=1)'],
        'failures': [] if passed or not ran else ['test_case'],
        'ran_total': ran, 'elapsed_s': 1.0,
    }
    value['receipt_digest'] = hashlib.sha256(
        task_advance._json_bytes(value)).hexdigest()
    return value


def _outcome(result, code=None, modules=(ALPHA,)):
    return {'executor_task': EXECUTOR, 'sha': HEAD, 'result': result,
            'code': code, 'modules': list(modules)}


def _record(*, declared=(ALPHA,), receipts=(), outcomes=(), claims=None):
    record = {
        'task_id': TASK, 'run_id': RUN, 'pm_session_id': 'pm-' + OWNER,
        # The required modules come from the Task's declared Developer paths.
        'developer': {
            'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
            'write_paths': [f'tools/llmtool/tests/{name}.py' for name in declared],
        },
        'completion': {
            'executor_task_id': EXECUTOR,
            'evidence': {'common_dir': '/fixture/.git'},
        },
        'remote_test_receipts': list(receipts),
        'remote_test_outcomes': list(outcomes),
    }
    if claims is not None:
        record['review_dispatch_claim'] = claims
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
    """A read-only Task record that remembers every attempted write."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, task_id):
        if task_id != TASK:
            raise LLMToolError(DETAIL)
        return dict(self.record)

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))

    def update(self, *args, **kwargs):
        self.writes.append((args, kwargs))


def _gate(record, get, *, version=1, executor=EXECUTOR, registration=None):
    registration = registration or Mock(
        return_value=SimpleNamespace(result_sha=HEAD))
    with patch.object(task_completion, 'read_d6_registration', registration), \
            patch.object(task_completion, '_github_get', side_effect=get):
        return review_dispatch.cli_test_gate_allows(
            store=_Store(record), task_id=TASK, executor_task=executor,
            pr_number=PR, version=version)


# (name, record arguments, PR files, PR fields, a review is allowed)
SCENARIOS = (
    ('no evidence', {}, CODE, {}, False),
    ('complete valid pass', {'receipts': [_receipt()]}, CODE, {}, True),
    ('pass misses a declared module',
     {'receipts': [_receipt(module=BETA)]}, CODE, {}, False),
    ('pass misses a PR-added module',
     {'receipts': [_receipt()]}, ADDS_BETA, {}, False),
    ('pass covers the PR-added module',
     {'declared': (), 'receipts': [_receipt(module=BETA)]}, ADDS_BETA, {}, True),
    ('newer failure after a pass',
     {'receipts': [_receipt(), _receipt('FAIL')]}, CODE, {}, False),
    ('newer pass after a failure',
     {'receipts': [_receipt('FAIL'), _receipt()]}, CODE, {}, True),
    ('pass of another head',
     {'receipts': [_receipt(head=OLD_HEAD)]}, CODE, {}, False),
    ('pass with a wrong digest',
     {'receipts': [dict(_receipt(), receipt_digest='0' * 64)]}, CODE, {}, False),
    ('documentation only', {}, DOCS, {}, True),
    ('documentation only after a failure',
     {'receipts': [_receipt('FAIL')]}, DOCS, {}, True),
    ('documentation only after a timeout',
     {'outcomes': [_outcome('TIMEOUT')]}, DOCS, {}, True),
    ('documentation only on a stale base',
     {'receipts': [_receipt('FAIL', ran=0)]}, DOCS, {}, False),
    ('no admissible module, recorded',
     {'declared': (), 'outcomes': [_outcome(
         'ADMISSION_DENIED', 'MODULE_NOT_ADMITTED', ())]}, CODE, {}, True),
    ('no admissible module, not recorded', {'declared': ()}, CODE, {}, False),
    ('no admissible module, PR adds one',
     {'declared': (), 'outcomes': [_outcome(
         'ADMISSION_DENIED', 'MODULE_NOT_ADMITTED', ())]}, ADDS_BETA, {}, False),
    ('first timeout', {'outcomes': [_outcome('TIMEOUT')]}, CODE, {}, False),
    ('second timeout',
     {'outcomes': [_outcome('TIMEOUT'), _outcome('TIMEOUT')]}, CODE, {}, False),
    ('timeout receipt', {'receipts': [_receipt('TIMEOUT')]}, CODE, {}, False),
    ('runner unreachable once',
     {'outcomes': [_outcome('UNAVAILABLE', 'SSH_FAILED')]}, CODE, {}, False),
    ('runner unreachable twice',
     {'outcomes': [_outcome('UNAVAILABLE', 'SSH_FAILED'),
                   _outcome('UNAVAILABLE', 'SSH_UNAVAILABLE')]}, CODE, {}, False),
    ('merged pull request', {'receipts': [_receipt()]}, CODE,
     {'state': 'closed', 'merged': True}, False),
)


class GateOutcomeTests(unittest.TestCase):
    def test_fixture_declares_the_expected_required_modules(self):
        self.assertEqual(remote_test.remote_required_modules(_record()), (ALPHA,))
        self.assertEqual(
            remote_test.remote_required_modules(_record(declared=())), ())

    def test_gate_outcomes(self):
        for name, fields, files, pr_fields, allowed in SCENARIOS:
            with self.subTest(name):
                self.assertIs(
                    _gate(_record(**fields), _github(files, **pr_fields)), allowed)

    def test_task_advance_reaches_the_same_outcomes(self):
        def ci_passed(number, head, github_get, latest_out=None, read_out=None,
                      **_kwargs):
            read_out['checks_readable'] = True
            return None, None

        with tempfile.TemporaryDirectory() as root:
            d6 = {'root': root, 'branch': 'feat/x', 'dirty': False,
                  'result_head': HEAD, 'recorded_result_head': HEAD}
            for name, fields, files, pr_fields, allowed in SCENARIOS:
                dispatch = Mock(return_value={'state': 'DISPATCHED'})
                with self.subTest(name), \
                        patch.object(task_advance, '_closed_train_member_head',
                                     return_value=None), \
                        patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                        patch.object(task_advance, '_merged_review_target',
                                     return_value=None), \
                        patch.object(task_advance, '_review_ci_gate',
                                     side_effect=ci_passed), \
                        patch.object(task_advance, '_run_remote_test',
                                     return_value={}), \
                        patch.object(task_advance, '_post_remote_test_comment'), \
                        patch.object(task_advance, '_test_family_used_up',
                                     return_value=False), \
                        patch.object(task_advance, '_remote_test_failure_details',
                                     return_value=({}, [])), \
                        redirect_stdout(io.StringIO()):
                    task_advance.advance(
                        task_id=TASK, store=_Store(_record(**fields)), pr_number=PR,
                        github_get=_github(files, **pr_fields),
                        dispatch_review_call=dispatch,
                        repair_review_call=Mock(return_value={}))
                    self.assertEqual(dispatch.called, allowed)


# #2680: a bound verdict carries a stored word review_classify recognises;
# an empty stored result is not a bound verdict (test_review_dispatch_classify_2680).
BOUND_RESULT = {'verdict': 'FAIL'}


class BoundVerdictReplayTests(unittest.TestCase):
    def _claim(self, **changes):
        return dict({'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                     'version': 1, 'state': 'COMPLETED',
                     'review_result': dict(BOUND_RESULT)},
                    **changes)

    def test_replay_needs_no_evidence_and_no_github_read(self):
        for claims in ([self._claim()], self._claim()):
            with self.subTest(shape=type(claims).__name__):
                get = Mock(side_effect=AssertionError('GitHub read'))
                self.assertIs(_gate(_record(claims=claims), get), True)
                get.assert_not_called()

    def test_replay_refuses_when_the_head_cannot_be_read(self):
        record = _record(claims=[self._claim()])
        for name, registration in (
                ('unreadable', Mock(side_effect=LLMToolError(DETAIL))),
                ('no head', Mock(return_value=SimpleNamespace(result_sha=None)))):
            with self.subTest(name):
                get = Mock(side_effect=AssertionError('GitHub read'))
                self.assertIs(
                    _gate(record, get, registration=registration), False)
                get.assert_not_called()

    def test_claim_of_an_old_head_needs_evidence_for_the_new_head(self):
        claims = [self._claim(head_sha=OLD_HEAD)]
        stale = _record(claims=claims, receipts=[_receipt(head=OLD_HEAD)])
        self.assertIs(_gate(stale, _github(CODE)), False)
        tested = _record(claims=claims, receipts=[_receipt()])
        self.assertIs(_gate(tested, _github(CODE)), True)

    def test_other_claims_do_not_skip_the_gate(self):
        cases = {
            'unknown': self._claim(state='UNKNOWN'),
            'claimed': self._claim(state='CLAIMED'),
            'dispatched': self._claim(state='DISPATCHED'),
            'unbound': self._claim(review_result=None),
            'ruling': self._claim(purpose='ruling'),
            'other version': self._claim(version=2),
            'other pr': self._claim(pr=PR + 1),
            'other executor': self._claim(executor_task='5' * 32),
            'old head': self._claim(head_sha=OLD_HEAD),
        }
        for name, claim in cases.items():
            with self.subTest(name):
                self.assertIs(
                    _gate(_record(claims=[claim]), _github(CODE)), False)


class FailClosedTests(unittest.TestCase):
    def test_unreadable_evidence_refuses(self):
        record = _record(receipts=[_receipt()])
        failing = Mock(side_effect=LLMToolError(DETAIL))
        self.assertIs(_gate(record, _github(CODE), registration=failing), False)
        self.assertIs(_gate(record, _github(CODE), executor='5' * 32), False)
        self.assertIs(_gate(dict(record, completion=None), _github(CODE)), False)
        self.assertIs(_gate(
            record, _github(CODE),
            registration=Mock(return_value=SimpleNamespace(result_sha=None))), False)

    def test_unreadable_or_inconsistent_pr_data_refuses(self):
        good = _github(CODE)

        def files_unreadable(path):
            if path == FILES_PATH:
                raise LLMToolError(DETAIL)
            return good(path)

        def files_malformed(path):
            return {} if path == FILES_PATH else good(path)

        cases = {
            'all reads fail': Mock(side_effect=LLMToolError(DETAIL)),
            'file list unreadable': files_unreadable,
            'file list malformed': files_malformed,
            'file count differs': _github(CODE, changed_files=2),
            'head moved': _github(CODE, head={'sha': OLD_HEAD}),
        }
        for name, get in cases.items():
            with self.subTest(name):
                self.assertIs(_gate(_record(receipts=[_receipt()]), get), False)

    def test_unusable_required_module_set_refuses(self):
        with patch.object(remote_test, 'remote_required_modules', return_value=None):
            self.assertIs(
                _gate(_record(receipts=[_receipt()]), _github(CODE)), False)


class CommandLineTests(unittest.TestCase):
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

    def _run(self, record, get, *extra, session=OWNER):
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', TASK, '--executor-task', EXECUTOR,
            '--pr', str(PR), '--pm-session', session, *extra])
        store = _Store(record)
        output, errors = io.StringIO(), io.StringIO()
        registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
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

    def _assert_refused(self, run, code='REVIEW_REMOTE_TEST_REQUIRED'):
        self.assertEqual(run.code, 1)
        run.dispatch.assert_not_called()
        lines = run.output.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {
            'task_id': TASK, 'step': 'REFUSED', 'result': None, 'next': 'REFUSED',
            'codes': [code], 'acked': []})

    def test_missing_evidence_prints_one_refusal_line(self):
        self._assert_refused(self._run(_record(), _github(CODE)))

    def test_refusal_carries_no_error_detail(self):
        run = self._run(_record(), Mock(side_effect=LLMToolError(DETAIL)))
        self._assert_refused(
            run, review_dispatch.REVIEW_REMOTE_TEST_INPUT_UNREADABLE)
        for fragment in ('synthetic-detail', '/fixture', 'gate_fixture'):
            self.assertNotIn(fragment, run.output)

    def test_caller_check_comes_first(self):
        get = Mock(side_effect=AssertionError('GitHub read'))
        run = self._run(_record(), get, session=OTHER)
        self._assert_refused(run, 'PM_CALLER_NOT_TASK_OWNER')
        run.registration.assert_not_called()
        get.assert_not_called()

    def test_passing_evidence_dispatches_unchanged_arguments(self):
        run = self._run(_record(receipts=[_receipt()]), _github(CODE))
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once_with(
            store=run.store, task_id=TASK, executor_task=EXECUTOR,
            pr_number=PR, version=1, reviewer=None)
        self.assertEqual(json.loads(run.output), {'state': 'DISPATCHED'})

    def test_explicit_agy_reviewer_passes_with_evidence_only(self):
        extra = ('--reviewer', 'agy-reviewer')
        self._assert_refused(self._run(_record(), _github(CODE), *extra))
        run = self._run(_record(receipts=[_receipt()]), _github(CODE), *extra)
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once_with(
            store=run.store, task_id=TASK, executor_task=EXECUTOR,
            pr_number=PR, version=1, reviewer='agy-reviewer')

    def test_bound_verdict_replay_dispatches_without_evidence(self):
        claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                 'version': 1, 'state': 'COMPLETED',
                 'review_result': dict(BOUND_RESULT)}
        get = Mock(side_effect=AssertionError('GitHub read'))
        run = self._run(_record(claims=[claim]), get)
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once()
        get.assert_not_called()

    def test_old_head_claim_of_the_same_version_gets_the_refusal_line(self):
        claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': OLD_HEAD,
                 'version': 1, 'state': 'COMPLETED',
                 'review_result': dict(BOUND_RESULT)}
        self._assert_refused(
            self._run(_record(claims=[claim]), _github(CODE)))


if __name__ == '__main__':
    unittest.main()
