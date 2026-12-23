"""#2793: a Developer start in an installed copy pins, sends and records the package's cards.

Piece C of docs/design/a13-4-installed-receipt-design-2793.md. Each test starts
a project Task through the real OpenCode, AGY and Claude delegates with the real
ledger, card source and completion gate, on a small packed tree built by the
test_card_source_2793 fixture. The provider, the worktree and the Task store are
stand-ins; Git, GitHub, the fetch and the trust files are mocks that fail when
called. Test data rule (Owner #763 A): every value is a made-up, non-secret label.
"""

import contextlib
import hashlib
import io
import json
import os
import subprocess
from argparse import Namespace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_card_source_2793 import CARDS, PackedTreeCase
from test_project_card_selection_4478 import (HEAD, PROJECT_RECORD, ROUTES, _selection,
                                              _Store, _task)

from llmtool import (card_source, own_repository_cards, own_repository_rules,
                     own_repository_trust, skill_gate, skill_ledger, skill_manifest,
                     source_freshness, task_completion, task_submission_cli as cli, trust)
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectResult

COMMIT = '1' * 40
SESSION = {'agy': '12345678-1234-4234-8234-123456789abc',
           'claude': '12345678-1234-4234-8234-123456789abc',
           'opencode': 'ses_sample'}
MODEL = {'agy': 'gemini-test', 'claude': 'claude-test-1',
         'opencode': 'opencode/sample-model-free'}
AGENT = {'agy': 'agy-developer', 'claude': 'claude-developer',
         'opencode': 'opencode-developer'}
DIFF = b'diff --git a/src.py b/src.py\n'
PREFIX = ''.join('\nREQUIRED_SKILL_BEGIN path={0}\n{1}\nREQUIRED_SKILL_END path={0}'.format(
    path, content.decode('utf-8')) for path, content in CARDS.items())
PACKAGE_NEXT = ('; next: record a new Task that continues this one, or put the pinned '
                'package version back')
SOURCE_NEXT = ('; next: record a new Task that continues this one, or go back to the copy '
               'of llmtool that pinned it')
# The real trust check and its loader, kept before setUp puts mocks in place.
VERIFIED_OWN_TRUST = own_repository_cards._verified_own_trust
LOAD_OWN_TRUST = own_repository_trust.load_own_repository_trust


class InstalledCardDeliveryTests(PackedTreeCase):

    def setUp(self):
        super().setUp()
        self.ledgers = 0
        self.fresh_ledger()
        self.patch(skill_ledger, '_path', lambda: self.path)
        self.outside = {}
        for target, name in (
                (own_repository_trust, 'load_own_repository_trust'),
                (own_repository_cards, '_verified_own_trust'),
                (trust, 'load_trust'),
                (trust, 'verify_repository'),
                (task_completion, 'read_authenticated_main_sha'),
                (task_completion, 'ensure_main_commit'),
                (source_freshness, '_fetch_origin_main'),
                (skill_manifest, '_run_git'),
                (subprocess, 'run'), (subprocess, 'Popen')):
            call = Mock(side_effect=LLMToolError(name + ' called'))
            self.outside[name] = call
            self.patch(target, name, call)

    def fresh_ledger(self):
        self.ledgers += 1
        home = self.base / ('ledger-' + str(self.ledgers))
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        self.path = home / 'skill-ledger.jsonl'

    def rows(self):
        return [json.loads(line) for line in self.path.read_bytes().splitlines()]

    def assert_nothing_outside(self):
        # A refusal code could hide a failing mock, so count the calls too.
        for name, call in self.outside.items():
            self.assertEqual(call.call_count, 0, name)

    def start(self, route, *, during=lambda: None, selected='alpha'):
        """Start one project Task; return store, prompts, error and stderr.

        ``during`` runs while the provider runs, before it returns its result.
        """
        store = _Store(_task(route, 'alpha'))
        root = str(self.base / 'worktree')
        snapshot = SimpleNamespace(root=root, common_dir=root + '/.git',
                                   branch='task-branch', head=HEAD, clean=True)
        registration = SimpleNamespace(
            task_id='executor-d6', root=root, common_dir=snapshot.common_dir,
            branch=snapshot.branch, source_sha=HEAD, result_sha=HEAD,
            trusted_agent_id=AGENT[route], session_ref='session-ref',
            native_session_id=None, **PROJECT_RECORD)
        args = Namespace(
            task_id='a' * 32, provider=route,
            mode='proposal' if route == 'opencode' else 'direct', background=False,
            owner_ref=None, context_stdin=False, selection_source='PM', timeout=None,
            acceptance=['record the bounded result'],
            egress_basis='Approved non-sensitive Task context.', data_class='PUBLIC_REPO',
            executor_task='executor-d6', cwd=root, read_path=['src.py'],
            write_path=['src.py'], repair_packet=None)
        config = {'routes': {route: {
            'executable': route, 'denied_dirs': ['.' + route],
            'default_model': MODEL[route], 'allowed_models': [MODEL[route]],
            'default_effort': 'high', 'max_diff_bytes': 64 * 1024}}}
        prompts = []

        def direct_run(_route, request, **_kwargs):
            prompts.append(request['prompt'])
            during()
            return SimpleNamespace(
                session_id=SESSION[route], model=MODEL[route], exit_code=0,
                stdout_sha256='e' * 64, elapsed_ms=42, cleanup_status='CONFIRMED',
                usage={'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5})

        def opencode_run(**kwargs):
            prompts.append(kwargs['prompt'])
            during()
            return DirectResult(0, SESSION[route], 'Updated src.py.', None, 'UNKNOWN',
                                'a' * 64, 32, 'CONFIRMED', 'opencode v2.0.32', 10, 1,
                                'b' * 64)

        boundary = SimpleNamespace(
            prepare=lambda *_args: ((), 'f' * 64),
            verify=lambda *_args, **_kwargs: {'verified': True, 'policy_sha256': 'f' * 64})
        binding = (registration, snapshot)
        error, stderr = None, io.StringIO()
        with contextlib.ExitStack() as stack, _selection(selected):
            enter = stack.enter_context
            enter(contextlib.redirect_stderr(stderr))
            for target, name, value in (
                    (cli.worker_dispatch, 'evaluate', SimpleNamespace(
                        allowed=True, reason_code='OWNER_POLICY_ALLOWED')),
                    (cli.worker_dispatch, 'authorize_dispatch', None),
                    (cli.task_completion, 'validate_task_binding', None),
                    (cli.task_completion, 'bind_executor_task', binding),
                    (cli.task_completion, 'read_d6_registration', registration),
                    (cli.task_completion, 'collect_git_snapshot', snapshot),
                    (cli.task_completion, '_worktree_diff', (['src.py'], DIFF)),
                    (cli, '_delegate_d6_binding', binding),
                    (cli, '_direct_result_callback', {'state': 'WAITING_EXECUTOR'}),
                    (cli, '_remote_receipt_test_policy', 'LOCAL'),
                    (cli, '_developer_output_rejection', None),
                    # The binding of the Developer's session is another piece.
                    (cli, '_bind_direct_native_session', False),
                    # The check of the project's worktree reads the project, not cards.
                    (cli, '_with_worktree_check', direct_run),
                    (cli, '_project_check_refusal', None),
                    (cli, 'run_task_direct_result_event', 0),
                    (cli, '_task_view', {}),
                    (cli, '_print', None),
                    (cli, 'load_route_config', config),
                    (cli.shutil, 'which', '/usr/bin/' + route),
                    (cli, '_agy_developer_profile', (MODEL[route], 'high')),
                    (cli, '_claude_developer_profile',
                     (MODEL[route], 'high', '/tmp/claude-config')),
                    (cli, '_opencode_developer_profile', (MODEL[route], 12)),
                    (cli, 'for_platform', boundary)):
                enter(patch.object(target, name, return_value=value))
            enter(patch.object(cli, '_delegate_chain_gate',
                               side_effect=lambda _args, _store, _binding, claim: claim()))
            enter(patch.object(cli.opencode_direct_developer, 'run',
                               side_effect=opencode_run))
            missing = str(self.base / 'no-route-setting.json')
            enter(patch.object(cli, 'opencode_route_setting_path', return_value=missing))
            enter(patch.object(cli, 'claude_route_setting_path', return_value=missing))
            try:
                if route == 'opencode':
                    cli.run_task_opencode_delegate(args, store=store, d6_binding=binding)
                elif route == 'agy':
                    cli.run_task_agy_delegate(args, store=store, route_runner=direct_run)
                else:
                    cli.run_task_claude_delegate(args, store=store, route_runner=direct_run)
            except (LLMToolError, trust.TrustError) as exc:
                error = exc
        return SimpleNamespace(store=store, prompts=prompts, error=error,
                               stderr=stderr.getvalue())

    @contextlib.contextmanager
    def checkout_without_trust_file(self):
        """Run from a checkout whose real trust check finds no trust file."""
        self.run_from_checkout()
        home = self.base / 'home-without-trust'
        home.mkdir(mode=0o700, exist_ok=True)

        def load():
            return LOAD_OWN_TRUST(home=str(home), _allow_root=os.geteuid() == 0)

        with patch.object(own_repository_cards, '_verified_own_trust', VERIFIED_OWN_TRUST), \
                patch.object(own_repository_cards, 'load_own_repository_trust', load), \
                patch.object(own_repository_rules, '_read_own_main_sha') as read_main:
            yield
        read_main.assert_not_called()

    def assert_refused(self, route, message, **kwargs):
        """A pre-launch refusal of llmtool's own with message, and nothing started."""
        error = self.assert_not_started(route, message, **kwargs)
        self.assertTrue(error.prelaunch_refusal)
        return error

    def assert_not_started(self, route, message, **kwargs):
        """The start refuses with message, before any Task write, row or provider run."""
        before = self.path.read_bytes() if self.path.exists() else None
        task = _task(route, 'alpha')
        run = self.start(route, **kwargs)
        self.assertIsNotNone(run.error)
        self.assertEqual(str(run.error), message)
        self.assertEqual((run.store.writes, run.store.task), (0, task))
        self.assertEqual(run.prompts, [])
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)
        return run.error

    def test_start_receipt_and_completion_gate_agree_on_the_package(self):
        tree, digest = self.pack('tree')
        self.run_from(tree)
        for route in ROUTES:
            with self.subTest(route=route):
                self.fresh_ledger()
                run = self.start(route)
                self.assertIsNone(run.error)
                self.assertEqual(run.stderr, '')
                self.assertEqual(len(run.prompts), 1)
                self.assertIn(PREFIX, run.prompts[0])
                self.assertEqual(run.store.task['developer']['state'], 'DEVELOPER_RESPONDED')
                pin, receipt = self.rows()
                for row in (pin, receipt):
                    self.assertEqual((row['package_version'], row['package_digest']),
                                     ('1.2.3', digest))
                    self.assertNotIn('base_commit', row)
                    self.assertEqual(row['route'], cli._SKILL_CARD_ROUTES[route])
                self.assertEqual(receipt['pin_id'], pin['receipt_id'])
                self.assertEqual(receipt['session_id'], SESSION[route])
                self.assertEqual(receipt['manifest_sha256'],
                                 hashlib.sha256(PREFIX.encode('utf-8')).hexdigest())
                self.assertEqual(skill_gate.check_completion(run.store.task), 'VERIFIED')
        self.assert_nothing_outside()

    def test_package_changed_during_the_run_keeps_the_result_without_a_receipt(self):
        tree, _digest = self.pack('tree')
        other, _other_digest = self.pack('other')
        damaged, _damaged_digest = self.pack('tree-damaged')
        self.damage(damaged)
        self.run_from(damaged)
        doubt = source_freshness.install_state()
        self.assertTrue(doubt.startswith('LLMTOOL_ARTIFACT_'))
        for route in ROUTES:
            for change, code in ((lambda: self.run_from(other), 'CARD_PACKAGE_CHANGED'),
                                 (lambda: self.run_from(damaged), doubt)):
                with self.subTest(route=route, code=code):
                    self.fresh_ledger()
                    self.run_from(tree)
                    self.assert_kept_without_receipt(route, change, code)
        self.assert_nothing_outside()
        # Without its install metadata the copy counts as a checkout. There is
        # no trust file for its cards, and the pin still names the real cause.
        for route in ROUTES:
            with self.subTest(route=route, code='CARD_SOURCE_CHANGED'):
                self.fresh_ledger()
                self.run_from(tree)
                self.assert_kept_without_receipt(
                    route, self.run_from_checkout, 'CARD_SOURCE_CHANGED')

    def assert_kept_without_receipt(self, route, change, code):
        run = self.start(route, during=change)
        self.assertIsNone(run.error)
        self.assertEqual(
            run.stderr, route.upper() + '_SKILL_LEDGER_OUTCOME_UNKNOWN: ' + code + '\n')
        developer = run.store.task['developer']
        self.assertEqual((developer['state'], developer['artifact']),
                         ('DEVELOPER_RESPONDED', DIFF.decode('utf-8')))
        self.assertEqual([row['entry_type'] for row in self.rows()], ['DISPATCH_PIN'])
        with self.assertRaisesRegex(LLMToolError, 'SKILL_DELIVERY_RECEIPT_MISSING'):
            skill_gate.check_completion(run.store.task)

    def test_changed_or_moved_copy_refuses_the_start_and_names_the_next_step(self):
        tree, _digest = self.pack('tree')
        other, _other_digest = self.pack('other')
        pinned = '_SKILL_PIN_FAILED: '
        for route in ROUTES:
            with self.subTest(route=route, case='another package'):
                self.fresh_ledger()
                self.run_from(tree)
                self.assertIsNone(self.start(route).error)
                self.run_from(other)
                error = self.assert_refused(
                    route, route.upper() + pinned + 'CARD_PACKAGE_CHANGED' + PACKAGE_NEXT)
                self.assertEqual(error.code, route.upper() + '_SKILL_PIN_FAILED')
            with self.subTest(route=route, case='commit pin in a package'):
                self.fresh_ledger()
                skill_ledger._append_new(skill_ledger._pin_row(
                    'a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[route],
                    {'base_commit': COMMIT}))
                self.assert_refused(
                    route, route.upper() + pinned + 'CARD_SOURCE_CHANGED' + SOURCE_NEXT)
        self.assert_nothing_outside()
        for route in ROUTES:
            with self.subTest(route=route, case='package pin in a checkout'):
                self.fresh_ledger()
                self.run_from(tree)
                self.assertIsNone(self.start(route).error)
                with self.checkout_without_trust_file():
                    error = self.assert_refused(
                        route, route.upper() + pinned + 'CARD_SOURCE_CHANGED' + SOURCE_NEXT)
                self.assertEqual(error.code, route.upper() + '_SKILL_PIN_FAILED')
        self.assert_nothing_outside()

    def test_checkout_without_a_package_pin_keeps_the_refusal_of_the_trust_check(self):
        def no_pin(_route):
            pass

        def commit_pin(route):
            skill_ledger._append_new(skill_ledger._pin_row(
                'a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[route], {'base_commit': COMMIT}))

        def unreadable(_route):
            self.path.write_bytes(b'not a row\n')
            self.path.chmod(0o600)

        for route in ROUTES:
            for prepare, judged in ((no_pin, 0), (commit_pin, 1), (unreadable, 0)):
                with self.subTest(route=route, case=prepare.__name__):
                    self.fresh_ledger()
                    prepare(route)
                    with self.checkout_without_trust_file(), patch.object(
                            skill_ledger, 'pin_dispatch',
                            side_effect=skill_ledger.pin_dispatch) as pin:
                        error = self.assert_not_started(route, 'TRUST_MISSING')
                    self.assertIs(type(error), trust.TrustError)
                    self.assertEqual(pin.call_count, judged)
        self.assert_nothing_outside()

    def test_package_in_doubt_refuses_the_start_whatever_the_environment_says(self):
        tree, _digest = self.pack('tree')
        self.damage(tree)
        self.run_from(tree)
        state = source_freshness.install_state()
        for route in ROUTES:
            with self.subTest(route=route), patch.dict(
                    os.environ, {'LLMTOOL_ALLOW_STALE_SOURCE': '1'}):
                self.assert_refused(route, route.upper() + '_SKILL_PIN_FAILED: ' + state)
        self.assert_nothing_outside()

    def test_package_changed_between_the_pin_and_the_cards_refuses_the_start(self):
        tree, _digest = self.pack('tree')
        other, _other_digest = self.pack('other')
        real_pin = skill_ledger.pin_dispatch

        def pin_then_update(*args):
            pinned = real_pin(*args)
            self.run_from(other)
            return pinned

        for route in ROUTES:
            with self.subTest(route=route):
                self.fresh_ledger()
                self.run_from(tree)
                real_pin('a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[route])
                with patch.object(skill_ledger, 'pin_dispatch', side_effect=pin_then_update):
                    self.assert_refused(route, route.upper() + '_SKILL_PIN_FAILED: '
                                        'CARD_PACKAGE_CHANGED' + PACKAGE_NEXT)
        self.assert_nothing_outside()

    def test_cards_that_do_not_name_the_pin_are_refused(self):
        tree, _digest = self.pack('tree')
        self.run_from(tree)
        real_build = card_source.build_package_cards
        for route in ROUTES:
            skill_ledger.pin_dispatch('a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[route])
            for wrong in ({'route': 'other'}, {'package_version': '1.2.4'},
                          {'package_digest': 'd' * 64}):
                with self.subTest(route=route, wrong=wrong), patch.object(
                        card_source, 'build_package_cards',
                        side_effect=lambda *args, wrong=wrong: {**real_build(*args), **wrong}):
                    self.assert_refused(route, route.upper() + '_ROLE_CARD_PIN_MISMATCH')
        self.assert_nothing_outside()

    def test_missing_card_refuses_the_start(self):
        tree, _digest = self.pack('tree', cards=dict(list(CARDS.items())[:1]))
        self.run_from(tree)
        for route in ROUTES:
            with self.subTest(route=route):
                skill_ledger.pin_dispatch('a' * 32, 'b' * 32, cli._SKILL_CARD_ROUTES[route])
                self.assert_refused(route, route.upper() + '_ROLE_CARD_MISSING')
        self.assert_nothing_outside()

    def test_project_selection_is_checked_before_the_package(self):
        with patch.object(card_source, 'running_source') as running:
            for route in ROUTES:
                for selected in (None, 'beta'):
                    with self.subTest(route=route, selected=selected):
                        error = self.assert_refused(
                            route, 'PROJECT_SELECTION_MISMATCH: a project Task starts only '
                            'with its own project selected; no Task write was made',
                            selected=selected)
                        self.assertEqual(error.code, 'PROJECT_SELECTION_MISMATCH')
            running.assert_not_called()
        self.assert_nothing_outside()


if __name__ == '__main__':
    unittest.main()
