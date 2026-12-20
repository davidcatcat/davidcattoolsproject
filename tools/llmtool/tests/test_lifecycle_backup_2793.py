"""Tests for llmtool.lifecycle_backup (Issue #2793)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import lifecycle_backup as lb
from llmtool import lifecycle_inventory as li
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
)


class LifecycleBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lcbak-test-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / 'home'
        self.home.mkdir()
        self.cfg_dir = self.home / '.config' / 'llmtool'

    def _write_cfg_file(self, name: str, data: bytes | str) -> Path:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        target = self.cfg_dir / name
        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data, encoding='utf-8')
        return target

    def test_create_backup_set_copies_present_files_and_sets_modes(self):
        cfg_bytes = b'active_provider: default\n'
        policy_bytes = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-policy-value'}
        ).encode('utf-8')
        routes_bytes = json.dumps(
            {'schema_version': 2, 'label': 'synthetic-routes-value'}
        ).encode('utf-8')

        self._write_cfg_file(li.CONFIG_FILE, cfg_bytes)
        self._write_cfg_file(li.POLICY_FILE, policy_bytes)
        self._write_cfg_file(li.ROUTES_FILE, routes_bytes)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            backup_path_str = lb.create_backup_set({}, str(self.home))

        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')

        backup_path = Path(backup_path_str)
        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        self.assertEqual(backup_path.parent, backups_root)
        self.assertTrue(backup_path.is_dir())

        self.assertEqual(stat.S_IMODE(backups_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode), 0o700)

        manifest_path = backup_path / lb.MANIFEST_FILE
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)

        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(manifest['schema_version'], 1)
        expected = [
            (li.CONFIG_FILE, li.STATE_UNVERSIONED, None, cfg_bytes),
            (li.POLICY_FILE, li.STATE_VERSIONED, 1, policy_bytes),
            (li.ROUTES_FILE, li.STATE_VERSIONED, 2, routes_bytes),
        ]
        self.assertEqual(len(manifest['files']), len(expected))
        for entry, (name, state, version, raw) in zip(manifest['files'], expected):
            self.assertEqual(entry['name'], name)
            self.assertEqual(entry['state'], state)
            self.assertEqual(entry['schema_version'], version)
            self.assertEqual(entry['size'], len(raw))
            self.assertEqual(entry['sha256'], hashlib.sha256(raw).hexdigest())

            copied = backup_path / name
            self.assertTrue(copied.is_file())
            self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o600)
            self.assertEqual(copied.read_bytes(), raw)

        # Absent per-user files are not created or copied.
        self.assertFalse((backup_path / li.PLACES_FILE).exists())
        # Original per-user files are untouched.
        self.assertEqual((self.cfg_dir / li.CONFIG_FILE).read_bytes(), cfg_bytes)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), policy_bytes)
        self.assertEqual((self.cfg_dir / li.ROUTES_FILE).read_bytes(), routes_bytes)

        self.assertEqual(lb.check_backup_set(backup_path_str), lb.CHECK_OK)

    def test_create_backup_set_preserves_earlier_sets_and_uses_xdg_dir(self):
        xdg_dir = self.tmp / 'xdg-cfg'
        config_dir = xdg_dir / 'llmtool'
        config_dir.mkdir(parents=True)
        (config_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 1}),
            encoding='utf-8',
        )
        env = {XDG_CONFIG_HOME_ENV: str(xdg_dir)}
        first = lb.create_backup_set(env, str(self.home))
        second = lb.create_backup_set(env, str(self.home))

        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).is_dir())
        self.assertTrue(Path(second).is_dir())
        self.assertEqual(Path(first).parent, config_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual(lb.check_backup_set(first), lb.CHECK_OK)
        self.assertEqual(lb.check_backup_set(second), lb.CHECK_OK)

        with self.assertRaises(UserConfigDirError) as caught:
            lb.create_backup_set({XDG_CONFIG_HOME_ENV: 'relative/path'}, str(self.home))
        self.assertEqual(caught.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_unreadable_or_symlink_source_writes_nothing_and_raises_fixed_code(self):
        self._write_cfg_file(li.CONFIG_FILE, 'active_provider: default\n')
        self._write_cfg_file(li.PLACES_FILE, '{not-valid-json-synthetic-secret')

        with self.assertRaises(lb.LifecycleBackupError) as caught:
            lb.create_backup_set({}, str(self.home))
        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        self.assertNotIn('synthetic-secret', str(caught.exception))
        self.assertFalse((self.cfg_dir / lb.BACKUPS_DIR_NAME).exists())

        # Fix places.json, add a symlink for registry.json -> refused.
        self._write_cfg_file(li.PLACES_FILE, json.dumps({'schema_version': 1}))
        outside = self.tmp / 'outside.json'
        outside.write_text(json.dumps({'schema_version': 1}), encoding='utf-8')
        (self.cfg_dir / li.REGISTRY_FILE).symlink_to(outside)

        with self.assertRaises(lb.LifecycleBackupError) as caught:
            lb.create_backup_set({}, str(self.home))
        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        self.assertFalse((self.cfg_dir / lb.BACKUPS_DIR_NAME).exists())

    def test_refused_config_dir_writes_nothing_and_raises_fixed_code(self):
        real_dir = self.tmp / 'real-dir'
        real_dir.mkdir()
        (real_dir / li.POLICY_FILE).write_text(
            json.dumps({'schema_version': 1}),
            encoding='utf-8',
        )
        self.cfg_dir.parent.mkdir(parents=True, exist_ok=True)
        self.cfg_dir.symlink_to(real_dir)

        with self.assertRaises(lb.LifecycleBackupError) as caught:
            lb.create_backup_set({}, str(self.home))
        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        self.assertFalse((real_dir / lb.BACKUPS_DIR_NAME).exists())

    def test_failed_mid_write_leaves_no_partial_backup_folder(self):
        self._write_cfg_file(li.POLICY_FILE, json.dumps({'schema_version': 1}))

        real_write = lb._write_file_0600

        def fail_on_manifest(path: str, data: bytes) -> None:
            if path.endswith(lb.MANIFEST_FILE):
                raise OSError('simulated write failure')
            real_write(path, data)

        with mock.patch.object(lb, '_write_file_0600', side_effect=fail_on_manifest):
            with self.assertRaises(lb.LifecycleBackupError) as caught:
                lb.create_backup_set({}, str(self.home))

        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        self.assertEqual(list(backups_root.iterdir()), [])

    def test_check_backup_set_detects_every_mismatch_kind(self):
        self._write_cfg_file(
            li.POLICY_FILE,
            json.dumps({'schema_version': 1, 'note': 'synthetic'}),
        )
        backup_path = Path(lb.create_backup_set({}, str(self.home)))
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)

        # Missing backup directory.
        self.assertEqual(
            lb.check_backup_set(self.tmp / 'does-not-exist'),
            lb.CHECK_BACKUP_DIR_INVALID,
        )

        # Extra file in backup folder.
        extra = backup_path / 'extra.txt'
        extra.write_text('extra', encoding='utf-8')
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_EXTRA_FILE)
        extra.unlink()
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)

        # Altered file with same length -> digest mismatch.
        copied_policy = backup_path / li.POLICY_FILE
        original_bytes = copied_policy.read_bytes()
        altered_same_len = b' ' + original_bytes[1:]
        copied_policy.chmod(0o600)
        copied_policy.write_bytes(altered_same_len)
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_FILE_DIGEST_MISMATCH)

        # Altered file with different length -> size mismatch.
        copied_policy.write_bytes(original_bytes + b' ')
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_FILE_SIZE_MISMATCH)

        # Replace copied file with symlink -> invalid file.
        copied_policy.unlink()
        outside = self.tmp / 'outside-copy.json'
        outside.write_bytes(original_bytes)
        copied_policy.symlink_to(outside)
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_FILE_INVALID)

        # Missing copied file -> file missing.
        copied_policy.unlink()
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_FILE_MISSING)
        copied_policy.write_bytes(original_bytes)
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)

        # Altered manifest -> manifest invalid.
        manifest_path = backup_path / lb.MANIFEST_FILE
        manifest_bytes = manifest_path.read_bytes()
        manifest_path.chmod(0o600)
        manifest_path.write_text('{bad json', encoding='utf-8')
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_MANIFEST_INVALID)

        # Missing manifest -> manifest missing.
        manifest_path.unlink()
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_MANIFEST_MISSING)
        manifest_path.write_bytes(manifest_bytes)
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)


if __name__ == '__main__':
    unittest.main()
