"""Standard-library tests for treeguard.backup_create (Issue #2787 B1)."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

TREEGUARD_ROOT = Path(__file__).resolve().parents[1]
if str(TREEGUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(TREEGUARD_ROOT))

from treeguard import backup_create  # noqa: E402
from treeguard import backup_scan  # noqa: E402


class BackupCreateTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)
        self.repo = self.tmp_path / 'source_repo'
        self.repo.mkdir()
        self.backup_dir = self.tmp_path / 'backup_out'
        self.restore_dir = self.tmp_path / 'restore_out'
        self.git_exe = backup_create.find_git_executable()
        self.assertIsNotNone(self.git_exe, 'git executable must exist for tests')
        self._init_repo()

    def _git(self, repo: Path, *args: str) -> subprocess.CompletedProcess:
        env = backup_create.build_git_env()
        argv = [
            self.git_exe,
            *backup_create.GIT_CONFIG_ARGS,
            '-c', 'user.name=Test User',
            '-c', 'user.email=test@example.invalid',
            '-C', os.fspath(repo),
            *args,
        ]
        completed = subprocess.run(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=False,
            env=env,
            timeout=backup_create.GIT_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != 0:
            raise AssertionError(
                f'git {args!r} failed: {completed.stderr.decode("utf-8", errors="replace")}'
            )
        return completed

    def _init_repo(self) -> None:
        self._git(self.repo, 'init', '-b', 'main')
        (self.repo / 'tracked.txt').write_text('initial text\n', encoding='utf-8')
        (self.repo / 'blob.bin').write_bytes(bytes(range(32)))
        self._git(self.repo, 'add', 'tracked.txt', 'blob.bin')
        self._git(self.repo, 'commit', '-m', 'Initial commit')

    def test_round_trip_backup_and_restore_reproduces_head_tracked_and_untracked(self) -> None:
        (self.repo / 'tracked.txt').write_text('modified text\n', encoding='utf-8')
        updated_bin = bytes(range(32)) + b'\x00\xff\x10\x20changed'
        (self.repo / 'blob.bin').write_bytes(updated_bin)

        untracked_dir = self.repo / 'notes'
        untracked_dir.mkdir()
        untracked_bytes = b'untracked\x00binary\xffpayload\n'
        (untracked_dir / 'extra.bin').write_bytes(untracked_bytes)

        backup = backup_create.create_backup(self.repo, self.backup_dir)

        self.assertTrue(backup.bundle_path.is_file())
        self.assertTrue(backup.diff_path.is_file())
        self.assertTrue(backup.archive_path.is_file())
        self.assertTrue(backup.manifest_path.is_file())
        self.assertEqual(backup.branch, 'main')

        restored = backup_create.restore_backup(self.backup_dir, self.restore_dir)

        self.assertEqual(restored.head_sha, backup.head_sha)
        self.assertEqual(restored.branch, 'main')
        self.assertEqual(
            (self.restore_dir / 'tracked.txt').read_text(encoding='utf-8'),
            'modified text\n',
        )
        self.assertEqual(
            (self.restore_dir / 'blob.bin').read_bytes(),
            updated_bin,
        )
        self.assertEqual(
            (self.restore_dir / 'notes' / 'extra.bin').read_bytes(),
            untracked_bytes,
        )

    def test_backup_directory_is_owner_only_and_source_worktree_unchanged(self) -> None:
        (self.repo / 'tracked.txt').write_text('dirty tracked\n', encoding='utf-8')
        (self.repo / 'untracked.txt').write_text('dirty untracked\n', encoding='utf-8')

        head_before = self._git(self.repo, 'rev-parse', 'HEAD').stdout
        status_before = self._git(self.repo, 'status', '--porcelain').stdout

        backup_create.create_backup(self.repo, self.backup_dir)

        mode = stat.S_IMODE(os.stat(self.backup_dir).st_mode)
        self.assertEqual(mode, 0o700)

        head_after = self._git(self.repo, 'rev-parse', 'HEAD').stdout
        status_after = self._git(self.repo, 'status', '--porcelain').stdout
        self.assertEqual(head_after, head_before)
        self.assertEqual(status_after, status_before)

    def test_untracked_symlink_refuses_with_scan_reason_and_leaves_no_partial_dir(self) -> None:
        (self.repo / 'link.txt').symlink_to(self.repo / 'tracked.txt')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_SYMLINK)
        self.assertFalse(self.backup_dir.exists())

    def test_credential_path_without_exclusion_refuses_and_leaves_no_partial_dir(self) -> None:
        (self.repo / '.env').write_text('', encoding='utf-8')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_credential_path_with_explicit_exclusion_succeeds_and_omits_file(self) -> None:
        (self.repo / '.env').write_text('', encoding='utf-8')
        (self.repo / 'keep.txt').write_text('keep\n', encoding='utf-8')

        result = backup_create.create_backup(
            self.repo, self.backup_dir, exclusions=['.env'],
        )
        self.assertEqual(result.archivable_files, ('keep.txt',))
        self.assertEqual(result.excluded_files, ('.env',))
        with tarfile.open(result.archive_path, 'r') as archive:
            self.assertEqual(archive.getnames(), ['keep.txt'])

    def test_untracked_fifo_refuses_with_scan_reason_and_leaves_no_partial_dir(self) -> None:
        os.mkfifo(self.repo / 'pipe.fifo')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_FIFO_OR_SOCKET)
        self.assertFalse(self.backup_dir.exists())

    def test_ignored_fifo_is_excluded_and_not_refused(self) -> None:
        (self.repo / '.gitignore').write_text('*.fifo\n', encoding='utf-8')
        self._git(self.repo, 'add', '.gitignore')
        self._git(self.repo, 'commit', '-m', 'Ignore fifos')

        os.mkfifo(self.repo / 'ignored.fifo')
        (self.repo / 'keep.txt').write_text('archived\n', encoding='utf-8')

        result = backup_create.create_backup(self.repo, self.backup_dir)
        self.assertEqual(result.archivable_files, ('keep.txt',))

    def test_ignored_files_are_not_archived_and_report_states_count_and_exclusion(self) -> None:
        (self.repo / '.gitignore').write_text('*.log\nbuild/\n', encoding='utf-8')
        self._git(self.repo, 'add', '.gitignore')
        self._git(self.repo, 'commit', '-m', 'Add gitignore')

        (self.repo / 'debug.log').write_text('ignored log\n', encoding='utf-8')
        (self.repo / 'build').mkdir()
        (self.repo / 'build' / 'out.bin').write_bytes(b'ignored build')
        (self.repo / 'keep.txt').write_text('archived\n', encoding='utf-8')

        result = backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(result.ignored_count, 2)
        self.assertTrue(result.ignored_excluded)
        self.assertIn('2', result.report)
        self.assertIn('excluded', result.report.lower())

        with tarfile.open(result.archive_path, 'r') as archive:
            names = archive.getnames()
        self.assertEqual(names, ['keep.txt'])
        self.assertNotIn('debug.log', names)
        self.assertNotIn('build/out.bin', names)

    def test_manifest_mismatch_refuses_restore_before_any_write(self) -> None:
        backup = backup_create.create_backup(self.repo, self.backup_dir)
        backup.diff_path.write_bytes(b'tampered diff bytes')

        called = []

        def fail_if_called(argv, env, timeout):
            called.append(argv)
            raise AssertionError('git must not run when manifest fails')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.restore_backup(
                self.backup_dir, self.restore_dir, runner=fail_if_called,
            )

        self.assertEqual(caught.exception.reason, backup_create.REASON_MANIFEST_MISMATCH)
        self.assertEqual(called, [])
        self.assertFalse(self.restore_dir.exists())

    def test_git_calls_carry_hardened_argv_and_controlled_env(self) -> None:
        (self.repo / 'tracked.txt').write_text('changed\n', encoding='utf-8')
        (self.repo / 'extra.txt').write_text('extra\n', encoding='utf-8')

        recorded = []

        def recording_runner(argv, env, timeout):
            recorded.append((tuple(argv), dict(env), timeout))
            return subprocess.run(
                list(argv),
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=False,
                env=dict(env),
                timeout=timeout,
                check=False,
            )

        backup_create.create_backup(self.repo, self.backup_dir, runner=recording_runner)
        backup_create.restore_backup(
            self.backup_dir, self.restore_dir, runner=recording_runner,
        )

        self.assertGreater(len(recorded), 0)
        expected_hook_cfg = f'core.hooksPath={os.devnull}'
        diff_invocations = [argv for argv, _, _ in recorded if 'diff' in argv]
        self.assertEqual(len(diff_invocations), 1)
        self.assertIn('--no-ext-diff', diff_invocations[0])
        for argv, env, timeout in recorded:
            self.assertIn(argv[0], backup_create.GIT_PATHS)
            self.assertTrue(os.path.isabs(argv[0]))
            self.assertIn(expected_hook_cfg, argv)
            self.assertIn('core.fsmonitor=false', argv)
            self.assertIn('submodule.recurse=false', argv)
            self.assertEqual(env.get('GIT_CONFIG_NOSYSTEM'), '1')
            self.assertEqual(env.get('GIT_CONFIG_GLOBAL'), os.devnull)
            self.assertEqual(env.get('GIT_ALLOW_PROTOCOL'), 'file')
            self.assertEqual(env.get('GIT_TERMINAL_PROMPT'), '0')
            self.assertNotIn('HOME', env)
            self.assertEqual(timeout, backup_create.GIT_TIMEOUT_SECONDS)

    def test_tracked_credential_path_without_exclusion_refuses_and_leaves_no_partial_dir(self) -> None:
        (self.repo / '.env').write_text('', encoding='utf-8')
        self._git(self.repo, 'add', '.env')
        self._git(self.repo, 'commit', '-m', 'Add tracked dotenv')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_modified_tracked_credential_path_without_exclusion_refuses(self) -> None:
        (self.repo / 'cert.pem').write_text('', encoding='utf-8')
        self._git(self.repo, 'add', 'cert.pem')
        self._git(self.repo, 'commit', '-m', 'Add tracked pem')
        (self.repo / 'cert.pem').write_text('updated\n', encoding='utf-8')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_tracked_credential_path_with_explicit_exclusion_refuses_and_leaves_no_partial_dir(self) -> None:
        (self.repo / '.env').write_text('', encoding='utf-8')
        self._git(self.repo, 'add', '.env')
        self._git(self.repo, 'commit', '-m', 'Add tracked dotenv')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(
                self.repo, self.backup_dir, exclusions=['.env'],
            )

        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_backup_dir_inside_source_worktree_refuses_without_modifying_worktree(self) -> None:
        head_before = self._git(self.repo, 'rev-parse', 'HEAD').stdout
        status_before = self._git(self.repo, 'status', '--porcelain').stdout

        inside_backup = self.repo / 'nested' / 'backup_out'
        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, inside_backup)

        self.assertEqual(caught.exception.reason, backup_create.REASON_INVALID_BACKUP_DIR)
        self.assertFalse(inside_backup.exists())
        self.assertFalse((self.repo / 'nested').exists())
        self.assertEqual(self._git(self.repo, 'rev-parse', 'HEAD').stdout, head_before)
        self.assertEqual(self._git(self.repo, 'status', '--porcelain').stdout, status_before)

    def test_external_diff_helper_is_not_invoked_during_backup(self) -> None:
        marker = self.tmp_path / 'ext_diff_ran'
        helper_cmd = (
            f'"{sys.executable}" -c '
            f'"from pathlib import Path; Path({str(marker)!r}).write_text(\'ran\'); '
            'raise SystemExit(1)"'
        )
        self._git(self.repo, 'config', 'diff.external', helper_cmd)
        (self.repo / 'tracked.txt').write_text('changed without ext diff\n', encoding='utf-8')

        backup = backup_create.create_backup(self.repo, self.backup_dir)
        self.assertFalse(marker.exists())

        restored = backup_create.restore_backup(self.backup_dir, self.restore_dir)
        self.assertEqual(restored.head_sha, backup.head_sha)
        self.assertEqual(
            (self.restore_dir / 'tracked.txt').read_text(encoding='utf-8'),
            'changed without ext diff\n',
        )

    def test_relative_backup_and_restore_destinations_succeed(self) -> None:
        (self.repo / 'tracked.txt').write_text('relative change\n', encoding='utf-8')
        (self.repo / 'extra.txt').write_text('relative extra\n', encoding='utf-8')

        caller_dir = self.tmp_path / 'caller_cwd'
        caller_dir.mkdir()
        old_cwd = os.getcwd()
        os.chdir(caller_dir)
        self.addCleanup(os.chdir, old_cwd)

        rel_backup = Path('rel_backup')
        rel_restore = Path('rel_restore')

        backup = backup_create.create_backup(self.repo, rel_backup)
        self.assertTrue((caller_dir / rel_backup / backup_create.BUNDLE_FILENAME).is_file())
        self.assertTrue((caller_dir / rel_backup / backup_create.MANIFEST_FILENAME).is_file())

        restored = backup_create.restore_backup(rel_backup, rel_restore)
        self.assertEqual(restored.head_sha, backup.head_sha)
        self.assertEqual(
            (caller_dir / rel_restore / 'tracked.txt').read_text(encoding='utf-8'),
            'relative change\n',
        )
        self.assertEqual(
            (caller_dir / rel_restore / 'extra.txt').read_text(encoding='utf-8'),
            'relative extra\n',
        )

    def test_default_git_runner_disables_shell_and_stdin(self) -> None:
        fake_completed = subprocess.CompletedProcess(
            args=['/usr/bin/git'], returncode=0, stdout=b'', stderr=b'',
        )
        with mock.patch('subprocess.run', return_value=fake_completed) as run_mock:
            backup_create._default_git_runner(
                ['/usr/bin/git', 'status'], {'GIT_ALLOW_PROTOCOL': 'file'}, 10.0,
            )

        run_mock.assert_called_once()
        _, kwargs = run_mock.call_args
        self.assertFalse(kwargs['shell'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['timeout'], 10.0)

    def test_subdirectory_of_repo_refuses_as_invalid_worktree(self) -> None:
        subdir = self.repo / 'subdir'
        subdir.mkdir()
        (self.repo / 'tracked.txt').write_text('root modification\n', encoding='utf-8')
        (subdir / 'sub.txt').write_text('sub untracked\n', encoding='utf-8')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(subdir, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_create.REASON_INVALID_WORKTREE)
        self.assertFalse(self.backup_dir.exists())

    def test_non_git_directory_refuses_as_invalid_worktree(self) -> None:
        non_git = self.tmp_path / 'plain_dir'
        non_git.mkdir()
        (non_git / 'file.txt').write_text('hello\n', encoding='utf-8')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(non_git, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_create.REASON_INVALID_WORKTREE)
        self.assertFalse(self.backup_dir.exists())

    def test_ignored_credential_without_exclusion_refuses_and_leaves_no_partial_dir(self) -> None:
        (self.repo / '.gitignore').write_text('.env\n', encoding='utf-8')
        self._git(self.repo, 'add', '.gitignore')
        self._git(self.repo, 'commit', '-m', 'Ignore dotenv')

        (self.repo / '.env').write_text('', encoding='utf-8')
        (self.repo / 'keep.txt').write_text('keep\n', encoding='utf-8')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_named_rebuildable_path_is_not_judged_and_nothing_else_changes(self) -> None:
        (self.repo / '.gitignore').write_text('.venv/\n', encoding='utf-8')
        self._git(self.repo, 'add', '.gitignore')
        self._git(self.repo, 'commit', '-m', 'Ignore venv')
        bundle = self.repo / '.venv' / 'certifi' / 'cacert.pem'
        bundle.parent.mkdir(parents=True)
        bundle.write_text('synthetic placeholder\n', encoding='utf-8')
        (self.repo / 'keep.txt').write_text('keep\n', encoding='utf-8')

        result = backup_create.create_backup(
            self.repo, self.backup_dir, regenerable=['.venv/'],
        )
        self.assertEqual(result.archivable_files, ('keep.txt',))
        self.assertEqual(result.excluded_files, ())
        shutil.rmtree(self.backup_dir)

        # An untracked credential name is judged even when a name covers it.
        (self.repo / 'server.pem').write_text('synthetic placeholder\n', encoding='utf-8')
        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.create_backup(
                self.repo, self.backup_dir, regenerable=['.venv/', 'server.pem'],
            )
        self.assertEqual(caught.exception.reason, backup_scan.REASON_CREDENTIAL_PATH)
        self.assertFalse(self.backup_dir.exists())

    def test_ignored_credential_with_explicit_exclusion_succeeds_and_omits_file(self) -> None:
        (self.repo / '.gitignore').write_text('.env\n', encoding='utf-8')
        self._git(self.repo, 'add', '.gitignore')
        self._git(self.repo, 'commit', '-m', 'Ignore dotenv')

        (self.repo / '.env').write_text('', encoding='utf-8')
        (self.repo / 'keep.txt').write_text('keep\n', encoding='utf-8')

        result = backup_create.create_backup(
            self.repo, self.backup_dir, exclusions=['.env'],
        )
        self.assertEqual(result.archivable_files, ('keep.txt',))
        self.assertEqual(result.excluded_files, ('.env',))
        self.assertEqual(result.ignored_count, 1)
        self.assertTrue(result.ignored_excluded)
        with tarfile.open(result.archive_path, 'r') as archive:
            self.assertEqual(archive.getnames(), ['keep.txt'])

    def test_parent_symlink_swap_between_scan_and_archive_refuses_and_leaves_no_partial_dir(self) -> None:
        nested = self.repo / 'nested'
        (nested / 'sub').mkdir(parents=True)
        (nested / 'sub' / 'note.txt').write_text('inside\n', encoding='utf-8')

        outside = self.tmp_path / 'outside'
        (outside / 'sub').mkdir(parents=True)
        (outside / 'sub' / 'note.txt').write_text('outside payload\n', encoding='utf-8')

        real_scan = backup_scan.scan_backup_paths

        def swap_after_scan(root, rel_paths, exclusions=None):
            result = real_scan(root, rel_paths, exclusions=exclusions)
            shutil.rmtree(nested)
            nested.symlink_to(outside)
            return result

        with mock.patch.object(
            backup_scan, 'scan_backup_paths', side_effect=swap_after_scan,
        ):
            with self.assertRaises(backup_create.BackupError) as caught:
                backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_SYMLINK)
        self.assertFalse(self.backup_dir.exists())

    def test_parent_symlink_enotdir_on_open_maps_to_symlink_reason(self) -> None:
        nested = self.repo / 'nested'
        (nested / 'sub').mkdir(parents=True)
        (nested / 'sub' / 'note.txt').write_text('inside\n', encoding='utf-8')

        outside = self.tmp_path / 'outside'
        (outside / 'sub').mkdir(parents=True)
        (outside / 'sub' / 'note.txt').write_text('outside payload\n', encoding='utf-8')

        real_scan = backup_scan.scan_backup_paths
        real_open = os.open

        def swap_after_scan(root, rel_paths, exclusions=None):
            result = real_scan(root, rel_paths, exclusions=exclusions)
            shutil.rmtree(nested)
            nested.symlink_to(outside)
            return result

        def linux_like_open(path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None and path == 'nested':
                raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR))
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(
            backup_scan, 'scan_backup_paths', side_effect=swap_after_scan,
        ):
            with mock.patch('os.open', side_effect=linux_like_open):
                with self.assertRaises(backup_create.BackupError) as caught:
                    backup_create.create_backup(self.repo, self.backup_dir)

        self.assertEqual(caught.exception.reason, backup_scan.REASON_SYMLINK)
        self.assertFalse(self.backup_dir.exists())

    def test_nested_untracked_file_round_trip_with_confined_open(self) -> None:
        deep_dir = self.repo / 'a' / 'b' / 'c'
        deep_dir.mkdir(parents=True)
        payload = b'deep\x00nested\xffbytes\n'
        (deep_dir / 'deep.bin').write_bytes(payload)

        backup = backup_create.create_backup(self.repo, self.backup_dir)
        self.assertEqual(backup.archivable_files, ('a/b/c/deep.bin',))

        restored = backup_create.restore_backup(self.backup_dir, self.restore_dir)
        self.assertEqual(
            (self.restore_dir / 'a' / 'b' / 'c' / 'deep.bin').read_bytes(),
            payload,
        )
        self.assertEqual(restored.restored_untracked, ('a/b/c/deep.bin',))

    def test_confined_open_closes_descriptors_on_success_and_refusal(self) -> None:
        deep_dir = self.repo / 'dir1' / 'dir2'
        deep_dir.mkdir(parents=True)
        (deep_dir / 'item.txt').write_text('ok\n', encoding='utf-8')

        opened_fds: list[int] = []
        real_open = os.open

        def tracking_open(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            opened_fds.append(fd)
            return fd

        with mock.patch('os.open', side_effect=tracking_open):
            backup_create.create_backup(self.repo, self.backup_dir)

        self.assertGreater(len(opened_fds), 0)
        for fd in set(opened_fds):
            with self.assertRaises(OSError) as caught_stat:
                os.fstat(fd)
            self.assertEqual(caught_stat.exception.errno, errno.EBADF)

        opened_fds.clear()
        (self.repo / 'link.txt').symlink_to(self.repo / 'tracked.txt')
        backup_dir_two = self.tmp_path / 'backup_out_two'
        with mock.patch('os.open', side_effect=tracking_open):
            with self.assertRaises(backup_create.BackupError):
                backup_create.create_backup(self.repo, backup_dir_two)

        self.assertGreater(len(opened_fds), 0)
        for fd in set(opened_fds):
            with self.assertRaises(OSError) as caught_stat:
                os.fstat(fd)
            self.assertEqual(caught_stat.exception.errno, errno.EBADF)

    def test_restore_refuses_competing_nonempty_destination_without_deleting_it(self) -> None:
        backup_create.create_backup(self.repo, self.backup_dir)
        called = []

        def fail_if_called(argv, env, timeout):
            called.append(argv)
            raise AssertionError('git must not run when reservation loses race')

        real_find_git = backup_create.find_git_executable

        def create_competing_dir():
            self.restore_dir.mkdir()
            (self.restore_dir / 'sentinel.txt').write_text('keep me\n', encoding='utf-8')
            return real_find_git()

        with mock.patch.object(
            backup_create, 'find_git_executable', side_effect=create_competing_dir,
        ):
            with self.assertRaises(backup_create.BackupError) as caught:
                backup_create.restore_backup(
                    self.backup_dir, self.restore_dir, runner=fail_if_called,
                )

        self.assertEqual(caught.exception.reason, backup_create.REASON_RESTORE_DIR_EXISTS)
        self.assertEqual(called, [])
        self.assertEqual(
            (self.restore_dir / 'sentinel.txt').read_text(encoding='utf-8'),
            'keep me\n',
        )

    def test_restore_refuses_existing_dir_file_and_dangling_symlink_unchanged(self) -> None:
        backup_create.create_backup(self.repo, self.backup_dir)
        called = []

        def fail_if_called(argv, env, timeout):
            called.append(argv)
            raise AssertionError('git must not run for existing restore_dir')

        existing_dir = self.tmp_path / 'existing_dir'
        existing_dir.mkdir()
        (existing_dir / 'sentinel.txt').write_text('dir data\n', encoding='utf-8')
        with self.assertRaises(backup_create.BackupError) as caught_dir:
            backup_create.restore_backup(
                self.backup_dir, existing_dir, runner=fail_if_called,
            )
        self.assertEqual(caught_dir.exception.reason, backup_create.REASON_RESTORE_DIR_EXISTS)
        self.assertEqual(
            (existing_dir / 'sentinel.txt').read_text(encoding='utf-8'),
            'dir data\n',
        )

        existing_file = self.tmp_path / 'existing_file'
        existing_file.write_text('file data\n', encoding='utf-8')
        with self.assertRaises(backup_create.BackupError) as caught_file:
            backup_create.restore_backup(
                self.backup_dir, existing_file, runner=fail_if_called,
            )
        self.assertEqual(caught_file.exception.reason, backup_create.REASON_RESTORE_DIR_EXISTS)
        self.assertEqual(existing_file.read_text(encoding='utf-8'), 'file data\n')

        dangling_link = self.tmp_path / 'dangling_link'
        dangling_target = self.tmp_path / 'missing_target'
        dangling_link.symlink_to(dangling_target)
        with self.assertRaises(backup_create.BackupError) as caught_link:
            backup_create.restore_backup(
                self.backup_dir, dangling_link, runner=fail_if_called,
            )
        self.assertEqual(caught_link.exception.reason, backup_create.REASON_RESTORE_DIR_EXISTS)
        self.assertTrue(dangling_link.is_symlink())
        self.assertEqual(os.readlink(dangling_link), os.fspath(dangling_target))
        self.assertEqual(called, [])

    def test_restore_clone_failure_preserves_reserved_dir_contents(self) -> None:
        backup_create.create_backup(self.repo, self.backup_dir)

        def failing_clone_runner(argv, env, timeout):
            if 'clone' in argv:
                (self.restore_dir / 'sentinel.txt').write_text(
                    'partial clone data\n', encoding='utf-8',
                )
                return subprocess.CompletedProcess(
                    args=list(argv), returncode=1, stdout=b'', stderr=b'clone failed',
                )
            raise AssertionError(f'unexpected git call: {argv}')

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.restore_backup(
                self.backup_dir, self.restore_dir, runner=failing_clone_runner,
            )

        self.assertEqual(caught.exception.reason, backup_create.REASON_GIT_FAILED)
        self.assertEqual(stat.S_IMODE(os.stat(self.restore_dir).st_mode), 0o700)
        self.assertEqual(
            (self.restore_dir / 'sentinel.txt').read_text(encoding='utf-8'),
            'partial clone data\n',
        )

    def test_restore_clone_timeout_and_oserror_preserve_partial_dir(self) -> None:
        backup_create.create_backup(self.repo, self.backup_dir)

        timeout_dir = self.tmp_path / 'restore_timeout'

        def timeout_runner(argv, env, timeout):
            (timeout_dir / 'partial.txt').write_text('timeout data\n', encoding='utf-8')
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout)

        with self.assertRaises(backup_create.BackupError) as caught_timeout:
            backup_create.restore_backup(
                self.backup_dir, timeout_dir, runner=timeout_runner,
            )
        self.assertEqual(caught_timeout.exception.reason, backup_create.REASON_GIT_TIMEOUT)
        self.assertEqual(
            (timeout_dir / 'partial.txt').read_text(encoding='utf-8'),
            'timeout data\n',
        )

        oserror_dir = self.tmp_path / 'restore_oserror'

        def oserror_runner(argv, env, timeout):
            (oserror_dir / 'partial.txt').write_text('oserror data\n', encoding='utf-8')
            raise OSError('runner failure')

        with self.assertRaises(backup_create.BackupError) as caught_oserror:
            backup_create.restore_backup(
                self.backup_dir, oserror_dir, runner=oserror_runner,
            )
        self.assertEqual(caught_oserror.exception.reason, backup_create.REASON_GIT_FAILED)
        self.assertEqual(
            (oserror_dir / 'partial.txt').read_text(encoding='utf-8'),
            'oserror data\n',
        )

    def test_restore_apply_failure_preserves_cloned_output(self) -> None:
        (self.repo / 'tracked.txt').write_text('modified for apply fail\n', encoding='utf-8')
        backup_create.create_backup(self.repo, self.backup_dir)

        def fail_on_apply(argv, env, timeout):
            if 'apply' in argv:
                return subprocess.CompletedProcess(
                    args=list(argv), returncode=1, stdout=b'', stderr=b'apply failed',
                )
            return backup_create._default_git_runner(argv, env, timeout)

        with self.assertRaises(backup_create.BackupError) as caught:
            backup_create.restore_backup(
                self.backup_dir, self.restore_dir, runner=fail_on_apply,
            )

        self.assertEqual(caught.exception.reason, backup_create.REASON_GIT_FAILED)
        self.assertTrue((self.restore_dir / '.git').is_dir())
        self.assertEqual(
            (self.restore_dir / 'tracked.txt').read_text(encoding='utf-8'),
            'initial text\n',
        )


if __name__ == '__main__':
    unittest.main()
