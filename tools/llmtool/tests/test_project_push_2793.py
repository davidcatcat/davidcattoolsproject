"""Project publish through row 30, with a local bare stand-in for HTTPS."""

import contextlib
import dataclasses
import subprocess
import unittest
from unittest import mock

from llmtool import project_git_network as network
from llmtool import task_advance

import test_project_publish_advance_2793 as base


class ProjectPushTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions['branch_push'] = True
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        hook = self.fx.repo / '.git' / 'hooks' / 'pre-push'
        hook.write_text(f"#!/bin/sh\n: > '{self.fx.markers / 'push'}'\n", encoding='utf-8')
        hook.chmod(0o755)

    def test_only_registered_true_allows_remote_access(self):
        record = self.task()
        record['permissions'] = {'branch_push': True}
        for value in (False, 1, 'true', None):
            with self.subTest(value=value):
                if value is None:
                    del self.project.permissions['branch_push']
                else:
                    self.project.permissions['branch_push'] = value
                result = self.advance(record)
                self.assertEqual(result['codes'], ['PROJECT_PERMISSION_DENIED'])
                head = self.fx.registered_head()
                self.assertNotEqual(head, self.fx.start)
                self.assertEqual(result['head'], head)
                self.registration = dataclasses.replace(self.registration, result_sha=head)
                self.assertEqual(len(self.recorded), 1)
                self.assertEqual(self.network_calls, [])
                self.assert_nothing_unprotected()

    def test_target_branch_refused_before_remote_access(self):
        self.fx.plain('-c', 'core.hooksPath=/dev/null', 'symbolic-ref', 'HEAD',
                      'refs/heads/main')
        self.registration = dataclasses.replace(self.registration, branch='main')
        result = self.advance(self.task())
        self.assertEqual(result['codes'], ['PUBLISH_PROTECTED_BRANCH'])
        self.assertEqual(self.network_calls, [])
        self.assertEqual(self.recorded, [])
        self.assert_nothing_unprotected()

    @contextlib.contextmanager
    def local_remote(self):
        bare = self.fx.base / 'remote.git'
        self.fx.plain('init', '--bare', '-q', str(bare))
        self.fx.plain('fetch', '-q', str(self.fx.repo), 'main:refs/heads/main', cwd=bare)
        self.commands = []
        # Only the fixture's local transport uses this handle. The base
        # fixture monitors all process starts made by advance.
        start = subprocess.Popen

        @contextlib.contextmanager
        def prepare(root, common, origins, *, objects_key=None):
            self.network_calls.append((root, common, tuple(origins)))

            def run(args, **options):
                self.commands.append(args)
                if args[0] not in ('ls-remote', 'push') or args[-2] != base.ORIGIN:
                    raise AssertionError('unexpected network command')
                if args[0] == 'push':
                    self.head_at_push = self.fx.registered_head()
                argv = [base.GIT, *args[:-2], str(bare), args[-1]]
                with start(argv, cwd=self.fx.root, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env={'PATH': '/usr/bin:/bin', 'HOME': str(self.fx.home),
                                'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                                'GIT_ALLOW_PROTOCOL': 'file'}) as proc:
                    out, err = proc.communicate()
                    if 'stderr_sink' in options:
                        options['stderr_sink'].extend(err)
                    return out, proc.returncode
            yield run

        with mock.patch.object(network, '_prepared', side_effect=prepare):
            yield bare

    @contextlib.contextmanager
    def stand_ins(self, selected=base.KEY):
        # Keep the base fixture's GitHub and fetch traps. Exercise the real
        # network argument builders only when local_remote supplies transport.
        read, push = network.read_remote_head, network.push_commit
        with super().stand_ins(selected), mock.patch.object(
                task_advance, '_publish_pr', side_effect=self.fail_if_called('_publish_pr')), \
                mock.patch.object(task_advance, '_project_gh_refused',
                                  side_effect=self.fail_if_called('project gh')):
            if hasattr(self, 'commands'):
                with mock.patch.object(network, 'read_remote_head', read), \
                        mock.patch.object(network, 'push_commit', push):
                    yield
            else:
                yield

    def test_push_recorded_head_verify_and_repeat_without_push(self):
        record = self.task()
        with self.local_remote() as bare:
            first = self.advance(record)
            self.assertEqual(first['codes'], ['PROJECT_PULL_REQUEST_UNSUPPORTED'])
            head = self.fx.registered_head()
            self.assertEqual(first['head'], head)
            self.assertEqual(self.head_at_push, head)
            self.assertEqual(self.fx.plain('rev-parse', 'task', cwd=bare).stdout.strip(),
                             head.encode())
            task = ('ls-remote', '--heads', base.ORIGIN, 'refs/heads/task')
            main = ('ls-remote', '--heads', base.ORIGIN, 'refs/heads/main')
            push = ('push', '--quiet', '--no-verify', '--recurse-submodules=no',
                    base.ORIGIN, f'{head}:refs/heads/task')
            self.assertEqual(self.commands, [task, main, main, push, task])
            self.assertEqual(self.guard_calls, [base.TASK_ID] * 3)
            self.registration = dataclasses.replace(self.registration, result_sha=head)
            second = self.advance(record)
            self.assertEqual(second['codes'], first['codes'])
            self.assertEqual(second['head'], head)
            self.assertEqual(len(self.recorded), 1)
            self.assertEqual([cmd for cmd in self.commands if cmd[0] == 'push'], [push])
            self.assertEqual(self.commands[-1], task)
            self.assertTrue(all(call == (self.fx.root, self.fx.common, (base.ORIGIN,))
                                for call in self.network_calls))
            self.assert_nothing_unprotected()

    def test_failed_push_keeps_cause_and_reason(self):
        with self.local_remote(), mock.patch.object(
                network, 'push_commit', side_effect=network.PushRefused(
                    'REMOTE_REJECTED', 'HOOK_DECLINED')):
            result = self.advance(self.task())
        self.assertEqual(result['codes'], ['PUBLISH_PUSH_FAILED'])
        self.assertEqual(result['push_cause'], 'REMOTE_REJECTED')
        self.assertEqual(result['push_reason'], 'HOOK_DECLINED')
        self.assert_nothing_unprotected()

    def test_success_without_remote_update_refuses(self):
        with self.local_remote(), mock.patch.object(network, 'push_commit', return_value=None):
            result = self.advance(self.task())
        self.assertEqual(result['codes'], ['PUBLISH_HEAD_MOVED'])
        self.assert_nothing_unprotected()


if __name__ == '__main__':
    unittest.main()
