"""Save and restore partial D6 write-path changes on ended gw-agent failures (#3781)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess

from .test_output_excerpts import _emitted_sensitive

D6_DIRTY_AFTER_FAILURE = 'D6_DIRTY_AFTER_FAILURE'

_PARTIAL_DIFF_DIR = 'gw-agent-partial-diffs'
_MAX_PARTIAL_DIFF_BYTES = 5 * 1024 * 1024
_HEX40 = re.compile(r'[0-9a-f]{40}\Z')
_SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_GIT_TIMEOUT_SECONDS = 30

# Outcomes where the gw-agent run may still be writing or did not exit cleanly.
_UNKNOWN_OUTCOME_CODES = frozenset((
    'DEVELOPER_INTERRUPTED',
    'DEVELOPER_RESULT_UNKNOWN',
    'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
    'DEVELOPER_GW_AGENT_TIMEOUT',
    'DEVELOPER_GW_AGENT_INTERRUPTED',
    'DEVELOPER_GW_AGENT_RUNNER_FAILED',
    'DEVELOPER_GW_AGENT_D6_BINDING_CHANGED',
    'DEVELOPER_GW_AGENT_D6_SESSION_REFUSED',
    'DEVELOPER_GW_AGENT_D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE',
))

_REDACT_PATTERNS = (
    re.compile(r'-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----.*?-----END (?:[A-Z ]+ )?PRIVATE KEY-----', re.S),
    re.compile(r'\b(?:bearer|basic)\s+\S+', re.I),
    re.compile(
        r'(?i)(["\']?\b(?:api[_-]?key|password|passwd|token|secret|access[_-]?token|'
        r'client[_-]?secret|aws_secret_access_key)["\']?\s*[:=]\s*)'
        r'("[^"\n]*"|\'[^\'\n]*\'|[^\s,;}\]]+)'
    ),
    re.compile(r'\b[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/@]+@[^\s/]+', re.I),
)
_PATH_COMPONENT = r'[^\x00-\x1f\x7f\s/"\'`()\[\]{}<>,;:!?\\]+'
_EXTERNAL_PATH = re.compile(
    rf'(?:^|(?<=[\s"\'`(=,;:\[{{<+-])|(?<=file://))/(?!/){_PATH_COMPONENT}(?:/{_PATH_COMPONENT})*/?'
)


def is_run_ended(*, state: str, error_code: str, interrupted: bool = False) -> bool:
    """Return True only when the failed gw-agent run is known to have ended."""
    if interrupted or state != 'DEVELOPER_UNAVAILABLE':
        return False
    return error_code not in _UNKNOWN_OUTCOME_CODES


def _safe_git_env() -> dict[str, str]:
    return {
        'PATH': '/usr/bin:/bin',
        'LC_ALL': 'C',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_NO_LAZY_FETCH': '1',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_PAGER': 'cat',
        'PAGER': 'cat',
        'GIT_LITERAL_PATHSPECS': '1',
        'TMPDIR': '/tmp',
    }


def _default_git_runner(root: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess:
    safe = (
        '-c', 'core.useReplaceRefs=false',
        '-c', 'core.fsmonitor=false',
        '-c', 'core.hooksPath=/dev/null',
        '-c', 'core.untrackedCache=false',
        '-c', 'core.attributesFile=/dev/null',
        '-c', 'core.pager=cat',
        '-c', 'color.ui=false',
        '-c', 'protocol.allow=never',
    )
    return subprocess.run(
        ['/usr/bin/git', '--no-pager', *safe, *args],
        cwd=str(root),
        env=_safe_git_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def _valid_relative_write_path(root: Path, rel: str) -> bool:
    """Return True only for a safe repository-relative path inside root (no symlinks)."""
    if (type(rel) is not str or not rel or rel.startswith('/') or '\\' in rel):
        return False
    parts = rel.split('/')
    if any(part in ('', '.', '..') or part.casefold() == '.git' for part in parts):
        return False
    cur = root
    for part in parts:
        cur = cur / part
        try:
            if cur.is_symlink():
                return False
        except OSError:
            return False
    return True


def _is_git_worktree(root: Path, git_runner) -> bool:
    if not root.is_dir():
        return False
    try:
        res = git_runner(root, ('rev-parse', '--is-inside-work-tree'))
        return res.returncode == 0 and res.stdout.strip() == b'true'
    except Exception:
        return False


def _current_head(root: Path, git_runner) -> str | None:
    try:
        res = git_runner(root, ('rev-parse', '--verify', 'HEAD'))
        if res.returncode != 0:
            return None
        head = res.stdout.decode('ascii', 'strict').strip()
        return head if _HEX40.fullmatch(head) is not None else None
    except Exception:
        return None


def _porcelain_status_paths(root: Path, git_runner, pathspecs: tuple[str, ...] = ()) -> list[str] | None:
    """Return dirty/untracked paths from porcelain v1 -z, or None on error."""
    args: tuple[str, ...] = ('status', '--porcelain=v1', '-z', '--untracked-files=all')
    if pathspecs:
        args = (*args, '--', *pathspecs)
    try:
        res = git_runner(root, args)
    except Exception:
        return None
    if res.returncode != 0:
        return None
    raw = res.stdout
    if not raw:
        return []
    if not raw.endswith(b'\0'):
        return None
    records = raw.split(b'\0')
    paths: list[str] = []
    idx = 0
    while idx < len(records):
        rec = records[idx]
        idx += 1
        if not rec:
            continue
        if len(rec) < 4 or rec[2:3] != b' ':
            return None
        try:
            paths.append(rec[3:].decode('utf-8', 'strict'))
        except UnicodeError:
            return None
        if rec[:2] in (b'R ', b'C ', b' R', b' C'):
            if idx >= len(records) or not records[idx]:
                return None
            try:
                paths.append(records[idx].decode('utf-8', 'strict'))
            except UnicodeError:
                return None
            idx += 1
    return paths


def _exists_in_commit(root: Path, git_runner, commit: str, path: str) -> bool | None:
    """Return True if path exists in commit, False if absent, None on git error."""
    try:
        res = git_runner(root, ('cat-file', '-e', f'{commit}:{path}'))
    except Exception:
        return None
    if res.returncode == 0:
        return True
    # cat-file -e exits non-zero (128) when missing; verify commit itself exists first.
    try:
        commit_res = git_runner(root, ('cat-file', '-e', f'{commit}^{{commit}}'))
    except Exception:
        return None
    if commit_res.returncode != 0:
        return None
    return False


def _sanitize_diff_text(text: str, root: Path) -> str:
    """Redact recognizable credentials and strip D6 root and external absolute paths."""
    cleaned = text
    for pattern in _REDACT_PATTERNS:
        cleaned = pattern.sub('[REDACTED]', cleaned)
    root_variants = {str(root)}
    try:
        root_variants.add(str(root.resolve()))
    except OSError:
        pass
    for variant in sorted(root_variants, key=len, reverse=True):
        if variant:
            cleaned = cleaned.replace(variant + '/', '').replace(variant, '[D6_ROOT]')
    lines = []
    for line in cleaned.splitlines(keepends=True):
        stripped = line.rstrip('\r\n')
        if stripped in ('--- /dev/null', '+++ /dev/null'):
            lines.append(line)
        else:
            lines.append(_EXTERNAL_PATH.sub('[REDACTED_PATH]', line))
    cleaned = ''.join(lines)
    if _emitted_sensitive(cleaned):
        return '[REDACTED_SENSITIVE_DIFF]\n'
    return cleaned


def _has_binary_patch(diff_text: str) -> bool:
    """Return True when git diff output contains an unscreenable binary patch."""
    return any(line == 'GIT binary patch' for line in diff_text.splitlines())


def _collect_partial_diff(
    root: Path,
    git_runner,
    source_sha: str,
    touched_paths: list[str],
    existed_map: dict[str, bool],
) -> str | None:
    """Collect unified diff against source_sha limited to touched_paths."""
    chunks: list[str] = []
    tracked = [p for p in touched_paths if existed_map[p]]
    created = [p for p in touched_paths if not existed_map[p]]

    if tracked:
        try:
            res = git_runner(
                root,
                ('diff', '--binary', '--no-color', '--no-ext-diff', '--no-renames', source_sha, '--', *tracked),
            )
        except Exception:
            return None
        if res.returncode != 0:
            return None
        if res.stdout:
            try:
                chunk = res.stdout.decode('utf-8', 'strict')
            except UnicodeDecodeError:
                return None
            if _has_binary_patch(chunk):
                return None
            chunks.append(chunk)

    for rel in created:
        target = root / rel
        if not target.is_file() or target.is_symlink():
            continue
        try:
            res = git_runner(
                root,
                ('diff', '--binary', '--no-color', '--no-ext-diff', '--no-index', '--', '/dev/null', rel),
            )
        except Exception:
            return None
        # git diff --no-index returns 1 when differences exist, 0 when empty.
        if res.returncode not in (0, 1):
            return None
        if res.stdout:
            try:
                chunk = res.stdout.decode('utf-8', 'strict')
            except UnicodeDecodeError:
                return None
            if _has_binary_patch(chunk):
                return None
            chunks.append(chunk)

    combined = '\n'.join(c.rstrip('\n') for c in chunks if c)
    if combined:
        combined += '\n'
    sanitized = _sanitize_diff_text(combined, root)
    raw = sanitized.encode('utf-8', 'replace')
    if len(raw) > _MAX_PARTIAL_DIFF_BYTES:
        # Retain writes when the complete diff cannot be saved within the cap.
        return None
    return raw.decode('utf-8', 'replace')


def _save_partial_diff(store, task_id: str, assignment_id: str, diff_text: str) -> bool:
    """Write diff_text into private Task state under store.root. Return True on success."""
    store_root = getattr(store, 'root', None)
    if store_root is None:
        return False
    if (type(task_id) is not str or _SAFE_ID.fullmatch(task_id) is None or
            type(assignment_id) is not str or _SAFE_ID.fullmatch(assignment_id) is None):
        return False
    try:
        ensure = getattr(store, '_ensure_root', None)
        if callable(ensure):
            ensure()
        parent = Path(store_root) / _PARTIAL_DIFF_DIR
        try:
            parent.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = parent.lstat()
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or
                info.st_uid != os.getuid() or (stat.S_IMODE(info.st_mode) & 0o077) != 0):
            return False
        target = parent / f'{task_id}-{assignment_id}.diff'
        temp_path = parent / f'.tmp-{task_id}-{os.urandom(8).hex()}'
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        if hasattr(os, 'O_CLOEXEC'):
            flags |= os.O_CLOEXEC
        payload = diff_text.encode('utf-8', 'replace')
        fd = os.open(temp_path, flags, 0o600)
        renamed = False
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.rename(temp_path, target)
            renamed = True
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if not renamed:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        return True
    except Exception:
        return False


def _restore_write_paths(
    root: Path,
    git_runner,
    unlink_fn,
    source_sha: str,
    touched_paths: list[str],
    existed_map: dict[str, bool],
) -> bool:
    """Restore each touched write path to source_sha. Stop on first failure."""
    for rel in touched_paths:
        if existed_map[rel]:
            try:
                res = git_runner(root, ('checkout', source_sha, '--', rel))
            except Exception:
                return False
            if res.returncode != 0:
                return False
        else:
            target = root / rel
            if os.path.lexists(target):
                if target.is_symlink() or target.is_dir():
                    return False
                try:
                    unlink_fn(target)
                except Exception:
                    return False
            # If the created path was staged in the index, unstage it.
            try:
                staged = git_runner(root, ('ls-files', '--error-unmatch', '--', rel))
                if staged.returncode == 0:
                    reset_res = git_runner(root, ('reset', '-q', 'HEAD', '--', rel))
                    if reset_res.returncode != 0:
                        return False
            except Exception:
                return False
    remaining = _porcelain_status_paths(root, git_runner, tuple(touched_paths))
    if remaining is None or len(remaining) != 0:
        return False
    for rel in touched_paths:
        if not existed_map[rel] and os.path.lexists(root / rel):
            return False
    return True


def handle_gw_agent_failure(
    store,
    *,
    task_id: str,
    assignment_id: str,
    d6_root: str | os.PathLike | None,
    source_sha: str | None,
    write_paths: list[str] | tuple[str, ...] | None,
    state: str,
    error_code: str,
    interrupted: bool = False,
    git_runner=None,
    unlink_fn=None,
) -> bool:
    """Save partial diff and restore write_paths if run ended; return True if D6 is dirty.

    Returns False when no D6 worktree is available, when the run ended cleanly
    with no dirty write_paths, or when save + restore succeeded.
    Returns True (so the caller records D6_DIRTY_AFTER_FAILURE) when the run's
    outcome is UNKNOWN and the D6 is dirty, or when saving/restoring fails.
    """
    if d6_root is None:
        return False
    root = Path(d6_root)
    git_fn = _default_git_runner if git_runner is None else git_runner
    rm_fn = os.unlink if unlink_fn is None else unlink_fn

    if not _is_git_worktree(root, git_fn):
        return False

    ended = is_run_ended(state=state, error_code=error_code, interrupted=interrupted)
    if not ended:
        status_paths = _porcelain_status_paths(root, git_fn)
        if status_paths is None:
            return True
        if status_paths:
            return True
        if (type(source_sha) is str and _HEX40.fullmatch(source_sha) is not None and
                write_paths):
            for rel in write_paths:
                if _valid_relative_write_path(root, rel) and os.path.lexists(root / rel):
                    existed = _exists_in_commit(root, git_fn, source_sha, rel)
                    if existed is None or not existed:
                        return True
        return False

    if (type(source_sha) is not str or _HEX40.fullmatch(source_sha) is None or
            not write_paths):
        status_paths = _porcelain_status_paths(root, git_fn)
        return bool(status_paths) if status_paths is not None else True

    valid_writes = [p for p in write_paths if _valid_relative_write_path(root, p)]
    if len(valid_writes) != len(write_paths):
        return True

    head = _current_head(root, git_fn)
    if head != source_sha:
        status_paths = _porcelain_status_paths(root, git_fn)
        return True if status_paths is None or status_paths else False

    touched = _porcelain_status_paths(root, git_fn, tuple(valid_writes))
    if touched is None:
        return True
    touched_set = set(touched)
    touched_write_paths: list[str] = []
    existed_map: dict[str, bool] = {}
    for rel in dict.fromkeys(valid_writes):
        in_status = rel in touched_set
        on_disk = os.path.lexists(root / rel)
        if not in_status and not on_disk:
            continue
        existed = _exists_in_commit(root, git_fn, source_sha, rel)
        if existed is None:
            return True
        # An ignored created file is absent from git status but exists on disk.
        if in_status or not existed:
            touched_write_paths.append(rel)
            existed_map[rel] = existed
    if not touched_write_paths:
        return False

    diff_text = _collect_partial_diff(root, git_fn, source_sha, touched_write_paths, existed_map)
    if diff_text is None:
        return True

    if not _save_partial_diff(store, task_id, assignment_id, diff_text):
        return True

    if not _restore_write_paths(root, git_fn, rm_fn, source_sha, touched_write_paths, existed_map):
        return True

    return False
