"""Apply a confirmed per-user configuration plan.

Issue #3094 (A13.4 setup wizard), part C-1b.  ``apply_user_config_plan``
takes the input document of ``user_config_plan.build_user_config_plan`` and
the plan digest the caller confirmed.  Under the per-user lock it rebuilds
the plan from the current state and writes only when the rebuilt digest is
still the confirmed one; a stale digest refuses with one fixed code and
writes no planned file.

A plan may also carry ``single-ai-mode.json`` when its input has the optional
``single_ai_mode`` field, and ``formal-review.json`` when it has the optional
``formal_review`` field; each is written under the same target, lock and
digest checks as the two base files.

Writes go through ``project_atomic_write.write_project_file`` (an exclusive
0600 temporary file in the destination directory, synced and renamed), so
each target holds either its old bytes or its planned bytes.  A file the plan
reports as ``keep`` is never touched and no progress file is kept.  ``config.yaml`` is only ever
created: it is linked into place, so a file that appeared since the plan makes
the apply refuse and stays as it is.  The lock
is ``project_registry_lock.acquire_registry_lock`` on the per-user
configuration directory; when that directory or one of its parents is
absent, each is created exclusively as an owner-only (0700) directory first.

Every refusal the plan can raise leaves unchanged.  Any other failure,
including a changed digest, a lock refusal, a symlinked target or a write
failure, becomes one of the module's fixed apply codes.  The module prints
nothing; the returned result names each planned file and what was done to it.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import stat

from . import project_atomic_write, project_registry_lock, user_config_places_plan, user_config_plan

# Codes this module defines.
USER_CONFIG_APPLY_FAILED = 'USER_CONFIG_APPLY_FAILED'
USER_CONFIG_APPLY_DIGEST_MISMATCH = 'USER_CONFIG_APPLY_DIGEST_MISMATCH'

OWN_CODES = frozenset((USER_CONFIG_APPLY_FAILED,
                       USER_CONFIG_APPLY_DIGEST_MISMATCH))


class UserConfigApplyError(ValueError):
    """An apply refusal carrying one fixed ``code`` and no value or path."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AppliedFile:
    """One planned file and what apply did: created, updated or kept."""

    name: str
    action: str


@dataclass(frozen=True)
class UserConfigApplyResult:
    """The per-file outcomes and the digest the apply was confirmed against."""

    files: tuple
    plan_digest: str


def _refuse(code=USER_CONFIG_APPLY_FAILED):
    return UserConfigApplyError(code)


def _leaving(error):
    """Return the refusal that leaves for ``error``.

    An apply refusal is returned unchanged, a plan refusal with a code in the
    plan module's closed set is returned unchanged, and every other failure
    becomes ``USER_CONFIG_APPLY_FAILED``.
    """
    if isinstance(error, UserConfigApplyError):
        return error
    try:
        known = user_config_plan._passthrough(error)
    except Exception:
        known = None
    if known is not None:
        return known
    return _refuse()


def _digest_matches(planned, confirmed):
    """Return whether ``confirmed`` is exactly the rebuilt plan digest."""
    return type(confirmed) is str and confirmed == planned


def _missing_directories(path):
    """Return the absent ancestors of ``path``, nearest first.

    Walking upwards stops at the first entry that exists.  A chain that
    reaches the root without finding one, an existing entry that is not a
    directory and a symlink whose target is not a directory refuse with the
    fixed apply code.  Nothing is created here.
    """
    missing = []
    current = Path(path)
    while True:
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            missing.append(current)
            parent = current.parent
            if parent == current:
                raise _refuse() from None
            current = parent
            continue
        except OSError:
            raise _refuse() from None
        if stat.S_ISLNK(info.st_mode):
            try:
                target = os.stat(current)
            except OSError:
                raise _refuse() from None
            if not stat.S_ISDIR(target.st_mode):
                raise _refuse()
        elif not stat.S_ISDIR(info.st_mode):
            raise _refuse()
        return missing


def _create_missing_directories(path):
    """Create every absent ancestor of ``path``, outermost first.

    Each directory is created exclusively and owner-only by
    ``create_project_directory``; an entry that appears in the meantime makes
    that call refuse rather than adopt it.
    """
    for directory in reversed(_missing_directories(path)):
        project_atomic_write.create_project_directory(directory)


def _prepare_directory(directory):
    """Return ``directory``, creating it and any absent parents when missing.

    An existing entry is never adopted by ``create_project_directory``.  A
    symlink, a non-directory or a creation failure refuses with the fixed
    apply code; the lock then applies its own ownership and mode rules.
    """
    path = Path(directory)
    try:
        link = path.is_symlink()
        exists = path.exists()
    except OSError:
        raise _refuse() from None
    if link:
        raise _refuse()
    if not exists:
        try:
            _create_missing_directories(path)
        except project_atomic_write.ProjectWriteError:
            raise _refuse() from None
    try:
        is_directory = path.is_dir()
    except OSError:
        is_directory = False
    if not is_directory:
        raise _refuse()
    return path


def _check_target(directory, name):
    """Refuse a target that is not a regular file inside ``directory``.

    The name is one of the plan's fixed file names, the directory itself is a
    real (non-symlink) directory, the target's parent resolves to it and the
    target, when present, is a regular non-symlink file.  A present
    ``config.yaml`` always refuses.  Nothing is written.
    """
    if (name not in user_config_plan.PLANNED_FILES and
            name not in (user_config_plan.SINGLE_AI_MODE_FILE,
                         user_config_plan.REVIEWERS_FILE,
                         user_config_plan.CODEX_FILE,
                         user_config_plan.FORMAL_REVIEW_FILE) and
            not user_config_places_plan.is_planned_file_name(name)):
        raise _refuse()
    base = os.path.realpath(os.fspath(directory))
    if os.path.islink(os.fspath(directory)) or not os.path.isdir(base):
        raise _refuse()
    path = os.path.join(base, name)
    if os.path.dirname(os.path.realpath(path)) != base:
        raise _refuse()
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        raise _refuse() from None
    if not stat.S_ISREG(info.st_mode) or name == user_config_plan.CODEX_FILE:
        # A present config.yaml is the user's own and is never replaced.
        raise _refuse()


def _create_only(path, raw):
    """Write ``raw`` to ``path`` atomically; a present ``path`` refuses."""
    temporary = path.with_name('.config.' + secrets.token_hex(12))
    project_atomic_write.write_project_file(temporary, raw)
    try:
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def _write_plan(directory, plan):
    """Write the planned new or changed files and return the per-file result."""
    actionable = tuple(item for item in plan.files if item.action != 'keep')
    # Preflight every target before the first write: a symlinked or otherwise
    # unusable target refuses without a partial set.
    for item in actionable:
        _check_target(directory, item.name)

    results = []
    for item in plan.files:
        if item.action == 'keep':
            results.append(AppliedFile(item.name, 'kept'))
            continue
        # Recheck immediately before the write so a target swapped for a link
        # after the preflight is still refused.
        _check_target(directory, item.name)
        if item.action == 'create':
            outcome = 'created'
        elif item.action == 'update':
            outcome = 'updated'
        else:
            raise _refuse()
        write = (_create_only if item.name == user_config_plan.CODEX_FILE
                 else project_atomic_write.write_project_file)
        write(Path(directory) / item.name, item.planned_bytes)
        results.append(AppliedFile(item.name, outcome))
    return UserConfigApplyResult(tuple(results), plan.plan_digest)


def apply_user_config_plan(input_bytes, plan_digest, *, env, home):
    """Apply the plan for ``input_bytes`` when it still matches ``plan_digest``.

    ``input_bytes`` and the ``env``/``home`` inputs are the ones accepted by
    ``build_user_config_plan``.  ``plan_digest`` is the digest of the plan the
    caller confirmed.  The plan is rebuilt once to reject an already-stale
    digest before any directory or lock is created, and again under the
    per-user lock before any planned file is written.

    A plan refusal leaves unchanged.  A stale digest refuses with
    ``USER_CONFIG_APPLY_DIGEST_MISMATCH``; every other apply failure refuses
    with ``USER_CONFIG_APPLY_FAILED``.  Nothing is printed.
    """
    try:
        plan = user_config_plan.build_user_config_plan(
            input_bytes, env=env, home=home)
        if not _digest_matches(plan.plan_digest, plan_digest):
            raise _refuse(USER_CONFIG_APPLY_DIGEST_MISMATCH)
        directory, _source = user_config_plan._resolve_directory(env, home)
        _prepare_directory(directory)
    except Exception as error:
        raise _leaving(error) from None

    try:
        with project_registry_lock.acquire_registry_lock(directory):
            rebuilt = user_config_plan.build_user_config_plan(
                input_bytes, env=env, home=home)
            if not _digest_matches(rebuilt.plan_digest, plan_digest):
                raise _refuse(USER_CONFIG_APPLY_DIGEST_MISMATCH)
            return _write_plan(directory, rebuilt)
    except Exception as error:
        raise _leaving(error) from None


#: Short alias for callers that name the operation rather than the plan half.
apply_user_config = apply_user_config_plan


__all__ = [
    'AppliedFile',
    'OWN_CODES',
    'USER_CONFIG_APPLY_DIGEST_MISMATCH',
    'USER_CONFIG_APPLY_FAILED',
    'UserConfigApplyError',
    'UserConfigApplyResult',
    'apply_user_config',
    'apply_user_config_plan',
]
