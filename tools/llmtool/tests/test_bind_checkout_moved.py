"""A session bind reads llmtool's checkout again while the checkout moves forward.

The checkout is a made-up Git repository, the worktree script is never started
for real, and the wait between two readings is a stand-in, so no test waits.
All values are synthetic.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_opencode_bind_retry as bind_retry
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import trust as trust_module

HELPER = 'tools/llmtool/scripts/d6_worktree_env.py'
LIFECYCLE = 'tools/llmtool/scripts/d6_worktree_lifecycle.py'
DISPATCHER = 'tools/llmtool/llmtool/task_submission_cli.py'
ORIGIN = 'https://example.invalid/example-org/llmtool-own.git'
SESSION = 'ses_abc123'
UNTRUSTED = 'D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED'
UNAVAILABLE = 'D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE'


class BindWhileCheckoutMovesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name)) / 'llmtool-own'
        for relative in (HELPER, LIFECYCLE, DISPATCHER):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# old\n', encoding='utf-8')
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Bind Fixture')
        self.git('config', 'user.email', 'bind@example.invalid')
        self.git('remote', 'add', 'origin', ORIGIN)
        self.git('add', 'tools')
        self.git('commit', '-m', 'old')
        self.readings = 0
        self.starts = []
        self.waits = []
        self.trust = SimpleNamespace(canonical_root=str(self.root),
                                     repository={'allowed_origins': (ORIGIN,)})

    def git(self, *args):
        subprocess.run(['/usr/bin/git', *args], cwd=self.root, check=True,
                       capture_output=True)

    def bind(self, on_wait=lambda: None, session=SESSION, trust_error=None):
        real_run = subprocess.run

        def load():
            self.readings += 1
            if trust_error is not None:
                raise trust_error
            return self.trust

        def run(argv, **kwargs):
            if argv[0] == sys.executable:
                self.starts.append(argv)
                return subprocess.CompletedProcess(argv, 0, b'', b'')
            return real_run(argv, **kwargs)

        def wait(seconds):
            self.waits.append(seconds)
            on_wait()

        registration = SimpleNamespace(task_id='executor-d6',
                                       env2_approved_tooling_sha=None)
        with patch.object(cli, 'load_own_repository_trust', side_effect=load), \
                patch.object(cli, '__file__', str(self.root / DISPATCHER)), \
                patch.object(cli.subprocess, 'run', side_effect=run), \
                patch.object(cli, '_bind_source_wait', side_effect=wait):
            return cli._bind_codex_native_session(registration, session)

    def assert_counts(self, readings, starts):
        self.assertEqual((self.readings, len(self.starts)), (readings, starts))
        self.assertEqual(self.waits,
                         [cli._BIND_SOURCE_WAIT_SECONDS] * max(readings - 1, 0))

    def test_refused_once_then_whole_starts_the_script_once(self):
        # Half of the new files are there; the move ends during the wait.
        (self.root / LIFECYCLE).write_text('# new\n', encoding='utf-8')

        def finish_move():
            self.git('commit', '-am', 'new')

        self.assertEqual(self.bind(finish_move), 'BOUND')
        self.assert_counts(readings=2, starts=1)

    def test_file_changed_or_missing_after_a_clean_status_is_read_again(self):
        # The move starts after the status reading: hide the change from status.
        self.git('update-index', '--assume-unchanged', LIFECYCLE)
        path = self.root / LIFECYCLE
        for change in (lambda: path.write_text('# new\n', encoding='utf-8'),
                       path.unlink):
            with self.subTest(change=change):
                self.readings, self.starts, self.waits = 0, [], []
                change()
                self.assertEqual(
                    self.bind(lambda: path.write_text('# old\n', encoding='utf-8')),
                    'BOUND')
                self.assert_counts(readings=2, starts=1)

    def test_checkout_that_stays_changed_is_refused_with_the_same_code(self):
        path = self.root / LIFECYCLE
        path.write_text('# new\n', encoding='utf-8')
        self.assertEqual(self.bind(), UNTRUSTED)
        self.assert_counts(readings=cli._BIND_SOURCE_READINGS, starts=0)

        self.readings, self.waits = 0, []
        self.git('update-index', '--assume-unchanged', LIFECYCLE)
        path.unlink()
        self.assertEqual(self.bind(), UNAVAILABLE)
        self.assert_counts(readings=cli._BIND_SOURCE_READINGS, starts=0)

    def test_refusals_not_from_a_moving_checkout_are_not_repeated(self):
        def wrong_origin():
            self.trust.repository = {'allowed_origins': ()}

        def wrong_root():
            self.trust.canonical_root = str(self.root.parent)

        self.assertEqual(self.bind(session=''), 'D6_BIND_NATIVE_SESSION_INPUT_INVALID')
        self.assert_counts(readings=0, starts=0)
        self.assertEqual(
            self.bind(trust_error=trust_module.TrustError('TRUST_MISSING')),
            'TRUST_MISSING')
        self.assert_counts(readings=1, starts=0)
        for change in (wrong_origin, wrong_root):
            with self.subTest(change=change.__name__):
                self.readings = 0
                change()
                self.assertEqual(self.bind(), UNTRUSTED)
                self.assert_counts(readings=1, starts=0)


class RefusedOpenCodeRunKeepsCodeTests(unittest.TestCase):
    def test_record_keeps_the_code_of_the_bind_step(self):
        delegate = bind_retry.OpenCodeDelegateBindRetryTests()
        status, _calls, task = delegate._run_delegate([UNTRUSTED])
        developer = task['developer']
        self.assertEqual(status, 1)
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'OPENCODE_D6_SESSION_REFUSED')
        self.assertEqual(developer['error_cause'], UNTRUSTED)
        # The store's own rule for the field accepts it.
        self.assertIn('error_cause', task_store._DEVELOPER_ERROR_CAUSE_FIELDS)
        self.assertIsNotNone(task_store._ERROR_CAUSE.fullmatch(developer['error_cause']))


if __name__ == '__main__':
    unittest.main()
