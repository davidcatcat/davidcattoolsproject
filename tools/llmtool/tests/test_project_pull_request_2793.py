"""Project PR publication against a local push target and a recording gh stand-in."""

import contextlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import project_git_network as network
from llmtool import task_advance

import test_project_publish_advance_2793 as base
import test_project_push_2793 as push


class ProjectPullRequestTests(base._Base):
    local_remote = push.ProjectPushTests.local_remote

    def setUp(self):
        super().setUp()
        self.project.permissions.update(branch_push=True, pull_request_write=True)
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        self.calls = []
        self.existing = False
        self.old_head = False
        self.program = str(self.fx.base / 'gh')
        Path(self.program).write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        Path(self.program).chmod(0o700)
        self.marker = self.fx.markers / 'parent-found'

    def store(self, record):
        store = super().store(record)

        def publish(task_id, number, head):
            self.assertEqual(task_id, base.TASK_ID)
            record['published_pr'] = {'pr': number, 'head_sha': head}

        store.record_published_pr = publish
        return store

    @contextlib.contextmanager
    def stand_ins(self, selected=base.KEY):
        read, send = network.read_remote_head, network.push_commit
        run, start = subprocess.run, subprocess.Popen
        temporary = tempfile.TemporaryDirectory

        def directory(**kwargs):
            return temporary(dir=self.fx.repo, **kwargs)

        def gh(argv, *args, **kwargs):
            if argv[0] != self.program:
                return run(argv, *args, **kwargs)
            cwd, env = Path(kwargs['cwd']), kwargs['env']
            self.calls.append((argv, cwd, set(env)))
            self.assertEqual(cwd.parent, self.fx.repo)
            self.assertEqual(env['GIT_CEILING_DIRECTORIES'], str(cwd.parent))
            self.assertEqual(cwd.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(cwd.iterdir()), [])
            self.assertEqual(self.commands[-1][-1], 'refs/heads/task')
            # Probe from the exact gh directory with the exact child environment.
            with start([base.GIT, 'rev-parse', '--show-toplevel'], cwd=cwd, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                proc.communicate()
                if proc.returncode == 0:
                    self.marker.touch()
            head = self.fx.start if self.old_head else self.fx.registered_head()
            repo = {'full_name': base.SLUG}
            pull = {'number': 17, 'state': 'open',
                    'base': {'ref': 'main', 'repo': repo},
                    'head': {'ref': 'task', 'sha': head, 'repo': repo}}
            response = pull if 'POST' in argv else ([pull] if self.existing else [])
            return subprocess.CompletedProcess(argv, 0, json.dumps(response).encode())

        with super().stand_ins(selected), \
                mock.patch.object(network, 'read_remote_head', read), \
                mock.patch.object(network, 'push_commit', send), \
                mock.patch.object(network.ai_github_exec, 'verified_ai_env', return_value={
                    'GH_CONFIG_DIR': str(self.fx.home), 'PATH': str(self.fx.base),
                }) as identity, \
                mock.patch.object(tempfile, 'TemporaryDirectory', side_effect=directory), \
                mock.patch.object(subprocess, 'run', side_effect=gh):
            before = len(self.calls)
            yield
            self.assertEqual(identity.call_count, len(self.calls) - before)

    def check_calls(self, methods):
        self.assertEqual([args[4] for args, _, _ in self.calls], methods)
        self.assertEqual(len({cwd for _, cwd, _ in self.calls}), len(methods))
        for args, cwd, names in self.calls:
            self.assertEqual(args[:4], [self.program, 'api', f'repos/{base.SLUG}/pulls',
                                        '--method'])
            self.assertFalse(cwd.exists())
            self.assertIn('GH_CONFIG_DIR', names)
            self.assertNotIn('GIT_DIR', names)
        if methods:
            self.assertEqual(self.calls[0][0][5:], ['-f', 'state=open', '-f',
                                                    'head=example-org:task'])
        self.assert_nothing_unprotected()

    def test_create_record_and_stop_before_further_git_or_github(self):
        record = self.task()
        # Control for the marker probe: without the ceiling Git finds the parent.
        with tempfile.TemporaryDirectory(dir=self.fx.repo) as child:
            self.assertEqual(self.fx.plain('rev-parse', '--show-toplevel', cwd=child)
                             .stdout.decode().strip(), str(self.fx.repo))
        with self.local_remote():
            result = self.advance(record)
            self.assertEqual(result['codes'], [])
            self.assertEqual(record['published_pr'],
                             {'pr': 17, 'head_sha': self.fx.registered_head()})
            counts = len(self.processes), len(self.commands)
            for options in ({'merge': True}, {'pr_number': 17}, {'integration_pr': 17},
                            {'executor_task': base.EXECUTOR}):
                with self.stand_ins():
                    stopped = task_advance.advance(task_id=base.TASK_ID, store=self.store(record),
                        **options, github_get=self.fail_if_called('github_get'))
                self.assertEqual(stopped['codes'], ['PROJECT_STEP_UNSUPPORTED'])
                self.assertEqual((len(self.processes), len(self.commands)), counts)
        self.check_calls(['GET', 'POST'])
        self.assertIn('head=task', self.calls[1][0])
        self.assertIn('base=main', self.calls[1][0])

    def test_reuse_open_pr(self):
        self.existing = True
        record = self.task()
        with self.local_remote():
            self.assertEqual(self.advance(record)['codes'], [])
        self.assertEqual(record['published_pr'], {'pr': 17, 'head_sha': self.fx.registered_head()})
        self.check_calls(['GET'])

    def test_other_head_is_left_alone(self):
        self.existing = self.old_head = True
        record = self.task()
        with self.local_remote():
            self.assertEqual(self.advance(record)['codes'], ['PUBLISH_GITHUB_FAILED'])
        self.assertNotIn('published_pr', record)
        self.check_calls(['GET'])

    def test_permission_must_be_registered_true_even_after_push(self):
        self.project.permissions['pull_request_write'] = 1
        record = self.task()
        record['permissions'] = {'pull_request_write': True}
        with self.local_remote():
            self.assertEqual(self.advance(record)['codes'], ['PROJECT_PERMISSION_DENIED'])
        self.assertEqual(self.head_at_push, self.fx.registered_head())
        self.assertNotIn('published_pr', record)
        self.check_calls([])


if __name__ == '__main__':
    unittest.main()
