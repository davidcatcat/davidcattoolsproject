"""Tests for the ``consent`` command group (grant, show, revoke).

Each test uses a temporary HOME, an injected terminal state and injected
prompt input. The consent store is the real one. The registry reader, the
project trust reader and (except in ``RealValidatorTest``) the trust schema
validator are replaced by test doubles on the ``consent_cli`` module, so the
tests need no real registration; the wiring, the refusal flow and the store
behaviour are the real ones. No test data is credential-shaped: digests are
computed from fixture bytes at run time.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import cli, consent_cli
from llmtool import external_write_consent_store as store

KEY = 'demo-project'
OTHER_KEY = 'other-project'
SLUG = 'example-org/example-repo'
USAGE = 'llmtool: invalid command or options; use --help\n'


def trust_bytes(note=''):
    document = {'project_id': KEY, 'repository': {'slug': SLUG}, 'note': note}
    return json.dumps(document, sort_keys=True).encode('utf-8')


class _Base(unittest.TestCase):
    patch_validator = True

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix='llmtool-consent-'))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = {'HOME': self.home}
        self.prompts = []
        # The real prompt writer targets this file instead of /dev/tty. It
        # lives outside HOME so it never counts as a stored record.
        prompt_dir = os.path.realpath(tempfile.mkdtemp(prefix='llmtool-prompt-'))
        self.addCleanup(shutil.rmtree, prompt_dir, True)
        self.prompt_file = Path(prompt_dir, 'terminal')
        prompt_device = mock.patch.object(
            consent_cli, '_PROMPT_DEVICE', str(self.prompt_file))
        prompt_device.start()
        self.addCleanup(prompt_device.stop)
        self.set_trust(trust_bytes())
        self.read_registry = mock.Mock(side_effect=self._registry)
        self.read_trust = mock.Mock(side_effect=self._trust)
        self.validate = mock.Mock(return_value=None)
        patches = [
            mock.patch.object(consent_cli, 'read_registry', self.read_registry),
            mock.patch.object(consent_cli, 'read_project_trust', self.read_trust),
        ]
        if self.patch_validator:
            patches.append(mock.patch.object(
                consent_cli, 'validate_project_trust', self.validate))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- doubles -------------------------------------------------------

    def set_trust(self, raw):
        """Set the project trust bytes and the digest the registry binds."""
        self.raw = raw
        self.sha = hashlib.sha256(raw).hexdigest()
        self.registered = {KEY: self.sha}

    def _registry(self, home):
        projects = {name: {'trust_sha256': digest}
                    for name, digest in self.registered.items()}
        return SimpleNamespace(document={'projects': projects})

    def _trust(self, home, key):
        if key != KEY:
            return None
        return SimpleNamespace(raw=self.raw, sha256=self.sha)

    # -- helpers -------------------------------------------------------

    def run_consent(self, argv, terminal=True, answers=()):
        args = cli.parser_for_cli().parse_args(['consent'] + list(argv))
        queue = list(answers)
        prompts = self.prompts

        def input_fn(text):
            prompts.append(text)
            if not queue:
                raise EOFError
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = consent_cli.run_consent(
                args, env=self.env, home=self.home, terminal=terminal,
                input_fn=input_fn)
        return code, out.getvalue(), err.getvalue()

    def grant(self, *operations):
        argv = ['grant', KEY]
        for operation in operations:
            argv += ['--operation', operation]
        return self.run_consent(argv, answers=['yes ' + KEY])

    def stored_files(self):
        return [path for path in Path(self.home).rglob('*') if path.is_file()]

    def load(self):
        return store.load(self.env, self.home, KEY)

    def assertRefused(self, result, code):
        status, out, err = result
        self.assertEqual(status, 1)
        self.assertEqual(out, '')
        self.assertEqual(err, 'llmtool: ' + code + '\n')
        # A refusal prints only the code: no path, key, slug or digest.
        for value in (self.home, KEY, OTHER_KEY, SLUG, self.sha):
            self.assertNotIn(value, err)


class ParserTest(_Base):
    def test_actions_are_registered_and_key_is_optional(self):
        parser = cli.parser_for_cli()
        for action in ('show', 'revoke'):
            args = parser.parse_args(['consent', action])
            self.assertEqual((args.command, args.action, args.key),
                             ('consent', action, None))
        args = parser.parse_args(
            ['consent', 'grant', KEY, '--operation', 'merge',
             '--operation', 'branch_push'])
        self.assertEqual((args.command, args.action, args.key),
                         ('consent', 'grant', KEY))
        self.assertEqual(args.operations, ['merge', 'branch_push'])

    def test_absent_or_invalid_operation_is_a_usage_error(self):
        parser = cli.parser_for_cli()
        for argv in (['consent', 'grant', KEY],
                     ['consent', 'grant', KEY, '--operation', 'all'],
                     ['consent', 'grant', KEY, '--operation', 'unlisted-class'],
                     ['consent', 'grant', KEY, '--operation']):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as raised:
                        parser.parse_args(argv)
                self.assertEqual(raised.exception.code, 2)
                self.assertEqual(err.getvalue(), USAGE)

    def test_missing_action_is_a_usage_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                cli.parser_for_cli().parse_args(['consent'])
        self.assertEqual(raised.exception.code, 2)

    def test_grant_without_operations_is_a_usage_error_before_anything_else(self):
        args = SimpleNamespace(command='consent', action='grant', key=KEY,
                               operations=None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = consent_cli.run_consent(
                args, env=self.env, home=self.home, terminal=True,
                input_fn=mock.Mock(side_effect=AssertionError))
        self.assertEqual((status, err.getvalue()), (2, USAGE))
        self.read_registry.assert_not_called()
        self.assertEqual(self.stored_files(), [])


class GrantTest(_Base):
    def test_grant_recorded(self):
        status, out, err = self.grant('merge', 'branch_push', 'merge')
        self.assertEqual(status, 0)
        self.assertIn(KEY, out)
        self.assertEqual(err, '')
        record = self.load()
        self.assertEqual(record, {
            'project_id': KEY,
            'trust_sha256': self.sha,
            'operations': ['branch_push', 'merge'],
            'confirmed': True,
        })
        # The prompt names the project, its repository slug and the operations.
        self.assertEqual(len(self.prompts), 1)
        for text in (KEY, SLUG, 'branch push', 'merge'):
            self.assertIn(text, self.prompts[0])
        # The trust document was validated before its slug was used.
        self.validate.assert_called_once()
        self.assertEqual(self.validate.call_args.args[0]['repository']['slug'], SLUG)

    def test_grant_declined(self):
        for answers in (['no'], ['yes'], ['YES ' + KEY], [' yes ' + KEY], []):
            with self.subTest(answers=answers):
                result = self.run_consent(
                    ['grant', KEY, '--operation', 'merge'], answers=answers)
                # No key, slug or operation on stdout; only the code on stderr.
                self.assertRefused(result, 'CONFIRMATION_DECLINED')
                self.assertIsNone(self.load())
                self.assertEqual(self.stored_files(), [])

    def test_grant_replaces_an_earlier_record(self):
        self.grant('merge')
        self.grant('issue_write')
        self.assertEqual(self.load()['operations'], ['issue_write'])


class ShowTest(_Base):
    def test_show_in_force(self):
        self.grant('pull_request_write', 'branch_push')
        # The grant asked once; showing must not ask again.
        self.assertEqual(len(self.prompts), 1)
        del self.prompts[:]
        status, out, err = self.run_consent(['show', KEY])
        self.assertEqual((status, err), (0, ''))
        self.assertEqual(out.splitlines(), [
            'project: ' + KEY,
            'repository: ' + SLUG,
            'operations: branch_push, pull_request_write',
            'state: in force',
        ])
        self.assertEqual(self.prompts, [])

    def test_show_lapsed_after_the_project_trust_bytes_change(self):
        self.grant('merge')
        self.set_trust(trust_bytes('changed'))
        status, out, err = self.run_consent(['show', KEY])
        self.assertEqual((status, err), (0, ''))
        self.assertIn('state: lapsed', out)
        self.assertNotIn('in force', out)
        self.assertIn('operations: merge', out)
        # Showing never edits the stored record.
        self.assertNotEqual(self.load()['trust_sha256'], self.sha)

    def test_show_with_nothing_recorded(self):
        status, out, err = self.run_consent(['show', KEY])
        self.assertEqual((status, err), (0, ''))
        self.assertEqual(out, consent_cli.NO_CONSENT_MESSAGE + '\n')
        self.assertNotIn(KEY, out)
        self.assertEqual(self.stored_files(), [])


class RevokeTest(_Base):
    def test_revoke_confirmed(self):
        self.grant('merge', 'issue_write')
        status, out, err = self.run_consent(
            ['revoke', KEY], answers=['yes ' + KEY])
        self.assertEqual(status, 0)
        self.assertEqual(err, '')
        self.assertEqual(out, 'Consent revoked for project ' + KEY + '.\n')
        # The record is shown on the prompt channel, with the confirmation,
        # never on stdout.
        for text in ('operations: issue_write, merge', 'state: in force', SLUG):
            self.assertIn(text, self.prompts[-1])
        self.assertIn('yes ' + KEY, self.prompts[-1])
        self.assertIsNone(self.load())
        self.assertEqual(self.stored_files(), [])

    def test_revoke_declined_keeps_the_record(self):
        self.grant('merge')
        before = self.load()
        for answers in (['no'], ['yes'], []):
            with self.subTest(answers=answers):
                result = self.run_consent(['revoke', KEY], answers=answers)
                # Nothing on stdout, only the code line on stderr.
                self.assertRefused(result, 'CONFIRMATION_DECLINED')
                for value in ('merge',):
                    self.assertNotIn(value, result[2])
                self.assertEqual(self.load(), before)

    def test_revoke_with_nothing_recorded(self):
        input_fn = mock.Mock(side_effect=AssertionError)
        args = cli.parser_for_cli().parse_args(['consent', 'revoke', KEY])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = consent_cli.run_consent(
                args, env=self.env, home=self.home, terminal=True,
                input_fn=input_fn)
        self.assertEqual(status, 0)
        self.assertEqual(out.getvalue(), consent_cli.NO_CONSENT_MESSAGE + '\n')
        self.assertEqual(err.getvalue(), '')
        input_fn.assert_not_called()
        self.assertEqual(self.stored_files(), [])


class RefusalTest(_Base):
    ACTIONS = (
        ['grant', KEY, '--operation', 'merge'],
        ['show', KEY],
        ['revoke', KEY],
    )

    def test_non_terminal_refuses_every_action_before_touching_anything(self):
        # A recorded consent must survive every non-terminal refusal.
        self.grant('merge')
        before = self.load()
        files = self.stored_files()
        self.read_registry.reset_mock()
        self.read_trust.reset_mock()
        self.validate.reset_mock()
        for argv in self.ACTIONS:
            with self.subTest(action=argv[0]):
                result = self.run_consent(argv, terminal=False, answers=['yes ' + KEY])
                self.assertRefused(result, 'INTERACTIVE_TERMINAL_REQUIRED')
        self.read_registry.assert_not_called()
        self.read_trust.assert_not_called()
        self.validate.assert_not_called()
        self.assertEqual(len(self.prompts), 1)  # only the earlier grant
        self.assertEqual(self.load(), before)
        self.assertEqual(self.stored_files(), files)

    def test_non_terminal_with_no_record_creates_none(self):
        for argv in self.ACTIONS:
            with self.subTest(action=argv[0]):
                self.assertRefused(self.run_consent(argv, terminal=False),
                                   'INTERACTIVE_TERMINAL_REQUIRED')
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.stored_files(), [])
        self.assertFalse(Path(self.home, '.config').exists())

    def test_missing_key(self):
        for argv in (['grant', '--operation', 'merge'], ['show'], ['revoke']):
            with self.subTest(action=argv[0]):
                self.assertRefused(self.run_consent(argv, answers=['yes ' + KEY]),
                                   'PROJECT_SELECTION_REQUIRED')
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.stored_files(), [])

    def test_unregistered_key(self):
        for argv in (['grant', OTHER_KEY, '--operation', 'merge'],
                     ['show', OTHER_KEY], ['revoke', OTHER_KEY]):
            with self.subTest(action=argv[0]):
                self.assertRefused(
                    self.run_consent(argv, answers=['yes ' + OTHER_KEY]),
                    'PROJECT_NOT_REGISTERED')
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.stored_files(), [])

    def test_no_registry_means_not_registered(self):
        self.read_registry.side_effect = lambda home: None
        for argv in self.ACTIONS:
            with self.subTest(action=argv[0]):
                self.assertRefused(self.run_consent(argv), 'PROJECT_NOT_REGISTERED')
        self.assertEqual(self.stored_files(), [])

    def test_invalid_key_refuses_without_echoing_it(self):
        bad = 'Bad_Key'
        result = self.run_consent(['show', bad])
        status, out, err = result
        self.assertEqual((status, out), (1, ''))
        self.assertEqual(err, 'llmtool: PROJECT_KEY_INVALID\n')
        self.assertNotIn(bad, err)

    def test_trust_file_that_does_not_match_the_registered_digest(self):
        self.registered[KEY] = hashlib.sha256(b'other bytes').hexdigest()
        for argv in self.ACTIONS:
            with self.subTest(action=argv[0]):
                self.assertRefused(self.run_consent(argv, answers=['yes ' + KEY]),
                                   'PROJECT_TRUST_DIGEST_MISMATCH')
        self.assertEqual(self.stored_files(), [])

    def test_registered_project_without_a_trust_file(self):
        self.read_trust.side_effect = lambda home, key: None
        self.assertRefused(self.run_consent(['show', KEY]),
                           'PROJECT_TRUST_DIGEST_MISMATCH')
        self.assertEqual(self.stored_files(), [])

    def test_trust_file_for_another_project(self):
        other = json.dumps({'project_id': OTHER_KEY,
                            'repository': {'slug': SLUG}}).encode('utf-8')
        self.set_trust(other)
        self.assertRefused(self.run_consent(['show', KEY]),
                           'PROJECT_CONTEXT_MISMATCH')

    def test_unreadable_stored_record_refuses_show(self):
        self.grant('merge')
        record_file = next(path for path in self.stored_files()
                           if path.name == KEY + '.json')
        record_file.write_bytes(b'not json')
        os.chmod(record_file, 0o600)
        self.assertRefused(self.run_consent(['show', KEY]),
                           store.CONSENT_STORE_INVALID)

    def test_a_refusal_with_a_code_outside_the_fixed_form_is_generic(self):
        error = store.ConsentStoreError('has a path /tmp/x and a value')
        with mock.patch.object(consent_cli, '_resolve_project', side_effect=error):
            self.assertRefused(self.run_consent(['show', KEY]),
                               consent_cli.CONSENT_REFUSED)


class InterruptTest(_Base):
    """An interrupt of the confirmation is exit 130, never a decline."""

    def assertInterrupted(self, result):
        status, out, err = result
        self.assertEqual((status, out), (130, ''))
        self.assertEqual(err, 'llmtool: interrupted\n')

    def test_interrupted_grant(self):
        result = self.run_consent(['grant', KEY, '--operation', 'merge'],
                                  answers=[KeyboardInterrupt()])
        self.assertInterrupted(result)
        self.assertEqual(len(self.prompts), 1)
        self.assertIsNone(self.load())
        self.assertEqual(self.stored_files(), [])

    def test_interrupted_revoke_keeps_the_record(self):
        self.grant('merge')
        before = self.load()
        result = self.run_consent(['revoke', KEY],
                                  answers=[KeyboardInterrupt()])
        status, out, err = result
        self.assertEqual(status, 130)
        self.assertEqual(err, 'llmtool: interrupted\n')
        self.assertNotIn('Consent revoked', out)
        self.assertEqual(self.load(), before)


class RealPromptStreamTest(_Base):
    """The real prompt reader (not the injected one) writes the project key,
    slug and operations to the terminal device only, so a declined
    confirmation leaves nothing on stdout and only the code line on stderr."""

    def prompt_text(self):
        return self.prompt_file.read_text(encoding='utf-8')

    def run_real(self, argv, typed):
        args = cli.parser_for_cli().parse_args(['consent'] + list(argv))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch('sys.stdin', io.StringIO(typed)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = consent_cli.run_consent(
                args, env=self.env, home=self.home, terminal=True)
        return code, out.getvalue(), err.getvalue()

    def assertOnlyCodeOnStderr(self, err, code):
        self.assertEqual(err, 'llmtool: ' + code + '\n')
        for value in (self.home, KEY, SLUG, self.sha, 'merge'):
            self.assertNotIn(value, err)

    def test_real_prompt_goes_to_the_terminal_on_a_grant(self):
        status, out, err = self.run_real(
            ['grant', KEY, '--operation', 'merge'], 'yes ' + KEY + '\n')
        self.assertEqual((status, err), (0, ''))
        self.assertEqual(out, 'Consent recorded for project ' + KEY + '.\n')
        for text in (KEY, SLUG, 'merge', 'yes ' + KEY):
            self.assertIn(text, self.prompt_text())
        self.assertEqual(self.load()['operations'], ['merge'])

    def test_declined_grant_with_the_real_prompt(self):
        for typed in ('no\n', 'yes\n', ''):
            with self.subTest(typed=typed):
                status, out, err = self.run_real(
                    ['grant', KEY, '--operation', 'merge'], typed)
                self.assertEqual(status, 1)
                self.assertEqual(out, '')
                self.assertOnlyCodeOnStderr(err, 'CONFIRMATION_DECLINED')
                self.assertIn(SLUG, self.prompt_text())  # shown on the terminal
                self.assertEqual(self.stored_files(), [])

    def test_declined_revoke_with_the_real_prompt(self):
        self.grant('merge')
        before = self.load()
        for typed in ('no\n', 'yes\n', ''):
            with self.subTest(typed=typed):
                status, out, err = self.run_real(['revoke', KEY], typed)
                self.assertEqual(status, 1)
                self.assertEqual(out, '')
                self.assertOnlyCodeOnStderr(err, 'CONFIRMATION_DECLINED')
                for text in (KEY, SLUG, 'operations: merge'):
                    self.assertIn(text, self.prompt_text())
                self.assertEqual(self.load(), before)

    def test_confirmed_revoke_with_the_real_prompt(self):
        self.grant('merge')
        status, out, err = self.run_real(['revoke', KEY], 'yes ' + KEY + '\n')
        self.assertEqual((status, err), (0, ''))
        self.assertEqual(out, 'Consent revoked for project ' + KEY + '.\n')
        self.assertIsNone(self.load())

    def test_unopenable_terminal_refuses_before_any_record_changes(self):
        self.grant('merge')
        before = self.load()
        missing = str(self.prompt_file.parent / 'absent' / 'terminal')
        with mock.patch.object(consent_cli, '_PROMPT_DEVICE', missing):
            for argv in (['grant', KEY, '--operation', 'issue_write'],
                         ['revoke', KEY]):
                with self.subTest(action=argv[0]):
                    status, out, err = self.run_real(argv, 'yes ' + KEY + '\n')
                    self.assertEqual((status, out), (1, ''))
                    self.assertOnlyCodeOnStderr(
                        err, 'INTERACTIVE_TERMINAL_REQUIRED')
        self.assertEqual(self.load(), before)


class ConfigDirectoryRefusalTest(_Base):
    """A relative XDG_CONFIG_HOME makes the store refuse; the command prints
    one fixed code line and exits 1, with no traceback and no value."""

    def test_relative_config_home_refuses_every_action(self):
        self.env = {'HOME': self.home, 'XDG_CONFIG_HOME': 'relative-config'}
        for argv in RefusalTest.ACTIONS:
            with self.subTest(action=argv[0]):
                status, out, err = self.run_consent(
                    argv, answers=['yes ' + KEY])
                self.assertEqual((status, out), (1, ''))
                self.assertRegex(err, r'\Allmtool: [A-Z][A-Z0-9_]*\n\Z')
                self.assertNotIn('Traceback', err)
                for value in ('relative-config', self.home, KEY, SLUG,
                              self.sha):
                    self.assertNotIn(value, err)
        self.assertEqual(self.stored_files(), [])


class RealValidatorTest(_Base):
    """The trust schema validator is the real one: a document it refuses
    stops every action, and nothing is recorded."""

    patch_validator = False

    def test_schema_refusal_stops_every_action(self):
        for argv in RefusalTest.ACTIONS:
            with self.subTest(action=argv[0]):
                status, out, err = self.run_consent(argv, answers=['yes ' + KEY])
                self.assertEqual((status, out), (1, ''))
                self.assertRegex(err, r'\Allmtool: [A-Z][A-Z0-9_]*\n\Z')
                for value in (self.home, KEY, SLUG, self.sha):
                    self.assertNotIn(value, err)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.stored_files(), [])


class MainDispatchTest(_Base):
    def test_consent_needs_no_configured_provider(self):
        for argv in (['consent', 'show', KEY],
                     ['consent', 'revoke', KEY],
                     ['consent', 'grant', KEY, '--operation', 'merge']):
            with self.subTest(action=argv[1]):
                err = io.StringIO()
                with mock.patch.object(consent_cli, '_stdio_is_terminal',
                                       return_value=False), \
                        mock.patch.object(cli, 'resolve_config',
                                          side_effect=AssertionError), \
                        contextlib.redirect_stderr(err):
                    status = cli.main(argv)
                self.assertEqual(status, 1)
                self.assertEqual(err.getvalue(),
                                 'llmtool: INTERACTIVE_TERMINAL_REQUIRED\n')
        self.read_registry.assert_not_called()
        self.assertEqual(self.stored_files(), [])


if __name__ == '__main__':
    unittest.main()
