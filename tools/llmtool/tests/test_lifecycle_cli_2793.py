"""Tests for llmtool.lifecycle_cli (Issue #2793)."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import lifecycle_backup as lb
from llmtool import lifecycle_cli as lc
from llmtool import lifecycle_inventory as li
from llmtool import lifecycle_restore as lr
from llmtool.user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
)


class LifecycleCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='llmtool-lccli-test-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / 'home'
        self.home.mkdir()
        self.cfg_dir = self.home / '.config' / 'llmtool'
        environment = mock.patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(XDG_CONFIG_HOME_ENV, None)

    def _new_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog='llmtool')
        subparsers = parser.add_subparsers(dest='command', required=True)
        lc.add_lifecycle_parser(subparsers)
        return parser

    def _write_cfg_file(self, name: str, data: bytes | str) -> Path:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        target = self.cfg_dir / name
        if isinstance(data, bytes):
            target.write_bytes(data)
        else:
            target.write_text(data, encoding='utf-8')
        return target

    def _run(self, args, environ=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = lc.run_lifecycle(
                args,
                home=str(self.home),
                environ={} if environ is None else environ,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_parser_registers_four_actions_and_requires_explicit_folder(self):
        parser = self._new_parser()

        inv_args = parser.parse_args(['lifecycle', 'inventory'])
        self.assertEqual((inv_args.command, inv_args.action), ('lifecycle', 'inventory'))

        bak_args = parser.parse_args(['lifecycle', 'backup'])
        self.assertEqual((bak_args.command, bak_args.action), ('lifecycle', 'backup'))

        chk_args = parser.parse_args(['lifecycle', 'check', '/tmp/example-set'])
        self.assertEqual(
            (chk_args.command, chk_args.action, chk_args.backup_dir),
            ('lifecycle', 'check', '/tmp/example-set'),
        )

        rst_args = parser.parse_args(['lifecycle', 'restore', '/tmp/example-set'])
        self.assertEqual(
            (rst_args.command, rst_args.action, rst_args.backup_dir),
            ('lifecycle', 'restore', '/tmp/example-set'),
        )

        for incomplete in (
            ['lifecycle'],
            ['lifecycle', 'check'],
            ['lifecycle', 'restore'],
        ):
            with self.subTest(argv=incomplete):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        parser.parse_args(incomplete)
                self.assertNotEqual(caught.exception.code, 0)

    def test_inventory_prints_name_path_state_and_version_without_content(self):
        self._write_cfg_file(li.CONFIG_FILE, 'active_provider: default\n')
        self._write_cfg_file(
            li.POLICY_FILE,
            json.dumps({'schema_version': 2, 'note': 'synthetic-policy-value'}),
        )

        parser = self._new_parser()
        args = parser.parse_args(['lifecycle', 'inventory'])
        code, stdout, stderr = self._run(args)

        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        lines = stdout.splitlines()
        self.assertEqual(len(lines), len(li.PER_USER_FILES) + 1)
        self.assertEqual(lines[-1], 'config_dir_agreement: AGREE')

        by_name = {
            line.split(':', 1)[0]: line
            for line in lines
        }
        self.assertIn(str(self.cfg_dir / li.CONFIG_FILE), by_name[li.CONFIG_FILE])
        self.assertIn(li.STATE_UNVERSIONED, by_name[li.CONFIG_FILE])
        self.assertNotIn('schema_version=', by_name[li.CONFIG_FILE])

        self.assertIn(str(self.cfg_dir / li.POLICY_FILE), by_name[li.POLICY_FILE])
        self.assertIn(li.STATE_VERSIONED, by_name[li.POLICY_FILE])
        self.assertIn('2', by_name[li.POLICY_FILE])

        self.assertIn(li.STATE_ABSENT, by_name[li.ROUTES_FILE])
        self.assertNotIn('synthetic-policy-value', stdout)
        self.assertNotIn('active_provider', stdout)

    def test_inventory_reports_differ_with_both_directories_printable(self):
        alt_config_dir = self.tmp / 'alt\x07config'
        parser = self._new_parser()
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'inventory']),
            environ={XDG_CONFIG_HOME_ENV: str(alt_config_dir)},
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        lines = stdout.splitlines()
        self.assertEqual(len(lines), len(li.PER_USER_FILES) + 1)
        agreement = lines[-1]
        self.assertIn('DIFFER', agreement)
        self.assertIn(str(self.cfg_dir), agreement)
        self.assertIn(str(alt_config_dir).replace('\x07', '?'), agreement)
        self.assertNotIn('\x07', agreement)
        self.assertFalse(alt_config_dir.exists())

    def test_inventory_reports_xdg_invalid_from_agreement(self):
        parser = self._new_parser()
        with mock.patch.object(li, 'inventory_per_user_files', return_value=()):
            code, stdout, stderr = self._run(
                parser.parse_args(['lifecycle', 'inventory']),
                environ={XDG_CONFIG_HOME_ENV: 'relative/path'},
            )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        self.assertEqual(stdout, 'config_dir_agreement: XDG_INVALID\n')

    def test_backup_check_and_restore_round_trip(self):
        orig_cfg = b'active_provider: default\n'
        orig_policy = json.dumps(
            {'schema_version': 1, 'label': 'synthetic-original'}
        ).encode('utf-8')
        self._write_cfg_file(li.CONFIG_FILE, orig_cfg)
        self._write_cfg_file(li.POLICY_FILE, orig_policy)

        parser = self._new_parser()

        # backup
        code, stdout, stderr = self._run(parser.parse_args(['lifecycle', 'backup']))
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        backup_path = stdout.strip()
        self.assertEqual(Path(backup_path).parent, self.cfg_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual(lb.check_backup_set(backup_path), lb.CHECK_OK)

        # check (OK -> 0)
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'check', backup_path])
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        self.assertEqual(stdout, lb.CHECK_OK + '\n')

        # check (non-OK -> 1)
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'check', str(self.tmp / 'missing-set')])
        )
        self.assertEqual(code, 1)
        self.assertEqual(stderr, '')
        self.assertEqual(stdout, lb.CHECK_BACKUP_DIR_INVALID + '\n')

        # Mutate live files, then restore
        new_policy = json.dumps(
            {'schema_version': 2, 'label': 'synthetic-updated'}
        ).encode('utf-8')
        self._write_cfg_file(li.POLICY_FILE, new_policy)

        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'restore', backup_path])
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        pre_restore_path = stdout.strip()
        self.assertNotEqual(pre_restore_path, backup_path)
        self.assertEqual(Path(pre_restore_path).parent, self.cfg_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual(lb.check_backup_set(pre_restore_path), lb.CHECK_OK)
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), orig_policy)
        self.assertEqual(
            (Path(pre_restore_path) / li.POLICY_FILE).read_bytes(),
            new_policy,
        )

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

    def test_restore_prints_projects_list_kept_line_only_when_kept(self):
        self.home.chmod(0o700)
        digest_old = hashlib.sha256(
            b'synthetic-cli-project-old'
        ).hexdigest()
        digest_new = hashlib.sha256(
            b'synthetic-cli-project-new'
        ).hexdigest()
        old_registry = self._registry_bytes({'proj-old': digest_old})
        new_registry = self._registry_bytes({'proj-new': digest_new})
        old_policy = json.dumps({'schema_version': 1}).encode('utf-8')
        new_policy = json.dumps({'schema_version': 2}).encode('utf-8')
        self._write_cfg_file(li.REGISTRY_FILE, old_registry).chmod(0o600)
        self._write_cfg_file(li.POLICY_FILE, old_policy)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)
        parser = self._new_parser()

        code, stdout, stderr = self._run(parser.parse_args(['lifecycle', 'backup']))
        self.assertEqual((code, stderr), (0, ''))
        backup_path = stdout.strip()

        self._write_cfg_file(li.REGISTRY_FILE, new_registry).chmod(0o600)
        self._write_cfg_file(li.POLICY_FILE, new_policy)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'restore', backup_path])
        )
        self.assertEqual((code, stderr), (0, ''))
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(Path(lines[0]).parent, self.cfg_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual(lines[1], lc.PROJECTS_LIST_KEPT_LINE)
        self.assertIn('kept', lines[1])
        self.assertNotIn('proj-new', stdout)
        self.assertNotIn(digest_new, stdout)
        self.assertEqual(
            (self.cfg_dir / li.REGISTRY_FILE).read_bytes(), new_registry
        )
        self.assertEqual((self.cfg_dir / li.POLICY_FILE).read_bytes(), old_policy)

        # An empty present list is replaced from the set, with no kept line.
        self._write_cfg_file(
            li.REGISTRY_FILE, self._registry_bytes({})
        ).chmod(0o600)
        self.cfg_dir.parent.chmod(0o700)
        self.cfg_dir.chmod(0o700)
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'restore', backup_path])
        )
        self.assertEqual((code, stderr), (0, ''))
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(Path(lines[0]).parent, self.cfg_dir / lb.BACKUPS_DIR_NAME)
        self.assertEqual(
            (self.cfg_dir / li.REGISTRY_FILE).read_bytes(), old_registry
        )

        # Identical bytes in the set and present file are not reported as kept.
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'restore', backup_path])
        )
        self.assertEqual((code, stderr), (0, ''))
        self.assertEqual(len(stdout.splitlines()), 1)

    def test_printable_filter_replaces_non_printable_characters(self):
        parser = self._new_parser()
        with mock.patch.object(
            lb,
            'create_backup_set',
            return_value='/tmp/backup-\x07\x1b-dir',
        ):
            code, stdout, stderr = self._run(parser.parse_args(['lifecycle', 'backup']))
        self.assertEqual(code, 0)
        self.assertEqual(stderr, '')
        self.assertEqual(stdout, '/tmp/backup-??-dir\n')

    def test_lifecycle_module_errors_print_fixed_code_and_exit_1(self):
        parser = self._new_parser()

        # UserConfigDirError from relative XDG_CONFIG_HOME
        for argv in (
            ['lifecycle', 'inventory'],
            ['lifecycle', 'backup'],
            ['lifecycle', 'restore', str(self.tmp / 'any-set')],
        ):
            with self.subTest(argv=argv):
                code, stdout, stderr = self._run(
                    parser.parse_args(argv),
                    environ={XDG_CONFIG_HOME_ENV: 'relative/path'},
                )
                self.assertEqual(code, 1)
                self.assertEqual(stdout, '')
                self.assertEqual(
                    stderr,
                    'llmtool: ' + CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE + '\n',
                )

        # LifecycleBackupError
        self._write_cfg_file(li.PLACES_FILE, '{not-valid-json-synthetic-marker')
        code, stdout, stderr = self._run(parser.parse_args(['lifecycle', 'backup']))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, '')
        self.assertEqual(stderr, 'llmtool: ' + lb.CODE_BACKUP_SOURCE_INVALID + '\n')
        self.assertNotIn('synthetic-marker', stderr)

        # LifecycleRestoreError (folder outside lifecycle-backups)
        outside = self.tmp / 'outside-backup'
        outside.mkdir()
        code, stdout, stderr = self._run(
            parser.parse_args(['lifecycle', 'restore', str(outside)])
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, '')
        self.assertEqual(stderr, 'llmtool: ' + lr.CODE_RESTORE_SOURCE_INVALID + '\n')

    def test_unexpected_error_prints_lifecycle_failed_and_exits_1(self):
        parser = self._new_parser()
        with mock.patch.object(
            lb,
            'create_backup_set',
            side_effect=RuntimeError('unexpected-synthetic-detail'),
        ):
            code, stdout, stderr = self._run(parser.parse_args(['lifecycle', 'backup']))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, '')
        self.assertEqual(stderr, 'llmtool: ' + lc.LIFECYCLE_FAILED + '\n')
        self.assertNotIn('unexpected-synthetic-detail', stderr)

        for bad_args in (None, SimpleNamespace(action='restore')):
            with self.subTest(bad_args=bad_args):
                code, stdout, stderr = self._run(bad_args)
                self.assertEqual(code, 1)
                self.assertEqual(stdout, '')
                self.assertEqual(stderr, 'llmtool: ' + lc.LIFECYCLE_FAILED + '\n')


if __name__ == '__main__':
    unittest.main()
