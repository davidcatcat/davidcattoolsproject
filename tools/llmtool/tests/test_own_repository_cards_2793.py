"""Developer role cards and receipts come from llmtool's own repository (#2793).

Test data rule (Owner #763 A): fixed non-secret labels and repeated hex digits
only. Trust loading, GitHub reads, Git card reads and the ledger path are
injected with unittest.mock so no real trust document, Git checkout, network
or provider is used. Stdlib unittest only.
"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import (
    own_repository_cards,
    skill_gate,
    skill_ledger,
    skill_manifest,
    task_completion,
    task_submission_cli,
    trust,
)
from llmtool.errors import LLMToolError

OWN_ROOT = '/own/llmtool/checkout'
OWN_SLUG = 'example-org/own-llmtool'
PROJECT_ROOT = '/selected/project/checkout'
OWN_PIN = '1' * 40
PROJECT_PIN = '2' * 40
PREFIX = 'fixed own-repo role-card prefix\n'
PREFIX_DIGEST = hashlib.sha256(PREFIX.encode('utf-8')).hexdigest()
CARDS = (
    {'path': '.claude/skills/role-cards/common-core.md', 'sha256': 'a' * 64,
     'size': len('fixed common-core card\n'), 'text': 'fixed common-core card\n'},
    {'path': '.claude/skills/role-cards/developer.md', 'sha256': 'b' * 64,
     'size': len('fixed developer card\n'), 'text': 'fixed developer card\n'},
)
TASK_ID = 'task-own-cards'
RUN_ID = 'run-own-cards'
ROUTE = 'opencode-developer'
PROVIDER = 'opencode'


def _own_trust():
    return SimpleNamespace(
        canonical_root=OWN_ROOT,
        repository={'slug': OWN_SLUG},
    )


def _built(commit, route=ROUTE):
    return {
        'schema_version': 1,
        'commit': commit,
        'role': 'developer',
        'route': route,
        'cards': [dict(card) for card in CARDS],
        'cards_sha256': 'c' * 64,
        'prefix_size': len(PREFIX),
    }


class _BaseCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name) / 'ledger-home'
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        self.ledger_path = home / 'skill-ledger.jsonl'
        self._patch(skill_ledger, '_path', lambda: self.ledger_path)
        self._patch(skill_manifest, 'role_card_prefix', lambda built: PREFIX)

    def _patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _env(self, project=None):
        env = dict(os.environ)
        if project is None:
            env.pop(trust.PROJECT_ENV, None)
        else:
            env[trust.PROJECT_ENV] = project
        return mock.patch.dict(os.environ, env, clear=True)


class OwnRepositoryCardsTests(_BaseCase):
    def test_no_project_selected_uses_supplied_root_and_default_main_reader(self):
        with self._env(project=None), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  side_effect=AssertionError('must not read own trust')), \
                mock.patch.object(trust, 'verify_repository',
                                  side_effect=AssertionError('must not verify own trust')), \
                mock.patch.object(task_completion, 'read_authenticated_main_sha',
                                  return_value=PROJECT_PIN) as default_main:
            self.assertEqual(own_repository_cards.resolve_card_root(PROJECT_ROOT), PROJECT_ROOT)
            self.assertEqual(own_repository_cards.read_card_main_sha(), PROJECT_PIN)
            default_main.assert_called_once_with()

    def test_project_selected_pins_and_builds_cards_and_receipt_from_own_repo(self):
        github_calls = []
        build_roots = []
        ensured = []

        def fake_github_get(path, *, _slug=None):
            github_calls.append((path, _slug))
            if _slug != OWN_SLUG:
                raise AssertionError('unexpected slug: ' + str(_slug))
            return {
                'ref': 'refs/heads/main',
                'object': {'type': 'commit', 'sha': OWN_PIN},
            }

        def fake_build(repo_root, base_commit, route, *, main_ref):
            build_roots.append((repo_root, base_commit, route, main_ref))
            if repo_root != OWN_ROOT:
                raise AssertionError('selected project checkout used: ' + str(repo_root))
            return _built(base_commit, route)

        def fake_ensure(repo_root, main_sha):
            ensured.append((repo_root, main_sha))
            return True

        task = {'task_id': TASK_ID, 'run_id': RUN_ID}
        registration = SimpleNamespace(
            root=PROJECT_ROOT, common_dir=PROJECT_ROOT + '/.git',
            trusted_agent_id=ROUTE)
        snapshot = SimpleNamespace(head='d' * 40)
        result = SimpleNamespace(session_id='session-own')

        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  return_value=_own_trust()) as load_own, \
                mock.patch.object(trust, 'verify_repository') as verify_own, \
                mock.patch.object(task_completion, 'read_authenticated_main_sha',
                                  side_effect=AssertionError('must not read project main')), \
                mock.patch.object(task_completion, '_github_get',
                                  side_effect=fake_github_get), \
                mock.patch.object(task_completion, 'ensure_main_commit',
                                  side_effect=fake_ensure), \
                mock.patch.object(skill_manifest, 'build_role_cards',
                                  side_effect=fake_build):
            prefix, digest = task_submission_cli._developer_card_prefix(
                task, registration, PROVIDER)
            task_submission_cli._record_skill_delivery(
                task, registration, snapshot, PROVIDER, 'model-a', digest, result)

        self.assertEqual(prefix, PREFIX)
        self.assertEqual(digest, PREFIX_DIGEST)
        self.assertEqual(github_calls, [('git/ref/heads/main', OWN_SLUG)])
        self.assertEqual(ensured, [(OWN_ROOT, OWN_PIN)])
        self.assertEqual(
            build_roots,
            [
                (OWN_ROOT, OWN_PIN, ROUTE, skill_manifest.DEFAULT_MAIN_REF),
                (OWN_ROOT, OWN_PIN, ROUTE, skill_manifest.DEFAULT_MAIN_REF),
            ],
        )
        self.assertGreaterEqual(load_own.call_count, 2)
        self.assertGreaterEqual(verify_own.call_count, 2)

    def test_project_selected_unreadable_own_trust_refuses_before_pin_or_build(self):
        task = {'task_id': TASK_ID, 'run_id': RUN_ID}
        registration = SimpleNamespace(root=PROJECT_ROOT)

        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  side_effect=LLMToolError('TRUST_MISSING')), \
                mock.patch.object(skill_ledger, 'pin_dispatch',
                                  side_effect=AssertionError('must not pin')), \
                mock.patch.object(task_completion, 'ensure_main_commit',
                                  side_effect=AssertionError('must not fetch')), \
                mock.patch.object(skill_manifest, 'build_role_cards',
                                  side_effect=AssertionError('must not build')):
            with self.assertRaisesRegex(LLMToolError, 'TRUST_MISSING'):
                task_submission_cli._developer_card_prefix(task, registration, PROVIDER)

        self.assertFalse(self.ledger_path.exists())

    def test_project_selected_unverified_own_checkout_refuses_before_pin_or_build(self):
        task = {'task_id': TASK_ID, 'run_id': RUN_ID}
        registration = SimpleNamespace(root=PROJECT_ROOT)

        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  return_value=_own_trust()), \
                mock.patch.object(trust, 'verify_repository',
                                  side_effect=LLMToolError('TRUST_REPO_INVALID')), \
                mock.patch.object(skill_ledger, 'pin_dispatch',
                                  side_effect=AssertionError('must not pin')), \
                mock.patch.object(task_completion, 'ensure_main_commit',
                                  side_effect=AssertionError('must not fetch')), \
                mock.patch.object(skill_manifest, 'build_role_cards',
                                  side_effect=AssertionError('must not build')):
            with self.assertRaisesRegex(LLMToolError, 'TRUST_REPO_INVALID'):
                task_submission_cli._developer_card_prefix(task, registration, PROVIDER)

        self.assertFalse(self.ledger_path.exists())

    def test_project_selected_direct_pin_and_record_refuse_on_unverified_own_trust(self):
        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  side_effect=LLMToolError('TRUST_MISSING')):
            with self.assertRaises(skill_ledger.SkillLedgerError) as caught:
                skill_ledger.pin_dispatch(TASK_ID, RUN_ID, ROUTE)
            self.assertEqual(caught.exception.skill_ledger_code, 'MAIN_REF_PIN_INVALID')
        self.assertFalse(self.ledger_path.exists())

        with self._env(project=None), \
                mock.patch.object(task_completion, 'read_authenticated_main_sha',
                                  return_value=OWN_PIN):
            skill_ledger.pin_dispatch(TASK_ID, RUN_ID, ROUTE)

        entry = {
            'task_id': TASK_ID, 'run_id': RUN_ID, 'session_id': 'session-own',
            'agent_id': ROUTE, 'role': 'developer', 'provider': PROVIDER,
            'model': 'model-a', 'repo': PROJECT_ROOT + '/.git', 'head': 'd' * 40,
            'manifest_sha256': PREFIX_DIGEST, 'route': ROUTE,
        }
        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  return_value=_own_trust()), \
                mock.patch.object(trust, 'verify_repository',
                                  side_effect=LLMToolError('TRUST_REPO_INVALID')), \
                mock.patch.object(skill_manifest, 'build_role_cards',
                                  side_effect=AssertionError('must not read project checkout')):
            with self.assertRaisesRegex(LLMToolError, 'TRUST_REPO_INVALID'):
                skill_ledger.record_card_delivery(entry, repo_root=PROJECT_ROOT)

    def test_project_selected_receipt_satisfies_completion_gate(self):
        def fake_github_get(path, *, _slug=None):
            self.assertEqual(_slug, OWN_SLUG)
            return {
                'ref': 'refs/heads/main',
                'object': {'type': 'commit', 'sha': OWN_PIN},
            }

        def fake_build(repo_root, base_commit, route, *, main_ref):
            self.assertEqual(repo_root, OWN_ROOT)
            return _built(base_commit, route)

        task = {
            'task_id': TASK_ID, 'run_id': RUN_ID,
            'developer': {'provider_profile': PROVIDER},
        }
        entry = {
            'task_id': TASK_ID, 'run_id': RUN_ID, 'session_id': 'session-own',
            'agent_id': ROUTE, 'role': 'developer', 'provider': PROVIDER,
            'model': 'model-a', 'repo': PROJECT_ROOT + '/.git', 'head': 'd' * 40,
            'manifest_sha256': PREFIX_DIGEST, 'route': ROUTE,
        }

        with self._env(project='other-project'), \
                mock.patch.object(own_repository_cards, 'load_own_repository_trust',
                                  return_value=_own_trust()), \
                mock.patch.object(trust, 'verify_repository'), \
                mock.patch.object(task_completion, '_github_get',
                                  side_effect=fake_github_get), \
                mock.patch.object(skill_manifest, 'build_role_cards',
                                  side_effect=fake_build):
            pinned = skill_ledger.pin_dispatch(TASK_ID, RUN_ID, ROUTE)
            self.assertEqual(pinned, OWN_PIN)
            skill_ledger.record_card_delivery(entry, repo_root=PROJECT_ROOT)
            self.assertEqual(skill_gate.check_completion(task), 'VERIFIED')

        # Also remains VERIFIED when checked later without project env set.
        with self._env(project=None):
            self.assertEqual(skill_gate.check_completion(task), 'VERIFIED')


if __name__ == '__main__':
    unittest.main()
