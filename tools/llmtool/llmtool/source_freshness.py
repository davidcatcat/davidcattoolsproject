"""Fail closed when llmtool is running from stale or dirty source.

With an approved install pin, STALE means behind the approved SHA. A missing
pin keeps the origin/main check; deleting the pin is the rollback. A same-user
AI can still set the override, edit the pin, or move the checkout, so this is
an accident guard, not a security boundary.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import warnings

import llmtool

from . import github_identity
from .errors import LLMToolError


_TIMEOUT_SECONDS = 5
# The fetch of origin's main has no wall-clock limit by default, so a slow
# machine only makes it slow (Owner decision 2026-12-06, as for Git snapshot
# reads in PR #3706). A numeric value still limits it and then ends the whole
# process group.
_FETCH_TIMEOUT_SECONDS = None
# Git's documented http.lowSpeedLimit / http.lowSpeedTime, passed with -c to
# the fetch command only. They bound a stalled transfer: the fetch gives up
# when it moves fewer than _FETCH_STALL_BYTES_PER_SECOND bytes per second for
# _FETCH_STALL_SECONDS seconds. They are not a limit on how long a working
# fetch may take.
_FETCH_STALL_BYTES_PER_SECOND = 1
_FETCH_STALL_SECONDS = 60
_ERROR_CODES = {
    'STALE': 'LLMTOOL_SOURCE_STALE',
    'UNAPPROVED': 'LLMTOOL_SOURCE_UNAPPROVED',
    'DIRTY': 'LLMTOOL_SOURCE_DIRTY',
    'UNKNOWN': 'LLMTOOL_SOURCE_UNKNOWN',
}
_SHA = re.compile(r'[0-9a-f]{40}\Z')
_JSON_BLOB = re.compile(r'^tools/llmtool/[^/]+\.json\Z')
_PIN_FIELDS = {'schema_version', 'approved_sha', 'previous_sha', 'approved_at'}
# Installed-artifact gate (A13.4): file names in the packed tree and read bounds.
_METADATA_NAME = 'install-metadata.json'
_MANIFEST_NAME = 'artifact-manifest.json'
_PACKAGE_JSON_NAME = 'package.json'
_METADATA_LIMIT = 64 * 1024
_PACKAGE_JSON_LIMIT = 1024 * 1024
_MANIFEST_LIMIT = 64 * 1024 * 1024
# Fixed values of artifact_freshness, kept here so the source path imports nothing new.
_ARTIFACT_FRESH = 'FRESH'
_ARTIFACT_FRESHNESS_UNKNOWN = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'


def pin_path():
    """Return the per-user approved-install pin path."""
    return Path.home() / '.local/state/llmtool/approved-install.json'


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate pin field')
        value[key] = item
    return value


def read_pin():
    """Read and validate the optional owner-only approved install pin."""
    path = pin_path()
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError('invalid pin path') from exc

    try:
        parent_info = path.parent.lstat()
        if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.getuid() or
                stat.S_IMODE(parent_info.st_mode) & 0o022):
            raise ValueError('invalid pin directory')

        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                    info.st_size > 4096):
                raise ValueError('invalid pin file')
            with os.fdopen(fd, 'rb') as stream:
                fd = -1
                raw = stream.read(4097)
        finally:
            if fd >= 0:
                os.close(fd)
    except OSError as exc:
        raise ValueError('invalid pin file') from exc
    if len(raw) > 4096:
        raise ValueError('oversize pin file')
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('invalid pin content') from exc
    if (type(value) is not dict or set(value) != _PIN_FIELDS or
            type(value.get('schema_version')) is not int or value['schema_version'] != 1 or
            type(value.get('approved_sha')) is not str or
            _SHA.fullmatch(value['approved_sha']) is None or
            (value.get('previous_sha') is not None and
             (type(value['previous_sha']) is not str or
              _SHA.fullmatch(value['previous_sha']) is None)) or
            type(value.get('approved_at')) is not int or value['approved_at'] < 0):
        raise ValueError('invalid pin content')
    return value


def _fetch_origin_main(repo_root):
    """Fetch origin/main once and report whether it succeeded.

    No wall-clock limit applies unless _FETCH_TIMEOUT_SECONDS is numeric; then
    the full process group is stopped when it passes. A stalled transfer ends
    through Git's low-speed setting. Returns False on a start error, a reported
    non-zero exit and a stopped fetch; otherwise True. A process object that
    reports no exit code is not treated as a failure. No output text, URL or
    path is returned.
    """
    home = os.environ.get('HOME') or os.path.expanduser('~')
    try:
        env = github_identity.ai_github_env(os.environ, home)
    except (ValueError, TypeError):
        return False
    env['GIT_TERMINAL_PROMPT'] = '0'
    argv = ['git',
            '-c', f'http.lowSpeedLimit={_FETCH_STALL_BYTES_PER_SECOND}',
            '-c', f'http.lowSpeedTime={_FETCH_STALL_SECONDS}',
            'fetch', '--no-auto-gc', '--quiet', '--no-tags', 'origin', 'main']
    try:
        process = subprocess.Popen(
            argv, cwd=str(repo_root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env,
            start_new_session=True)
    except OSError:
        return False
    try:
        process.communicate(timeout=_FETCH_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        return False
    # A real Popen reports returncode once communicate() returns. An injected
    # process object without that field, or with a value that is not an exit
    # code, reports no failure; only a reported non-zero exit is a failed fetch.
    code = getattr(process, 'returncode', 0)
    return not (type(code) is int and code != 0)


def code_tree():
    """#2027: digest of the llmtool package tree and rule JSON blobs at the checkout HEAD, or None."""
    try:
        package_file = Path(llmtool.__file__).resolve()
        repo_root = package_file.parents[3]
        proc = subprocess.run(
            ['git', 'ls-tree', 'HEAD', 'tools/llmtool/'],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            return None
        kept = []
        has_package_tree = False
        for line in proc.stdout.splitlines():
            if not line or '\t' not in line:
                continue
            meta, path = line.split('\t', 1)
            meta_parts = meta.split()
            if len(meta_parts) < 2:
                continue
            obj_type = meta_parts[1]
            if path == 'tools/llmtool/llmtool' and obj_type == 'tree':
                kept.append(line)
                has_package_tree = True
            elif _JSON_BLOB.match(path) and obj_type == 'blob':
                kept.append(line)
        if not has_package_tree:
            return None
        return hashlib.sha256('\n'.join(sorted(kept)).encode()).hexdigest()
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def source_freshness():
    """Return OK, STALE, UNAPPROVED, DIRTY, or UNKNOWN for the installed package checkout."""
    try:
        package_file = Path(llmtool.__file__).resolve()
        # llmtool lives at <repo>/tools/llmtool/llmtool/__init__.py.
        repo_root = package_file.parents[3]
        common = dict(cwd=str(repo_root), capture_output=True, text=True,
                      timeout=_TIMEOUT_SECONDS, check=False)
        top = subprocess.run(['git', 'rev-parse', '--show-toplevel'], **common)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != repo_root:
            return 'UNKNOWN'
        try:
            pin = read_pin()
        except (ValueError, OSError):
            return 'UNKNOWN'
        if pin is not None:
            status = subprocess.run(['git', 'status', '--porcelain'], **common)
            if status.returncode != 0:
                return 'UNKNOWN'
            if status.stdout:
                return 'DIRTY'
            head = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], **common)
            if head.returncode != 0:
                return 'UNKNOWN'
            head_sha = head.stdout.strip()
            if head_sha == pin['approved_sha']:
                return 'OK'
            ancestry = subprocess.run(
                ['git', 'merge-base', '--is-ancestor', pin['approved_sha'], 'HEAD'],
                **common)
            if ancestry.returncode == 0:
                return 'UNAPPROVED'
            if ancestry.returncode == 1:
                return 'STALE'
            return 'UNKNOWN'
        _fetch_origin_main(repo_root)
        head = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], **common)
        origin_main = subprocess.run(
            ['git', 'rev-parse', '--verify', 'refs/remotes/origin/main'], **common)
        if head.returncode != 0 or origin_main.returncode != 0:
            return 'UNKNOWN'
        status = subprocess.run(['git', 'status', '--porcelain'], **common)
        if status.returncode != 0:
            return 'UNKNOWN'
        if status.stdout:
            return 'DIRTY'
        if head.stdout.strip() != origin_main.stdout.strip():
            return 'STALE'
        return 'OK'
    except (OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError):
        return 'UNKNOWN'


def _read_regular(path, limit):
    """Return the bytes of one regular, non-symlink file of at most ``limit`` bytes.

    Any other file, an oversize file or a read failure raises ValueError with
    a fixed message that names no path.
    """
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError('unreadable file') from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('invalid file')
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError('oversize file')
            chunks.append(chunk)
    except OSError as exc:
        raise ValueError('unreadable file') from exc
    finally:
        os.close(fd)
    return b''.join(chunks)


def _read_json(path, limit):
    """Parse one bounded JSON file with unique keys; ValueError on any refusal."""
    raw = _read_regular(path, limit)
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError('invalid json') from exc


def _observed_identity(tree_root):
    """Read the packed tree's name, version and verified manifest digest.

    ``integrity`` is the SHA-256 of ``artifact-manifest.json`` only when every
    file the manifest lists matches on disk; otherwise it, like an unreadable
    name or version, is None, which check_artifact_identity treats as a
    mismatch. Nothing is written.
    """
    from . import artifact_manifest

    observed = {'name': None, 'version': None, 'integrity': None}
    try:
        package = _read_json(tree_root / _PACKAGE_JSON_NAME, _PACKAGE_JSON_LIMIT)
    except ValueError:
        package = None
    if type(package) is dict:
        observed['name'] = package.get('name')
        observed['version'] = package.get('version')
    try:
        manifest = _read_regular(tree_root / _MANIFEST_NAME, _MANIFEST_LIMIT)
    except ValueError:
        manifest = None
    if (manifest is not None and
            artifact_manifest.verify_manifest(str(tree_root), manifest) ==
            artifact_manifest.ARTIFACT_VERIFY_MATCH):
        observed['integrity'] = hashlib.sha256(manifest).hexdigest()
    return observed


def _artifact_status():
    """Return None when the source check decides, else a fixed artifact status.

    Explicit install metadata is looked for in the two places beside the
    package that doctor reads (doctor._check_install_mode). With none, None is
    returned and the source check runs as before; a missing Git directory
    alone never selects installed mode. With metadata, decide_install_mode
    decides with the real Git-directory presence: source mode returns None,
    a refusal returns its LLMTOOL_ARTIFACT_* code, and installed mode returns
    decide_artifact_freshness for the recorded and observed identity (FRESH
    or a fixed LLMTOOL_ARTIFACT_* code).
    """
    try:
        package_file = Path(llmtool.__file__).resolve()
        package_dir = package_file.parent
        candidates = (package_dir / _METADATA_NAME, package_dir.parent / _METADATA_NAME)
        found = next((path for path in candidates if os.path.lexists(path)), None)
    except (OSError, RuntimeError, ValueError):
        # The source check meets the same failure and reports UNKNOWN.
        return None
    if found is None:
        return None

    from . import artifact_freshness, artifact_identity, install_mode

    try:
        try:
            metadata = _read_json(found, _METADATA_LIMIT)
        except ValueError:
            return install_mode.ARTIFACT_METADATA_INVALID
        # Packed layout: <tree>/python/llmtool/__init__.py. The source layout's
        # checkout root (<repo>/tools/llmtool/llmtool/__init__.py) is the one
        # doctor and source_freshness use; a Git directory at either conflicts.
        tree_root = package_dir.parents[1]
        git_roots = [tree_root]
        if len(package_file.parents) > 3:
            git_roots.append(package_file.parents[3])
        has_git_dir = any(os.path.lexists(root / '.git') for root in git_roots)
        try:
            decision = install_mode.decide_install_mode(metadata, has_git_dir=has_git_dir)
        except LLMToolError as exc:
            code = getattr(exc, 'completion_code', None)
            if code in install_mode.ARTIFACT_ERROR_CODES:
                return code
            return install_mode.ARTIFACT_METADATA_INVALID
        if decision.mode is install_mode.InstallMode.SOURCE:
            return None
        record = {
            'name': decision.package_name,
            'version': decision.package_version,
            'integrity': decision.artifact_digest,
        }
        identity = artifact_identity.check_artifact_identity(
            record, _observed_identity(tree_root))
        return artifact_freshness.decide_artifact_freshness(decision, identity)
    except (OSError, RuntimeError, ValueError, IndexError, TypeError):
        return artifact_freshness.LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN


def install_state():
    """Return the install state decision require_fresh_source uses, read-only.

    None means a source checkout (the source check decides); otherwise FRESH
    or a fixed LLMTOOL_ARTIFACT_* code, exactly as _artifact_status returns.
    It starts no process and writes nothing.
    """
    return _artifact_status()


def require_fresh_source():
    """Refuse stale source unless an explicit emergency/test override is set.

    With install metadata the installed-artifact gate decides (_artifact_status);
    otherwise the source check decides exactly as before. Every refusal names
    only its fixed code.
    """
    artifact_status = _artifact_status()
    if artifact_status is None:
        status = source_freshness()
        if status == 'OK':
            return status
        code = _ERROR_CODES.get(status, _ERROR_CODES['UNKNOWN'])
    else:
        if artifact_status == _ARTIFACT_FRESH:
            return artifact_status
        status = artifact_status
        code = (artifact_status if type(artifact_status) is str and
                artifact_status.startswith('LLMTOOL_ARTIFACT_')
                else _ARTIFACT_FRESHNESS_UNKNOWN)
    if os.environ.get('LLMTOOL_ALLOW_STALE_SOURCE') == '1':
        warnings.warn(f'{code}: source freshness check overridden', RuntimeWarning,
                      stacklevel=2)
        return status
    error = LLMToolError(code)
    error.completion_code = code
    raise error
