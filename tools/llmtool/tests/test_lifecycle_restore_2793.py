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
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lcrst-test-')).resolve()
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

    def _registry_bytes(self, projects):
        return json.dumps(
            {
                'schema_version': 1,
                'projects': {
                    key: {'trust_sha256': digest}
                    for key, digest in projects.items()
                },
                'legacy_migration': None,
            }
        ).encode('utf-8')

    def test_restore_keeps_present_registry_with_projects_and_restores_other_files(self):
        self.home.chmod(0o700)
        digest_before = hashlib.sha256(
            b'synthetic-project-trust-before'
        ).hexdigest()
        digest_after = hashlib.sha256(
            b'synthetic-project-trust-after'
        ).hexdigest()
        old_registry = self._registry_bytes({'proj-before': digest_before})
        new_registry = self._registry_bytes({'proj-after': digest_after})
        old_policy = json.dumps({'schema_version': 1}).encode('utf-8')
        new_policy = json.dumps({'schema_version': 2}).encode('utf-8')
        self._write_cfg_file(li.REGISTRY_FILE, old_registry)
        self._write_cfg_file(li.POLICY_FILE, old_policy)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)
        backup = Path(lb.create_backup_set({}, str(self.home)))

        self._write_cfg_file(li.REGISTRY_FILE, new_registry)
        self._write_cfg_file(li.POLICY_FILE, new_policy)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            pre_restore = lr.restore_backup_set({}, str(self.home), backup)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(stderr.getvalue(), '')

        self.assertEqual(
            (self.cfg_dir / li.REGISTRY_FILE).read_bytes(), new_registry
        )
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), old_policy)
        self.assertEqual(
            stat.S_IMODE((self.cfg_dir / li.POLICY_FILE).stat().st_mode), 0o600
        )
        pre_restore_path = Path(pre_restore)
        self.assertEqual(lb.check_backup_set(pre_restore_path), lb.CHECK_OK)
        self.assertEqual(
            (pre_restore_path / li.REGISTRY_FILE).read_bytes(), new_registry
        )

    def test_restore_replaces_absent_empty_and_unreadable_present_registry(self):
        digest = hashlib.sha256(b'synthetic-project-trust').hexdigest()
        old_registry = self._registry_bytes({'proj-one': digest})
        for case_name, present_bytes in (
            ('absent', None),
            ('empty', self._registry_bytes({})),
            ('unreadable', b'{"schema_version": 1}'),
        ):
            with self.subTest(case=case_name):
                home = self.tmp / ('case-' + case_name)
                cfg_dir = home / '.config' / 'llmtool'
                cfg_dir.mkdir(parents=True)
                home.chmod(0o700)
                cfg_dir.parent.chmod(0o700)
                cfg_dir.chmod(0o700)
                registry_path = cfg_dir / li.REGISTRY_FILE
                registry_path.write_bytes(old_registry)
                registry_path.chmod(0o600)
                backup = lb.create_backup_set({}, str(home))
                if present_bytes is None:
                    registry_path.unlink()
                else:
                    registry_path.write_bytes(present_bytes)
                    registry_path.chmod(0o600)

                lr.restore_backup_set({}, str(home), backup)

                self.assertEqual(registry_path.read_bytes(), old_registry)
                self.assertEqual(
                    stat.S_IMODE(registry_path.stat().st_mode), 0o600
                )

    def test_restore_uses_main_behaviour_when_config_dir_is_not_home_default(self):
        self.home.chmod(0o700)
        xdg_dir = self.tmp / 'xdg-restore'
        xdg_config = xdg_dir / 'llmtool'
        xdg_config.mkdir(parents=True)
        xdg_dir.chmod(0o700)
        xdg_config.chmod(0o700)
        digest = hashlib.sha256(b'synthetic-project-trust').hexdigest()
        old_registry = self._registry_bytes({'proj-old': digest})
        new_registry = self._registry_bytes({'proj-new': digest})
        (xdg_config / li.REGISTRY_FILE).write_bytes(old_registry)
        env = {XDG_CONFIG_HOME_ENV: str(xdg_dir)}
        backup = lb.create_backup_set(env, str(self.home))
        (xdg_config / li.REGISTRY_FILE).write_bytes(new_registry)

        # A readable non-empty registry at the home default must not cause
        # the XDG registry to be kept.
        self._write_cfg_file(li.REGISTRY_FILE, old_registry)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)

        _, kept = lr.restore_backup_set_with_report(env, str(self.home), backup)

        self.assertFalse(kept)
        self.assertEqual(
            (xdg_config / li.REGISTRY_FILE).read_bytes(), old_registry
        )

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
