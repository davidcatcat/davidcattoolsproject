"""TreeGuard B1 backup creation and round-trip restore (Issue #2787).

Creates an owner-only backup directory containing:
- ``repo.bundle``: a git bundle of the worktree branch,
- ``tracked.patch``: ``git diff --binary HEAD`` for tracked changes,
- ``untracked.tar``: a tar archive of untracked non-ignored regular files
  screened by :mod:`treeguard.backup_scan`,
- ``manifest.json``: a SHA-256 manifest built by
  :mod:`treeguard.backup_manifest`.

Ignored files are counted via ``git ls-files --others --ignored
--exclude-standard -z``, never archived, and explicitly reported as excluded.

All Git invocations follow Issue #2787 G1 hardening: fixed absolute executable
path, ``shell=False``, ``stdin=DEVNULL``, fixed per-call timeout, controlled
environment ignoring system/global configuration and restricting transport to
``file``, and per-call ``-c`` settings disabling hooks, fsmonitor, and
submodule recursion.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
from typing import Callable, Dict, Iterable, Mapping, Optional, Sequence, Tuple, Union

from . import backup_manifest
from . import backup_scan

PathLikeStr = Union[str, os.PathLike]

BUNDLE_FILENAME = 'repo.bundle'
DIFF_FILENAME = 'tracked.patch'
ARCHIVE_FILENAME = 'untracked.tar'
MANIFEST_FILENAME = 'manifest.json'
ARTEFACT_NAMES: Tuple[str, ...] = (
    BUNDLE_FILENAME,
    DIFF_FILENAME,
    ARCHIVE_FILENAME,
)

GIT_PATHS: Tuple[str, ...] = (
    '/usr/bin/git',
    '/usr/local/bin/git',
    '/opt/homebrew/bin/git',
    '/bin/git',
)
GIT_TIMEOUT_SECONDS = 30.0
GIT_CONFIG_ARGS: Tuple[str, ...] = (
    '-c', f'core.hooksPath={os.devnull}',
    '-c', 'core.fsmonitor=false',
    '-c', 'submodule.recurse=false',
)

REASON_INVALID_WORKTREE = 'INVALID_WORKTREE'
REASON_BACKUP_DIR_EXISTS = 'BACKUP_DIR_EXISTS'
REASON_INVALID_BACKUP_DIR = 'INVALID_BACKUP_DIR'
REASON_RESTORE_DIR_EXISTS = 'RESTORE_DIR_EXISTS'
REASON_GIT_NOT_FOUND = 'GIT_NOT_FOUND'
REASON_GIT_FAILED = 'GIT_FAILED'
REASON_GIT_TIMEOUT = 'GIT_TIMEOUT'
REASON_NO_HEAD = 'NO_HEAD'
REASON_DETACHED_HEAD = 'DETACHED_HEAD'
REASON_MANIFEST_MISSING = 'MANIFEST_MISSING'
REASON_MANIFEST_MISMATCH = 'MANIFEST_MISMATCH'
REASON_UNSAFE_ARCHIVE_ENTRY = 'UNSAFE_ARCHIVE_ENTRY'
REASON_IO_ERROR = 'IO_ERROR'

GitRunner = Callable[
    [Sequence[str], Mapping[str, str], float],
    subprocess.CompletedProcess,
]


class BackupError(Exception):
    """Refusal raised by backup or restore with a stable upper-case reason."""

    def __init__(self, reason: str, detail: Optional[str] = None) -> None:
        self.reason = reason
        self.detail = detail
        message = reason if detail is None else f'{reason}: {detail}'
        super().__init__(message)


@dataclass(frozen=True)
class BackupResult:
    """Result and report of a completed backup."""

    backup_dir: Path
    bundle_path: Path
    diff_path: Path
    archive_path: Path
    manifest_path: Path
    manifest: backup_manifest.Manifest
    branch: str
    head_sha: str
    archivable_files: Tuple[str, ...]
    excluded_files: Tuple[str, ...]
    ignored_count: int
    ignored_excluded: bool
    report: str


@dataclass(frozen=True)
class RestoreResult:
    """Result of a completed, manifest-verified restore."""

    restore_dir: Path
    branch: str
    head_sha: str
    restored_untracked: Tuple[str, ...]


def _is_regular_executable(path: str) -> bool:
    if not os.path.isabs(path):
        return False
    try:
        info = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    return os.access(path, os.X_OK)


def find_git_executable() -> Optional[str]:
    """Return the first regular executable ``git`` at a fixed absolute path."""
    for path in GIT_PATHS:
        if _is_regular_executable(path):
            return path
    return None


def build_git_env() -> Dict[str, str]:
    """Return the controlled environment for hardened Git invocations."""
    return {
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_ALLOW_PROTOCOL': 'file',
        'LC_ALL': 'C',
        'PATH': '/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin',
    }


def _default_git_runner(
    argv: Sequence[str],
    env: Mapping[str, str],
    timeout: float,
) -> subprocess.CompletedProcess:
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


def _run_git(
    git_exe: str,
    args: Sequence[str],
    runner: GitRunner,
    *,
    worktree: Optional[str] = None,
) -> subprocess.CompletedProcess:
    argv = [git_exe, *GIT_CONFIG_ARGS]
    if worktree is not None:
        argv.extend(['-C', worktree])
    argv.extend(args)
    env = build_git_env()
    try:
        return runner(tuple(argv), env, GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise BackupError(REASON_GIT_TIMEOUT, ' '.join(args[:2])) from exc
    except OSError as exc:
        raise BackupError(REASON_GIT_FAILED, str(exc)) from exc


def _require_git_ok(
    completed: subprocess.CompletedProcess,
    context: str,
) -> bytes:
    if completed.returncode != 0:
        stderr = completed.stderr or b''
        if isinstance(stderr, bytes):
            detail = stderr.decode('utf-8', errors='replace').strip()
        else:
            detail = str(stderr).strip()
        raise BackupError(
            REASON_GIT_FAILED,
            f'{context}: {detail}' if detail else context,
        )
    stdout = completed.stdout
    if stdout is None:
        return b''
    if isinstance(stdout, str):
        return stdout.encode('utf-8')
    return stdout


def _normalize_rel_str(rel_path: PathLikeStr) -> str:
    raw = os.fspath(rel_path)
    seps = (os.sep, os.altsep) if os.altsep else (os.sep,)
    prefixes = tuple(f'.{sep}' for sep in seps)
    while raw.startswith(prefixes):
        for prefix in prefixes:
            if raw.startswith(prefix):
                raw = raw[len(prefix):]
                break
    sep_chars = ''.join(seps)
    if raw not in ('', *seps):
        raw = raw.rstrip(sep_chars)
    return raw


def _parse_nul_paths(raw: bytes) -> Tuple[str, ...]:
    if not raw:
        return ()
    parts = [item for item in raw.split(b'\x00') if item]
    return tuple(os.fsdecode(item) for item in parts)


def _parse_line_paths(raw: bytes) -> Tuple[str, ...]:
    if not raw:
        return ()
    return tuple(os.fsdecode(line) for line in raw.splitlines() if line)


def covered_by_regenerable(rel_path: str, regenerable: Iterable[str]) -> bool:
    """Whether a named rebuildable path covers ``rel_path``.

    A name ending in ``/`` covers what is below it; any other name is one
    exact file.  Paths are Git's ``/``-separated worktree paths.
    """
    return any(
        rel_path == named or (named.endswith('/') and rel_path.startswith(named))
        for named in regenerable
    )


def _check_regenerable(regenerable: Optional[Iterable[str]]) -> Tuple[str, ...]:
    names = tuple(regenerable or ())
    if any(type(name) is not str or not name or '\x00' in name for name in names):
        raise BackupError(backup_scan.REASON_INVALID_PATH, 'regenerable')
    return names


def _ignored_credentials(
    ignored_paths: Iterable[str],
    exclusion_set: set,
    regenerable: Tuple[str, ...],
) -> Tuple[list, list]:
    """Refused and excluded credential-looking ignored paths.

    An ignored path under a named rebuildable path is neither backed up nor
    judged: it is removed as rebuildable anyway.
    """
    refused: list[backup_scan.PathRefusal] = []
    excluded: list[str] = []
    for ignored_path in ignored_paths:
        if covered_by_regenerable(ignored_path, regenerable):
            continue
        if backup_scan.is_credential_path(ignored_path):
            if _normalize_rel_str(ignored_path) in exclusion_set:
                excluded.append(ignored_path)
            else:
                refused.append(
                    backup_scan.PathRefusal(
                        path=ignored_path,
                        reason=backup_scan.REASON_CREDENTIAL_PATH,
                    )
                )
    return refused, excluded


def credential_path_refusals(
    untracked_paths: Iterable[str],
    ignored_paths: Iterable[str],
    tracked_paths: Iterable[str],
    regenerable: Optional[Iterable[str]] = None,
) -> Tuple[backup_scan.PathRefusal, ...]:
    """The credential-name refusals :func:`create_backup` makes without exclusions.

    Judged by name only, as the backup judges them: an untracked or tracked
    credential-looking path is refused, and so is an ignored one unless a
    named rebuildable path covers it.  A retirement plan uses this to refuse
    what the backup of its execute would refuse.
    """
    names = _check_regenerable(regenerable)
    refused = [
        backup_scan.PathRefusal(path=path, reason=backup_scan.REASON_CREDENTIAL_PATH)
        for path in untracked_paths if backup_scan.is_credential_path(path)
    ]
    refused += _ignored_credentials(ignored_paths, set(), names)[0]
    refused += [
        backup_scan.PathRefusal(path=path, reason=backup_scan.REASON_CREDENTIAL_PATH)
        for path in dict.fromkeys(tracked_paths) if backup_scan.is_credential_path(path)
    ]
    return tuple(refused)


def _find_special_entries(worktree_real: str) -> Tuple[str, ...]:
    """Return relative POSIX paths of non-regular, non-symlink, non-dir entries."""
    special: list[str] = []
    stack: list[Tuple[str, str]] = [(worktree_real, '')]
    while stack:
        current_dir, rel_prefix = stack.pop()
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    if entry.name == '.git':
                        continue
                    rel_path = (
                        f'{rel_prefix}/{entry.name}' if rel_prefix else entry.name
                    )
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((entry.path, rel_path))
                    elif not entry.is_file(follow_symlinks=False):
                        special.append(rel_path)
        except OSError as exc:
            raise BackupError(REASON_IO_ERROR, str(exc)) from exc
    special.sort()
    return tuple(special)


def _no_follow_opener(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0))


_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_O_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
_O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)
_REAL_OS_OPEN = os.open


def _require_confined_open_support() -> None:
    if not _O_NOFOLLOW or not _O_DIRECTORY or _REAL_OS_OPEN not in os.supports_dir_fd:
        raise BackupError(
            REASON_IO_ERROR,
            'secure directory-confined open is not supported on this platform',
        )


def _open_confined_root(worktree_real: str) -> int:
    _require_confined_open_support()
    try:
        root_fd = os.open(
            worktree_real,
            os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
        )
    except OSError as exc:
        raise BackupError(REASON_IO_ERROR, str(exc)) from exc
    try:
        info = os.fstat(root_fd)
        if not stat.S_ISDIR(info.st_mode):
            raise BackupError(REASON_INVALID_WORKTREE, worktree_real)
    except Exception:
        os.close(root_fd)
        raise
    return root_fd


def _open_confined_file(root_fd: int, rel_path: str) -> int:
    _require_confined_open_support()
    if not rel_path or '\x00' in rel_path:
        raise BackupError(backup_scan.REASON_INVALID_PATH, repr(rel_path))
    native_path = Path(rel_path)
    if native_path.is_absolute() or bool(native_path.drive) or bool(native_path.root):
        raise BackupError(backup_scan.REASON_PATH_OUTSIDE_ROOT, rel_path)
    parts = native_path.parts
    if not parts or any(
        part in ('', '.', '..') or '/' in part or '\\' in part
        for part in parts
    ):
        raise BackupError(backup_scan.REASON_PATH_OUTSIDE_ROOT, rel_path)

    current_fd = root_fd
    opened_dir_fds: list[int] = []
    try:
        for component in parts[:-1]:
            try:
                next_fd = os.open(
                    component,
                    os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
                    dir_fd=current_fd,
                )
            except OSError as exc:
                err_no = getattr(exc, 'errno', None)
                if err_no == errno.ELOOP:
                    raise BackupError(backup_scan.REASON_SYMLINK, rel_path) from exc
                if err_no == errno.ENOTDIR:
                    if (
                        os.stat in os.supports_dir_fd
                        and os.stat in os.supports_follow_symlinks
                    ):
                        try:
                            info = os.stat(
                                component,
                                dir_fd=current_fd,
                                follow_symlinks=False,
                            )
                        except OSError:
                            info = None
                        if info is not None and stat.S_ISLNK(info.st_mode):
                            raise BackupError(
                                backup_scan.REASON_SYMLINK, rel_path,
                            ) from exc
                    raise BackupError(
                        backup_scan.REASON_NON_REGULAR_FILE, rel_path,
                    ) from exc
                raise BackupError(REASON_IO_ERROR, rel_path) from exc
            opened_dir_fds.append(next_fd)
            current_fd = next_fd

        leaf = parts[-1]
        try:
            return os.open(
                leaf,
                os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC,
                dir_fd=current_fd,
            )
        except OSError as exc:
            if getattr(exc, 'errno', None) == errno.ELOOP:
                raise BackupError(backup_scan.REASON_SYMLINK, rel_path) from exc
            raise BackupError(REASON_IO_ERROR, rel_path) from exc
    finally:
        for fd in reversed(opened_dir_fds):
            try:
                os.close(fd)
            except OSError:
                pass


def _write_owner_only_file(path: Path, data: bytes) -> None:
    fd = os.open(
        os.fspath(path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
        0o600,
    )
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
    except OSError as exc:
        raise BackupError(REASON_IO_ERROR, str(exc)) from exc
    os.chmod(path, 0o600)


def _write_untracked_tar(
    root_fd: int,
    rel_paths: Sequence[str],
    tar_path: Path,
) -> None:
    fd = os.open(
        os.fspath(tar_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
        0o600,
    )
    try:
        with os.fdopen(fd, 'wb') as raw_out:
            with tarfile.open(fileobj=raw_out, mode='w') as archive:
                for rel_path in rel_paths:
                    in_fd = _open_confined_file(root_fd, rel_path)
                    try:
                        in_file = os.fdopen(in_fd, 'rb')
                    except Exception:
                        os.close(in_fd)
                        raise
                    with in_file:
                        info = os.fstat(in_file.fileno())
                        if not stat.S_ISREG(info.st_mode):
                            raise BackupError(
                                backup_scan.REASON_NON_REGULAR_FILE,
                                rel_path,
                            )
                        arcname = Path(rel_path).as_posix()
                        tar_info = archive.gettarinfo(
                            arcname=arcname,
                            fileobj=in_file,
                        )
                        if not tar_info.isreg():
                            raise BackupError(
                                backup_scan.REASON_NON_REGULAR_FILE,
                                rel_path,
                            )
                        archive.addfile(tar_info, in_file)
    except BackupError:
        raise
    except OSError as exc:
        raise BackupError(REASON_IO_ERROR, str(exc)) from exc
    os.chmod(tar_path, 0o600)


def create_backup(
    worktree: PathLikeStr,
    backup_dir: PathLikeStr,
    exclusions: Optional[Iterable[PathLikeStr]] = None,
    *,
    runner: Optional[GitRunner] = None,
    regenerable: Optional[Iterable[str]] = None,
) -> BackupResult:
    """Create an owner-only backup of ``worktree`` at ``backup_dir``.

    Never modifies ``worktree``. Refuses if ``backup_dir`` already exists,
    if ``backup_scan`` refuses any untracked path (symlink, device, FIFO,
    credential-looking path without an explicit exclusion), or if any Git
    step fails. Leaves no partial ``backup_dir`` on refusal.

    ``regenerable`` names ignored paths that can be rebuilt (see
    :func:`covered_by_regenerable`).  An ignored file they cover is not
    judged by the credential-name rule; ignored files are never archived.
    Untracked and tracked files are judged the same with or without names.
    """
    regenerable_names = _check_regenerable(regenerable)
    worktree_raw = os.fspath(worktree)
    if not os.path.isdir(worktree_raw):
        raise BackupError(REASON_INVALID_WORKTREE, worktree_raw)
    worktree_real = os.path.realpath(worktree_raw)

    target_dir = Path(os.fspath(backup_dir))
    if target_dir.exists() or target_dir.is_symlink():
        raise BackupError(REASON_BACKUP_DIR_EXISTS, os.fspath(target_dir))
    target_real = os.path.realpath(os.fspath(target_dir))
    try:
        inside_worktree = (
            os.path.commonpath([worktree_real, target_real]) == worktree_real
        )
    except ValueError:
        inside_worktree = False
    if inside_worktree:
        raise BackupError(
            REASON_INVALID_BACKUP_DIR,
            f'{os.fspath(target_dir)} is inside source worktree',
        )

    git_exe = find_git_executable()
    if git_exe is None:
        raise BackupError(REASON_GIT_NOT_FOUND)
    active_runner = runner or _default_git_runner

    toplevel_res = _run_git(
        git_exe, ['rev-parse', '--show-toplevel'], active_runner,
        worktree=worktree_real,
    )
    if toplevel_res.returncode != 0:
        raise BackupError(REASON_INVALID_WORKTREE, worktree_raw)
    toplevel_bytes = _require_git_ok(
        toplevel_res, 'rev-parse --show-toplevel',
    ).rstrip(b'\r\n')
    toplevel_real = os.path.realpath(os.fsdecode(toplevel_bytes))
    if toplevel_real != worktree_real:
        raise BackupError(
            REASON_INVALID_WORKTREE,
            f'{worktree_raw} is not the Git worktree root ({toplevel_real})',
        )

    root_fd = _open_confined_root(worktree_real)
    try:
        head_res = _run_git(
            git_exe, ['rev-parse', '--verify', 'HEAD'], active_runner,
            worktree=worktree_real,
        )
        if head_res.returncode != 0:
            raise BackupError(REASON_NO_HEAD)
        head_sha = _require_git_ok(head_res, 'rev-parse HEAD').decode(
            'utf-8', errors='replace',
        ).strip()

        branch_res = _run_git(
            git_exe, ['symbolic-ref', '--short', 'HEAD'], active_runner,
            worktree=worktree_real,
        )
        if branch_res.returncode != 0:
            raise BackupError(REASON_DETACHED_HEAD)
        branch = _require_git_ok(branch_res, 'symbolic-ref HEAD').decode(
            'utf-8', errors='replace',
        ).strip()

        untracked_raw = _require_git_ok(
            _run_git(
                git_exe,
                ['ls-files', '--others', '--exclude-standard', '-z'],
                active_runner,
                worktree=worktree_real,
            ),
            'ls-files untracked',
        )
        untracked_paths = _parse_nul_paths(untracked_raw)

        ignored_raw = _require_git_ok(
            _run_git(
                git_exe,
                ['ls-files', '--others', '--ignored', '--exclude-standard', '-z'],
                active_runner,
                worktree=worktree_real,
            ),
            'ls-files ignored',
        )
        ignored_paths = _parse_nul_paths(ignored_raw)

        special_paths = _find_special_entries(worktree_real)
        if special_paths:
            check_res = _run_git(
                git_exe,
                ['-c', 'core.quotePath=false', 'check-ignore', '--', *special_paths],
                active_runner,
                worktree=worktree_real,
            )
            if check_res.returncode not in (0, 1):
                _require_git_ok(check_res, 'check-ignore')
            raw_ignored = check_res.stdout or b''
            if isinstance(raw_ignored, str):
                raw_ignored = raw_ignored.encode('utf-8')
            ignored_special = set(_parse_line_paths(raw_ignored))
            special_paths = tuple(p for p in special_paths if p not in ignored_special)

        untracked_set = set(untracked_paths)
        scan_paths = untracked_paths + tuple(
            p for p in special_paths if p not in untracked_set
        )

        exclusions_tuple = tuple(exclusions) if exclusions is not None else ()
        exclusion_set = {_normalize_rel_str(item) for item in exclusions_tuple}

        ignored_refused, ignored_excluded_creds = _ignored_credentials(
            ignored_paths, exclusion_set, regenerable_names,
        )

        tracked_index_raw = _require_git_ok(
            _run_git(
                git_exe,
                ['ls-files', '-z'],
                active_runner,
                worktree=worktree_real,
            ),
            'ls-files tracked',
        )
        tracked_head_raw = _require_git_ok(
            _run_git(
                git_exe,
                ['ls-tree', '-r', '--name-only', '-z', 'HEAD'],
                active_runner,
                worktree=worktree_real,
            ),
            'ls-tree HEAD',
        )
        tracked_paths = tuple(dict.fromkeys(
            _parse_nul_paths(tracked_index_raw) + _parse_nul_paths(tracked_head_raw)
        ))

        tracked_refused: list[backup_scan.PathRefusal] = []
        for tracked_path in tracked_paths:
            if backup_scan.is_credential_path(tracked_path):
                tracked_refused.append(
                    backup_scan.PathRefusal(
                        path=tracked_path,
                        reason=backup_scan.REASON_CREDENTIAL_PATH,
                    )
                )

        scan_result = backup_scan.scan_backup_paths(
            worktree_real,
            scan_paths,
            exclusions=exclusions_tuple,
        )
        all_refused = (
            scan_result.refused + tuple(ignored_refused) + tuple(tracked_refused)
        )
        if all_refused:
            distinct_reasons = {r.reason for r in all_refused}
            top_reason = (
                next(iter(distinct_reasons))
                if len(distinct_reasons) == 1
                else backup_scan.REASON_MULTIPLE_REFUSALS
            )
            tracked_refused_set = set(tracked_refused)
            detail_parts = []
            for r in all_refused:
                if r in tracked_refused_set and _normalize_rel_str(r.path) in exclusion_set:
                    detail_parts.append(
                        f'{r.path} ({r.reason}: tracked credential path cannot be excluded)'
                    )
                else:
                    detail_parts.append(f'{r.path} ({r.reason})')
            raise BackupError(top_reason, ', '.join(detail_parts))

        excluded_files = tuple(dict.fromkeys(
            scan_result.excluded + tuple(ignored_excluded_creds)
        ))

        diff_bytes = _require_git_ok(
            _run_git(
                git_exe,
                ['diff', '--no-ext-diff', '--binary', 'HEAD'],
                active_runner,
                worktree=worktree_real,
            ),
            'diff --no-ext-diff --binary HEAD',
        )

        try:
            os.makedirs(os.fspath(target_dir), mode=0o700, exist_ok=False)
            os.chmod(target_dir, 0o700)
        except OSError as exc:
            raise BackupError(REASON_IO_ERROR, str(exc)) from exc

        bundle_path = target_dir / BUNDLE_FILENAME
        diff_path = target_dir / DIFF_FILENAME
        archive_path = target_dir / ARCHIVE_FILENAME
        manifest_path = target_dir / MANIFEST_FILENAME

        try:
            bundle_res = _run_git(
                git_exe,
                [
                    'bundle', 'create', os.path.abspath(os.fspath(bundle_path)),
                    'HEAD', f'refs/heads/{branch}',
                ],
                active_runner,
                worktree=worktree_real,
            )
            _require_git_ok(bundle_res, 'bundle create')
            if bundle_path.exists():
                os.chmod(bundle_path, 0o600)

            _write_owner_only_file(diff_path, diff_bytes)
            _write_untracked_tar(root_fd, scan_result.archivable, archive_path)

            manifest = backup_manifest.build_manifest(target_dir, ARTEFACT_NAMES)
            _write_owner_only_file(
                manifest_path,
                backup_manifest.manifest_to_json(manifest).encode('utf-8'),
            )
        except Exception:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise
    finally:
        try:
            os.close(root_fd)
        except OSError:
            pass

    ignored_count = len(ignored_paths)
    report = (
        f'Backup created for branch {branch} ({head_sha}); '
        f'archived untracked files: {len(scan_result.archivable)}; '
        f'explicitly excluded paths: {len(excluded_files)}; '
        f'ignored files: {ignored_count} (excluded; not archived).'
    )

    return BackupResult(
        backup_dir=target_dir,
        bundle_path=bundle_path,
        diff_path=diff_path,
        archive_path=archive_path,
        manifest_path=manifest_path,
        manifest=manifest,
        branch=branch,
        head_sha=head_sha,
        archivable_files=scan_result.archivable,
        excluded_files=excluded_files,
        ignored_count=ignored_count,
        ignored_excluded=True,
        report=report,
    )


def _validate_tar_member(member: tarfile.TarInfo) -> str:
    name = member.name
    if not name or '\x00' in name:
        raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, repr(name))
    if name.startswith('/') or name.startswith('\\') or '\\' in name:
        raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, name)
    raw_parts = name.split('/')
    if any(part in ('', '.', '..') for part in raw_parts):
        raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, name)
    if not member.isreg():
        raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, name)
    return name


def _extract_validated_tar(tar_path: Path, restore_dir: Path) -> Tuple[str, ...]:
    extracted = []
    restore_real = os.path.realpath(os.fspath(restore_dir))
    fd = _no_follow_opener(os.fspath(tar_path), os.O_RDONLY)
    with os.fdopen(fd, 'rb') as raw_in:
        with tarfile.open(fileobj=raw_in, mode='r') as archive:
            members = archive.getmembers()
            for member in members:
                _validate_tar_member(member)
            for member in members:
                rel_name = member.name
                dest_path = os.path.join(restore_real, rel_name)
                dest_parent = os.path.dirname(dest_path)
                os.makedirs(dest_parent, exist_ok=True)
                parent_real = os.path.realpath(dest_parent)
                if os.path.commonpath([restore_real, parent_real]) != restore_real:
                    raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, rel_name)
                src_file = archive.extractfile(member)
                if src_file is None:
                    raise BackupError(REASON_UNSAFE_ARCHIVE_ENTRY, rel_name)
                with src_file:
                    out_fd = os.open(
                        dest_path,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL
                        | getattr(os, 'O_NOFOLLOW', 0),
                        0o600,
                    )
                    with os.fdopen(out_fd, 'wb') as out_handle:
                        shutil.copyfileobj(src_file, out_handle)
                    os.chmod(dest_path, (member.mode & 0o777) or 0o600)
                extracted.append(rel_name)
    return tuple(extracted)


def restore_backup(
    backup_dir: PathLikeStr,
    restore_dir: PathLikeStr,
    *,
    runner: Optional[GitRunner] = None,
) -> RestoreResult:
    """Verify the backup manifest and restore into a new ``restore_dir``.

    Refuses before writing anything to ``restore_dir`` if ``restore_dir``
    already exists, if ``manifest.json`` is missing or malformed, or if
    ``backup_manifest.verify_manifest`` reports any mismatch.

    After validation, ``restore_dir`` is atomically reserved with owner-only
    permissions (``0o700``). Failed restores preserve any partial output in
    ``restore_dir`` for inspection rather than recursively deleting it.
    """
    src_dir = Path(os.fspath(backup_dir))
    if not src_dir.is_dir():
        raise BackupError(REASON_INVALID_BACKUP_DIR, os.fspath(src_dir))

    dest_dir = Path(os.fspath(restore_dir))
    if dest_dir.exists() or dest_dir.is_symlink():
        raise BackupError(REASON_RESTORE_DIR_EXISTS, os.fspath(dest_dir))

    manifest_path = src_dir / MANIFEST_FILENAME
    try:
        fd = _no_follow_opener(os.fspath(manifest_path), os.O_RDONLY)
        with os.fdopen(fd, 'rb') as handle:
            manifest_text = handle.read().decode('utf-8')
    except FileNotFoundError as exc:
        raise BackupError(REASON_MANIFEST_MISSING, MANIFEST_FILENAME) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise BackupError(REASON_MANIFEST_MISMATCH, str(exc)) from exc

    try:
        manifest = backup_manifest.manifest_from_json(manifest_text)
    except backup_manifest.ManifestError as exc:
        raise BackupError(exc.reason, exc.detail) from exc

    if set(manifest.files.keys()) != set(ARTEFACT_NAMES):
        raise BackupError(
            REASON_MANIFEST_MISMATCH,
            'manifest artefact set mismatch',
        )

    verification = backup_manifest.verify_manifest(src_dir, manifest)
    if not verification.verified:
        detail = ', '.join(
            f'{diff.name} ({diff.reason})' for diff in verification.differences
        )
        raise BackupError(REASON_MANIFEST_MISMATCH, detail)

    archive_path = src_dir / ARCHIVE_FILENAME
    fd = _no_follow_opener(os.fspath(archive_path), os.O_RDONLY)
    with os.fdopen(fd, 'rb') as raw_in:
        with tarfile.open(fileobj=raw_in, mode='r') as archive:
            for member in archive.getmembers():
                _validate_tar_member(member)

    git_exe = find_git_executable()
    if git_exe is None:
        raise BackupError(REASON_GIT_NOT_FOUND)
    active_runner = runner or _default_git_runner

    bundle_path = src_dir / BUNDLE_FILENAME
    diff_path = src_dir / DIFF_FILENAME
    dest_abs = os.path.abspath(os.fspath(dest_dir))

    try:
        os.makedirs(dest_abs, mode=0o700, exist_ok=False)
        os.chmod(dest_abs, 0o700)
    except FileExistsError as exc:
        raise BackupError(REASON_RESTORE_DIR_EXISTS, os.fspath(dest_dir)) from exc
    except OSError as exc:
        raise BackupError(REASON_IO_ERROR, str(exc)) from exc

    clone_res = _run_git(
        git_exe,
        ['clone', os.path.abspath(os.fspath(bundle_path)), dest_abs],
        active_runner,
    )
    _require_git_ok(clone_res, 'clone bundle')

    if diff_path.stat().st_size > 0:
        apply_res = _run_git(
            git_exe,
            ['apply', '--binary', os.path.abspath(os.fspath(diff_path))],
            active_runner,
            worktree=dest_abs,
        )
        _require_git_ok(apply_res, 'apply diff')

    restored_untracked = _extract_validated_tar(archive_path, dest_dir)

    head_sha = _require_git_ok(
        _run_git(
            git_exe, ['rev-parse', '--verify', 'HEAD'], active_runner,
            worktree=os.fspath(dest_dir),
        ),
        'rev-parse HEAD',
    ).decode('utf-8', errors='replace').strip()

    branch = _require_git_ok(
        _run_git(
            git_exe, ['symbolic-ref', '--short', 'HEAD'], active_runner,
            worktree=os.fspath(dest_dir),
        ),
        'symbolic-ref HEAD',
    ).decode('utf-8', errors='replace').strip()

    return RestoreResult(
        restore_dir=dest_dir,
        branch=branch,
        head_sha=head_sha,
        restored_untracked=restored_untracked,
    )
