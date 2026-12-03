"""#3280: a PR that carries mac-ci but gets no Mac CI run stops advance.

The skipped-Mac labeller used to return WAITING_CI for a PR that already had the
mac-ci label, without labelling again. When GitHub never delivered the labeled
event, task drive polled WAITING_CI without limit (PR #3233). Now, once the
policy.json wait has passed since the latest mac-ci labeled event and no Mac CI
workflow run exists at the exact head created at or after it, advance stops with
MAC_CI_LABEL_NO_RUN and names the label removal. Any read failure keeps WAITING_CI.

All GitHub reads here are synthetic: fake callables return the listings.
"""

import contextlib
import copy
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from llmtool import repair_policy as rp
from llmtool import task_advance
from llmtool import task_drive
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError


TASK = '1' * 32
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
PR_NUMBER = 17
MAC_WORKFLOW = '.github/workflows/llmtool-mac-ci.yml'
EVENTS_PATH = f'issues/{PR_NUMBER}/events?per_page=100'
RUNS_PATH = f'actions/runs?head_sha={HEAD}&per_page=100'
POLICY_LABEL = 'tools/llmtool/policy.json'
KEY = 'mac_ci_label_no_run_wait_seconds'
BASE_POLICY = {'schema_version': 1, 'repair_max': 5, 'parent_debug_max': 1,
               'group_debug_max': 3, 'child_max': 3, 'replan_max': 1,
               'test_fail_max': 5, 'review_fail_max': 6,
               'waiting_notify_after_hours': 24}

HOUR = 3600
STOP = 'STOPPED'

# The drift check is a script, not an installed module; load it by path.
_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'guidance_drift_check.py'
_SPEC = importlib.util.spec_from_file_location('guidance_drift_check_3280', _SCRIPT)
drift = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(drift)


def ago(seconds):
    """A GitHub style UTC time this many seconds before now."""
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def labeled(seconds_ago, name='mac-ci'):
    return {'event': 'labeled', 'label': {'name': name}, 'created_at': ago(seconds_ago)}


def mac_run(seconds_ago, *, head=HEAD, path=MAC_WORKFLOW):
    return {'head_sha': head, 'path': path, 'created_at': ago(seconds_ago)}


def pull_request(labels=('mac-ci',)):
    return {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
            'merged': False, 'mergeable': True,
            'labels': [{'name': name} for name in labels]}


def synthetic_get(*, labels=('mac-ci',), events=None, runs=None, events_error=False,
                  runs_error=False, calls=None):
    """A fake GitHub read; events and runs are the listings it returns."""
    def get(path):
        if calls is not None:
            calls.append(path)
        if path == f'pulls/{PR_NUMBER}':
            return pull_request(labels)
        if path == EVENTS_PATH:
            if events_error:
                raise RuntimeError('events unavailable')
            return events
        if path == RUNS_PATH:
            if runs_error:
                raise RuntimeError('runs unavailable')
            return runs
        if path == f'pulls/{PR_NUMBER}/files?per_page=100':
            return [{'filename': 'src/module.py'}]
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [{
                'id': 1, 'name': 'check (Linux 3.14)', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success'}]}
        if path == 'branches/main':
            return {'commit': {'sha': 'e' * 40}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        return []
    return get


def d6():
    return {'root': '/repo/task', 'common_dir': '/repo/.git', 'branch': 'feat/task',
            'task_id': 'executor-1', 'result_head': HEAD,
            'recorded_result_head': HEAD, 'registered_result_head': HEAD,
            'dirty': False, 'state': 'CLEAN'}


def base_record():
    return {
        'task_id': TASK, 'run_id': '2' * 32, 'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [{'pr': PR_NUMBER, 'head_sha': HEAD, 'version': 1,
                                   'state': 'COMPLETED',
                                   'review_result': {'verdict': 'PASS'}}],
        'review_repair_claims': [],
        'completion_events': [{'event_id': '4' * 32, 'source': 'REVIEWER',
                               'source_sha': HEAD, 'version': 1,
                               'outcome': 'REVIEW_PASS'}],
        'remote_test_outcomes': [{'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED', 'executor_task': 'executor-1',
            'sha': HEAD, 'modules': []}],
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
    }


class Store:
    def __init__(self, record=None):
        self.record = copy.deepcopy(base_record() if record is None else record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.record.update(copy.deepcopy(changes))
        return self.record

    def record_completion_event(self, *_args, **_kwargs):
        return {'created': True}


class Runner:
    """A fake gh runner that records every command and never touches GitHub."""
    def __init__(self):
        self.calls = []

    def __call__(self, root, args):
        self.calls.append((root, list(args)))
        return type('Result', (), {'returncode': 0, 'stdout': b''})()


def call_labeller(get, runner=None, **extra):
    runner = Runner() if runner is None else runner
    pr = pull_request()
    with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
            patch.object(task_advance, '_pr_snapshot', return_value=pr), \
            patch.object(task_advance, '_merge_checks',
                         return_value='MERGE_MACOS_CHECK_SKIPPED'):
        result = task_advance.label_mac_ci_for_skipped_check(
            task_id=TASK, store=Store(), pr_number=PR_NUMBER, github_get=get,
            merge_gh_runner=runner, cwd='/repo/task', **extra)
    return result, runner


class LabellerStopTests(unittest.TestCase):
    def assertWaiting(self, result, runner):
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(result['codes'], [])
        self.assertEqual(runner.calls, [])

    def test_3233_shape_stops_with_the_named_code_and_next(self):
        # One Mac run before the label, none after it, the wait long passed.
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': [
            mac_run(3 * HOUR)]})
        result, runner = call_labeller(get)
        self.assertEqual(result['step'], STOP)
        self.assertEqual(result['codes'], ['MAC_CI_LABEL_NO_RUN'])
        self.assertIn('remove the mac-ci label', result['next'])
        self.assertEqual(result['result']['pr'], PR_NUMBER)
        self.assertEqual(result['result']['head'], HEAD)
        self.assertEqual(runner.calls, [])  # the stop never labels

    def test_stop_with_no_run_at_all_at_the_head(self):
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': []})
        result, runner = call_labeller(get)
        self.assertEqual((result['step'], result['codes']),
                         (STOP, ['MAC_CI_LABEL_NO_RUN']))
        self.assertEqual(runner.calls, [])

    def test_inside_the_wait_keeps_waiting_ci(self):
        get = synthetic_get(events=[labeled(60)], runs={'workflow_runs': [
            mac_run(3 * HOUR)]})
        result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_a_run_after_the_label_keeps_waiting_ci(self):
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': [
            mac_run(3 * HOUR), mac_run(HOUR)]})
        result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_a_run_created_at_the_label_time_counts_as_after(self):
        stamp = ago(2 * HOUR)
        get = synthetic_get(
            events=[{'event': 'labeled', 'label': {'name': 'mac-ci'},
                     'created_at': stamp}],
            runs={'workflow_runs': [{'head_sha': HEAD, 'path': MAC_WORKFLOW,
                                     'created_at': stamp}]})
        result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_runs_of_another_workflow_or_head_do_not_count(self):
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': [
            mac_run(HOUR, path='.github/workflows/llmtool-linux-ci.yml'),
            mac_run(HOUR, head=OTHER_HEAD)]})
        result, _ = call_labeller(get)
        self.assertEqual((result['step'], result['codes']),
                         (STOP, ['MAC_CI_LABEL_NO_RUN']))

    def test_the_latest_labeled_event_decides(self):
        # An old labeled event and one inside the wait: the latest is inside it.
        get = synthetic_get(
            events=[labeled(5 * HOUR), labeled(30), labeled(HOUR, name='other')],
            runs={'workflow_runs': []})
        result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_only_mac_ci_labeled_events_count(self):
        # No mac-ci labeled event at all is doubt, not a stop.
        events = [labeled(2 * HOUR, name='other'),
                  {'event': 'unlabeled', 'label': {'name': 'mac-ci'},
                   'created_at': ago(2 * HOUR)},
                  {'event': 'commented', 'created_at': ago(2 * HOUR)}]
        get = synthetic_get(events=events, runs={'workflow_runs': []})
        result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_an_unreadable_events_listing_keeps_waiting_ci(self):
        runs = {'workflow_runs': []}
        for case, kwargs in (
                ('raises', {'events_error': True}),
                ('not a list', {'events': {'unexpected': True}}),
                ('item not a dict', {'events': ['labeled']}),
                ('bad time', {'events': [{'event': 'labeled',
                                          'label': {'name': 'mac-ci'},
                                          'created_at': 'yesterday'}]})):
            with self.subTest(case=case):
                get = synthetic_get(runs=runs, **kwargs)
                result, runner = call_labeller(get)
                self.assertWaiting(result, runner)

    def test_an_unreadable_runs_listing_keeps_waiting_ci(self):
        events = [labeled(2 * HOUR)]
        for case, kwargs in (
                ('raises', {'runs_error': True}),
                ('not a dict', {'runs': []}),
                ('no workflow_runs list', {'runs': {'workflow_runs': 'none'}}),
                ('item not a dict', {'runs': {'workflow_runs': ['run']}}),
                ('bad time', {'runs': {'workflow_runs': [
                    {'head_sha': HEAD, 'path': MAC_WORKFLOW,
                     'created_at': 'unknown'}]}})):
            with self.subTest(case=case):
                get = synthetic_get(events=events, **kwargs)
                result, runner = call_labeller(get)
                self.assertWaiting(result, runner)

    def test_a_full_last_runs_page_is_doubt_not_a_stop(self):
        full = {'workflow_runs': [mac_run(3 * HOUR, head=OTHER_HEAD)
                                  for _ in range(100)]}
        get = synthetic_get(events=[labeled(2 * HOUR)], runs=full)

        def paged(path):
            # Page 2 onward is not served by the fake, so the listing is incomplete.
            if path.startswith('actions/runs?') and path != RUNS_PATH:
                raise RuntimeError('page unavailable')
            return get(path)

        result, runner = call_labeller(paged)
        self.assertWaiting(result, runner)

    def test_the_wait_comes_from_the_policy_loader(self):
        events = [labeled(120)]
        runs = {'workflow_runs': []}
        with patch.object(rp, 'mac_ci_label_no_run_wait_seconds', return_value=60):
            result, _ = call_labeller(synthetic_get(events=events, runs=runs))
        self.assertEqual((result['step'], result['codes']),
                         (STOP, ['MAC_CI_LABEL_NO_RUN']))
        with patch.object(rp, 'mac_ci_label_no_run_wait_seconds', return_value=300):
            result, runner = call_labeller(synthetic_get(events=events, runs=runs))
        self.assertWaiting(result, runner)

    def test_an_unreadable_policy_keeps_waiting_ci(self):
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': []})
        with patch.object(rp, 'mac_ci_label_no_run_wait_seconds',
                          side_effect=LLMToolError('POLICY_INVALID')):
            result, runner = call_labeller(get)
        self.assertWaiting(result, runner)

    def test_the_label_absent_keeps_the_existing_labelling(self):
        calls = []
        get = synthetic_get(labels=(), events=[labeled(2 * HOUR)],
                            runs={'workflow_runs': []}, calls=calls)
        result, runner = call_labeller(get)
        self.assertEqual((result['step'], result['codes']), ('WAITING_CI', []))
        self.assertEqual(runner.calls, [('/repo/task',
                                         ['pr', 'edit', '17', '--add-label', 'mac-ci'])])
        self.assertNotIn(EVENTS_PATH, calls)  # no events or runs read to label
        self.assertNotIn(RUNS_PATH, calls)

    def test_stop_only_never_labels(self):
        get = synthetic_get(events=[labeled(2 * HOUR)], runs={'workflow_runs': []})
        result, runner = call_labeller(get, stop_only=True)
        self.assertEqual((result['step'], result['codes']),
                         (STOP, ['MAC_CI_LABEL_NO_RUN']))
        self.assertEqual(runner.calls, [])
        absent = synthetic_get(labels=())
        result, runner = call_labeller(absent, stop_only=True)
        self.assertIsNone(result)
        self.assertEqual(runner.calls, [])
        inside = synthetic_get(events=[labeled(60)], runs={'workflow_runs': []})
        result, runner = call_labeller(inside, stop_only=True)
        self.assertIsNone(result)
        self.assertEqual(runner.calls, [])


class AdvanceStopTests(unittest.TestCase):
    def run_one(self, entry, get, runner=None):
        store = Store()
        runner = Runner() if runner is None else runner

        def complete(_args, *, store):
            store.record['completion']['missing_gates'] = ['CI_WORKFLOW_JOBS_INVALID']
            return 0

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_pr_changed_test_modules',
                             return_value=((), None)), \
                patch.object(task_advance, '_merge_checks',
                             return_value='MERGE_MACOS_CHECK_SKIPPED'), \
                patch.object(task_submission_cli, 'run_task_complete',
                             side_effect=complete), \
                patch.object(task_submission_cli, 'run_task_remote_test',
                             return_value=0):
            result = entry(
                task_id=TASK, store=store, pr_number=PR_NUMBER, github_get=get,
                publish_git_runner=lambda _root, _args: type(
                    'Result', (), {'returncode': 0, 'stdout': b''})(),
                publish_gh_runner=runner, merge_gh_runner=runner,
                dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'})
        return result, runner

    def test_advance_stops_in_the_3233_shape(self):
        get = synthetic_get(events=[labeled(2 * HOUR)],
                            runs={'workflow_runs': [mac_run(3 * HOUR)]})
        result, runner = self.run_one(task_advance.advance, get)
        self.assertEqual(result['step'], STOP)
        self.assertIn('MAC_CI_LABEL_NO_RUN', result['codes'])
        self.assertIn('CI_WORKFLOW_JOBS_INVALID', result['codes'])
        self.assertIn('remove the mac-ci label', result['next'])
        self.assertEqual(runner.calls, [])

    def test_advance_inside_the_wait_is_waiting_ci(self):
        get = synthetic_get(events=[labeled(60)],
                            runs={'workflow_runs': [mac_run(3 * HOUR)]})
        result, runner = self.run_one(task_advance.advance, get)
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertNotIn('MAC_CI_LABEL_NO_RUN', result['codes'])
        self.assertIn('MAC_CI_LABEL_READY', result['codes'])
        self.assertEqual(runner.calls, [])

    def test_advance_with_a_run_after_the_label_is_waiting_ci(self):
        get = synthetic_get(events=[labeled(2 * HOUR)],
                            runs={'workflow_runs': [mac_run(HOUR)]})
        result, _ = self.run_one(task_advance.advance, get)
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertNotIn('MAC_CI_LABEL_NO_RUN', result['codes'])

    def test_advance_with_unreadable_reads_is_waiting_ci(self):
        for kwargs in ({'events_error': True, 'runs': {'workflow_runs': []}},
                       {'events': [labeled(2 * HOUR)], 'runs_error': True}):
            with self.subTest(kwargs=sorted(kwargs)):
                result, _ = self.run_one(task_advance.advance, synthetic_get(**kwargs))
                self.assertEqual(result['step'], 'WAITING_CI')
                self.assertNotIn('MAC_CI_LABEL_NO_RUN', result['codes'])

    def test_plan_shows_the_same_stop(self):
        get = synthetic_get(events=[labeled(2 * HOUR)],
                            runs={'workflow_runs': [mac_run(3 * HOUR)]})
        planned, runner = self.run_one(task_advance.plan_advance, get)
        real, _ = self.run_one(task_advance.advance, get)
        self.assertEqual(planned['step'], STOP)
        self.assertEqual(planned['step'], real['step'])
        self.assertIn('MAC_CI_LABEL_NO_RUN', planned['codes'])
        self.assertEqual(planned['next'], real['next'])
        self.assertEqual(runner.calls, [])

    def test_plan_keeps_run_task_complete_when_no_stop_applies(self):
        cases = (
            ('inside the wait', {'events': [labeled(60)],
                                 'runs': {'workflow_runs': []}}),
            ('run after the label', {'events': [labeled(2 * HOUR)],
                                     'runs': {'workflow_runs': [mac_run(HOUR)]}}),
            ('events unreadable', {'events_error': True,
                                   'runs': {'workflow_runs': []}}),
            ('label absent', {'labels': (), 'events': [labeled(2 * HOUR)],
                              'runs': {'workflow_runs': []}}),
        )
        for case, kwargs in cases:
            with self.subTest(case=case):
                planned, runner = self.run_one(
                    task_advance.plan_advance, synthetic_get(**kwargs))
                self.assertEqual(planned['step'], 'RUN_TASK_COMPLETE')
                self.assertNotIn('MAC_CI_LABEL_NO_RUN', planned['codes'])
                self.assertEqual(runner.calls, [])


class DriveStopTests(unittest.TestCase):
    QUOTA = {'core': {'remaining': 5000, 'reset': 1700000100},
             'graphql': {'remaining': 5000, 'reset': 1700000200}}

    def drive(self, merge):
        calls, pauses = [], []

        def advance(**kwargs):
            calls.append(kwargs)
            return {'task_id': 't', 'step': 'STOPPED', 'next': 'remove the mac-ci label',
                    'codes': ['CI_WORKFLOW_JOBS_INVALID', 'MAC_CI_LABEL_NO_RUN']}

        result = task_drive.drive(
            task_id='t', merge=merge, advance_call=advance, sleep=pauses.append,
            code_tree_read=lambda: 'd' * 64, quota_read=lambda: self.QUOTA)
        return result, calls, pauses

    def test_drive_returns_on_the_stop_without_polling(self):
        for merge in (False, True):
            with self.subTest(merge=merge):
                result, calls, pauses = self.drive(merge)
                self.assertEqual(result['step'], 'STOPPED')
                self.assertIn('MAC_CI_LABEL_NO_RUN', result['codes'])
                self.assertEqual(len(calls), 1)
                self.assertEqual(pauses, [])


class PolicyKeyTests(unittest.TestCase):
    def write(self, value):
        handle, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(handle, 'w') as stream:
            stream.write(value if type(value) is str else json.dumps(value))
        self.addCleanup(os.unlink, path)
        return path

    def test_absent_key_keeps_the_loader_default(self):
        self.assertEqual(rp.MAC_CI_LABEL_NO_RUN_WAIT_SECONDS, 1800)
        self.assertEqual(rp.mac_ci_label_no_run_wait_seconds(self.write(BASE_POLICY)),
                         rp.MAC_CI_LABEL_NO_RUN_WAIT_SECONDS)

    def test_the_key_is_read_from_the_policy(self):
        for value in (1, 600, 1001, 10 ** 9):
            with self.subTest(value=value):
                path = self.write(dict(BASE_POLICY, **{KEY: value}))
                self.assertEqual(rp.load_policy(path)[KEY], value)
                self.assertEqual(rp.mac_ci_label_no_run_wait_seconds(path), value)

    def test_the_repository_policy_records_the_wait(self):
        self.assertEqual(rp.load_policy()[KEY], 1800)
        self.assertEqual(rp.mac_ci_label_no_run_wait_seconds(), 1800)

    def test_invalid_values_refuse_policy_invalid(self):
        for value in (0, -1, '5', True, False, 2.5, None, [5], {'value': 5}):
            with self.subTest(value=value):
                with self.assertRaises(LLMToolError) as caught:
                    rp.load_policy(self.write(dict(BASE_POLICY, **{KEY: value})))
                self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    def test_other_unknown_keys_are_still_refused(self):
        with self.assertRaises(LLMToolError):
            rp.load_policy(self.write(dict(BASE_POLICY, unknown_limit=1)))


class DriftSchemaTests(unittest.TestCase):
    def findings(self, policy):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        rule_dir = root / 'tools' / 'llmtool'
        rule_dir.mkdir(parents=True)
        (rule_dir / 'policy.json').write_text(json.dumps(policy), encoding='utf-8')
        return drift.check_rule_files(root)

    def test_the_key_is_admitted_with_the_repair_policy_type_rule(self):
        self.assertEqual(
            self.findings(dict(BASE_POLICY, **{KEY: rp.MAC_CI_LABEL_NO_RUN_WAIT_SECONDS})),
            [])
        for value in (0, -1, True, '5'):
            with self.subTest(value=value):
                self.assertEqual(
                    self.findings(dict(BASE_POLICY, **{KEY: value})),
                    [f'{POLICY_LABEL}: RULE_SCHEMA $.{KEY} must be an integer >= 1'])

    def test_the_repository_policy_passes_the_drift_check(self):
        with open(rp.policy_path(), encoding='utf-8') as stream:
            self.assertEqual(self.findings(json.load(stream)), [])


if __name__ == '__main__':
    unittest.main()
