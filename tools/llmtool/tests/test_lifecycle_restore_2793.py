"""Tests for llmtool.lifecycle_restore (Issue #2793)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from llmtool import lifecycle_backup as lb
from llmtool import lifecycle_inventory as li
from llmtool import lifecycle_restore as lr
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
)


class LifecycleRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lcrst-test-'))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / 'home'
        self.home.mkdir()
        self.cfg_dir = self.home / '.config' / 'llmtool'

    def _write_cfg_file(self, name: str, data: bytes | str, mode: int = 0o644) -> Path:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        target = self.cfg_dir / name
        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data, encoding='utf-8')
        target.chmod(mode)
        return target

    def test_round_trip_restores_bytes_and_mode_0600_and_preserves_unlisted_and_sets(self):
        orig_cfg = b'active_provider: default\n'
        orig_policy = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-original-policy'}
        ).encode('utf-8')
        orig_routes = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-original-routes'}
        ).encode('utf-8')

        self._write_cfg_file(li.CONFIG_FILE, orig_cfg, mode=0o644)
        self._write_cfg_file(li.POLICY_FILE, orig_policy, mode=0o644)
        self._write_cfg_file(li.ROUTES_FILE, orig_routes, mode=0o644)

        orig_backup = lb.create_backup_set({}, str(self.home))

        # Mutate files, remove routes.json, and add an unlisted per-user file.
        new_cfg = b'active_provider: updated\n'
        new_policy = json.dumps(
            {'schema_version': 2, 'label': 'synthetic-updated-policy'}
        ).encode('utf-8')
        new_places = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-unlisted-places'}
        ).encode('utf-8')

        self._write_cfg_file(li.CONFIG_FILE, new_cfg, mode=0o644)
        self._write_cfg_file(li.POLICY_FILE, new_policy, mode=0o644)
        (self.cfg_dir / li.ROUTES_FILE).unlink()
        self._write_cfg_file(li.PLACES_FILE, new_places, mode=0o644)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            pre_restore = lr.restore_backup_set({}, str(self.home), orig_backup)

        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')

        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        pre_restore_path = Path(pre_restore)
        self.assertNotEqual(pre_restore, orig_backup)
        self.assertEqual(pre_restore_path.parent, backups_root)
        self.assertTrue(pre_restore_path.is_dir())
        self.assertEqual(lb.check_backup_set(pre_restore), lb.CHECK_OK)
        self.assertEqual((pre_restore_path / li.CONFIG_FILE).read_bytes(), new_cfg)
        self.assertEqual((pre_restore_path / li.POLICY_FILE).read_bytes(), new_policy)
        self.assertEqual((pre_restore_path / li.PLACES_FILE).read_bytes(), new_places)

        # Restored files have exact backed-up bytes and mode 0600.
        for name, expected_bytes in (
            (li.CONFIG_FILE, orig_cfg),
            (li.POLICY_FILE, orig_policy),
            (li.ROUTES_FILE, orig_routes),
        ):
            target = self.cfg_dir / name
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_bytes(), expected_bytes)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

        # Unlisted per-user file and original backup set are preserved.
        self.assertEqual((self.cfg_dir / li.PLACES_FILE).read_bytes(), new_places)
        self.assertEqual(lb.check_backup_set(orig_backup), lb.CHECK_OK)

        # Restoring the pre-restore backup undoes the restore.
        undo_backup = lr.restore_backup_set({}, str(self.home), pre_restore)
        self.assertTrue(Path(undo_backup).is_dir())
        self.assertEqual((self.cfg_dir / li.CONFIG_FILE).read_bytes(), new_cfg)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), new_policy)

    def test_refuses_folder_outside_lifecycle_backups_and_writes_nothing(self):
        orig_policy = json.dumps({'schema_version': 1, 'v': 'orig'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, orig_policy)
        orig_backup = Path(lb.create_backup_set({}, str(self.home)))

        current_policy = json.dumps({'schema_version': 1, 'v': 'current'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, current_policy)

        outside_backup = self.tmp / 'outside-backup'
        shutil.copytree(orig_backup, outside_backup)
        self.assertEqual(lb.check_backup_set(outside_backup), lb.CHECK_OK)

        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        nested_backup = backups_root / 'nested' / 'set'
        nested_backup.parent.mkdir(parents=True)
        shutil.copytree(orig_backup, nested_backup)

        before_sets = sorted(p.name for p in backups_root.iterdir())
        for bad_dir in (outside_backup, backups_root, nested_backup):
            with self.subTest(bad_dir=bad_dir):
                with self.assertRaises(lr.LifecycleRestoreError) as caught:
                    lr.restore_backup_set({}, str(self.home), bad_dir)
                self.assertEqual(caught.exception.code, lr.CODE_RESTORE_SOURCE_INVALID)

        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), current_policy)
        self.assertEqual(sorted(p.name for p in backups_root.iterdir()), before_sets)

    def test_refuses_altered_backup_set_and_writes_nothing(self):
        orig_policy = json.dumps({'schema_version': 1, 'v': 'orig'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, orig_policy)
        orig_backup = Path(lb.create_backup_set({}, str(self.home)))

        current_policy = json.dumps({'schema_version': 1, 'v': 'current'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, current_policy)

        copied_policy = orig_backup / li.POLICY_FILE
        copied_policy.chmod(0o600)
        copied_policy.write_bytes(b' ' + orig_policy[1:])

        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        before_sets = sorted(p.name for p in backups_root.iterdir())

        with self.assertRaises(lr.LifecycleRestoreError) as caught:
            lr.restore_backup_set({}, str(self.home), orig_backup)
        self.assertEqual(caught.exception.code, lr.CODE_RESTORE_SOURCE_INVALID)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), current_policy)
        self.assertEqual(sorted(p.name for p in backups_root.iterdir()), before_sets)

    def test_refuses_manifest_with_foreign_file_name_and_writes_nothing(self):
        orig_policy = json.dumps({'schema_version': 1, 'v': 'orig'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, orig_policy)
        orig_backup = Path(lb.create_backup_set({}, str(self.home)))

        current_policy = json.dumps({'schema_version': 1, 'v': 'current'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, current_policy)

        foreign_bytes = b'foreign-content\n'
        (orig_backup / 'foreign.txt').write_bytes(foreign_bytes)
        manifest_path = orig_backup / lb.MANIFEST_FILE
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['files'].append({
            'name': 'foreign.txt',
            'state': li.STATE_UNVERSIONED,
            'schema_version': None,
            'size': len(foreign_bytes),
            'sha256': hashlib.sha256(foreign_bytes).hexdigest(),
        })
        manifest_path.chmod(0o600)
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')

        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        before_sets = sorted(p.name for p in backups_root.iterdir())

        with self.assertRaises(lr.LifecycleRestoreError) as caught:
            lr.restore_backup_set({}, str(self.home), orig_backup)
        self.assertEqual(caught.exception.code, lr.CODE_RESTORE_SOURCE_INVALID)
        self.assertFalse((self.cfg_dir / 'foreign.txt').exists())
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), current_policy)
        self.assertEqual(sorted(p.name for p in backups_root.iterdir()), before_sets)

    def test_failed_pre_restore_backup_changes_nothing_and_keeps_error_code(self):
        orig_policy = json.dumps({'schema_version': 1, 'v': 'orig'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, orig_policy)
        orig_backup = Path(lb.create_backup_set({}, str(self.home)))

        current_policy = json.dumps({'schema_version': 1, 'v': 'current'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, current_policy)
        # An unreadable per-user file causes create_backup_set to fail.
        self._write_cfg_file(li.PLACES_FILE, '{not-valid-json')

        backups_root = self.cfg_dir / lb.BACKUPS_DIR_NAME
        before_sets = sorted(p.name for p in backups_root.iterdir())

        with self.assertRaises(lb.LifecycleBackupError) as caught:
            lr.restore_backup_set({}, str(self.home), orig_backup)
        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), current_policy)
        self.assertEqual(sorted(p.name for p in backups_root.iterdir()), before_sets)

    def test_uses_xdg_config_home_and_rejects_relative_xdg(self):
        xdg_dir = self.tmp / 'xdg-cfg'
        config_dir = xdg_dir / 'llmtool'
        config_dir.mkdir(parents=True)
        orig_policy = json.dumps({'schema_version': 1, 'v': 'xdg-orig'}).encode('utf-8')
        (config_dir / li.POLICY_FILE).write_bytes(orig_policy)
        env = {XDG_CONFIG_HOME_ENV: str(xdg_dir)}

        orig_backup = lb.create_backup_set(env, str(self.home))
        (config_dir / li.POLICY_FILE).write_bytes(b'{"schema_version": 2}')

        pre_restore = lr.restore_backup_set(env, str(self.home), orig_backup)
        self.assertEqual(Path(pre_restore).parent, config_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual((config_dir / li.POLICY_FILE).read_bytes(), orig_policy)
        self.assertEqual(stat.S_IMODE((config_dir / li.POLICY_FILE).stat().st_mode), 0o600)

        with self.assertRaises(UserConfigDirError) as caught:
            lr.restore_backup_set({XDG_CONFIG_HOME_ENV: 'relative/path'}, str(self.home), orig_backup)
        self.assertEqual(caught.exception.code, CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)

    def test_mocked_pre_restore_backup_failure_preserves_code(self):
        orig_policy = json.dumps({'schema_version': 1, 'v': 'orig'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, orig_policy)
        orig_backup = lb.create_backup_set({}, str(self.home))

        current_policy = json.dumps({'schema_version': 1, 'v': 'current'}).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, current_policy)

        with mock.patch.object(
            lb,
            'create_backup_set',
            side_effect=lb.LifecycleBackupError(lb.CODE_BACKUP_SOURCE_INVALID),
        ):
            with self.assertRaises(lb.LifecycleBackupError) as caught:
                lr.restore_backup_set({}, str(self.home), orig_backup)
        self.assertEqual(caught.exception.code, lb.CODE_BACKUP_SOURCE_INVALID)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), current_policy)


if __name__ == '__main__':
    unittest.main()
