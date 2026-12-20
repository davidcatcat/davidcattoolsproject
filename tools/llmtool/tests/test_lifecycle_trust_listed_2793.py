"""Tests pinning legacy trust.json reporting in lifecycle inventory and uninstall-report (#2793)."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import llmtool
from llmtool import (
    lifecycle_backup as lb,
    lifecycle_inventory as li,
    lifecycle_restore as lr,
    project_paths,
    uninstall_report,
)
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
)


class LifecycleTrustListedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lctrust-test-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / 'home'
        self.home.mkdir(mode=0o700)
        self.cfg_dir = self.home / '.config' / 'llmtool'
        self.source_package = self.tmp / 'repo' / 'tools' / 'llmtool' / 'llmtool'
        self.source_package.mkdir(parents=True)
        (self.source_package / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')

    def _write_cfg_file(self, name: str, data: bytes | str) -> Path:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        target = self.cfg_dir / name
        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data, encoding='utf-8')
        return target

    def _run_report(self, environ=None) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        env = {'HOME': str(self.home)} if environ is None else environ
        with mock.patch.object(llmtool, '__file__', str(self.source_package / '__init__.py')), \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = uninstall_report.run_uninstall_report(
                home=str(self.home),
                environ=env,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_per_user_files_and_inventory_per_user_files_unchanged(self):
        self.assertNotIn(li.TRUST_FILE, li.PER_USER_FILES)
        self._write_cfg_file(
            li.TRUST_FILE,
            json.dumps({'schema_version': 1, 'label': 'synthetic-trust-label'}),
        )
        entries = li.inventory_per_user_files({}, str(self.home))
        self.assertEqual(tuple(entry.name for entry in entries), li.PER_USER_FILES)
        self.assertTrue(all(entry.state == li.STATE_ABSENT for entry in entries))

    def test_inventory_trust_file_states_and_no_content_returned(self):
        # Absent when config directory or trust.json does not exist.
        absent_status = li.inventory_trust_file({}, str(self.home))
        self.assertEqual(absent_status.name, li.TRUST_FILE)
        self.assertEqual(absent_status.path, str(self.cfg_dir / li.TRUST_FILE))
        self.assertEqual(absent_status.state, li.STATE_ABSENT)
        self.assertIsNone(absent_status.schema_version)

        # Versioned JSON returns schema_version only and no other value.
        marker = 'synthetic-trust-value'
        self._write_cfg_file(
            li.TRUST_FILE,
            json.dumps({'schema_version': 1, 'canonical_root': marker}),
        )
        versioned = li.inventory_trust_file({}, str(self.home))
        self.assertEqual(versioned.name, li.TRUST_FILE)
        self.assertEqual(versioned.state, li.STATE_VERSIONED)
        self.assertEqual(versioned.schema_version, 1)
        self.assertNotIn(marker, repr(versioned))

        # Unversioned JSON.
        self._write_cfg_file(li.TRUST_FILE, json.dumps({'canonical_root': marker}))
        unversioned = li.inventory_trust_file({}, str(self.home))
        self.assertEqual(unversioned.state, li.STATE_UNVERSIONED)
        self.assertIsNone(unversioned.schema_version)
        self.assertNotIn(marker, repr(unversioned))

        # Unreadable JSON.
        self._write_cfg_file(li.TRUST_FILE, '{not-valid-json ' + marker)
        unreadable = li.inventory_trust_file({}, str(self.home))
        self.assertEqual(unreadable.state, li.STATE_UNREADABLE)
        self.assertIsNone(unreadable.schema_version)
        self.assertNotIn(marker, repr(unreadable))

        # Symlink is refused.
        outside = self.tmp / 'outside-trust.json'
        outside.write_text(json.dumps({'schema_version': 4, 'note': marker}), encoding='utf-8')
        trust_path = self.cfg_dir / li.TRUST_FILE
        trust_path.unlink()
        trust_path.symlink_to(outside)
        refused = li.inventory_trust_file({}, str(self.home))
        self.assertEqual(refused.state, li.STATE_REFUSED)
        self.assertIsNone(refused.schema_version)
        self.assertNotIn(marker, repr(refused))

    def test_inventory_trust_file_respects_xdg_and_refuses_relative_xdg(self):
        xdg_dir = self.tmp / 'xdg-cfg'
        config_dir = xdg_dir / 'llmtool'
        config_dir.mkdir(parents=True)
        (config_dir / li.TRUST_FILE).write_text(
            json.dumps({'schema_version': 2, 'note': 'synthetic'}),
            encoding='utf-8',
        )
        status = li.inventory_trust_file(
            {XDG_CONFIG_HOME_ENV: str(xdg_dir)},
            str(self.home),
        )
        self.assertEqual(status.path, str(config_dir / li.TRUST_FILE))
        self.assertEqual(status.state, li.STATE_VERSIONED)
        self.assertEqual(status.schema_version, 2)

        with self.assertRaises(UserConfigDirError) as caught:
            li.inventory_trust_file(
                {XDG_CONFIG_HOME_ENV: 'relative/cfg'},
                str(self.home),
            )
        self.assertEqual(caught.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_uninstall_report_lists_trust_json_without_content_or_per_project_trust(self):
        marker = 'synthetic-trust-content-marker'
        self._write_cfg_file(
            li.TRUST_FILE,
            json.dumps({'schema_version': 1, 'canonical_root': marker}),
        )
        # Per-project trust file under projects/<key>/trust.json must not be listed.
        per_project_trust = Path(str(project_paths.registry_paths(str(self.home), 'proj-a')[3]))
        per_project_trust.parent.mkdir(parents=True, exist_ok=True)
        per_project_trust.write_text(
            json.dumps({'schema_version': 9, 'note': 'synthetic-project-trust'}),
            encoding='utf-8',
        )

        code, out, err = self._run_report()
        self.assertEqual((code, err), (0, ''))
        expected_line = 'file %s: %s (versioned, schema version 1)' % (
            li.TRUST_FILE,
            self.cfg_dir / li.TRUST_FILE,
        )
        self.assertIn(expected_line, out.splitlines())
        self.assertNotIn(marker, out)
        self.assertNotIn(str(per_project_trust), out)
        self.assertNotIn('synthetic-project-trust', out)
        self.assertNotIn('schema version 9', out)

    def test_backup_and_restore_keep_unchanged_file_set_without_trust_json(self):
        policy_bytes = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-policy'}
        ).encode('utf-8')
        trust_bytes = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-trust'}
        ).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, policy_bytes)
        self._write_cfg_file(li.TRUST_FILE, trust_bytes)

        backup_dir = Path(lb.create_backup_set({}, str(self.home)))
        self.assertEqual(lb.check_backup_set(backup_dir), lb.CHECK_OK)
        manifest = json.loads((backup_dir / lb.MANIFEST_FILE).read_text(encoding='utf-8'))
        self.assertEqual([item['name'] for item in manifest['files']], [li.POLICY_FILE])
        self.assertFalse((backup_dir / li.TRUST_FILE).exists())

        # Mutate both policy and trust.json, then restore: trust.json stays untouched.
        updated_trust = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-trust-updated'}
        ).encode('utf-8')
        self._write_cfg_file(
            li.POLICY_FILE,
            json.dumps({'schema_version': 2, 'label': 'synthetic-policy-updated'}),
        )
        self._write_cfg_file(li.TRUST_FILE, updated_trust)

        pre_restore_dir = Path(lr.restore_backup_set({}, str(self.home), backup_dir))
        self.assertEqual(lb.check_backup_set(pre_restore_dir), lb.CHECK_OK)
        self.assertFalse((pre_restore_dir / li.TRUST_FILE).exists())
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), policy_bytes)
        self.assertEqual((self.cfg_dir / li.TRUST_FILE).read_bytes(), updated_trust)


if __name__ == '__main__':
    unittest.main()
