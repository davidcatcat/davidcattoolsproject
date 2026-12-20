"""Tests for planning and applying standard per-user data directories (issue #3094)."""

import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import (
    config_override,
    diagnostics_settings,
    doctor,
    project_paths,
    setup_data_dirs,
    setup_plan,
    task_store,
)

READY = doctor.Readiness((), False, 'ready')


class SetupDataDirsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir(mode=0o755)
        self.env = {'PATH': str(self.base / 'bin')}

    def test_clean_home_plans_all_standard_directories_to_create_and_writes_nothing(self):
        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        self.assertTrue(plan.appliable)
        self.assertIsNone(plan.refusal)
        self.assertEqual(list(self.home.iterdir()), [])
        by_name = {entry.name: entry for entry in plan.entries}
        self.assertEqual(
            set(by_name),
            {'config', 'project_registry', 'task_store', 'diagnostics'},
        )
        for entry in plan.entries:
            self.assertEqual(entry.status, setup_data_dirs.CREATE)
            self.assertEqual(entry.mode, 0o700)
            self.assertIsNone(entry.refusal)
        self.assertEqual(
            by_name['config'].path,
            config_override._resolve_user_config_dir(self.env, str(self.home)),
        )
        self.assertEqual(
            by_name['project_registry'].path,
            Path(project_paths.registry_paths(str(self.home), 'default')[1].parent),
        )
        self.assertEqual(
            by_name['diagnostics'].path,
            diagnostics_settings.resolve_diagnostics_home(
                environ=self.env, home=str(self.home)),
        )
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            expected_tasks = Path(task_store.default_root())
        self.assertEqual(by_name['task_store'].path, expected_tasks)

    def test_synthetic_env_overrides_resolve_through_main_functions(self):
        xdg_config = self.base / 'custom-xdg-config'
        llmtool_home = self.base / 'custom-diag-home'
        env = dict(
            self.env,
            XDG_CONFIG_HOME=str(xdg_config),
            LLMTOOL_HOME=str(llmtool_home),
        )
        plan = setup_data_dirs.plan_data_directories(home=self.home, environ=env)
        self.assertTrue(plan.appliable)
        by_name = {entry.name: entry for entry in plan.entries}
        self.assertEqual(by_name['config'].path, xdg_config / 'llmtool')
        self.assertEqual(
            by_name['project_registry'].path,
            self.home / '.config' / 'llmtool',
        )
        self.assertEqual(by_name['diagnostics'].path, llmtool_home)

    def test_present_usable_directories_and_contents_are_never_changed(self):
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True, mode=0o755)
        config_dir.chmod(0o755)
        keep_file = config_dir / 'keep.txt'
        keep_file.write_text('existing-data', encoding='utf-8')
        keep_file.chmod(0o644)

        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        self.assertTrue(plan.appliable)
        by_name = {entry.name: entry for entry in plan.entries}
        self.assertEqual(by_name['config'].status, setup_data_dirs.PRESENT)
        self.assertEqual(
            by_name['project_registry'].status, setup_data_dirs.PRESENT)
        self.assertEqual(by_name['task_store'].status, setup_data_dirs.CREATE)
        self.assertEqual(by_name['diagnostics'].status, setup_data_dirs.CREATE)

        applied = setup_data_dirs.apply_data_directories_plan(
            plan, plan.plan_digest, home=self.home, environ=self.env)
        self.assertTrue(applied.appliable)
        self.assertEqual(stat.S_IMODE(config_dir.lstat().st_mode), 0o755)
        self.assertEqual(keep_file.read_text(encoding='utf-8'), 'existing-data')
        self.assertEqual(stat.S_IMODE(keep_file.lstat().st_mode), 0o644)
        self.assertEqual(
            stat.S_IMODE(by_name['task_store'].path.lstat().st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE(by_name['diagnostics'].path.lstat().st_mode), 0o700)

    def test_refused_symlink_makes_plan_not_appliable(self):
        target = self.base / 'symlink-target'
        target.mkdir(mode=0o700)
        config_parent = self.home / '.config'
        config_parent.mkdir(mode=0o700)
        (config_parent / 'llmtool').symlink_to(target)

        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        self.assertFalse(plan.appliable)
        self.assertEqual(plan.refusal, setup_data_dirs.DATA_DIR_SYMLINK)
        by_name = {entry.name: entry for entry in plan.entries}
        self.assertEqual(by_name['config'].status, setup_data_dirs.REFUSED)
        self.assertEqual(
            by_name['config'].refusal, setup_data_dirs.DATA_DIR_SYMLINK)
        with patch.object(doctor, 'readiness', return_value=READY):
            full = setup_plan.build_setup_plan(
                home=self.home, environ=self.env)
        self.assertFalse(full.appliable)
        self.assertEqual(full.steps[0].state, setup_plan.REFUSED)
        self.assertEqual(
            full.steps[0].refusal, setup_data_dirs.DATA_DIR_SYMLINK)

    def test_refused_not_directory_makes_plan_not_appliable(self):
        config_parent = self.home / '.config'
        config_parent.mkdir(mode=0o700)
        (config_parent / 'llmtool').write_text('not-a-dir', encoding='utf-8')

        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        self.assertFalse(plan.appliable)
        self.assertEqual(plan.refusal, setup_data_dirs.DATA_DIR_NOT_DIRECTORY)

    def test_refused_not_owned_by_user_makes_plan_not_appliable(self):
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True, mode=0o700)
        real_lstat = os.lstat
        other_uid = os.getuid() + 1

        def fake_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if Path(path) == config_dir:
                return os.stat_result((
                    info.st_mode, info.st_ino, info.st_dev, info.st_nlink,
                    other_uid, info.st_gid, info.st_size,
                    info.st_atime, info.st_mtime, info.st_ctime,
                ))
            return info

        with patch('os.lstat', side_effect=fake_lstat):
            plan = setup_data_dirs.plan_data_directories(
                home=self.home, environ=self.env)
        self.assertFalse(plan.appliable)
        self.assertEqual(plan.refusal, setup_data_dirs.DATA_DIR_NOT_OWNED)

    def test_refused_group_or_world_writable_makes_plan_not_appliable(self):
        for bad_mode in (0o770, 0o752):
            with self.subTest(mode=oct(bad_mode)):
                home = self.base / ('writable-' + oct(bad_mode))
                home.mkdir(mode=0o755)
                config_dir = home / '.config' / 'llmtool'
                config_dir.mkdir(parents=True, mode=0o700)
                config_dir.chmod(bad_mode)

                plan = setup_data_dirs.plan_data_directories(
                    home=home, environ=self.env)
                self.assertFalse(plan.appliable)
                self.assertEqual(plan.refusal, setup_data_dirs.DATA_DIR_WRITABLE)

    def test_apply_refuses_wrong_digest_and_writes_nothing(self):
        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        with self.assertRaises(setup_data_dirs.DataDirsError) as raised:
            setup_data_dirs.apply_data_directories_plan(
                plan, 'a' * 64, home=self.home, environ=self.env)
        self.assertEqual(
            raised.exception.code, setup_data_dirs.DATA_DIR_DIGEST_MISMATCH)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_apply_refuses_when_directory_appears_after_plan(self):
        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        (self.home / '.config' / 'llmtool').mkdir(parents=True, mode=0o700)

        with self.assertRaises(setup_data_dirs.DataDirsError) as raised:
            setup_data_dirs.apply_data_directories_plan(
                plan, plan.plan_digest, home=self.home, environ=self.env)
        self.assertEqual(
            raised.exception.code, setup_data_dirs.DATA_DIR_CHANGED)
        self.assertFalse((self.home / '.local').exists())

    def test_apply_refuses_when_mkdir_races_and_creates_nothing_more(self):
        plan = setup_data_dirs.plan_data_directories(
            home=self.home, environ=self.env)
        real_mkdir = os.mkdir
        config_dir = self.home / '.config' / 'llmtool'

        def racing_mkdir(path, mode=0o777, *args, **kwargs):
            if Path(path) == config_dir:
                raise FileExistsError('concurrent create')
            return real_mkdir(path, mode, *args, **kwargs)

        with patch('os.mkdir', side_effect=racing_mkdir):
            with self.assertRaises(setup_data_dirs.DataDirsError) as raised:
                setup_data_dirs.apply_data_directories_plan(
                    plan, plan.plan_digest, home=self.home, environ=self.env)
        self.assertEqual(
            raised.exception.code, setup_data_dirs.DATA_DIR_CHANGED)
        self.assertFalse((self.home / '.local').exists())


if __name__ == '__main__':
    unittest.main()
