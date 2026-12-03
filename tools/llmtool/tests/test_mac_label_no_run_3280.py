"""#3280: a present mac-ci label with no run after it stops advance after a wait."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import repair_policy, task_advance, task_drive  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

TASK_ID = '1' * 32
RUN_ID = '2' * 32
EXECUTOR = 'executor-1'
NUMBER = 17
HEAD = 'a' * 40
NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
MAC_PATH = '.github/workflows/llmtool-mac-ci.yml'
POLICY = Path(__file__).resolve().parents[1] / 'policy.json'


def _record():
    return {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': EXECUTOR,
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [],
    }


def _d6():
    return {'root': '/fake/d6', 'task_id': EXECUTOR, 'result_head': HEAD,
            'recorded_result_head': HEAD, 'dirty': False, 'state': 'CLEAN'}


def _pull(labels=('mac-ci',)):
    return {'number': NUMBER, 'state': 'open', 'merged': False,
            'mergeable': True, 'head': {'sha': HEAD},
            'labels': [{'name': name} for name in labels]}


def _events(labeled_at, *, name='mac-ci'):
    return [{'event': 'labeled', 'label': {'name': name},
             'created_at': labeled_at.strftime('%Y-%m-%dT%H:%M:%SZ')}]


def _runs(*created_at):
    return {'total_count': len(created_at),
            'workflow_runs': [{'head_sha': HEAD, 'path': MAC_PATH, 'status': 'completed',
                               'created_at': moment.strftime('%Y-%m-%dT%H:%M:%SZ')}
                              for moment in created_at]}


class _Store:
    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise LLMToolError('TASK_NOT_FOUND')
        return copy.deepcopy(self.record)


class _Github:
    def __init__(self, *, events=None, runs=None, pull=None,
                 events_error=False, runs_error=False):
        self.events = [] if events is None else events
        self.runs = _runs() if runs is None else runs
        self.pull = _pull() if pull is None else pull
        self.events_error = events_error
        self.runs_error = runs_error
        self.reads = []

    def __call__(self, path):
        self.reads.append(path)
        if path == f'pulls/{NUMBER}':
            return copy.deepcopy(self.pull)
        if path.startswith(f'issues/{NUMBER}/events?'):
            if self.events_error:
                raise OSError('events unavailable')
            return copy.deepcopy(self.events)
        if path.startswith('actions/') and 'head_sha=' in path:
            if self.runs_error:
                raise OSError('runs unavailable')
            return copy.deepcopy(self.runs)
        raise LookupError(path)


def _runner():
    calls = []

    def run(root, args):
        calls.append((root, args))
        return type('R', (), {'returncode': 0})()
    return calls, run


def _label(github, *, plan=False, now=NOW, runner=None):
    calls, default_runner = _runner()
    run = default_runner if runner is None else runner
    with mock.patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
            mock.patch.object(task_advance, '_merge_checks',
                              return_value='MERGE_MACOS_CHECK_SKIPPED'):
        answer = task_advance.label_mac_ci_for_skipped_check(
            task_id=TASK_ID, store=_Store(_record()), pr_number=NUMBER,
            github_get=github, merge_gh_runner=run, plan=plan, now=now)
    return answer, calls


def _review_record():
    record = _record()
    record['review_dispatch_claim'] = [{
        'pr': NUMBER, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}]
    return record


REVIEW_EVENT = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                'outcome': 'REVIEW_PASS'}


class MacLabelNoRunStopTests(unittest.TestCase):
    def test_hash_3233_shape_stops_after_the_wait(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(NOW - timedelta(hours=2)))
        answer, calls = _label(github)
        self.assertEqual(answer['step'], 'STOPPED', answer)
        self.assertEqual(answer['codes'], [task_advance.MAC_CI_LABEL_NO_RUN])
        self.assertEqual(answer['next'], task_advance.MAC_CI_LABEL_NO_RUN_NEXT)
        self.assertEqual(calls, [])

    def test_same_shape_inside_the_wait_keeps_waiting(self):
        github = _Github(events=_events(NOW - timedelta(seconds=30)),
                         runs=_runs(NOW - timedelta(hours=2)))
        answer, _ = _label(github)
        self.assertEqual(answer['step'], 'WAITING_CI', answer)

    def test_run_after_the_label_keeps_waiting(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(NOW - timedelta(minutes=30)))
        answer, _ = _label(github)
        self.assertEqual(answer['step'], 'WAITING_CI', answer)

    def test_unreadable_events_listing_keeps_waiting(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(), events_error=True)
        answer, _ = _label(github)
        self.assertEqual(answer['step'], 'WAITING_CI', answer)

    def test_unreadable_runs_listing_keeps_waiting(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(), runs_error=True)
        answer, _ = _label(github)
        self.assertEqual(answer['step'], 'WAITING_CI', answer)

    def test_absent_label_still_uses_the_existing_labelling_path(self):
        github = _Github(events=[], runs=_runs(), pull=_pull(labels=()))
        answer, calls = _label(github)
        self.assertEqual(answer['step'], 'WAITING_CI', answer)
        self.assertEqual(calls, [('/fake/d6', ['pr', 'edit', str(NUMBER),
                                              '--add-label', 'mac-ci'])])

    def test_plan_reports_the_same_stop_without_labelling(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(NOW - timedelta(hours=2)))
        answer, calls = _label(github, plan=True)
        self.assertEqual(answer['step'], 'STOPPED', answer)
        self.assertEqual(calls, [])


class AdvanceMacLabelStopTests(unittest.TestCase):
    def _plan(self, github):
        record = _review_record()
        with mock.patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                mock.patch.object(task_advance, '_review_outcomes',
                                  return_value=[dict(REVIEW_EVENT)]), \
                mock.patch.object(task_advance, '_merge_checks',
                                  return_value='MERGE_MACOS_CHECK_SKIPPED'):
            return task_advance.plan_advance(
                task_id=TASK_ID, store=_Store(record), pr_number=NUMBER,
                github_get=github, now=NOW)

    def _advance(self, github):
        store = _Store(_review_record())

        def complete(_args, *, store):
            store.record['completion']['missing_gates'] = [
                'CI_WORKFLOW_JOBS_INVALID']
            return 0

        with mock.patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                mock.patch.object(task_advance, '_review_outcomes',
                                  return_value=[dict(REVIEW_EVENT)]), \
                mock.patch.object(task_advance, '_merge_checks',
                                  return_value='MERGE_MACOS_CHECK_SKIPPED'):
            return task_advance.advance(
                task_id=TASK_ID, store=store, pr_number=NUMBER,
                github_get=github, run_task_complete_call=complete,
                publish_gh_runner=lambda *_args: type('R', (), {'returncode': 0})(),
                now=NOW)

    def test_plan_shows_the_stop_and_its_next_action(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(NOW - timedelta(hours=2)))
        answer = self._plan(github)
        self.assertEqual(answer['step'], 'STOPPED', answer)
        self.assertEqual(answer['codes'], [task_advance.MAC_CI_LABEL_NO_RUN])
        self.assertEqual(answer['next'], task_advance.MAC_CI_LABEL_NO_RUN_NEXT)

    def test_advance_returns_the_stop_and_drive_stops_on_it(self):
        github = _Github(events=_events(NOW - timedelta(hours=1)),
                         runs=_runs(NOW - timedelta(hours=2)))
        answer = self._advance(github)
        self.assertEqual(answer['step'], 'STOPPED', answer)
        self.assertEqual(answer['codes'], [task_advance.MAC_CI_LABEL_NO_RUN])
        self.assertEqual(answer['next'], task_advance.MAC_CI_LABEL_NO_RUN_NEXT)

        calls = []

        def advance_call(**kwargs):
            calls.append(kwargs)
            return answer

        driven = task_drive.drive(
            task_id=TASK_ID, advance_call=advance_call,
            code_tree_read=lambda: 'c' * 64,
            sleep=lambda _seconds: self.fail('drive must not poll a stop'))
        self.assertEqual(driven['step'], 'STOPPED')
        self.assertEqual(len(calls), 1)


class MacLabelNoRunPolicyTests(unittest.TestCase):
    def _write(self, value):
        handle, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(handle, 'w') as stream:
            stream.write(value if type(value) is str else json.dumps(value))
        self.addCleanup(os.unlink, path)
        return path

    def test_repository_policy_has_the_key_and_loader_reads_it(self):
        with open(POLICY, 'rb') as stream:
            self.assertEqual(json.loads(stream.read().decode('utf-8'))[
                'mac_label_no_run_wait_seconds'], 1800)
        self.assertEqual(repair_policy.mac_label_no_run_wait_seconds(POLICY), 1800)

        base = json.loads(POLICY.read_text(encoding='utf-8'))
        base['mac_label_no_run_wait_seconds'] = 7
        self.assertEqual(repair_policy.mac_label_no_run_wait_seconds(
            self._write(base)), 7)

    def test_invalid_wait_value_refuses(self):
        base = json.loads(POLICY.read_text(encoding='utf-8'))
        base['mac_label_no_run_wait_seconds'] = 0
        with self.assertRaises(LLMToolError) as caught:
            repair_policy.mac_label_no_run_wait_seconds(self._write(base))
        self.assertEqual(str(caught.exception), 'POLICY_INVALID')

    def test_policy_schema_admits_the_new_key(self):
        script = (Path(__file__).resolve().parents[1] / 'scripts'
                  / 'guidance_drift_check.py')
        spec = importlib.util.spec_from_file_location('_guidance_drift_check', script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        value = json.loads(POLICY.read_text(encoding='utf-8'))
        self.assertEqual(module.RULE_SCHEMAS['policy.json'].errors(value, '$'), [])


if __name__ == '__main__':
    unittest.main()
