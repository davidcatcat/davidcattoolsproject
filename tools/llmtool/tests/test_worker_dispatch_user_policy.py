"""#2793 A13.4: the per-user worker dispatch policy candidate.

Every test uses a temporary HOME, a fixture module layout and a fixture data
prefix. Decisions go through the real selector, reader, parser and gate; only
the trusted repository identity is injected.

Layout fact under test: the module counts as installed only when its package
directory is `llmtool` directly under the interpreter's purelib or platlib
directory. The fact never looks at a policy file, and a layout that cannot be
decided counts as the source checkout (fail closed). In this repository the
checkout policy is the sole source of Owner dispatch authority.
"""

import hashlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import artifact_manifest, worker_dispatch
import worker_policy_fixture


REPOSITORY = {'slug': 'davidcatcat/davidcattoolsproject',
              'dispatch_issue': 289, 'dispatch_evidence_pr': 283}
WORKER = 'company-gw'


class _LayoutTestCase(unittest.TestCase):
    """Shared fixture; subclasses choose where the module fixture lives."""

    def _module_path(self):
        raise NotImplementedError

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
        os.environ.pop('XDG_STATE_HOME', None)

        self.site = self.root / 'site-packages'
        self.prefix = self.root / 'installed-prefix'
        module = self._module_path()
        module.parent.mkdir(parents=True)
        module.write_text('# module fixture', encoding='utf-8')
        self.module = module
        self.source = module.parent.parent / 'worker-dispatch.json'
        self.package = module.parent / 'worker-dispatch.json'
        self.installed = self.prefix / 'llmtool' / 'worker-dispatch.json'
        self.user = self.home / '.config' / 'llmtool' / 'worker-dispatch.json'
        for patcher in (
                patch.object(worker_dispatch, '__file__', str(module)),
                patch.object(worker_dispatch.sysconfig, 'get_path',
                             side_effect=self._get_path),
                patch.object(worker_dispatch, 'repository_config', return_value=REPOSITORY)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _get_path(self, name, *args, **kwargs):
        return str({'data': self.prefix, 'purelib': self.site,
                    'platlib': self.site}[name])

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


class SourceLayoutUserPolicyTests(_LayoutTestCase):
    """Source checkout layout: the checkout policy is required on every call."""

    def _module_path(self):
        return self.root / 'repo' / 'tools' / 'llmtool' / 'llmtool' / 'worker_dispatch.py'

    def test_fixture_is_the_source_layout(self):
        self.assertFalse(worker_dispatch._installed_layout())
        self.assertEqual(worker_dispatch._checkout_policy_path(), self.source)

    def test_no_user_file_keeps_the_source_path(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.source])
        self._assert_allowed_from(self.source)

    def test_no_file_at_all_keeps_the_source_fallback_and_fails_closed(self):
        self.assertEqual(self._select(), self.source)
        self.assertEqual(worker_dispatch._policy_candidates(), [])
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_user_file_alone_is_refused_as_missing(self):
        for state in ('ALLOWED', 'PAUSED'):
            with self.subTest(state=state):
                self._write(self.user, state)
                self.assertEqual(worker_dispatch._policy_path(), self.user)
                with patch.object(worker_dispatch, '_DEFAULT_POLICY_PATH', self.user), \
                        patch.object(worker_dispatch, '_POLICY_PATH', self.user):
                    self.assertEqual(worker_dispatch._policy_candidates(), [self.user])
                    decision = self._assert_refused('WORKER_POLICY_MISSING')
                self.assertIsNone(decision.policy_sha256)

    def test_identical_user_file_is_admitted_and_is_the_first_candidate(self):
        self._write(self.source)
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.user, self.source])
        self._assert_allowed_from(self.user)

    def test_user_file_is_the_first_candidate_beside_identical_copies(self):
        for path in (self.user, self.source, self.installed):
            self._write(path)
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(),
                         [self.user, self.source, self.installed])
        self._assert_allowed_from(self.user)

    def test_user_file_differing_from_the_checkout_copy_is_ambiguous(self):
        self._write(self.source)
        self._write(self.user, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self.assertIsNone(self._assert_refused('WORKER_POLICY_AMBIGUOUS').policy_sha256)

    def test_a_pausing_user_file_cannot_override_an_allowing_checkout(self):
        self._write(self.source, 'ALLOWED')
        self._write(self.user, 'PAUSED')
        self._select()
        self.assertFalse(worker_dispatch.evaluate(WORKER).allowed)
        self._write(self.source, 'PAUSED')
        self._write(self.user, 'ALLOWED')
        decision = self._assert_refused('WORKER_POLICY_AMBIGUOUS')
        self.assertFalse(decision.allowed)

    def test_identical_user_and_checkout_beside_a_differing_installed_copy_is_ambiguous(self):
        self._write(self.source)
        self._write(self.user)
        self._write(self.installed, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')

    def test_checkout_removed_after_selection_refuses_as_missing(self):
        self._write(self.source)
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self._assert_allowed_from(self.user)
        self.source.unlink()
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_checkout_removed_after_selecting_the_checkout_refuses_as_missing(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self._assert_allowed_from(self.source)
        self.source.unlink()
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_differing_user_file_added_after_selection_is_ambiguous(self):
        self._write(self.source)
        self.assertEqual(self._select(), self.source)
        self._assert_allowed_from(self.source)
        self._write(self.user, 'PAUSED')
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')

    def test_absolute_xdg_config_home_names_the_user_file(self):
        config_home = self.root / 'xdg'
        selected = config_home / 'llmtool' / 'worker-dispatch.json'
        self._write(self.source)
        self._write(selected)
        self._write(self.user, 'PAUSED')
        # user_config_dir uses the llmtool subdirectory of an absolute
        # XDG_CONFIG_HOME value.
        os.environ['XDG_CONFIG_HOME'] = str(config_home)
        self.assertEqual(self._select(), selected)
        self.assertEqual(worker_dispatch._policy_candidates(), [selected, self.source])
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
        self._write(self.source)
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
        self._write(self.source)
        self._write(self.user)
        os.link(self.user, self.root / 'second-link.json')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_unparsable_user_file_is_refused_as_ambiguous(self):
        # A readable user file that is not byte-identical to the checkout policy
        # is refused as ambiguous before any parsing; it never decides.
        self._write(self.source)
        self.user.parent.mkdir(parents=True)
        self.user.write_text('{broken', encoding='utf-8')
        self.assertEqual(self._select(), self.user)
        self.assertIsNone(self._assert_refused('WORKER_POLICY_AMBIGUOUS').policy_sha256)

    def test_oversize_user_file_is_refused(self):
        self._write(self.source)
        self.user.parent.mkdir(parents=True)
        self.user.write_bytes(b' ' * (worker_dispatch.MAX_POLICY_BYTES + 1))
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_evaluation_rereads_both_files_on_every_call(self):
        self._write(self.source)
        self._write(self.user)
        self._select()
        self._assert_allowed_from(self.user)
        self._write(self.source, 'PAUSED')
        self._write(self.user, 'PAUSED')
        self._assert_refused('OWNER_PAUSED')
        self._write(self.source)
        self._write(self.user)
        self._assert_allowed_from(self.user)
        self._write(self.user, 'PAUSED')
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')
        self._write(self.user)
        self._assert_allowed_from(self.user)
        # The selected file is gone: refused, not replaced by another copy.
        self.user.unlink()
        self._assert_refused('WORKER_POLICY_MISSING')


class InstalledLayoutUserPolicyTests(_LayoutTestCase):
    """Installed layout: a valid per-user file may decide alone."""

    def _module_path(self):
        return self.site / 'llmtool' / 'worker_dispatch.py'

    def test_fixture_is_the_installed_layout(self):
        self.assertTrue(worker_dispatch._installed_layout())
        self.assertIsNone(worker_dispatch._checkout_policy_path())

    def test_layout_fact_ignores_policy_files(self):
        for path in (self.user, self.source, self.package, self.installed):
            self._write(path)
        self.assertTrue(worker_dispatch._installed_layout())
        for path in (self.user, self.source, self.package, self.installed):
            path.unlink()
        self.assertTrue(worker_dispatch._installed_layout())

    def test_no_user_file_keeps_the_installed_path(self):
        self._write(self.installed)
        self.assertEqual(self._select(), self.installed)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.installed])
        self._assert_allowed_from(self.installed)

    def test_no_file_at_all_fails_closed(self):
        self.assertEqual(self._select(), Path(os.path.abspath(self.source)))
        self.assertEqual(worker_dispatch._policy_candidates(), [])
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_user_file_alone_decides(self):
        self._write(self.user, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.user])
        decision = self._assert_refused('OWNER_PAUSED')
        self.assertEqual(decision.policy_sha256,
                         hashlib.sha256(self.user.read_bytes()).hexdigest())

    def test_user_file_alone_can_allow(self):
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self._assert_allowed_from(self.user)

    def test_identical_installed_copy_is_admitted(self):
        self._write(self.user)
        self._write(self.installed)
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.user, self.installed])
        self._assert_allowed_from(self.user)

    def test_user_file_differing_from_the_installed_copy_is_ambiguous(self):
        self._write(self.installed, 'PAUSED')
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self.assertIsNone(self._assert_refused('WORKER_POLICY_AMBIGUOUS').policy_sha256)

    def test_differing_user_file_added_after_selection_is_ambiguous(self):
        self._write(self.installed)
        self.assertEqual(self._select(), self.installed)
        self._assert_allowed_from(self.installed)
        self._write(self.user, 'PAUSED')
        self._assert_refused('WORKER_POLICY_AMBIGUOUS')

    def test_absolute_xdg_config_home_names_the_user_file(self):
        config_home = self.root / 'xdg'
        selected = config_home / 'llmtool' / 'worker-dispatch.json'
        self._write(selected)
        self._write(self.user, 'PAUSED')
        os.environ['XDG_CONFIG_HOME'] = str(config_home)
        self.assertEqual(self._select(), selected)
        self.assertEqual(worker_dispatch._policy_candidates(), [selected])
        self._assert_allowed_from(selected)

    def test_symlinked_user_file_is_refused(self):
        self._write(self.installed)
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.installed)
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_dangling_user_symlink_is_refused_without_fallback(self):
        self._write(self.installed)
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.root / 'absent.json')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_symlinked_user_file_added_after_selection_is_refused(self):
        self._write(self.installed)
        self.assertEqual(self._select(), self.installed)
        self.user.parent.mkdir(parents=True)
        self.user.symlink_to(self.installed)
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


class PackedLayoutUserPolicyTests(_LayoutTestCase):
    """Packed npm tree layout: recognised via artifact-manifest.json; per-user policy decides alone."""

    def _module_path(self):
        return self.root / 'packed' / 'python' / 'llmtool' / 'worker_dispatch.py'

    def setUp(self):
        super().setUp()
        self.tree = self.root / 'packed'
        self.manifest = self.tree / 'artifact-manifest.json'
        manifest_bytes = artifact_manifest.build_manifest(
            self.tree, ['python/llmtool/worker_dispatch.py'])
        self.assertIsInstance(manifest_bytes, bytes)
        self.manifest.write_bytes(manifest_bytes)

    def test_fixture_is_recognised_as_installed(self):
        self.assertTrue(worker_dispatch._installed_layout())
        self.assertIsNone(worker_dispatch._checkout_policy_path())

    def test_user_file_alone_decides(self):
        self._write(self.user, 'PAUSED')
        self.assertEqual(self._select(), self.user)
        self.assertEqual(worker_dispatch._policy_candidates(), [self.user])
        decision = self._assert_refused('OWNER_PAUSED')
        self.assertEqual(decision.policy_sha256,
                         hashlib.sha256(self.user.read_bytes()).hexdigest())
        self._write(self.user)
        self._assert_allowed_from(self.user)

    def test_missing_manifest_is_not_recognised_and_refuses_user_file_alone(self):
        self.manifest.unlink()
        self.assertFalse(worker_dispatch._installed_layout())
        self.assertEqual(worker_dispatch._checkout_policy_path(), self.source)
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_invalid_or_incomplete_manifest_is_not_recognised(self):
        self.manifest.write_text('{broken', encoding='utf-8')
        self.assertFalse(worker_dispatch._installed_layout())
        self.manifest.write_text('[]', encoding='utf-8')
        self.assertFalse(worker_dispatch._installed_layout())

    def test_symlinked_manifest_is_not_recognised(self):
        target = self.root / 'real-manifest.json'
        target.write_bytes(self.manifest.read_bytes())
        self.manifest.unlink()
        try:
            self.manifest.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are unavailable')
        self.assertFalse(worker_dispatch._installed_layout())

    def test_missing_policy_refuses_worker_policy_missing(self):
        self.assertEqual(self._select(), Path(os.path.abspath(self.source)))
        self.assertEqual(worker_dispatch._policy_candidates(), [])
        self._assert_refused('WORKER_POLICY_MISSING')

    def test_invalid_user_policy_refuses_worker_policy_invalid(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_text('{broken', encoding='utf-8')
        self.assertEqual(self._select(), self.user)
        self._assert_refused('WORKER_POLICY_INVALID')

    def test_disagreeing_candidates_refuse_worker_policy_ambiguous(self):
        self._write(self.installed, 'PAUSED')
        self._write(self.user)
        self.assertEqual(self._select(), self.user)
        self.assertIsNone(self._assert_refused('WORKER_POLICY_AMBIGUOUS').policy_sha256)


class UndecidableLayoutTests(_LayoutTestCase):
    """A layout that cannot be decided counts as the source checkout."""

    def _module_path(self):
        return self.site / 'llmtool' / 'worker_dispatch.py'

    def test_sysconfig_failure_counts_as_source_and_a_user_file_alone_is_refused(self):
        self.assertTrue(worker_dispatch._installed_layout())
        self._write(self.user)

        def failing_get_path(name, *args, **kwargs):
            if name in ('purelib', 'platlib'):
                raise KeyError(name)
            return str(self.prefix)

        with patch.object(worker_dispatch.sysconfig, 'get_path',
                          side_effect=failing_get_path):
            self.assertFalse(worker_dispatch._installed_layout())
            self.assertEqual(worker_dispatch._checkout_policy_path(), self.source)
            self.assertEqual(self._select(), self.user)
            self._assert_refused('WORKER_POLICY_MISSING')

    def test_unusable_sysconfig_value_counts_as_source(self):
        with patch.object(worker_dispatch.sysconfig, 'get_path', return_value=None):
            self.assertFalse(worker_dispatch._installed_layout())
        with patch.object(worker_dispatch.sysconfig, 'get_path', return_value=''):
            self.assertFalse(worker_dispatch._installed_layout())

    def test_a_policy_file_beside_the_module_does_not_make_it_installed(self):
        # The module sits outside purelib and platlib: source, with or without
        # any policy file in sight.
        elsewhere = self.root / 'elsewhere'
        with patch.object(worker_dispatch, '__file__',
                          str(elsewhere / 'llmtool' / 'worker_dispatch.py')):
            self.assertFalse(worker_dispatch._installed_layout())
            self._write(elsewhere / 'llmtool' / 'worker-dispatch.json')
            self._write(elsewhere / 'worker-dispatch.json')
            self.assertFalse(worker_dispatch._installed_layout())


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
                os.environ.pop('XDG_STATE_HOME', None)
                spec = importlib.util.spec_from_file_location(name, real_module)
                probe = importlib.util.module_from_spec(spec)
                sys.modules[name] = probe
                self.addCleanup(sys.modules.pop, name, None)
                spec.loader.exec_module(probe)
                self.assertEqual(probe._DEFAULT_POLICY_PATH, user)
                self.assertEqual(probe._POLICY_PATH, user)
                self.assertEqual(probe._policy_candidates()[0], user)
                # The shipped copy is still a candidate, so it conflicts.
                with patch.object(probe, 'repository_config', return_value=REPOSITORY):
                    self.assertEqual(probe.evaluate(WORKER).reason_code,
                                     'WORKER_POLICY_AMBIGUOUS')


if __name__ == '__main__':
    unittest.main()
