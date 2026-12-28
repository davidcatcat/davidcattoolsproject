"""The Mac CI run on the Owner's Mac: which PRs it takes, what counts as a PASS,
and how the workflow reads the result."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / '.github/workflows/llmtool-mac-ci.yml'
HEAD, OTHER = 'a' * 40, 'b' * 40


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f'tools/mac-runner/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pull(**changes):
    value = {'number': 7, 'state': 'open', 'base': {'ref': 'main'},
             'head': {'sha': HEAD, 'repo': {'full_name': 'davidcatcat/davidcattoolsproject'}},
             'labels': [{'name': 'mac-ci'}]}
    value.update(changes)
    return value


def result(**changes):
    value = {'sha': HEAD, 'result': 'PASS', 'seconds': 9,
             'shards': [{'shard': n, 'result': 'PASS', 'tests': 5} for n in (1, 2, 3)]}
    value.update(changes)
    return value


@unittest.skipUnless(os.name == 'posix', 'the program runs on a Mac')
class OwnerMacHostTests(unittest.TestCase):
    def setUp(self):
        self.host = load('owner_mac_ci')

    def test_only_an_open_labelled_pr_of_this_repository_is_taken(self):
        self.assertIsNone(self.host.refusal(pull()))
        refused = {
            'closed': pull(state='closed'),
            'fork': pull(head={'sha': HEAD, 'repo': {'full_name': 'someone/davidcattoolsproject'}}),
            'deleted fork': pull(head={'sha': HEAD, 'repo': None}),
            'other base': pull(base={'ref': 'release'}),
            'no label': pull(labels=[]),
            'intel': pull(labels=[{'name': 'mac-ci'}, {'name': 'mac-ci-intel'}]),
            'short head': pull(head={'sha': 'abc', 'repo': pull()['head']['repo']}),
        }
        for name, value in refused.items():
            with self.subTest(name):
                self.assertIsNotNone(self.host.refusal(value))

    def test_a_pass_needs_all_three_shards_with_tests_at_this_head(self):
        self.assertTrue(self.host.passed(result(), HEAD))
        shards = result()['shards']
        refused = {
            'other head': result(sha=OTHER), 'failed': result(result='FAIL'),
            'two shards': result(shards=shards[:2]),
            'a failed shard': result(shards=[*shards[:2], {**shards[2], 'result': 'FAIL'}]),
            'no tests': result(shards=[*shards[:2], {**shards[2], 'tests': 0}]),
        }
        for name, value in refused.items():
            with self.subTest(name):
                self.assertFalse(self.host.passed(value, HEAD))

    def test_the_longest_waiting_pr_is_chosen_and_a_started_one_is_left_alone(self):
        def jobs(created, status='queued'):
            return {'jobs': [{'name': f'shards ({n}/3)', 'status': status,
                              'created_at': created} for n in (1, 2, 3)]}
        heads = {1: '1' * 40, 2: '2' * 40, 3: '3' * 40}
        answers = {'pulls?': [pull(number=n, head={**pull()['head'], 'sha': sha})
                              for n, sha in heads.items()],
                   '/11/jobs': jobs('2026-12-28T02:00:00Z'),
                   '/12/jobs': jobs('2026-12-28T01:00:00Z'),
                   '/13/jobs': jobs('2026-12-28T00:00:00Z', 'in_progress')}
        for n, sha in heads.items():
            answers[f'head_sha={sha}'] = {'workflow_runs': [
                {'id': 10 + n, 'name': 'llmtool Mac CI', 'status': 'queued'}]}

        def api(path, *args):
            return next(value for key, value in answers.items() if key in path)
        with mock.patch.object(self.host, 'api', api):
            self.assertEqual(self.host.choose_next(), 2)

    def test_only_a_pass_at_an_unchanged_head_is_recorded(self):
        cases = {'pass': (result(), pull(), 0, True),
                 'fail': (result(result='FAIL'), pull(), 1, False),
                 'new head': (result(), pull(head={**pull()['head'], 'sha': OTHER}), 2, False)}
        for name, (answer, later, code, recorded) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                reads, posts = [pull(), later], []

                def api(path, *args):
                    if path.startswith('statuses/'):
                        posts.append((path, args))
                        return {}
                    return reads.pop(0)
                with mock.patch.multiple(self.host, api=api, gh=mock.DEFAULT, STATE=Path(folder),
                                         run_in_vm=mock.Mock(return_value=answer)) as fakes, \
                        mock.patch('builtins.print'):
                    self.assertEqual(self.host.main(['pr', '7', '--execute']), code)
                self.assertEqual([path for path, _ in posts],
                                 [f'statuses/{HEAD}'] if recorded else [])
                self.assertEqual(fakes['gh'].called, recorded)

    def test_without_execute_nothing_runs(self):
        with mock.patch.multiple(self.host, api=mock.Mock(return_value=pull()),
                                 run_in_vm=mock.DEFAULT, gh=mock.DEFAULT) as fakes, \
                mock.patch('builtins.print'):
            self.assertEqual(self.host.main(['pr', '7']), 0)
        fakes['run_in_vm'].assert_not_called()
        fakes['gh'].assert_not_called()


@unittest.skipUnless(os.name == 'posix', 'the program runs on a Mac')
class OwnerMacGuestTests(unittest.TestCase):
    def setUp(self):
        self.guest = load('owner_mac_guest')
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))

    def test_the_shards_of_this_workflow_can_be_run(self):
        for shard in (1, 2, 3):
            steps = dict(self.guest.shard_steps(self.workflow, shard))
            self.assertRegex(steps['Offline canonical shard checks'],
                             rf'ci_test_shards\.py"? 3 "?{shard}\b')
            self.assertIn('Working tree is clean', steps)
            self.assertEqual('Monitor script checks' in steps, shard == 1)

    def test_an_unknown_step_stops_the_run(self):
        for change in ({'uses': 'someone/action@v1'}, {'name': 'x', 'run': 'true', 'if': 'false'},
                       {'name': 'x', 'run': 'true', 'env': {'A': '1'}},
                       {'name': 'x', 'run': 'echo ${{ github.token }}'}):
            workflow = copy.deepcopy(self.workflow)
            workflow['jobs']['shards']['steps'].append(change)
            with self.subTest(change), self.assertRaises(self.guest.Refused):
                self.guest.shard_steps(workflow, 1)

    def test_the_test_step_must_report_pass_for_this_head_and_shard(self):
        text = f'canonical shard: shard 2/3 of 9\ncanonical exact HEAD: {HEAD}\ncanonical result: PASS\n'
        self.assertTrue(self.guest.shard_passed(text, HEAD, 2))
        self.assertFalse(self.guest.shard_passed(text, HEAD, 1))
        self.assertFalse(self.guest.shard_passed(text, OTHER, 2))
        self.assertFalse(self.guest.shard_passed(text.replace('PASS', 'FAIL'), HEAD, 2))


@unittest.skipUnless(os.name == 'posix' and shutil.which('jq') and shutil.which('bash'),
                     'the steps need bash and jq')
class OwnerMacWorkflowTests(unittest.TestCase):
    """Run both workflow steps with a fake gh that answers from a file."""

    def run_step(self, job, answer):
        jobs = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))['jobs']
        script, = [step['run'] for step in jobs[job]['steps']
                   if step.get('name') == 'Owner Mac result']
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if answer is not None:
                (root / 'answer').write_text(json.dumps(answer), encoding='utf-8')
            tool = root / 'gh'
            tool.write_text('#!/bin/sh\nset -e\n'
                            f'test "$2" = "repos/o/r/commits/{HEAD}/statuses?per_page=100"\n'
                            f'jq -r "$4" < "{root}/answer"\n', encoding='utf-8')
            tool.chmod(0o755)
            out = root / 'out'
            out.touch()
            done = subprocess.run(
                ['bash', '-e', '-o', 'pipefail', '-c', script], capture_output=True, text=True,
                env={'PATH': f"{root}{os.pathsep}{os.environ['PATH']}", 'GITHUB_OUTPUT': str(out),
                     'GITHUB_REPOSITORY': 'o/r', 'EXPECTED_SHA': HEAD})
            return done.returncode, out.read_text(encoding='utf-8')

    def test_only_our_newest_success_leaves_the_shards_out(self):
        context, author = load('owner_mac_ci').CONTEXT, {'login': 'ddavidccatssun'}
        good = {'context': context, 'state': 'success', 'creator': author}
        cases = {
            'success': ([good], True),
            'none': ([], False),
            'unreadable': (None, False),
            'other context': ([{**good, 'context': 'x'}], False),
            'other author': ([{**good, 'creator': {'login': 'someone'}}], False),
            'newer failure': ([{**good, 'state': 'failure'}, good], False),
        }
        for name, (answer, accepted) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.run_step('select', answer),
                                 (0, 'run=false\n' if accepted else ''))
                self.assertEqual(self.run_step('check', answer)[0] == 0, accepted)


if __name__ == '__main__':
    unittest.main()
