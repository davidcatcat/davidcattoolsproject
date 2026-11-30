"""#2793 A13.4: the per-user worker dispatch policy candidate.

Every test uses a temporary HOME, a fixture module layout and a fixture data
prefix. Decisions go through the real selector, reader, parser and gate; only
the trusted repository identity is injected.
"""

import hashlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import worker_dispatch
import worker_policy_fixture


REPOSITORY = {'slug': 'davidcatcat/davidcattoolsproject',
              'dispatch_issue': 289, 'dispatch_evidence_pr': 283}
WORKER = 'company-gw'


class UserPolicyCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        environment = patch.dict(os.environ, {'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        # patch.dict restores an inherited value when it stops.
        os.environ.pop('XDG_CONFIG_HOME', None)

        module = self.root / 'repo' / 'tools' / 'llmtool' / 'llmtool' / 'worker_dispatch.py'
        module.parent.mkdir(parents=True)
        module.write_text('# module fixture', encoding='utf-8')
        prefix = self.root / 'installed-prefix'
        self.source = module.parent.parent / 'worker-dispatch.json'
        self.installed = prefix / 'llmtool' / 'worker-dispatch.json'
        self.user = self.home / '.config' / 'llmtool' / 'worker-dispatch.json'
        for patcher in (
                patch.object(worker_dispatch, '__file__', str(module)),
                patch.object(worker_dispatch.sysconfig, 'get_path', return_value=str(prefix)),
                patch.object(worker_dispatch, 'repository_config', return_value=REPOSITORY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write(self, path, state='ALLOWED'):
        path.parent.mkdir(parents=True, exist_ok=True)
        return worker_policy_fixture.write(
            path, worker_policy_fixture.policy({WORKER: state}))

    def _select(self):
        """Select the policy path as module import does, for the current files."""
        selected = worker_dispatch._policy_path()
        for name in ('_DEFAULT_POLICY_PATH', '_POLICY_PATH'):
            patcher = patch.object(worker_dispatch, name, selected)
            patcher.start()
            self.addCleanup(patcher.stop)
        return selected

    def _assert_refused(self, reason_code):
        decision = worker_dispatch.evaluate(WORKER)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason_code, reason_code)
        return decision

    def _assert_allowed_from(self, path):
        decision = worker_dispatch.evaluate(WORKER)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason_code, 'OWNER_POLICY_ALLOWED')
        self.assertEqual(decision.policy_sha256,
                         hashlib.sha256(path.read_bytes()).hexdigest())

    def test_no_user_file_keeps_the_source_path(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.source])
        self._assert_allowed_from(self.source)

    def test_no_user_file_keeps_the_installed_path(self):
        self._write(self.installed)
        self.assertEqual(self._select(), self.installed)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.installed])
        self._assert_allowed_from(self.installed)

    def test_no_file_at_all_keeps_the_source_fallback_and_fails_closed(self):
        self.assertEqual(self._select(), self.source)
        self.assertEqual(worker_dispatch._policy_candidates(), [])
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_user_file_alone_wins(self):
        self._write(self.user, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.user])
        decision = self._assert_refused('OWNER_PAUSED')
        self.assertEqual(decision.policy_sha256,
                         hashlib.sha256(self.user.read_bytes()).hexdigest())

    def test_user_file_is_the_first_candidate_beside_identical_copies(self):
        for path in (self.user, self.source, self.installed):
            self._write(path)
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(),
                         [self.user, self.source, self.installed])
        self._assert_allowed_from(self.user)

    def test_user_file_differing_from_the_source_copy_is_ambiguous(self):
        self._write(self.source)
        self._write(self.user, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self.assertIsNone(self._assert_refused('WORKER_POLICY_AMBIGUOUS').policy_sha256)

    def test_user_file_differing_from_the_installed_copy_is_ambiguous(self):
        self._write(self.installed, 'PAUSED')
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')

    def test_differing_user_file_added_after_selection_is_ambiguous(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self._assert_allowed_from(self.source)
        self._write(self.user, 'PAUSED')
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')

    def test_absolute_xdg_config_home_names_the_user_file(self):
        config_home = self.root / 'xdg'
        selected = config_home / 'worker-dispatch.json'
        self._write(selected)
        self._write(self.user, 'PAUSED')
        # user_config_dir returns an absolute XDG_CONFIG_HOME value unchanged.
        os.environ['XDG_CONFIG_HOME'] = str(config_home)
        self.assertEqual(self._select(), selected)
        self.assertEqual(worker_dispatch._policy_candidates(), [selected])
        self._assert_allowed_from(selected)

    def test_unusable_config_location_names_no_user_file(self):
        self._write(self.source)
        # Files a relative location would reach from the working directory.
        self._write(self.root / 'relative' / 'worker-dispatch.json', 'PAUSED')
        self._write(self.root / 'relative' / '.config' / 'llmtool' / 'worker-dispatch.json',
                    'PAUSED')
        self._write(self.user, 'PAUSED')
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        for name, value in (('XDG_CONFIG_HOME', 'relative'), ('XDG_CONFIG_HOME', ''),
                            ('HOME', 'relative')):
            with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                self.assertIsNone(worker_dispatch._user_policy_path())
                self.assertEqual(worker_dispatch._policy_path(), self.source)
                self.assertEqual(worker_dispatch._policy_candidates(), [self.source])

    def test_symlinked_user_file_is_refused(self):
        self._write(self.source)
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.source)
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_dangling_user_symlink_is_refused_without_fallback(self):
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.root / 'absent.json')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_symlinked_user_file_added_after_selection_is_refused(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.source)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_hard_linked_user_file_is_refused(self):
        self._write(self.user)
        os.link(self.user, self.root / 'second-link.json')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_invalid_user_file_is_refused(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_text('{broken', encoding='utf-8')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_oversize_user_file_is_refused(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_bytes(b' ' * (worker_dispatch.MAX_POLICY_BYTES + 1))
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_evaluation_rereads_the_user_policy_on_every_call(self):
        self._write(self.user)
        self._select()
        self._assert_allowed_from(self.user)
        self._write(self.user, 'PAUSED')
        self._assert_refused('OWNER_PAUSED')
        self._write(self.user)
        self._assert_allowed_from(self.user)
        self.user.unlink()
        self._assert_refused('WORKER_POLICY_MISSING')


class UserPolicyImportSelectionTests(unittest.TestCase):
    """The module-level selection, run on a fresh copy of the real module."""

    def test_import_selects_the_user_file_in_a_temporary_home(self):
        real_module = Path(worker_dispatch.__file__)
        name = 'llmtool._worker_dispatch_user_policy_probe'
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            user = home / '.config' / 'llmtool' / 'worker-dispatch.json'
            user.parent.mkdir(parents=True)
            # Bytes that differ from every shipped copy.
            worker_policy_fixture.write(
                user, worker_policy_fixture.policy({WORKER: 'PAUSED'}))
            with patch.dict(os.environ, {'HOME': str(home)}):
                os.environ.pop('XDG_CONFIG_HOME', None)
                spec = importlib.util.spec_from_file_location(name, real_module)
                probe = importlib.util.module_from_spec(spec)
                sys.modules[name] = probe
                self.addCleanup(sys.modules.pop, name, None)
                spec.loader.exec_module(probe)
                self.assertEqual(probe._DEFAULT_POLICY_PATH, user)
                self.assertEqual(probe._POLICY_PATH, user)
                self.assertEqual(probe._policy_candidates()[0], user)
                # The source checkout copy is still a candidate, so it conflicts.
                with patch.object(probe, 'repository_config', return_value=REPOSITORY):
                    self.assertEqual(probe.evaluate(WORKER).reason_code,
                                     'WORKER_POLICY_AMBIGUOUS')


if __name__ == '__main__':
    unittest.main()
