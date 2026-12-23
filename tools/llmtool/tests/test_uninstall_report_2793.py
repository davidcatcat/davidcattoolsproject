"""llmtool uninstall-report: a read-only report for the current user (A13.6).

Each test uses a temporary home, a synthetic environment and, where needed,
a temporary source layout or packed tree that llmtool.__file__ points at.
"""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import llmtool
from llmtool import (
    cli, external_write_consent_store, lifecycle_inventory,
    manual_acceptance_store, project_paths, setup_data_dirs,
    source_freshness, uninstall_report)
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE, XDG_CONFIG_HOME_ENV, UserConfigDirError)


_PACK_MANIFEST = Path(__file__).resolve().parents[1] / 'npm' / 'pack_manifest.py'
_NAME = 'uninstall-report-fixture'
_VERSION = '1.2.3'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location('_pack_manifest_2793', _PACK_MANIFEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()


def _snapshot(root):
    """Every path under ``root`` with its type, mode and file bytes."""
    found = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        content = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        found[path.relative_to(root).as_posix()] = (info.st_mode, content)
    return found


class UninstallReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o700)
        self.env = {'HOME': str(self.home)}
        # A source layout: <base>/repo/tools/llmtool/llmtool/__init__.py, no metadata.
        self.source_package = self.base / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        self.source_package.mkdir(parents=True)
        (self.source_package / '__init__.py').write_text('VALUE = 1\n')
        # A packed tree: <base>/pkg/python/llmtool/__init__.py.
        self.tree = self.base / 'pkg'
        self.packed_package = self.tree / 'python' / 'llmtool'
        self.packed_package.mkdir(parents=True)
        (self.packed_package / '__init__.py').write_text('VALUE = 1\n')
        (self.tree / 'package.json').write_text(
            json.dumps({'name': _NAME, 'version': _VERSION}))
        self.digest = pack_manifest.write_manifest(str(self.tree))
        # No process may start while the report is built.
        for target in ('subprocess.run', 'subprocess.Popen'):
            patcher = patch(target, side_effect=AssertionError('no process may start'))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _use_package(self, package_dir):
        patcher = patch.object(llmtool, '__file__', str(package_dir / '__init__.py'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_metadata(self, **updates):
        value = {'schema_version': 1, 'mode': 'installed', 'package_name': _NAME,
                 'package_version': _VERSION, 'artifact_digest': self.digest}
        value.update(updates)
        path = self.packed_package / source_freshness._METADATA_NAME
        path.write_text(json.dumps(value))
        return path

    def _run(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        before = _snapshot(self.base)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = uninstall_report.run_uninstall_report(
                home=str(self.home), environ=self.env)
        self.assertEqual(_snapshot(self.base), before)
        return code, stdout.getvalue(), stderr.getvalue()

    def _expected_directory_lines(self, present_paths=()):
        # Presence follows the path: several standard names may share one directory.
        plan = setup_data_dirs.plan_data_directories(home=str(self.home), environ=self.env)
        self.assertEqual([entry.name for entry in plan.entries],
                         ['config', 'project_registry', 'task_store', 'diagnostics'])
        return ['directory %s: %s (%s)' % (
                    entry.name, entry.path,
                    'present' if os.fspath(entry.path) in map(os.fspath, present_paths)
                    else 'absent')
                for entry in plan.entries]

    def _config_dir(self):
        return self.home / '.config' / 'llmtool'

    def _expected_file_lines(self, states=None):
        states = states or {}
        return ['file %s: %s (%s)' % (name, self._config_dir() / name,
                                      states.get(name, 'absent'))
                for name in (*lifecycle_inventory.PER_USER_FILES,
                             lifecycle_inventory.TRUST_FILE)]

    def _records_paths(self):
        projects = (Path(project_paths.registry_paths(str(self.home), 'default')[1].parent)
                    / 'projects')
        return {
            'projects': projects,
            'consents': (self._config_dir()
                         / external_write_consent_store.CONSENT_DIRECTORY),
            'acceptances': (self._config_dir()
                            / manual_acceptance_store.ACCEPTANCES_DIRNAME),
        }

    def _expected_record_lines(self, states=None):
        states = states or {}
        paths = self._records_paths()
        return ['records %s: %s (%s)' % (
                    name, paths[name], states.get(name, 'absent'))
                for name in ('projects', 'consents', 'acceptances')]

    def test_source_checkout_with_missing_directories(self):
        self._use_package(self.source_package)
        self.assertIsNone(source_freshness.install_state())
        code, out, err = self._run()
        self.assertEqual((code, err), (0, ''))
        candidates = (self.source_package / source_freshness._METADATA_NAME,
                      self.source_package.parent / source_freshness._METADATA_NAME)
        self.assertEqual(out.splitlines(), [
            'llmtool version: ' + llmtool.__version__,
            'install state: source checkout',
            *self._expected_directory_lines(),
            *self._expected_file_lines(),
            *self._expected_record_lines(),
            'install metadata: absent (looked at %s, %s)' % candidates,
            uninstall_report.CLOSING_LINE,
        ])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_present_directory_is_reported_present(self):
        self._use_package(self.source_package)
        plan = setup_data_dirs.plan_data_directories(home=str(self.home), environ=self.env)
        config_dir = plan.entries[0].path
        # Owner-only at every level, whatever the umask.
        current = self.home
        for part in config_dir.relative_to(self.home).parts:
            current = current / part
            current.mkdir()
            current.chmod(0o700)
        code, out, _err = self._run()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[2:6], self._expected_directory_lines(present_paths=(config_dir,)))
        self.assertIn('directory config: %s (present)' % config_dir, lines)

    def test_per_user_files_in_every_state_between_directories_and_metadata(self):
        self._use_package(self.source_package)
        config_dir = self._config_dir()
        current = self.home
        for part in config_dir.relative_to(self.home).parts:
            current = current / part
            current.mkdir()
            current.chmod(0o700)
        marker = 'synthetic-content-marker'
        li = lifecycle_inventory
        (config_dir / li.CONFIG_FILE).write_text('label: %s\n' % marker)
        (config_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 2, 'label': marker}))
        (config_dir / li.ROUTES_FILE).write_text('{not valid json ' + marker)
        outside = self.base / 'outside.json'
        outside.write_text(json.dumps({'schema_version': 7, 'label': marker}))
        (config_dir / li.SINGLE_AI_MODE_FILE).symlink_to(outside)
        code, out, err = self._run()
        self.assertEqual((code, err), (0, ''))
        lines = out.splitlines()
        self.assertEqual(lines[2:6], self._expected_directory_lines(
            present_paths=(config_dir,)))
        expected_file_lines = self._expected_file_lines({
            li.CONFIG_FILE: 'unversioned',
            li.POLICY_FILE: 'versioned, schema version 2',
            li.ROUTES_FILE: 'unreadable',
            li.SINGLE_AI_MODE_FILE: 'refused',
        })
        file_end = 6 + len(expected_file_lines)
        records_end = file_end + 3
        self.assertEqual(lines[6:file_end], expected_file_lines)
        self.assertEqual(lines[file_end:records_end], self._expected_record_lines())
        self.assertTrue(lines[records_end].startswith('install metadata: '))
        self.assertEqual(lines[records_end + 1:], [uninstall_report.CLOSING_LINE])
        # No file content and no value other than the integer version is printed.
        self.assertNotIn(marker, out)
        self.assertNotIn('schema version 7', out)

    def test_records_lines_absent_and_present_without_entry_names_or_content(self):
        self._use_package(self.source_package)
        paths = self._records_paths()
        code, out, err = self._run()
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith('records ')],
            self._expected_record_lines())

        content_marker = 'synthetic-record-content-marker'
        project_key = 'synthetic-project-key-marker'
        for name, path in paths.items():
            path.mkdir(parents=True, mode=0o700)
            if name == 'projects':
                (path / project_key).mkdir()
                (path / project_key / 'trust.json').write_text(content_marker)
                (path / 'other-entry').write_text(content_marker)
            elif name == 'consents':
                (path / (project_key + '.json')).write_text(content_marker)
            else:
                (path / project_key).mkdir()
        code, out, err = self._run()
        self.assertEqual((code, err), (0, ''))
        states = {
            'projects': 'present, 2 entries',
            'consents': 'present, 1 entry',
            'acceptances': 'present, 1 entry',
        }
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith('records ')],
            self._expected_record_lines(states))
        for secret in (content_marker, project_key, 'other-entry'):
            self.assertNotIn(secret, out)

    def test_records_link_and_file_are_refused_without_following(self):
        self._use_package(self.source_package)
        paths = self._records_paths()
        paths['consents'].parent.mkdir(parents=True)
        outside = self.base / 'outside-records'
        outside.mkdir()
        content_marker = 'synthetic-outside-content-marker'
        (outside / 'outside-entry').write_text(content_marker)
        paths['projects'].symlink_to(outside, target_is_directory=True)
        paths['consents'].write_text(content_marker)
        code, out, err = self._run()
        self.assertEqual((code, err), (0, ''))
        states = {'projects': 'refused', 'consents': 'refused'}
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith('records ')],
            self._expected_record_lines(states))
        for secret in (content_marker, str(outside), 'outside-entry'):
            self.assertNotIn(secret, out)

    def test_inventory_failure_prints_one_fixed_code(self):
        self._use_package(self.source_package)
        for label, env_update, inventory_patch in (
                ('relative XDG_CONFIG_HOME', {XDG_CONFIG_HOME_ENV: 'relative/cfg'}, None),
                ('inventory raises', {}, patch.object(
                    lifecycle_inventory, 'inventory_per_user_files',
                    side_effect=UserConfigDirError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)))):
            with self.subTest(case=label):
                self.env = {'HOME': str(self.home), **env_update}
                with inventory_patch or contextlib.nullcontext():
                    code, out, err = self._run()
                self.assertEqual((code, out), (1, ''))
                self.assertEqual(err, 'llmtool: LLMTOOL_UNINSTALL_REPORT_FAILED\n')

    def test_installed_tree_fresh_and_refusal(self):
        self._use_package(self.packed_package)
        for label, metadata, state in (
                ('fresh', {}, 'installed artifact (verified)'),
                ('other version', {'package_version': '9.9.9'},
                 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH')):
            with self.subTest(case=label):
                path = self._write_metadata(**metadata)
                with patch.object(source_freshness, '_artifact_status',
                                  wraps=source_freshness._artifact_status) as gate:
                    code, out, err = self._run()
                gate.assert_called_once_with()
                self.assertEqual((code, err), (0, ''))
                lines = out.splitlines()
                self.assertEqual(lines[1], 'install state: ' + state)
                self.assertEqual(lines[-2], 'install metadata: present at %s' % path)
                self.assertEqual(lines[-1], uninstall_report.CLOSING_LINE)
                # Metadata and package contents are never printed.
                for value in (_NAME, self.digest, '9.9.9'):
                    self.assertNotIn(value, out)

    def test_install_state_is_the_decision_require_fresh_source_uses(self):
        self._use_package(self.packed_package)
        self._write_metadata()
        self.assertEqual(source_freshness.install_state(), 'FRESH')
        self.assertEqual(source_freshness.require_fresh_source(), 'FRESH')
        self._write_metadata(package_version='9.9.9')
        self.assertEqual(source_freshness.install_state(),
                         'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH')

    def test_unexpected_failure_prints_one_fixed_code(self):
        self._use_package(self.source_package)
        with patch.object(setup_data_dirs, 'plan_data_directories',
                          side_effect=RuntimeError('DETAIL_MARKER')):
            code, out, err = self._run()
        self.assertEqual((code, out), (1, ''))
        self.assertEqual(err, 'llmtool: LLMTOOL_UNINSTALL_REPORT_FAILED\n')

    def test_cli_dispatches_without_fresh_source(self):
        self._use_package(self.source_package)
        stdout = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(source_freshness, 'require_fresh_source',
                             side_effect=AssertionError('no fresh source needed')), \
                contextlib.redirect_stdout(stdout):
            code = cli.main(['uninstall-report'])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().splitlines()[-1], uninstall_report.CLOSING_LINE)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
