"""#4045: one bounded CI failed-job rerun before a counted CI repair."""

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import ci_profile
from llmtool import repair_policy as rp
from llmtool import review_repair, task_advance, task_drive, task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, _json_bytes, new_id


HEAD = 'a' * 40
PR_NUMBER = 4045
LINUX_CHECK = 'check (Linux 3.14)'
_PROFILE = ci_profile.default_profile()
MAC_CHECK = _PROFILE.macos_check
MAC_WORKFLOW = '.github/workflows/' + _PROFILE.macos_workflow_file
WORKFLOW_RUN_ID = 9001
SHARD_1_JOB_ID = 9101
AGGREGATE_JOB_ID_1 = 9201
AGGREGATE_JOB_ID_2 = 9202

_DRIFT_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'guidance_drift_check.py'
_DRIFT_SPEC = importlib.util.spec_from_file_location('guidance_drift_check_4045', _DRIFT_SCRIPT)
_DRIFT = importlib.util.module_from_spec(_DRIFT_SPEC)
_DRIFT_SPEC.loader.exec_module(_DRIFT)


def _create_task(store, *, pr_changed_files=()):
    task_id = new_id()
    run_id = new_id()
    request = 'Fix production logic.'
    record = task_submission_cli._record(
        task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
        state='PM_RESPONDED', provider_type='openai-compatible',
        model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
        request_sha=hashlib.sha256(request.encode()).hexdigest(),
    )
    record.update(
        pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model', 'base_url': None},
        response='PM reply.',
        error_code=None,
        pm_assignment={
            'schema_version': 1,
            'route': 'agy',
            'risk': 'LOW',
            'goal': 'Fix production logic.',
            'acceptance': ['tests pass'],
        },
        developer={
            'assignment_id': new_id(),
            'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'agy',
            'provider_type': 'agy-cli',
            'model': 'gemini-3.8-flash-medium',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + new_id(),
            'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': sorted(set([
                'tools/llmtool/llmtool/task_advance.py',
                'tools/llmtool/tests/test_alpha.py',
                *pr_changed_files,
            ])),
            'write_paths': sorted(set(['tools/llmtool/llmtool/task_advance.py', *pr_changed_files])),
            'acceptance': ['tests pass'],
            'context_sha256': 'c' * 64,
            'egress_basis': 'PUBLIC_REPO',
            'input_bytes': 128,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': 'diff --git a/x b/x\n',
            'artifact_sha256': hashlib.sha256(b'diff --git a/x b/x\n').hexdigest(),
            'usage': None,
            'error_code': None,
            'created_at': '2026-12-15T00:00:00Z',
            'owner_assignment_ref': None,
            'executor_task_id': 'executor-1',
        },
        completion={
            'state': 'WAITING_REVIEW',
            'executor_task_id': 'executor-1',
            'reviewer_task_id': None,
            'evidence': {'result': {'result_head': HEAD}},
            'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED',
            'pm_response': None,
            'pm_recommendation': None,
            'pm_usage': None,
            'pm_error_code': None,
        },
    )
    receipt = {
        'task_id': task_id,
        'run_id': run_id,
        'executor_task': 'executor-1',
        'source_sha': HEAD,
        'fetch_head': HEAD,
        'tree': 'f' * 40,
        'result': 'PASS',
        'exit_code': 0,
        'modules': ['test_alpha'],
        'ran_total': 1,
        'elapsed_s': 0.01,
        'final': ['OK'],
        'failures': [],
        'log_bytes': 0,
        'log_sha256': 'd' * 64,
        'remote_log_path': None,
        'identity': {'uid': 65534},
        'started_at': '2026-12-15T00:00:00Z',
        'ended_at': '2026-12-15T00:00:01Z',
        'pm_session': record['pm_session_id'],
        'command_digest': 'e' * 64,
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    record['remote_test_receipts'] = [receipt]
    with patch.object(TaskStore, '_gate_created_developer', return_value=None):
        store.create(record)
    return task_id


def _check_run(check_id, conclusion='failure', *, status='completed', name=LINUX_CHECK,
               output=None):
    return {
        'id': check_id,
        'name': name,
        'head_sha': HEAD,
        'status': status,
        'conclusion': conclusion,
        'details_url': f'https://example.test/actions/runs/{WORKFLOW_RUN_ID}/job/{check_id}',
        'output': {} if output is None else {'summary': output},
    }


def _mac_check_run(check_id, conclusion='failure', output=None):
    return _check_run(check_id, conclusion, name=MAC_CHECK, output=output)


def _jobs_listing(aggregate_id, conclusion='failure', attempt=1):
    return {
        'total_count': 2,
        'jobs': [
            {
                'id': aggregate_id,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': attempt,
                'head_sha': HEAD,
                'name': LINUX_CHECK,
                'status': 'completed',
                'conclusion': conclusion,
            },
            {
                'id': SHARD_1_JOB_ID,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': attempt,
                'head_sha': HEAD,
                'name': 'linux shard 1/3 (3.14)',
                'status': 'completed',
                'conclusion': conclusion,
            },
        ],
    }


def _mac_jobs_listing(aggregate_id, shards):
    jobs = [{
        'id': aggregate_id,
        'run_id': WORKFLOW_RUN_ID,
        'run_attempt': 1,
        'head_sha': HEAD,
        'name': MAC_CHECK,
        'status': 'completed',
        'conclusion': 'failure',
    }]
    for shard_id, name, conclusion in shards:
        jobs.append({
            'id': shard_id,
            'run_id': WORKFLOW_RUN_ID,
            'run_attempt': 1,
            'head_sha': HEAD,
            'name': name,
            'status': 'completed',
            'conclusion': conclusion,
        })
    return {'total_count': len(jobs), 'jobs': jobs}


def _github_standin(check_runs_sequence, *, pr_files=None, jobs_listing=None):
    files = pr_files if pr_files is not None else [
        {'filename': 'tools/llmtool/llmtool/task_advance.py', 'status': 'modified'}
    ]
    pr_doc = {
        'number': PR_NUMBER,
        'head': {'sha': HEAD},
        'state': 'open',
        'merged': False,
        'changed_files': len(files),
    }

    def get(path):
        if path == f'pulls/{PR_NUMBER}':
            return pr_doc
        if path.startswith(f'pulls/{PR_NUMBER}/files?per_page='):
            return files
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            runs = check_runs_sequence[-1] if isinstance(check_runs_sequence[0], list) else check_runs_sequence
            return {'total_count': len(runs), 'check_runs': runs}
        if path.startswith('check-runs/'):
            cid = int(path.split('/')[-1])
            runs = check_runs_sequence[-1] if isinstance(check_runs_sequence[0], list) else check_runs_sequence
            for r in runs:
                if r['id'] == cid:
                    return r
            raise RuntimeError(f'missing check run {cid}')
        if path == f'actions/runs/{WORKFLOW_RUN_ID}':
            return {'head_sha': HEAD, 'path': MAC_WORKFLOW, 'status': 'completed'}
        if path == f'actions/runs/{WORKFLOW_RUN_ID}/jobs?per_page=100':
            if jobs_listing is not None:
                return jobs_listing
            runs = check_runs_sequence[-1] if isinstance(check_runs_sequence[0], list) else check_runs_sequence
            latest = max(runs, key=lambda item: item['id'])
            return _jobs_listing(latest['id'], conclusion=latest['conclusion'])
        if path == f'issues/{PR_NUMBER}/comments?per_page=100':
            return []
        return []

    return get


class CiRerunBeforeRepair4045Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.store = TaskStore(root / 'tasks')
        self.repo_root = root / 'repo'
        (self.repo_root / 'tools' / 'llmtool' / 'tests').mkdir(parents=True)
        (self.repo_root / 'tools' / 'llmtool' / 'tests' / 'test_alpha.py').write_text(
            'import unittest\n', encoding='utf-8')
        self.d6 = {
            'root': str(self.repo_root),
            'task_id': 'executor-1',
            'result_head': HEAD,
            'recorded_result_head': HEAD,
            'registered_result_head': HEAD,
            'dirty': False,
            'state': 'CLEAN',
        }

    def test_one_rerun_recorded_before_request_and_pass_continues_with_no_repair(self):
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        run_2 = _check_run(AGGREGATE_JOB_ID_2, 'success')
        check_runs_state = [[run_1]]
        events = []

        def rerun_call(wf_id):
            # Marker must already be recorded on the Task before GitHub is asked.
            rec = self.store.get(task_id)
            self.assertTrue(task_advance._has_ci_rerun_marker(
                rec, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REQUESTED))
            events.append(('rerun', wf_id))
            check_runs_state.append([run_1, run_2])

        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1 != 2\n',
        }
        repairs = []
        dispatches = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {},
                dispatch_review_call=lambda **kw: dispatches.append(kw) or {'state': 'DISPATCHED'},
            )
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {},
                dispatch_review_call=lambda **kw: dispatches.append(kw) or {'state': 'DISPATCHED'},
            )

        self.assertEqual(first['step'], 'WAITING_CI')
        self.assertEqual(first['codes'], [task_advance.CI_RERUN_REQUESTED])
        self.assertEqual(events, [('rerun', WORKFLOW_RUN_ID)])
        self.assertEqual(repairs, [])
        self.assertEqual(second['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatches), 1)
        rec = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_ACCEPTED))
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_PASSED))

    def test_second_failure_repairs_with_both_attempts_failing_tests_and_no_second_rerun(self):
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        run_2 = _check_run(AGGREGATE_JOB_ID_2, 'failure')
        check_runs_state = [[run_1]]
        rerun_calls = []
        logs_by_attempt = [
            'FAIL: test_attempt_one (test_alpha.AlphaTests.test_attempt_one)\nAssertionError: a\n',
            'FAIL: test_attempt_two (test_alpha.AlphaTests.test_attempt_two)\nAssertionError: b\n',
        ]

        def rerun_call(wf_id):
            rerun_calls.append(wf_id)
            check_runs_state.append([run_1, run_2])

        def job_log_fetch(jid):
            if jid == SHARD_1_JOB_ID:
                return logs_by_attempt[len(check_runs_state) - 1]
            return None

        repairs = []

        def repair_call(**kw):
            repairs.append(kw)
            packet, _ = review_repair._ci_failure(
                self.store.get(task_id), executor_task='executor-1',
                pr_number=PR_NUMBER, ci_failure=kw['ci_failure'],
            )
            return {'packet': packet}

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=job_log_fetch,
                ci_rerun_call=rerun_call,
                repair_review_call=repair_call,
            )
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=job_log_fetch,
                ci_rerun_call=rerun_call,
                repair_review_call=repair_call,
            )

        self.assertEqual(first['step'], 'WAITING_CI')
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertEqual(second['step'], 'CI_FAILED')
        self.assertEqual(second['codes'], [])
        self.assertEqual(len(repairs), 1)
        packet_text = second['result']['packet']['reviewer_text_excerpt_untrusted_data']
        self.assertIn('test_attempt_one (test_alpha.AlphaTests.test_attempt_one)', packet_text)
        self.assertIn('test_attempt_two (test_alpha.AlphaTests.test_attempt_two)', packet_text)
        rec = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))

    def test_no_rerun_when_failing_module_is_pr_changed_test_module(self):
        changed_test = 'tools/llmtool/tests/test_alpha.py'
        task_id = _create_task(self.store, pr_changed_files=(changed_test,))
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        rerun_calls = []
        repairs = []
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        pr_files = [
            {'filename': 'tools/llmtool/llmtool/task_advance.py', 'status': 'modified'},
            {'filename': changed_test, 'status': 'modified'},
        ]
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            res = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]], pr_files=pr_files),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 1)

    def test_no_rerun_when_policy_is_zero_and_policy_accepts_zero_and_one(self):
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        rerun_calls = []
        repairs = []
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(rp, 'ci_rerun_before_repair_max', return_value=0):
            res = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 1)

        base = {
            'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 3,
            'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
            'test_fail_max': 5, 'review_fail_max': 6,
            'waiting_notify_after_hours': 24,
        }
        for valid in (0, 1):
            p = Path(self.temp.name) / f'policy_{valid}.json'
            p.write_text(json.dumps(dict(base, ci_rerun_before_repair_max=valid)), encoding='utf-8')
            self.assertEqual(rp.ci_rerun_before_repair_max(p), valid)
            self.assertEqual(_DRIFT.RULE_SCHEMAS['policy.json'].errors(
                dict(base, ci_rerun_before_repair_max=valid), '$'), [])
        for bad in (-1, 2, True, '1'):
            p = Path(self.temp.name) / f'policy_bad_{bad}.json'
            p.write_text(json.dumps(dict(base, ci_rerun_before_repair_max=bad)), encoding='utf-8')
            with self.assertRaises(LLMToolError):
                rp.load_policy(p)
            self.assertTrue(_DRIFT.RULE_SCHEMAS['policy.json'].errors(
                dict(base, ci_rerun_before_repair_max=bad), '$'))

    def test_refused_request_or_unwritable_record_falls_through_to_repair(self):
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        repairs = []

        def refused_rerun(_wf_id):
            raise LLMToolError('CI_RERUN_REFUSED')

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            res_refused = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=refused_rerun,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res_refused['step'], 'CI_FAILED')
        self.assertEqual(len(repairs), 1)
        rec_refused = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec_refused, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REQUESTED))
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec_refused, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REFUSED))
        self.assertFalse(task_advance._has_ci_rerun_marker(
            rec_refused, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_ACCEPTED))
        self.assertEqual(
            task_advance._read_ci_rerun_sidecar(self.store, task_id)[HEAD][LINUX_CHECK]['outcome'],
            task_advance.CI_RERUN_REFUSED,
        )

        # Unwritable store must not invoke GitHub rerun at all and must fall through.
        task_id_2 = _create_task(self.store)
        rec_2 = self.store.get(task_id_2)
        unwritable_store = type('ReadOnlyStore', (), {
            'get': lambda _self, _tid: rec_2,
            'task_ids': lambda _self: [task_id_2],
        })()
        rerun_calls = []
        repairs_2 = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            res_unwritable = task_advance.advance(
                task_id=task_id_2, store=unwritable_store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs_2.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res_unwritable['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs_2), 1)

    def test_plan_mode_names_step_and_makes_no_request_and_skips_2491_remote_test(self):
        # PR also changes an unrelated test_beta.py (not the failing test_alpha.py):
        # #2491 would normally turn WAITING_CI into RUN_REMOTE_TEST, but ci_routed
        # WAITING_CI must stay WAITING_CI with CI_RERUN_REQUESTED.
        beta = 'tools/llmtool/tests/test_beta.py'
        (self.repo_root / beta).write_text('import unittest\n', encoding='utf-8')
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        pr_files = [
            {'filename': 'tools/llmtool/llmtool/task_advance.py', 'status': 'modified'},
            {'filename': beta, 'status': 'modified'},
        ]
        rerun_calls = []
        remote_calls = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_run_remote_test',
                             side_effect=lambda *a, **kw: remote_calls.append(a) or {}):
            planned = task_advance.plan_advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]], pr_files=pr_files),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
            )
        self.assertEqual(planned['step'], 'WAITING_CI')
        self.assertEqual(planned['codes'], [task_advance.CI_RERUN_REQUESTED])
        self.assertEqual(rerun_calls, [])
        self.assertEqual(remote_calls, [])
        self.assertFalse(task_advance._has_ci_rerun_marker(
            self.store.get(task_id), task_id, HEAD, LINUX_CHECK))

    def test_sensitive_failing_test_outside_excerpt_refuses_and_persists_nothing(self):
        # F1: failing test identifier outside the 40-line tail excerpt, with an
        # otherwise clean excerpt, must fail screening before any persistence or rerun.
        clean_tail = '\n'.join(f'clean diagnostic line {i}' for i in range(45))
        sensitive_log = (
            'FAIL: test_sensitive_marker (test_alpha.AlphaTests.test_sensitive_marker)\n'
            + clean_tail + '\n'
        )
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        run_2 = _check_run(AGGREGATE_JOB_ID_2, 'failure')

        def fake_sensitive(text):
            return 'test_sensitive_marker' in text

        # Attempt 1 refusal: no marker, no sidecar, no rerun request.
        task_id_1 = _create_task(self.store)
        rerun_calls_1 = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_submission_cli, '_emitted_sensitive', side_effect=fake_sensitive):
            with self.assertRaises(LLMToolError) as ctx1:
                task_advance.advance(
                    task_id=task_id_1, store=self.store, pr_number=PR_NUMBER,
                    github_get=_github_standin([[run_1]]),
                    job_log_fetch=lambda jid: sensitive_log if jid == SHARD_1_JOB_ID else None,
                    ci_rerun_call=lambda wf_id: rerun_calls_1.append(wf_id),
                )
        self.assertEqual(getattr(ctx1.exception, 'code', None), 'DELEGATE_TEXT_SENSITIVE')
        self.assertEqual(rerun_calls_1, [])
        self.assertFalse(task_advance._has_ci_rerun_marker(
            self.store.get(task_id_1), task_id_1, HEAD, LINUX_CHECK))
        self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id_1), {})

        # Attempt 2 refusal: clean attempt 1 succeeds, then sensitive attempt 2
        # refuses before recording CI_RERUN_FAILED, attempt_2, or calling repair.
        task_id_2 = _create_task(self.store)
        check_runs_state = [[run_1]]
        clean_log = 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n'
        repairs = []

        def rerun_call(_wf_id):
            check_runs_state.append([run_1, run_2])

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_submission_cli, '_emitted_sensitive', side_effect=fake_sensitive):
            first = task_advance.advance(
                task_id=task_id_2, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: clean_log if jid == SHARD_1_JOB_ID else None,
                ci_rerun_call=rerun_call,
            )
            self.assertEqual(first['step'], 'WAITING_CI')
            with self.assertRaises(LLMToolError) as ctx2:
                task_advance.advance(
                    task_id=task_id_2, store=self.store, pr_number=PR_NUMBER,
                    github_get=_github_standin(check_runs_state),
                    job_log_fetch=lambda jid: sensitive_log if jid == SHARD_1_JOB_ID else None,
                    ci_rerun_call=rerun_call,
                    repair_review_call=lambda **kw: repairs.append(kw) or {},
                )
        self.assertEqual(getattr(ctx2.exception, 'code', None), 'DELEGATE_TEXT_SENSITIVE')
        self.assertEqual(repairs, [])
        rec_2 = self.store.get(task_id_2)
        self.assertFalse(task_advance._has_ci_rerun_marker(
            rec_2, task_id_2, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))
        sidecar = task_advance._read_ci_rerun_sidecar(self.store, task_id_2)
        entry = sidecar[HEAD][LINUX_CHECK]
        self.assertIsNone(entry['outcome'])
        self.assertNotIn('attempt_2', entry)

    def test_same_failed_check_after_accepted_rerun_waits_until_later_attempt_completes(self):
        # F2: if GitHub still returns the original completed failure after
        # accepting the rerun request, advance keeps WAITING_CI and does not
        # record CI_RERUN_FAILED or start a repair until a later attempt completes.
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        run_2 = _check_run(AGGREGATE_JOB_ID_2, 'failure')
        check_runs_state = [[run_1]]
        rerun_calls = []
        repairs = []
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }

        def rerun_call(wf_id):
            rerun_calls.append(wf_id)
            # Note: check_runs_state still only has [run_1] right after rerun is accepted.

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
            self.assertEqual(first['step'], 'WAITING_CI')
            self.assertEqual(first['codes'], [task_advance.CI_RERUN_REQUESTED])
            self.assertEqual(second['step'], 'WAITING_CI')
            self.assertEqual(second['codes'], [task_advance.CI_RERUN_REQUESTED])
            self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
            self.assertEqual(repairs, [])
            rec_mid = self.store.get(task_id)
            self.assertFalse(task_advance._has_ci_rerun_marker(
                rec_mid, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))

            # Once the later attempt completes and fails, repair starts.
            check_runs_state.append([run_1, run_2])
            third = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(third['step'], 'CI_FAILED')
        self.assertEqual(third['codes'], [])
        self.assertEqual(len(repairs), 1)
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertTrue(task_advance._has_ci_rerun_marker(
            self.store.get(task_id), task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))

    def test_sidecar_write_failure_after_marker_skips_rerun_and_repairs_on_later_advances(self):
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        rerun_calls = []
        repairs = []
        real_replace = os.replace

        def fail_sidecar_replace(src, dst, **kwargs):
            if '.ci-rerun.' in str(src) or str(dst).endswith('.ci-rerun.json'):
                raise OSError('disk full')
            return real_replace(src, dst, **kwargs)

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            with patch.object(task_advance.os, 'replace', side_effect=fail_sidecar_replace):
                first = task_advance.advance(
                    task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                    github_get=_github_standin([[run_1]]),
                    job_log_fetch=lambda jid: logs.get(jid),
                    ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                    repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                )
            self.assertEqual(first['step'], 'CI_FAILED')
            self.assertEqual(rerun_calls, [])
            self.assertEqual(len(repairs), 1)
            rec_mid = self.store.get(task_id)
            self.assertTrue(task_advance._has_ci_rerun_marker(
                rec_mid, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REQUESTED))
            self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id), {})

            # A subsequent advance with a completed failure must not wait for a
            # rerun whose attempt-1 record cannot be read.
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(second['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 2)
        self.assertFalse(task_advance._has_ci_rerun_marker(
            self.store.get(task_id), task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))

    def test_refused_rerun_then_refused_repair_without_claim_repairs_on_next_advance(self):
        # F1: when rerun raises, CI_RERUN_REFUSED is recorded while CI_RERUN_REQUESTED
        # keeps the allowance used. If the first repair is refused without a claim,
        # the next advance on the same failed check goes straight to repair (no wait).
        task_id = _create_task(self.store)
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        rerun_calls = []
        repairs = []

        def refused_rerun(wf_id):
            rerun_calls.append(wf_id)
            raise LLMToolError('CI_RERUN_REFUSED')

        def repair_call(**kw):
            repairs.append(kw)
            if len(repairs) == 1:
                exc = LLMToolError('WORKER_QUOTA')
                exc.review_repair_code = 'WORKER_QUOTA'
                raise exc
            return {'state': 'DISPATCHED'}

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=refused_rerun,
                repair_review_call=repair_call,
            )
            self.assertEqual(first['step'], 'CI_FAILED')
            self.assertEqual(first['codes'], ['LINUX_CI_FAILED', 'WORKER_QUOTA'])
            self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
            self.assertEqual(len(repairs), 1)
            rec_mid = self.store.get(task_id)
            self.assertTrue(task_advance._has_ci_rerun_marker(
                rec_mid, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REQUESTED))
            self.assertTrue(task_advance._has_ci_rerun_marker(
                rec_mid, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REFUSED))
            self.assertFalse(task_advance._has_ci_rerun_marker(
                rec_mid, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_ACCEPTED))
            sidecar_mid = task_advance._read_ci_rerun_sidecar(self.store, task_id)[HEAD][LINUX_CHECK]
            self.assertIs(sidecar_mid['accepted'], False)
            self.assertEqual(sidecar_mid['outcome'], task_advance.CI_RERUN_REFUSED)

            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=refused_rerun,
                repair_review_call=repair_call,
            )
        self.assertEqual(second['step'], 'CI_FAILED')
        self.assertEqual(second['codes'], [])
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertEqual(len(repairs), 2)
        self.assertNotIn('rerun_attempt', repairs[1]['ci_failure'])
        rec_end = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec_end, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_REFUSED))
        self.assertFalse(task_advance._has_ci_rerun_marker(
            rec_end, task_id, HEAD, LINUX_CHECK, task_advance.CI_RERUN_FAILED))
        sidecar_end = task_advance._read_ci_rerun_sidecar(self.store, task_id)[HEAD][LINUX_CHECK]
        self.assertEqual(sidecar_end['outcome'], task_advance.CI_RERUN_REFUSED)
        self.assertNotIn('attempt_2', sidecar_end)

    def _completion_call(self, task_id, missing, *, state=None):
        def complete(_args, *, store):
            rec = store.get(task_id)
            completion = dict(rec.get('completion') or {})
            completion['missing_gates'] = list(missing)
            if state is not None:
                completion['state'] = state
            store.compare_and_update(
                task_id, expected={'completion': rec.get('completion')},
                completion=completion)
            return 0 if not missing else 1
        return complete

    def test_mac_one_rerun_recorded_before_request_and_pass_continues_with_no_repair(self):
        task_id = _create_task(self.store)
        run_1 = _mac_check_run(
            9301, 'failure',
            'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1 != 2\n')
        run_2 = _mac_check_run(9302, 'success')
        linux_ok = _check_run(AGGREGATE_JOB_ID_1, 'success')
        check_runs_state = [[linux_ok, run_1]]
        rerun_calls = []
        repairs = []

        def rerun_call(wf_id):
            rec = self.store.get(task_id)
            self.assertTrue(task_advance._has_ci_rerun_marker(
                rec, task_id, HEAD, MAC_CHECK, task_advance.CI_RERUN_REQUESTED))
            rerun_calls.append(wf_id)
            check_runs_state.append([linux_ok, run_1, run_2])

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                ci_rerun_call=rerun_call,
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, [], state='PM_EVIDENCE_READY'))

        self.assertEqual(first['step'], 'WAITING_CI')
        self.assertEqual(first['codes'], [task_advance.CI_RERUN_REQUESTED])
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertEqual(repairs, [])
        self.assertNotIn(second['step'], ('WAITING_CI', 'CI_FAILED'))
        rec = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, MAC_CHECK, task_advance.CI_RERUN_ACCEPTED))
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, MAC_CHECK, task_advance.CI_RERUN_PASSED))

    def test_mac_second_failure_repairs_with_both_attempts_and_no_second_rerun(self):
        task_id = _create_task(self.store)
        run_1 = _mac_check_run(
            9301, 'failure',
            'FAIL: test_attempt_one (test_alpha.AlphaTests.test_attempt_one)\nAssertionError: a\n')
        run_2 = _mac_check_run(
            9302, 'failure',
            'FAIL: test_attempt_two (test_alpha.AlphaTests.test_attempt_two)\nAssertionError: b\n')
        linux_ok = _check_run(AGGREGATE_JOB_ID_1, 'success')
        check_runs_state = [[linux_ok, run_1]]
        rerun_calls = []
        repairs = []

        def rerun_call(wf_id):
            rerun_calls.append(wf_id)
            check_runs_state.append([linux_ok, run_1, run_2])

        def repair_call(**kw):
            repairs.append(kw)
            packet, _ = review_repair._ci_failure(
                self.store.get(task_id), executor_task='executor-1',
                pr_number=PR_NUMBER, ci_failure=kw['ci_failure'],
            )
            return {'packet': packet}

        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False):
            first = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                ci_rerun_call=rerun_call, repair_review_call=repair_call,
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
            second = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(check_runs_state),
                ci_rerun_call=rerun_call, repair_review_call=repair_call,
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))

        self.assertEqual(first['step'], 'WAITING_CI')
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertEqual(second['step'], 'CI_FAILED')
        self.assertEqual(second['codes'], [])
        self.assertEqual(len(repairs), 1)
        packet_text = second['result']['packet']['reviewer_text_excerpt_untrusted_data']
        self.assertIn('test_attempt_one (test_alpha.AlphaTests.test_attempt_one)', packet_text)
        self.assertIn('test_attempt_two (test_alpha.AlphaTests.test_attempt_two)', packet_text)
        rec = self.store.get(task_id)
        self.assertTrue(task_advance._has_ci_rerun_marker(
            rec, task_id, HEAD, MAC_CHECK, task_advance.CI_RERUN_FAILED))

    def test_mac_sharded_rerun_skipped_when_failing_shard_holds_pr_changed_test(self):
        changed_test = 'tools/llmtool/tests/test_alpha.py'
        task_id = _create_task(self.store, pr_changed_files=(changed_test,))
        run_1 = _mac_check_run(9301, 'failure')
        linux_ok = _check_run(AGGREGATE_JOB_ID_1, 'success')
        jobs = _mac_jobs_listing(9301, [
            (9401, 'shards (1)', 'failure'),
            (9402, 'shards (2)', 'success'),
        ])
        logs = {
            9401: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        pr_files = [
            {'filename': 'tools/llmtool/llmtool/task_advance.py', 'status': 'modified'},
            {'filename': changed_test, 'status': 'modified'},
        ]
        rerun_calls = []
        repairs = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False):
            res = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(
                    [[linux_ok, run_1]], pr_files=pr_files, jobs_listing=jobs),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
        self.assertEqual(res['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 1)

    def test_mac_sharded_rerun_asked_when_failing_shard_holds_only_other_tests(self):
        task_id = _create_task(self.store)
        run_1 = _mac_check_run(9301, 'failure')
        linux_ok = _check_run(AGGREGATE_JOB_ID_1, 'success')
        jobs = _mac_jobs_listing(9301, [
            (9401, 'shards (1)', 'failure'),
            (9402, 'shards (2)', 'success'),
        ])
        logs = {
            9401: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        rerun_calls = []
        repairs = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False):
            res = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[linux_ok, run_1]], jobs_listing=jobs),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
        self.assertEqual(res['step'], 'WAITING_CI')
        self.assertEqual(res['codes'], [task_advance.CI_RERUN_REQUESTED])
        self.assertEqual(rerun_calls, [WORKFLOW_RUN_ID])
        self.assertEqual(repairs, [])

    def test_mac_unreadable_failing_modules_ask_no_rerun(self):
        task_id = _create_task(self.store)
        run_1 = _mac_check_run(9301, 'failure')
        linux_ok = _check_run(AGGREGATE_JOB_ID_1, 'success')
        jobs = _mac_jobs_listing(9301, [
            (9401, 'shards (1)', 'failure'),
        ])
        rerun_calls = []
        repairs = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False):
            res = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[linux_ok, run_1]], jobs_listing=jobs),
                job_log_fetch=lambda jid: None,
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
        self.assertEqual(res['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 1)

    def test_mac_policy_zero_goes_to_repair_with_no_rerun(self):
        task_id = _create_task(self.store)
        run_1 = _mac_check_run(
            9301, 'failure',
            'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n')
        rerun_calls = []
        repairs = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=False), \
                patch.object(task_advance.formal_review_setting, 'security_gate_code', return_value=None), \
                patch.object(task_advance, '_security_dispatch_needed', return_value=False), \
                patch.object(rp, 'ci_rerun_before_repair_max', return_value=0):
            result = task_advance.advance(
                task_id=task_id, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin(
                    [[_check_run(AGGREGATE_JOB_ID_1, 'success'), run_1]]),
                ci_rerun_call=lambda wf_id: rerun_calls.append(wf_id),
                repair_review_call=lambda **kw: repairs.append(kw) or {'state': 'DISPATCHED'},
                run_task_complete_call=self._completion_call(
                    task_id, ['REQUIRED_CI_FAILED']))
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls, [])
        self.assertEqual(len(repairs), 1)
        self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id), {})

    def test_sidecar_and_temp_symlinks_leave_targets_unchanged(self):
        run_1 = _check_run(AGGREGATE_JOB_ID_1, 'failure')
        logs = {
            SHARD_1_JOB_ID: 'FAIL: test_one (test_alpha.AlphaTests.test_one)\nAssertionError: 1\n',
        }
        outside_dir = Path(self.temp.name).resolve() / 'outside'
        outside_dir.mkdir()

        # 1. Symlink planted at the sidecar name: read returns {}, write refuses, target untouched.
        task_id_sidecar = _create_task(self.store)
        sidecar_target = outside_dir / 'sidecar_target.json'
        sidecar_sentinel = '{"preserved": "sidecar"}\n'
        sidecar_target.write_text(sidecar_sentinel, encoding='utf-8')
        os.symlink(sidecar_target, self.store.root / f'.{task_id_sidecar}.ci-rerun.json')

        self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id_sidecar), {})
        rerun_calls_1 = []
        repairs_1 = []
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            res_1 = task_advance.advance(
                task_id=task_id_sidecar, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls_1.append(wf_id),
                repair_review_call=lambda **kw: repairs_1.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res_1['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls_1, [])
        self.assertEqual(len(repairs_1), 1)
        self.assertEqual(sidecar_target.read_text(encoding='utf-8'), sidecar_sentinel)
        self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id_sidecar), {})

        # 2. Symlink planted at the temporary name: write refuses, target untouched.
        task_id_tmp = _create_task(self.store)
        tmp_target = outside_dir / 'tmp_target.txt'
        tmp_sentinel = 'preserved temporary target\n'
        tmp_target.write_text(tmp_sentinel, encoding='utf-8')
        fixed_uuid = type('FixedUUID', (), {'hex': '0' * 32})()
        os.symlink(
            tmp_target,
            self.store.root / f'.{task_id_tmp}.ci-rerun.json.{fixed_uuid.hex}.tmp',
        )

        rerun_calls_2 = []
        repairs_2 = []
        with patch('llmtool.task_store.uuid.uuid4', return_value=fixed_uuid), \
                patch.object(task_advance, '_d6_snapshot', return_value=self.d6), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance.formal_review_setting, 'required', return_value=True):
            res_2 = task_advance.advance(
                task_id=task_id_tmp, store=self.store, pr_number=PR_NUMBER,
                github_get=_github_standin([[run_1]]),
                job_log_fetch=lambda jid: logs.get(jid),
                ci_rerun_call=lambda wf_id: rerun_calls_2.append(wf_id),
                repair_review_call=lambda **kw: repairs_2.append(kw) or {'state': 'DISPATCHED'},
            )
        self.assertEqual(res_2['step'], 'CI_FAILED')
        self.assertEqual(rerun_calls_2, [])
        self.assertEqual(len(repairs_2), 1)
        self.assertEqual(tmp_target.read_text(encoding='utf-8'), tmp_sentinel)
        self.assertEqual(task_advance._read_ci_rerun_sidecar(self.store, task_id_tmp), {})


if __name__ == '__main__':
    unittest.main()
