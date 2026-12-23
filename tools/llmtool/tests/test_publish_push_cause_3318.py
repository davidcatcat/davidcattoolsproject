"""#3318: a refused publish push keeps PUBLISH_PUSH_FAILED and adds a fixed cause word.

The fake git runner returns each kind of failure for the push only; every other
git command runs for real in the fixture repository. The stderr samples are plain
git messages: none holds a credential-shaped string, and none may reach the result.
"""

import contextlib
import io
import json
import subprocess
import types
import unittest
from unittest import mock

from llmtool import pm_caller, task_advance, task_submission_cli
import test_task_advance

CAUSES = ('NON_FAST_FORWARD', 'REMOTE_REJECTED', 'AUTHENTICATION',
          'NETWORK_OR_TIMEOUT', 'RUNNER_EXCEPTION', 'OTHER')
# Follow-up: the closed list of reason words, carried only with REMOTE_REJECTED.
REASONS = ('LOCK_OR_UPDATE', 'RULE_OR_PROTECTED_BRANCH', 'PUSH_PROTECTION',
           'HOOK_DECLINED', 'REMOTE_INTERNAL_ERROR', 'OTHER_REASON')
PASSING_REASONS = ('LOCK_OR_UPDATE', 'REMOTE_INTERNAL_ERROR')

# Distinct marker text: if any of it appears in a result, stderr leaked.
LEAK = 'LEAKMARK-stderr-body'


def _stderr(first_line):
    return f'{first_line}\n{LEAK}\n'.encode('utf-8')


def _remote_text_sample():
    """Return (markers, stderr bytes) for one remote refusal full of stated text.

    The token-like text is a plain identifier-shaped word, not a credential
    shape (#763 A); the path and the long unusual message are plain text too.
    """
    token_like = 'QZXV_OPAQUE_WORD_7731'
    path = '/srv/remote-hooks/unusual-check.d/rule-file.txt'
    long_message = ('zyzzyva-unusual ' * 500) + LEAK
    text = (f'remote: {token_like} refused by {path}\n'
            f'remote: {long_message}\n'
            f' ! [remote rejected] HEAD -> feat ({long_message} {token_like})\n')
    return (token_like, path, 'zyzzyva', LEAK), text.encode('utf-8')


class _TaskRecordStore:
    """A Task store double that keeps one Task record as saved JSON text.

    Like TaskStore (one JSON file per Task), every write is saved into the
    record text, so a test can read exactly what the Task record would hold.
    Only the methods the advance path uses exist; any other call fails loudly.
    """

    def __init__(self, task_id):
        self.task_id = task_id
        self.saved = json.dumps({'task_id': task_id, 'publish_operations': [],
                                 'published_pr': None, 'writes': []}, sort_keys=True)
        self.writes = []

    def get(self, task_id):
        if task_id != self.task_id:
            raise KeyError('task not found')
        return json.loads(self.saved)

    def _save(self, name, change):
        record = json.loads(self.saved)
        record.update(change)
        record['writes'].append(name)
        self.saved = json.dumps(record, sort_keys=True, default=repr)
        self.writes.append(name)

    def record_publish_operation(self, task_id, operation):
        record = self.get(task_id)
        self._save('record_publish_operation',
                   {'publish_operations': record['publish_operations'] + [operation]})

    def record_published_pr(self, task_id, pr, head):
        self.get(task_id)
        self._save('record_published_pr', {'published_pr': [pr, head]})

    def advance_lease(self, task_id):
        return contextlib.nullcontext()

    def driver_lock(self, task_id):
        return contextlib.nullcontext()

    def check_external_action(self, task_id):
        self.get(task_id)


class PublishPushCauseTests(unittest.TestCase):
    # Reuse only the publish fixture (real git repo, bare remote, fake gh).
    _FIXTURE = test_task_advance.TaskAdvancePublishTests
    TASK_ID = _FIXTURE.TASK_ID
    EXECUTOR_TASK = _FIXTURE.EXECUTOR_TASK
    BRANCH = _FIXTURE.BRANCH
    WRITE_PATHS = _FIXTURE.WRITE_PATHS
    setUp = _FIXTURE.setUp
    git = staticmethod(_FIXTURE.git)
    git_runner = staticmethod(_FIXTURE.git_runner)
    gh = _FIXTURE.gh
    change_file = _FIXTURE.change_file
    publish = _FIXTURE.publish
    record_result = _FIXTURE.record_result

    def push_runner(self, *, returncode=1, stderr=b'', raises=None):
        pushes = []

        def runner(root, args):
            if args[:1] == ['push']:
                pushes.append(list(args))
                if raises is not None:
                    raise raises
                return subprocess.CompletedProcess(['git', *args], returncode,
                                                   stdout=b'', stderr=stderr)
            return self.git_runner(root, args)
        runner.pushes = pushes
        return runner

    def refusal(self, runner):
        self.change_file()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish(git_runner=runner)
        self.assertEqual(len(runner.pushes), 1)
        refusal = caught.exception
        self.assertEqual(refusal.code, 'PUBLISH_PUSH_FAILED')
        return refusal, task_advance._publish_refusal_result(None, self.TASK_ID, refusal)

    def assert_cause(self, runner, cause, reason=None):
        refusal, result = self.refusal(runner)
        self.assertEqual(result['codes'], ['PUBLISH_PUSH_FAILED'])
        self.assertEqual(result['push_cause'], cause)
        expected = {'push_cause': cause}
        if cause == 'REMOTE_REJECTED':
            # Follow-up: REMOTE_REJECTED also carries one word from the reason list.
            stated = refusal.details.get('push_reason')
            self.assertIn(stated, REASONS)
            if reason is not None:
                self.assertEqual(stated, reason)
            expected['push_reason'] = stated
            self.assertEqual(result['push_reason'], stated)
            self.assertIn(f'reason {stated}', result['message'])
        else:
            self.assertIsNone(reason)
            self.assertNotIn('push_reason', result)
        self.assertEqual(refusal.details, expected)
        self.assertIn(cause, result['message'])
        self.assertNotIn(LEAK, repr(result))
        self.assertNotIn(LEAK, result['message'])
        return result

    def test_each_failure_kind_maps_to_its_category(self):
        cases = (
            ('NON_FAST_FORWARD', ' ! [rejected]        HEAD -> feat (non-fast-forward)'),
            ('NON_FAST_FORWARD', ' ! [rejected]        HEAD -> feat (fetch first)'),
            ('REMOTE_REJECTED', ' ! [remote rejected] HEAD -> feat (pre-receive hook declined)'),
            ('REMOTE_REJECTED', ' ! [remote rejected] HEAD -> feat (protected branch hook declined)'),
            ('AUTHENTICATION', 'fatal: Authentication failed for the remote'),
            ('AUTHENTICATION', 'fatal: unable to access: The requested URL returned error: 403'),
            ('AUTHENTICATION', 'git@host: Permission denied (publickey).'),
            ('NETWORK_OR_TIMEOUT', 'fatal: unable to access: Could not resolve host: example.invalid'),
            ('NETWORK_OR_TIMEOUT', 'fatal: unable to access: Connection timed out'),
            ('NETWORK_OR_TIMEOUT', 'fatal: the remote end hung up unexpectedly'),
            ('OTHER', 'error: something git does not usually say'),
        )
        for cause, line in cases:
            with self.subTest(cause=cause, line=line):
                self.setUp()
                self.assert_cause(self.push_runner(returncode=1, stderr=_stderr(line)), cause)

    def test_no_stderr_or_unreadable_stderr_is_other(self):
        for label, stderr in (('empty', b''), ('none', None), ('bad type', 7),
                              ('undecodable', b'\xff\xfe\xfd')):
            with self.subTest(label):
                self.setUp()
                self.assert_cause(self.push_runner(returncode=128, stderr=stderr), 'OTHER')

    def test_str_stderr_is_read_like_bytes(self):
        self.assert_cause(
            self.push_runner(stderr=f'! [rejected] (non-fast-forward)\n{LEAK}\n'),
            'NON_FAST_FORWARD')

    def test_runner_exception_is_runner_exception(self):
        for exc in (OSError(f'git unavailable {LEAK}'), RuntimeError(LEAK), ValueError(LEAK)):
            with self.subTest(exc=type(exc).__name__):
                self.setUp()
                self.assert_cause(self.push_runner(raises=exc), 'RUNNER_EXCEPTION')

    def test_runner_timeout_is_network_or_timeout(self):
        self.assert_cause(
            self.push_runner(raises=subprocess.TimeoutExpired(['git', 'push'], 30)),
            'NETWORK_OR_TIMEOUT')

    def test_non_fast_forward_message_names_the_existing_recovery(self):
        result = self.assert_cause(
            self.push_runner(stderr=_stderr('! [rejected] (non-fast-forward)')),
            'NON_FAST_FORWARD')
        self.assertIn('#3284', result['message'])
        self.assertIn('task update-branch', result['message'])

    def test_every_category_has_one_fixed_hint_and_passes_the_screen(self):
        self.assertEqual(set(task_advance._PUSH_CAUSE_HINTS), set(CAUSES))
        for cause in CAUSES:
            with self.subTest(cause=cause):
                refusal = task_advance._publish_push_refusal('PUBLISH_PUSH_FAILED', cause)
                self.assertEqual(refusal.details, {'push_cause': cause})
                self.assertEqual(
                    refusal.message,
                    f'PUBLISH_PUSH_FAILED: cause {cause}. Next step: '
                    f'{task_advance._PUSH_CAUSE_HINTS[cause]}')
                for text in (cause, refusal.message):
                    self.assertEqual(task_submission_cli._screen_text(text, 4096), text)
        hints = list(task_advance._PUSH_CAUSE_HINTS.values())
        self.assertEqual(len(set(hints)), len(hints))

    def test_cause_function_returns_only_listed_words(self):
        samples = (
            task_advance._publish_push_cause(subprocess.CompletedProcess([], 1, b'', _stderr('x'))),
            task_advance._publish_push_cause(exc=RuntimeError(LEAK)),
            task_advance._publish_push_cause(exc=subprocess.TimeoutExpired('git', 1)),
            task_advance._publish_push_cause(subprocess.CompletedProcess(
                [], 1, b'', _stderr('! [rejected] (non-fast-forward)'))),
        )
        for value in samples:
            self.assertIn(value, CAUSES)
            self.assertNotIn(LEAK, value)

    def test_stderr_never_reaches_the_refusal_object(self):
        refusal, result = self.refusal(self.push_runner(
            stderr=_stderr('fatal: Authentication failed')))
        for text in (repr(vars(refusal)), repr(result), str(refusal)):
            self.assertNotIn(LEAK, text)
            self.assertNotIn('Authentication failed', text)

    def test_other_callers_keep_their_code_and_carry_no_cause(self):
        def failing(_root, _args):
            return subprocess.CompletedProcess(['git'], 1, b'', _stderr('! [rejected] (non-fast-forward)'))

        def raising(_root, _args):
            raise OSError(LEAK)

        for runner in (failing, raising):
            with self.subTest(runner=runner.__name__):
                with self.assertRaises(task_advance._PublishRefusal) as caught:
                    task_advance._publish_command(runner, self.root, ['status'])
                self.assertEqual(caught.exception.code, 'PUBLISH_COMMAND_FAILED')
                self.assertIsNone(caught.exception.details)
                self.assertIsNone(caught.exception.message)
                with self.assertRaises(task_advance._PublishRefusal) as caught:
                    task_advance._publish_command(runner, self.root, ['status'], code='PUBLISH_X')
                self.assertEqual(caught.exception.code, 'PUBLISH_X')
                self.assertIsNone(caught.exception.details)

    def test_successful_push_still_publishes(self):
        self.change_file()
        # The fixture's real git runner pushes to the bare remote: no refusal.
        outcome = self.publish(git_runner=self.git_runner)
        self.assertEqual(outcome['head'], self.pushed_head())

    pushed_head = _FIXTURE.pushed_head

    def test_real_runner_keeps_push_stderr_only_for_push(self):
        seen = []

        def fake_run(cmd, **kwargs):
            self.assertEqual(cmd[:5], [
                'git', '-c', 'core.hooksPath=/dev/null',
                '-c', 'core.fsmonitor=false'])
            seen.append((cmd[5], kwargs.get('stderr')))
            return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=None)

        with mock.patch.object(task_advance.subprocess, 'run', fake_run), \
                mock.patch.object(task_advance, 'verified_ai_env', lambda: {}):
            task_advance._publish_run_git(self.root, ['push', 'origin', 'HEAD:refs/heads/x'])
            task_advance._publish_run_git(self.root, ['fetch', 'origin', 'main'])
            task_advance._publish_run_git(self.root, ['status'])
        self.assertEqual(seen, [('push', subprocess.PIPE), ('fetch', subprocess.DEVNULL),
                                ('status', subprocess.DEVNULL)])

    def test_identity_refusal_in_the_real_runner_is_authentication(self):
        # The real _publish_run_git path: verified_ai_env raises, the runner returns
        # status 2, and the refusal reports AUTHENTICATION without the exception text.
        def refused():
            raise task_advance.AiIdentityError(f'AI_IDENTITY_X {LEAK}')

        def runner(root, args):
            if args[:1] == ['push']:
                runner.pushes.append(list(args))
                return task_advance._publish_run_git(root, args)
            return self.git_runner(root, args)
        runner.pushes = []

        with mock.patch.object(task_advance, 'verified_ai_env', refused), \
                mock.patch('sys.stderr'):
            refusal, result = self.refusal(runner)
        self.assertEqual(result['push_cause'], 'AUTHENTICATION')
        self.assertEqual(refusal.details, {'push_cause': 'AUTHENTICATION'})
        self.assertNotIn(LEAK, repr(result))
        self.assertNotIn(LEAK, repr(vars(refusal)))

    def test_identity_refusal_result_carries_only_the_fixed_marker(self):
        def refused():
            raise task_advance.AiIdentityError(f'AI_IDENTITY_X {LEAK}')

        with mock.patch.object(task_advance, 'verified_ai_env', refused), \
                mock.patch('sys.stderr'):
            push = task_advance._publish_run_git(self.root, ['push', 'origin', 'HEAD:x'])
            fetch = task_advance._publish_run_git(self.root, ['fetch', 'origin'])
        self.assertEqual(push.returncode, 2)
        self.assertEqual(push.stderr, task_advance._PUSH_IDENTITY_MARKER)
        self.assertNotIn(LEAK.encode(), push.stderr)
        self.assertEqual(task_advance._publish_push_cause(push), 'AUTHENTICATION')
        self.assertEqual((fetch.returncode, fetch.stderr), (2, b''))

    def test_no_hint_directs_a_manual_git_command(self):
        for cause, hint in task_advance._PUSH_CAUSE_HINTS.items():
            with self.subTest(cause=cause):
                self.assertNotIn('git push', hint)
                self.assertNotIn('by hand', hint)

    # Follow-up: the REMOTE_REJECTED reason word. The remote text below is plain
    # git/GitHub wording; none holds a credential-shaped string (#763 A).

    def test_each_remote_reason_maps_to_its_word(self):
        cases = (
            ('LOCK_OR_UPDATE', " ! [remote rejected] HEAD -> feat (cannot lock ref "
                               "'refs/heads/feat': is at 1111111 but expected 2222222)"),
            ('LOCK_OR_UPDATE', ' ! [remote rejected] HEAD -> feat (failed to update ref)'),
            ('LOCK_OR_UPDATE', ' ! [remote rejected] HEAD -> feat (incorrect old value provided)'),
            ('RULE_OR_PROTECTED_BRANCH',
             ' ! [remote rejected] HEAD -> feat (protected branch hook declined)'),
            ('RULE_OR_PROTECTED_BRANCH',
             'remote: error: GH006: Protected branch update failed for refs/heads/feat.\n'
             ' ! [remote rejected] HEAD -> feat (protected branch hook declined)'),
            ('RULE_OR_PROTECTED_BRANCH',
             'remote: error: GH013: Repository rule violations found for refs/heads/feat.\n'
             'remote: - Changes must be made through a pull request.\n'
             ' ! [remote rejected] HEAD -> feat (push declined due to repository rule violations)'),
            ('PUSH_PROTECTION',
             'remote: error: GH013: Repository rule violations found for refs/heads/feat.\n'
             'remote: - GITHUB PUSH PROTECTION\n'
             'remote:   Resolve the following violations before pushing again\n'
             ' ! [remote rejected] HEAD -> feat (push declined due to repository rule violations)'),
            ('PUSH_PROTECTION',
             'remote: - Push cannot contain secrets\n'
             ' ! [remote rejected] HEAD -> feat (push declined due to repository rule violations)'),
            ('HOOK_DECLINED', ' ! [remote rejected] HEAD -> feat (pre-receive hook declined)'),
            ('HOOK_DECLINED', 'remote: error: hook declined to update refs/heads/feat\n'
                              ' ! [remote rejected] HEAD -> feat (hook declined)'),
            ('REMOTE_INTERNAL_ERROR', ' ! [remote rejected] HEAD -> feat (Internal Server Error)'),
            ('REMOTE_INTERNAL_ERROR',
             'error: remote unpack failed: unable to create temporary object directory\n'
             ' ! [remote rejected] HEAD -> feat (unpacker error)'),
            ('REMOTE_INTERNAL_ERROR', 'remote: fatal error in commit_refs\n'
                                      ' ! [remote rejected] HEAD -> feat (failure)'),
            # A stated internal error with the generic hook-declined suffix is
            # still an internal error, not a declined hook (review F1).
            ('REMOTE_INTERNAL_ERROR',
             'remote: internal server error\n'
             ' ! [remote rejected] HEAD -> feat (pre-receive hook declined)'),
            ('OTHER_REASON', ' ! [remote rejected] HEAD -> feat (shallow update not allowed)'),
            ('OTHER_REASON',
             ' ! [remote rejected] HEAD -> feat (deletion of the current branch prohibited)'),
        )
        self.assertEqual({reason for reason, _ in cases}, set(REASONS))
        for reason, text in cases:
            with self.subTest(reason=reason, text=text):
                self.setUp()
                result = self.assert_cause(
                    self.push_runner(returncode=1, stderr=_stderr(text)),
                    'REMOTE_REJECTED', reason)
                self.assertEqual(result['push_reason'], reason)

    def test_internal_error_with_hook_suffix_gets_the_passing_hint(self):
        text = ('remote: internal server error\n'
                ' ! [remote rejected] HEAD -> feat (pre-receive hook declined)')
        refusal, result = self.refusal(self.push_runner(returncode=1, stderr=_stderr(text)))
        self.assertEqual(result['push_cause'], 'REMOTE_REJECTED')
        self.assertEqual(result['push_reason'], 'REMOTE_INTERNAL_ERROR')
        self.assertEqual(refusal.details, {'push_cause': 'REMOTE_REJECTED',
                                           'push_reason': 'REMOTE_INTERNAL_ERROR'})
        hint = task_advance._PUSH_REASON_HINTS['REMOTE_INTERNAL_ERROR']
        self.assertNotEqual(hint, task_advance._PUSH_CAUSE_HINTS['REMOTE_REJECTED'])
        self.assertTrue(refusal.message.endswith(f'Next step: {hint}'))
        self.assertIn('passing condition', refusal.message)

    def test_reason_function_returns_only_listed_words(self):
        for stderr in (b'', None, 7, b'\xff\xfe', _stderr('[remote rejected] (odd)'),
                       _stderr('[remote rejected] (cannot lock ref)')):
            with self.subTest(stderr=stderr):
                value = task_advance._publish_push_reason(
                    subprocess.CompletedProcess([], 1, b'', stderr))
                self.assertIn(value, REASONS)
                self.assertNotIn(LEAK, value)

    def test_other_causes_carry_no_reason_word(self):
        for cause in CAUSES:
            if cause == 'REMOTE_REJECTED':
                continue
            with self.subTest(cause=cause):
                refusal = task_advance._publish_push_refusal(
                    'PUBLISH_PUSH_FAILED', cause, 'LOCK_OR_UPDATE')
                self.assertEqual(refusal.details, {'push_cause': cause})
                self.assertNotIn(', reason ', refusal.message)
                result = task_advance._publish_refusal_result(None, self.TASK_ID, refusal)
                self.assertNotIn('push_reason', result)
                for word in REASONS:
                    self.assertNotIn(word, result['message'])

    def test_reason_outside_the_list_never_leaves_the_refusal(self):
        refusal = task_advance._publish_push_refusal(
            'PUBLISH_PUSH_FAILED', 'REMOTE_REJECTED', LEAK)
        self.assertEqual(refusal.details,
                         {'push_cause': 'REMOTE_REJECTED', 'push_reason': 'OTHER_REASON'})
        self.assertNotIn(LEAK, repr(vars(refusal)))

    def test_remote_text_never_reaches_refusal_result_record_or_stdout(self):
        markers, stderr = _remote_text_sample()

        class RecordingStore:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                def record(*args, **kwargs):
                    self.calls.append((name, args, kwargs))
                return record

        store = RecordingStore()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            refusal, plain = self.refusal(self.push_runner(stderr=stderr))
            result = task_advance._publish_refusal_result(store, self.TASK_ID, refusal)
        self.assertEqual(result['push_cause'], 'REMOTE_REJECTED')
        self.assertIn(result['push_reason'], REASONS)
        self.assertEqual(result, plain)
        for seen in (repr(vars(refusal)), str(refusal), repr(result), repr(store.calls),
                     out.getvalue(), err.getvalue()):
            for marker in markers:
                self.assertNotIn(marker, seen)

    def test_remote_text_stays_out_of_the_task_record_and_cli_stdout(self):
        # Review F1: the same remote-text sample through the command-line path.
        # run_task_advance (the `task advance` adapter and its stdout printer)
        # calls the real advance(), which takes the lease, guards the runner and
        # runs the ack steps against a store holding a saved Task record. Only
        # the step choice is replaced: the stand-in does what the PUBLISH branch
        # of _advance_step does with a publish refusal.
        markers, stderr = _remote_text_sample()
        runner = self.push_runner(stderr=stderr)
        store = _TaskRecordStore(self.TASK_ID)
        saved_before = store.saved
        self.change_file()

        def publish_step(*, task_id, store, publish_git_runner, **_options):
            try:
                self.publish(git_runner=publish_git_runner)
            except task_advance._PublishRefusal as exc:
                return task_advance._publish_refusal_result(store, task_id, exc)
            self.fail('the push was not refused')

        args = types.SimpleNamespace(
            task_id=self.TASK_ID, pm_session='pm-session-3318', plan=False,
            merge=False, pr=None, integration_pr=None, reviewer_session_done=False,
            owner_acceptance=None, owner_exception=None, executor_task=None)
        out, err = io.StringIO(), io.StringIO()
        # The caller-ownership check has its own tests; this test is about the
        # remote text, so the check is replaced in the test only.
        with mock.patch.object(pm_caller, 'check_caller', lambda *_a, **_k: None), \
                mock.patch.object(task_advance, '_advance_step', publish_step), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = task_submission_cli.run_task_advance(
                args, store=store, publish_git_runner=runner)
        self.assertEqual(code, 1)
        self.assertEqual(len(runner.pushes), 1)
        printed = json.loads(out.getvalue())
        self.assertEqual(printed['codes'], ['PUBLISH_PUSH_FAILED'])
        self.assertEqual(printed['push_cause'], 'REMOTE_REJECTED')
        self.assertIn(printed['push_reason'], REASONS)
        self.assertIn(f"reason {printed['push_reason']}", printed['message'])
        self.assertEqual(set(printed),
                         {'task_id', 'codes', 'message', 'push_cause', 'push_reason'})
        # A push refusal carries no publish operation, so the Task record gets no
        # write: it is the saved text from before the advance, byte for byte.
        self.assertEqual(store.writes, [])
        self.assertEqual(store.saved, saved_before)
        for seen in (out.getvalue(), err.getvalue(), store.saved):
            for marker in markers:
                self.assertNotIn(marker, seen)

    def test_passing_reasons_say_run_advance_again_and_others_keep_the_hint(self):
        self.assertEqual(set(task_advance._PUSH_REASONS), set(REASONS))
        self.assertEqual(set(task_advance._PUSH_REASON_HINTS), set(PASSING_REASONS))
        rules_hint = task_advance._PUSH_CAUSE_HINTS['REMOTE_REJECTED']
        for reason in REASONS:
            with self.subTest(reason=reason):
                refusal = task_advance._publish_push_refusal(
                    'PUBLISH_PUSH_FAILED', 'REMOTE_REJECTED', reason)
                hint = task_advance._PUSH_REASON_HINTS.get(reason, rules_hint)
                self.assertEqual(
                    refusal.message,
                    f'PUBLISH_PUSH_FAILED: cause REMOTE_REJECTED, reason {reason}. '
                    f'Next step: {hint}')
                if reason in PASSING_REASONS:
                    self.assertNotEqual(hint, rules_hint)
                    self.assertIn('passing condition', hint)
                    self.assertIn('run llmtool task advance again', hint.lower())
                    self.assertNotIn('git push', hint)
                    self.assertNotIn('by hand', hint)
                else:
                    self.assertEqual(hint, rules_hint)
                for value in (reason, refusal.message):
                    self.assertEqual(task_submission_cli._screen_text(value, 4096), value)

    def test_reason_free_remote_rejected_keeps_the_existing_message(self):
        refusal = task_advance._publish_push_refusal('PUBLISH_PUSH_FAILED', 'REMOTE_REJECTED')
        self.assertEqual(refusal.details, {'push_cause': 'REMOTE_REJECTED'})
        self.assertEqual(
            refusal.message,
            'PUBLISH_PUSH_FAILED: cause REMOTE_REJECTED. Next step: '
            f"{task_advance._PUSH_CAUSE_HINTS['REMOTE_REJECTED']}")


if __name__ == '__main__':
    unittest.main()
