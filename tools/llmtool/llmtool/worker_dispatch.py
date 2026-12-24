"""Fail-closed Owner worker dispatch policy and TaskStore audit helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sysconfig
import uuid

from .errors import LLMToolError
from .config import RepositoryConfigError, _read_yaml, repository_config, user_config_path
from . import artifact_manifest
from . import trust
from .own_repository_trust import load_own_repository_trust
from . import role_timeout
from . import start_failure
from .user_config_paths import UserConfigDirError, user_config_dir

POLICY_SCHEMA_VERSION = 1
MAX_POLICY_BYTES = 64 * 1024
MAX_AUDIT_ENTRIES = 64
MAX_REPAIR_PER_ASSIGNMENT = 1
MAX_RECOVERY_PER_ASSIGNMENT = 1
WORKERS = frozenset((
    'codex-developer', 'claude-developer', 'opencode-developer', 'agy',
    'company-gw', 'gw-agent', 'claude-reviewer', 'codex-reviewer', 'agy-reviewer',
))
# #1502 WP-E (E9): the gw Agent route's worker id is gw-agent. Its old id is a
# retired alias. Stored Task records, ledgers, receipts and monitor inputs that
# carry it still read as gw-agent through stored_worker_id(), the one place
# that maps it; a new evaluation naming it is refused WORKER_ID_RETIRED_ALIAS.
RETIRED_WORKER_ALIASES = {'company-gw-agent': 'gw-agent'}


def stored_worker_id(value):
    """Return the current worker id for one id read from a stored record.

    Read path only: never use it to accept a retired id on a new dispatch.
    Anything that is not a retired alias, including a non-string, is returned
    unchanged so the caller's own validation still applies."""
    if type(value) is str:
        return RETIRED_WORKER_ALIASES.get(value, value)
    return value
# #1502 WP-B: the AI Debug routes have their own keys. A policy file written
# before them (exactly WORKERS) still parses; a debug key it lacks is refused
# with WORKER_POLICY_ENTRY_MISSING. A file with only one debug key is invalid.
DEBUG_WORKERS = frozenset(('codex-debug', 'claude-debug'))
DISPATCH_STATES = frozenset(('ALLOWED', 'PAUSED', 'OWNER_ASSIGNMENT_ONLY'))
AUDIT_ACTIONS = frozenset((
    'DISPATCH', 'RETRY', 'REASSIGN', 'RECOVERY', 'REPAIR',
    'TIMEOUT_CONTINUATION', 'REVIEWER_HANDOFF', 'REVIEWER_RETRY',
    'COMMITTED_RESULT_CARRY', 'ROLE_TIMEOUT_RETRY', 'START_RETRY',
))
# #2188 design section 3: at most this many ALLOWED START_RETRY entries per Task.
MAX_START_RETRIES_PER_TASK = 2
# #1019 A11 row 41: a ROLE_TIMEOUT_RETRY entry names the writer that made it.
RETRY_PHASES = frozenset(('TRANSITION', 'ADAPTER'))
MAX_TIMEOUT_CONTINUATIONS_PER_TASK = 1  # default; policy.json timeout_continuation_max (#1815)
# SHA-256 of an empty diff: the recorded no-write evidence of a role timeout.
_EMPTY_DIFF_SHA256 = hashlib.sha256(b'').hexdigest()
MAX_COMMITTED_CARRIES = 1  # per Developer assignment (#1148)
# #2793 (Owner, 2026-12-23): in an installed copy a row may say that the user
# decided it on this machine. Both values together, or the row is invalid.
LOCAL_SETTING_DECIDED_BY = 'User'
LOCAL_SETTING_EVIDENCE = 'local-setting'
_LOCAL_SETTING_STATES = ('PAUSED', 'ALLOWED')


def _user_policy_path(environ=None, home=None):
    """Return the per-user policy location, or None when there is none to name.

    The directory comes from user_config_paths.user_config_dir with the given
    environment and home, by default the process's own. A relative or empty
    XDG_CONFIG_HOME, or a relative home, names no per-user location, so no file
    is ever selected relative to the working directory.
    """
    if environ is None:
        environ = os.environ
    if home is None:
        home = environ.get('HOME') or os.path.expanduser('~')
    try:
        directory = user_config_dir(environ, home)
    except UserConfigDirError:
        return None
    if not os.path.isabs(directory):
        return None
    return Path(directory) / 'worker-dispatch.json'


_PACKED_MANIFEST_NAME = 'artifact-manifest.json'
_PACKED_WORKER_DISPATCH_REL = 'python/llmtool/worker_dispatch.py'
_MAX_PACKED_MANIFEST_BYTES = 16 * 1024 * 1024


def _is_packed_tree_layout(package_dir):
    """True only when ``package_dir`` sits inside a manifest-verified packed npm tree."""
    try:
        if package_dir.name != 'llmtool' or package_dir.parent.name != 'python':
            return False
        manifest_path = package_dir.parent.parent / _PACKED_MANIFEST_NAME
        info = manifest_path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return False
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(manifest_path, flags)
        try:
            fd_info = os.fstat(fd)
            if (not stat.S_ISREG(fd_info.st_mode) or
                    fd_info.st_size > _MAX_PACKED_MANIFEST_BYTES):
                return False
            chunks = []
            remaining = _MAX_PACKED_MANIFEST_BYTES + 1
            while remaining:
                chunk = os.read(fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b''.join(chunks)
        finally:
            os.close(fd)
        if len(raw) > _MAX_PACKED_MANIFEST_BYTES:
            return False
        parsed = artifact_manifest._parse_manifest(raw)
        if type(parsed) is not list:
            return False
        return any(entry[0] == _PACKED_WORKER_DISPATCH_REL for entry in parsed)
    except Exception:  # undecidable layout: fail closed as a source checkout
        return False


def _installed_layout():
    """True only when this module is positively an installed copy.

    An installed copy is either:
    - a ``purelib`` or ``platlib`` install whose package directory is
      ``llmtool`` directly under the interpreter's ``purelib`` or ``platlib``
      directory; or
    - a packed npm tree whose package directory is ``python/llmtool`` under a
      tree root carrying a regular, non-symlink ``artifact-manifest.json``
      (written by ``pack_manifest.write_manifest``) that parses as a canonical
      artifact manifest and lists ``python/llmtool/worker_dispatch.py``.

    It does not look at any policy file. Anything that cannot be decided (a
    sysconfig error, an unusable path, a missing, symlinked, unreadable or
    invalid manifest) and any other place, including an editable install that
    runs from the source tree, counts as the source checkout (fail closed).
    """
    try:
        package_dir = Path(os.path.realpath(Path(__file__).resolve().parent))
        if _is_packed_tree_layout(package_dir):
            return True
        for name in ('purelib', 'platlib'):
            root = sysconfig.get_path(name)
            if (type(root) is str and root and
                    Path(os.path.realpath(root)) / 'llmtool' == package_dir):
                return True
    except Exception:  # undecidable layout: fail closed as a source checkout
        return False
    return False


def _checkout_policy_path():
    """Return the source-checkout policy path, or None for an installed layout.

    In this repository that file is the sole source of Owner dispatch authority;
    a per-user file is only ever admitted beside an identical copy of it.
    """
    if _installed_layout():
        return None
    module = Path(__file__).resolve()
    return Path(os.path.abspath(module.parent.parent / 'worker-dispatch.json'))


def _policy_candidates(environ=None, home=None):
    """List policy locations for this actual module layout, in authority order."""
    module = Path(__file__).resolve()
    user_policy = (_user_policy_path() if environ is None
                   else _user_policy_path(environ, home))
    source_policy = module.parent.parent / 'worker-dispatch.json'
    package_policy = module.parent / 'worker-dispatch.json'
    installed_policy = Path(sysconfig.get_path('data')) / 'llmtool' / 'worker-dispatch.json'
    result = []
    for candidate in (user_policy, source_policy, package_policy, installed_policy):
        if candidate is not None and os.path.lexists(candidate):
            absolute = Path(os.path.abspath(candidate))
            if absolute not in result:
                result.append(absolute)
    return result


def _policy_path(environ=None, home=None):
    """Choose the per-user file, else the source or installed file for this layout."""
    module = Path(__file__).resolve()
    user_policy = (_user_policy_path() if environ is None
                   else _user_policy_path(environ, home))
    source_policy = module.parent.parent / 'worker-dispatch.json'
    package_policy = module.parent / 'worker-dispatch.json'
    installed_policy = Path(sysconfig.get_path('data')) / 'llmtool' / 'worker-dispatch.json'
    for candidate in (user_policy, source_policy, package_policy, installed_policy):
        if candidate is not None and os.path.lexists(candidate):
            return Path(os.path.abspath(candidate))
    # Keep the path for the detected layout. A later missing-file check must fail
    # closed instead of falling back to a stale copy from another layout.
    return Path(os.path.abspath(source_policy))


_DEFAULT_POLICY_PATH = _policy_path()
_POLICY_PATH = _DEFAULT_POLICY_PATH
# The per-user location that startup selection looked at, whether or not a file
# was there. A supplied home naming this same location is this process's own.
_STARTUP_USER_POLICY_PATH = _user_policy_path()


def _selected_policy_paths(environ=None, home=None):
    """Return the (selected, default) policy paths for a home and environment.

    The process's own location, also when supplied explicitly, keeps the path
    selected at startup: a per-user file added or removed since then must give
    the same decision through both entry points. Any other location is selected
    now, as a process started with it would.
    """
    if environ is None or _user_policy_path(environ, home) == _STARTUP_USER_POLICY_PATH:
        return _POLICY_PATH, _DEFAULT_POLICY_PATH
    selected = _policy_path(environ, home)
    return selected, selected


def _own_repository_config(home=None):
    """Return llmtool's own repository identity, ignoring any project selection.

    Same result shape and refusals as config.repository_config with no project
    selected, but the trust is read through load_own_repository_trust, so a
    selected project's repository is never consulted. An unreadable own trust
    raises RepositoryConfigError; there is no fallback to the selected project.
    """
    path = user_config_path(home)
    try:
        user = _read_yaml(path, "user config") if os.path.lexists(path) else {}
    except LLMToolError:
        raise RepositoryConfigError("TRUST_REPOSITORY_CONFIG_INVALID") from None
    if "repository" in user:
        raise RepositoryConfigError("TRUST_LEGACY_REPOSITORY_CONFIG")
    try:
        repository = load_own_repository_trust(home).repository
        approval_refs = repository["approval_refs"]
        return {
            "slug": repository["slug"],
            "dispatch_issue": approval_refs["worker_dispatch_issue"],
            "dispatch_evidence_pr": approval_refs["worker_dispatch_evidence_pr"],
        }
    except trust.TrustError as error:
        raise RepositoryConfigError(error.code) from None
    except LLMToolError:
        raise RepositoryConfigError("TRUST_REPOSITORY_CONFIG_INVALID") from None
    except (KeyError, TypeError, AttributeError):
        raise RepositoryConfigError("TRUST_REPOSITORY_CONFIG_INVALID") from None


def _dispatch_repository(home=None):
    """Return the repository whose Owner references the dispatch gate accepts.

    With no project selected this is exactly repository_config, as on main
    (same call, so a stand-in for it keeps working). With a project selected it
    is llmtool's own repository (#2793): Owner dispatch authority never moves
    to the selected project's repository. ``home`` None means the process's own.
    """
    if os.environ.get(trust.PROJECT_ENV) is None:
        return repository_config() if home is None else repository_config(home)
    return _own_repository_config(home)


# The Owner's standing decision on the home LLM (gw-agent): the Issue whose link
# a PM pause cites, and the comment on it that allows the Worker. The repository
# is never written here; it comes from llmtool's own trusted settings.
_GW_AGENT_DECISION_ISSUE = 120
_GW_AGENT_DECISION_COMMENT = 6760670167


def _gw_agent_refs(slug):
    """Return the (paused, allowed) fixed gw-agent links in the repository ``slug``."""
    paused = 'https://github.com/' + slug + '/issues/' + str(_GW_AGENT_DECISION_ISSUE)
    return paused, paused + '#issuecomment-' + str(_GW_AGENT_DECISION_COMMENT)


class _ReferencePatterns(tuple):
    """The (owner comment, policy evidence) patterns of one trusted repository.

    ``gw_agent_refs`` holds the fixed gw-agent links of that same repository, so
    the parser can never take them from anywhere else.
    """

    def __new__(cls, patterns, gw_agent_refs):
        self = super().__new__(cls, patterns)
        self.gw_agent_refs = gw_agent_refs
        return self


def _build_reference_patterns(repository=None):
    """Build exact evidence references from validated trusted user config."""
    if repository is None:
        repository = _dispatch_repository()
    slug = re.escape(repository['slug'])
    dispatch_issue = repository['dispatch_issue']
    evidence_pr = repository['dispatch_evidence_pr']
    return _ReferencePatterns((
        re.compile(r'https://github\.com/' + slug + r'/issues/' + str(dispatch_issue)
                   + r'#issuecomment-[1-9][0-9]*\Z'),
        re.compile(r'https://github\.com/' + slug + r'/(?:issues/' + str(dispatch_issue)
                   + r'|pull/' + str(evidence_pr)
                   + r')(?:#issuecomment-[1-9][0-9]*)?\Z'),
    ), _gw_agent_refs(repository['slug']))


def owner_comment_ref():
    """Return the current trust-bound owner assignment reference pattern."""
    return _build_reference_patterns()[0]


_TASK_ID = re.compile(r'[0-9a-f]{32}\Z')
_GITHUB_POLICY_LINK = re.compile(
    r'https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100})'
    r'/(?:issues|pull)/[1-9][0-9]*(?:#issuecomment-[1-9][0-9]*)?\Z'
)
_UNSET = object()
_DEFAULT_DENIED_MESSAGE = 'worker dispatch denied; details omitted'
_DENIED_CODE_RE = re.compile(r'[A-Z0-9_]{1,64}\Z')


class WorkerDispatchDenied(LLMToolError):
    """A worker dispatch was denied or could not be durably audited."""

    def __init__(self, code, message=None):
        if message is None:
            if type(code) is str and _DENIED_CODE_RE.fullmatch(code) is not None:
                message = f'{_DEFAULT_DENIED_MESSAGE} ({code})'
            else:
                message = _DEFAULT_DENIED_MESSAGE
        super().__init__(message)
        self.dispatch_code = code


@dataclass(frozen=True)
class PolicyDecision:
    worker_key: str
    allowed: bool
    reason_code: str
    policy_sha256: str | None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _is_local_setting_row(key, worker):
    """True for a row the user decided on this machine; installed copies only.

    OWNER_ASSIGNMENT_ONLY is never a local setting, and gw-agent (the home LLM)
    may only be paused by one. The caller still checks date, reason and any
    assignment rows, and decides the layout.
    """
    return (type(worker) is dict and
            worker.get('decided_by') == LOCAL_SETTING_DECIDED_BY and
            worker.get('evidence') == LOCAL_SETTING_EVIDENCE and
            worker.get('dispatch') in _LOCAL_SETTING_STATES and
            (key != 'gw-agent' or worker.get('dispatch') == 'PAUSED'))


def _is_fixed_gw_agent_row(key, worker, patterns):
    """True for the PM pause or the Owner permission of the fixed gw-agent decision.

    The links are those of the trusted repository in ``patterns``. Without trust
    settings (``patterns`` is None) there is no fixed link, so no such row.
    """
    refs = getattr(patterns, 'gw_agent_refs', None)
    if key != 'gw-agent' or type(worker) is not dict or refs is None:
        return False
    paused_ref, allowed_ref = refs
    return ((worker.get('dispatch'), worker.get('decided_by'), worker.get('evidence')) in
            (('PAUSED', 'PM', paused_ref), ('ALLOWED', 'Owner', allowed_ref)))


def _own_trust_file_missing(home=None):
    """True when llmtool's own trust.json is absent in a non-group/world-writable dir.

    trust._read_trust_bytes checks that <home>/.config/llmtool is mode 0o700
    before opening trust.json, so a normal 0o755 user config directory without
    trust.json raises TRUST_DIRECTORY_NOT_PRIVATE instead of TRUST_MISSING.
    An existing trust.json (or symlink) or a group/world-writable directory
    still refuses.
    """
    if (os.name != 'posix' or not hasattr(os, 'geteuid') or
            not hasattr(os, 'O_DIRECTORY') or not hasattr(os, 'O_NOFOLLOW')):
        return False
    uid = os.geteuid()
    if home is None:
        try:
            home = trust.pwd.getpwuid(uid).pw_dir
        except (KeyError, OSError):
            return False
    if type(home) is not str or not os.path.isabs(home):
        return False
    config_dir = os.path.join(home, '.config', 'llmtool')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(config_dir, flags)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or
                (stat.S_IMODE(info.st_mode) & 0o022)):
            return False
        try:
            os.stat('trust.json', dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False
    finally:
        os.close(fd)


def _reference_patterns_for_layout(home=None, installed=None):
    """Return reference patterns from llmtool's trust, or None if missing in an installed copy."""
    if installed is None:
        installed = _installed_layout()
    try:
        repository = _dispatch_repository() if home is None else _dispatch_repository(home)
        return _build_reference_patterns(repository)
    except RepositoryConfigError as error:
        if installed and (error.code == 'TRUST_MISSING' or
                          (error.code == 'TRUST_DIRECTORY_NOT_PRIVATE' and
                           _own_trust_file_missing(home))):
            return None
        raise


def _paused_evidence_matches(evidence, policy_evidence_ref):
    """True when evidence is a valid policy link for a PAUSED row.

    When ``policy_evidence_ref`` is present, the link must match the trusted
    repository's exact policy evidence pattern. When llmtool's own trust file
    is missing in an installed copy (``policy_evidence_ref`` is None), a
    well-formed GitHub issue or pull-request link is accepted for PAUSED rows
    so that setup's paused template stays valid.
    """
    if type(evidence) is not str:
        return False
    if policy_evidence_ref is not None:
        return policy_evidence_ref.fullmatch(evidence) is not None
    match = _GITHUB_POLICY_LINK.fullmatch(evidence)
    return match is not None and match.group(1).split('/', 1)[1] not in ('.', '..')


def _parse_policy(raw, patterns=_UNSET):
    """Return the policy in ``raw``; any invalid row refuses the whole file.

    Who may decide a row depends on the layout, as _installed_layout() finds it:

    - Source checkout, and any layout that cannot be decided: the Owner only,
      with a link to the trusted repository's policy evidence, plus the fixed
      gw-agent rows, whose links are in that same repository. A local-setting
      row is invalid, so the checkout's policy file stays the only authority
      there.
    - Installed copy: the same linked rows, and also the user of this machine.
      Such a row has decided_by ``User`` and evidence ``local-setting``, both
      together, and is PAUSED or ALLOWED. OWNER_ASSIGNMENT_ONLY and every
      assignment row still need their links. gw-agent (the home LLM) may only
      be paused: a local ALLOWED row for it is invalid here, and evaluate_for
      refuses the fixed linked ALLOWED row, which stays readable.
    - Installed copy with no trust file of llmtool (TRUST_MISSING): the gate
      decides without the trust file. A local-setting row counts as above, and
      a row that cites a link may only pause (the paused rows that setup
      writes stay valid with their link); any row with a link that allows a
      Worker or needs an assignment, including gw-agent, is invalid and refuses
      the whole file, because nobody can check the link. There is no fixed
      gw-agent link either, so a PM pause of it is invalid. Only a missing trust
      file counts: an unreadable, malformed, unsafe or legacy trust config still
      refuses.
    """
    installed = _installed_layout()
    if patterns is _UNSET:
        patterns = _reference_patterns_for_layout(installed=installed)
    if patterns is None and not installed:
        raise ValueError('trust patterns required')
    owner_comment_ref, policy_evidence_ref = (
        patterns if patterns is not None else (None, None))
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if (type(value) is not dict or set(value) != {'schema_version', 'workers'} or
            type(value.get('schema_version')) is not int or
            value['schema_version'] != POLICY_SCHEMA_VERSION or
            type(value.get('workers')) is not dict or
            set(value['workers']) not in (WORKERS, WORKERS | DEBUG_WORKERS)):
        raise ValueError('invalid policy shape')
    for key, worker in value['workers'].items():
        # Keep the current Owner-authored v1 file shape. The Owner label is
        # provenance only; dispatch authority comes from the exact switch and,
        # where required, an exact task/ref row.
        is_local_setting = installed and _is_local_setting_row(key, worker)
        is_fixed_gw_agent = _is_fixed_gw_agent_row(key, worker, patterns)
        assignments = worker.get('owner_assignments') if type(worker) is dict else None
        if type(worker) is dict and 'owner_assignments' not in worker:
            assignments = []
        if (type(worker) is not dict or
                set(worker) not in (
                    {'dispatch', 'decided_by', 'decided_at', 'reason', 'evidence'},
                    {'dispatch', 'decided_by', 'decided_at', 'reason', 'evidence',
                     'owner_assignments'},
                ) or
                (worker.get('decided_by') != 'Owner' and not is_local_setting and
                 not is_fixed_gw_agent) or
                worker.get('dispatch') not in DISPATCH_STATES or
                (patterns is None and not is_local_setting and
                 worker.get('dispatch') != 'PAUSED') or
                type(worker.get('decided_at')) is not str or
                type(worker.get('reason')) is not str or
                not worker['reason'] or len(worker['reason']) > 512 or
                type(worker.get('evidence')) is not str or
                (not _paused_evidence_matches(worker['evidence'], policy_evidence_ref) and
                 not is_local_setting and not is_fixed_gw_agent) or
                type(assignments) is not list or
                any(type(assignment) is not dict or
                    set(assignment) != {'task_id', 'owner_assignment_ref'} or
                    type(assignment.get('task_id')) is not str or
                    _TASK_ID.fullmatch(assignment['task_id']) is None or
                    type(assignment.get('owner_assignment_ref')) is not str or
                    owner_comment_ref is None or
                    owner_comment_ref.fullmatch(assignment['owner_assignment_ref']) is None
                    for assignment in assignments) or
                len({(assignment['task_id'], assignment['owner_assignment_ref'])
                     for assignment in assignments}) != len(assignments)):
            raise ValueError('invalid worker policy')
        if key == 'gw-agent':
            # #2793: an Owner pause may cite the trusted repository's own policy
            # evidence, as every other worker does. This admits PAUSED only.
            is_repository_paused = (
                worker.get('dispatch') == 'PAUSED' and
                worker.get('decided_by') == 'Owner' and
                _paused_evidence_matches(worker.get('evidence'), policy_evidence_ref))
            if not (is_fixed_gw_agent or is_repository_paused or is_local_setting):
                raise ValueError('gw-agent requires the exact paused or Owner-authorized entry')
        if date.fromisoformat(worker['decided_at']).isoformat() != worker['decided_at']:
            raise ValueError('invalid decision date')
    return value


def _read_policy_file(path):
    before_path = path.lstat()
    if stat.S_ISLNK(before_path.st_mode):
        raise ValueError('policy symlink')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_size < 2 or before.st_size > MAX_POLICY_BYTES):
            raise ValueError('invalid policy file')
        chunks = []
        remaining = MAX_POLICY_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(4096, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b''.join(chunks)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    after_path = path.lstat()
    identity = lambda info: (info.st_dev, info.st_ino, info.st_mode,
                             info.st_nlink, info.st_size, info.st_mtime_ns,
                             info.st_ctime_ns)
    if (len(raw) > MAX_POLICY_BYTES or identity(before) != identity(after) or
            (before.st_dev, before.st_ino) != (after_path.st_dev, after_path.st_ino)):
        raise RuntimeError('policy changed')
    return raw


def evaluate(worker_key, owner_assignment_ref=None, task_id=None):
    """Read the one policy for the detected layout on every call; never cache decisions."""
    return evaluate_for(worker_key, owner_assignment_ref, task_id,
                        home=None, environ=None)


def evaluate_for(worker_key, owner_assignment_ref=None, task_id=None, *, home, environ):
    """Return the decision a dispatcher with this home and environment would make.

    ``home`` (an absolute path) and ``environ`` (a mapping) name the trust file
    and the per-user policy location. Both None means the process's own values:
    its trusted repository and the policy path selected when it started, which
    is how ``evaluate`` calls this. Supplied values that name the process's own
    per-user location keep that startup-selected path too. Read-only; no process
    state is changed.
    """
    if (home is None) != (environ is None):
        raise ValueError('home and environ must be given together')
    own_process = home is None
    if not own_process:
        home = os.fspath(home)
    try:
        patterns = _reference_patterns_for_layout(None if own_process else home)
    except LLMToolError:
        key = worker_key if type(worker_key) is str else 'unknown'
        return PolicyDecision(key, False, 'WORKER_REPOSITORY_CONFIG_INVALID', None)
    if type(worker_key) is not str or re.fullmatch(r'[a-z][a-z0-9-]{0,63}', worker_key) is None:
        key = 'unknown'
        return PolicyDecision(key, False, 'WORKER_KEY_INVALID', None)
    if worker_key in RETIRED_WORKER_ALIASES:
        # A retired id is never a new dispatch key, whatever the policy says;
        # RETIRED_WORKER_ALIASES names its replacement (#1502 WP-E).
        return PolicyDecision(worker_key, False, 'WORKER_ID_RETIRED_ALIAS', None)
    digest = None
    path, default_path = _selected_policy_paths(environ, home)
    try:
        # In the source-checkout layout the checkout policy must exist on every
        # call, whichever file was selected; a per-user file never stands in for
        # it. An installed layout has no checkout policy, so a valid per-user
        # file may decide alone there.
        checkout = _checkout_policy_path() if path == default_path else None
        checkout_raw = _read_policy_file(checkout) if checkout is not None else None
        raw = checkout_raw if checkout == path else _read_policy_file(path)
        if checkout_raw is not None and checkout_raw != raw:
            return PolicyDecision(worker_key, False, 'WORKER_POLICY_AMBIGUOUS', None)
        # A per-user file, the source copy and an installed data-file copy can
        # exist together. The first one is read; any copy that differs from it
        # fails closed. With no per-user file, the source policy comes first and
        # an isolated wheel install has only the sys.prefix data-file.
        if path == default_path:
            for candidate in (_policy_candidates() if own_process
                              else _policy_candidates(environ, home)):
                if candidate != path and _read_policy_file(candidate) != raw:
                    return PolicyDecision(worker_key, False,
                                          'WORKER_POLICY_AMBIGUOUS', None)
        digest = hashlib.sha256(raw).hexdigest()
        policy = _parse_policy(raw, patterns)
    except FileNotFoundError:
        return PolicyDecision(worker_key, False, 'WORKER_POLICY_MISSING', None)
    except RuntimeError:
        return PolicyDecision(worker_key, False, 'WORKER_POLICY_CHANGED', None)
    except (OSError, UnicodeError, ValueError, TypeError):
        return PolicyDecision(worker_key, False, 'WORKER_POLICY_INVALID', digest)

    if worker_key not in WORKERS | DEBUG_WORKERS:
        return PolicyDecision(worker_key, False, 'WORKER_UNKNOWN', digest)
    if worker_key not in policy['workers']:
        return PolicyDecision(worker_key, False, 'WORKER_POLICY_ENTRY_MISSING', digest)
    state = policy['workers'][worker_key]['dispatch']
    if state == 'ALLOWED' and worker_key == 'gw-agent' and _installed_layout():
        # #2793: the home LLM is not offered in an installed copy. Its row is
        # refused whatever it cites; the other rows of the file still decide.
        return PolicyDecision(worker_key, False, 'WORKER_POLICY_INVALID', digest)
    if state == 'ALLOWED':
        return PolicyDecision(worker_key, True, 'OWNER_POLICY_ALLOWED', digest)
    if state == 'OWNER_ASSIGNMENT_ONLY':
        assignments = policy['workers'][worker_key].get('owner_assignments', [])
        if (type(task_id) is str and _TASK_ID.fullmatch(task_id) is not None and
                type(owner_assignment_ref) is str and
                patterns[0].fullmatch(owner_assignment_ref) is not None and
                {'task_id': task_id, 'owner_assignment_ref': owner_assignment_ref} in assignments):
            return PolicyDecision(worker_key, True, 'OWNER_ASSIGNMENT_MATCHED', digest)
        return PolicyDecision(worker_key, False, 'OWNER_ASSIGNMENT_REQUIRED', digest)
    return PolicyDecision(worker_key, False, 'OWNER_PAUSED', digest)


def timeout_continuation_max():
    """#1815 T3: policy.json timeout_continuation_max (default 1); None if policy is unreadable."""
    from . import repair_policy
    try:
        return repair_policy.load_policy().get('timeout_continuation_max',
                                                MAX_TIMEOUT_CONTINUATIONS_PER_TASK)
    except LLMToolError:
        return None


def audit_entry(decision, action, *, binding=None, authorization_id=None, retry_phase=None):
    if type(action) is not str or action not in AUDIT_ACTIONS:
        raise WorkerDispatchDenied('WORKER_DISPATCH_ACTION_INVALID')
    # #1019 A11 row 41: ROLE_TIMEOUT_RETRY needs its phase; no other action has one.
    # A transition entry never carries an authorization_id.
    if action == 'ROLE_TIMEOUT_RETRY':
        if (type(retry_phase) is not str or retry_phase not in RETRY_PHASES or
                (retry_phase == 'TRANSITION' and authorization_id is not None)):
            raise WorkerDispatchDenied('WORKER_DISPATCH_ACTION_INVALID')
    elif retry_phase is not None:
        raise WorkerDispatchDenied('WORKER_DISPATCH_ACTION_INVALID')
    entry = {
        'attempt_id': uuid.uuid4().hex,
        'worker_key': decision.worker_key,
        'action': action,
        'decision': 'ALLOWED' if decision.allowed else 'BLOCKED',
        'reason_code': decision.reason_code,
        'policy_sha256': decision.policy_sha256,
        'at': datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
    }
    if retry_phase is not None:
        entry['retry_phase'] = retry_phase
    if binding is not None:
        if (type(binding) is not dict or set(binding) != set(_AUDIT_BINDING_FIELDS) or
                type(binding['assignment_id']) is not str or
                re.fullmatch(r'[0-9a-f]{32}', binding['assignment_id']) is None or
                type(binding['source_sha']) is not str or
                re.fullmatch(r'[0-9a-f]{40}', binding['source_sha']) is None or
                type(binding['contract_digest']) is not str or
                re.fullmatch(r'[0-9a-f]{64}', binding['contract_digest']) is None):
            raise WorkerDispatchDenied('WORKER_DISPATCH_BINDING_INVALID')
        entry.update(binding)
    if authorization_id is not None:
        if (type(authorization_id) is not str or
                re.fullmatch(r'[0-9a-f]{32}', authorization_id) is None or
                binding is None):
            raise WorkerDispatchDenied('WORKER_DISPATCH_BINDING_INVALID')
        entry['authorization_id'] = authorization_id
    return entry


_AUDIT_BINDING_FIELDS = ('assignment_id', 'source_sha', 'contract_digest')


def _assignment_audit_binding(record, developer):
    """Return the validated Task/Run and D6 source binding for one assignment."""
    task_binding = record.get('task_binding') if type(record) is dict else None
    if type(developer) is not dict or type(task_binding) is not dict:
        return None
    assignment_id = developer.get('assignment_id')
    source_sha = developer.get('source_sha')
    contract_digest = task_binding.get('contract_digest')
    if (type(assignment_id) is not str or re.fullmatch(r'[0-9a-f]{32}', assignment_id) is None or
            type(source_sha) is not str or re.fullmatch(r'[0-9a-f]{40}', source_sha) is None or
            type(contract_digest) is not str or
            re.fullmatch(r'[0-9a-f]{64}', contract_digest) is None):
        return None
    return {'assignment_id': assignment_id, 'source_sha': source_sha,
            'contract_digest': contract_digest}


def _matches_assignment_binding(entry, binding):
    return (type(binding) is dict and
            all(entry.get(field) == binding[field] for field in _AUDIT_BINDING_FIELDS))


def _latest_transition_authorization(record, worker_key, action, binding):
    audit = record.get('dispatch_audit', []) if type(record) is dict else []
    for entry in reversed(audit):
        if (type(entry) is dict and stored_worker_id(entry.get('worker_key')) == worker_key and
                entry.get('action') == action and entry.get('decision') == 'ALLOWED' and
                'authorization_id' not in entry and _matches_assignment_binding(entry, binding) and
                # #1019 A11 row 41: an adapter-phase entry is never a transition.
                (action != 'ROLE_TIMEOUT_RETRY' or entry.get('retry_phase') == 'TRANSITION')):
            return entry.get('attempt_id')
    return None


def _adapter_authorization_block_reason(record, entry):
    """Validate an adapter authorization against its current assignment and transition."""
    if 'authorization_id' not in entry:
        return None
    developer = record.get('developer') if type(record) is dict else None
    binding = _assignment_audit_binding(record, developer)
    if binding is None or not _matches_assignment_binding(entry, binding):
        return 'WORKER_DISPATCH_BINDING_MISMATCH'
    if entry.get('decision') != 'ALLOWED':
        return None
    worker_key = stored_worker_id(entry['worker_key'])
    state_code = _adapter_state_code(record, worker_key)
    if state_code is not None:
        return state_code
    transition_id = _latest_transition_authorization(
        record, worker_key, entry['action'], binding)
    if transition_id != entry.get('authorization_id'):
        return 'WORKER_DISPATCH_TRANSITION_NOT_FOUND'
    audit = record.get('dispatch_audit', [])
    if any(type(previous) is dict and previous.get('decision') == 'ALLOWED' and
           previous.get('authorization_id') == transition_id and
           stored_worker_id(previous.get('worker_key')) == worker_key and
           previous.get('action') == entry['action'] and
           _matches_assignment_binding(previous, binding)
           for previous in audit):
        return 'WORKER_DISPATCH_AUTHORIZATION_CONSUMED'
    return None


def authorize_dispatch(store, task_id, worker_key, action='DISPATCH'):
    """Authorize and durably record one adapter-boundary attempt.

    TaskStore state transitions separately record logical actions such as
    RETRY, RECOVERY, REPAIR and REASSIGN; this record is the final adapter gate.
    """
    if store is None or type(task_id) is not str or not task_id:
        raise WorkerDispatchDenied('WORKER_DISPATCH_AUDIT_UNAVAILABLE')
    try:
        current = store.get(task_id)
    except Exception:
        raise WorkerDispatchDenied('WORKER_DISPATCH_AUDIT_UNAVAILABLE') from None
    developer = current.get('developer') if type(current) is dict else None
    owner_assignment_ref = (developer.get('owner_assignment_ref')
                            if type(developer) is dict else None)
    binding = _assignment_audit_binding(current, developer)
    authorization_id = (_latest_transition_authorization(
        current, worker_key, action, binding) if binding is not None else None)
    decision = evaluate(worker_key, owner_assignment_ref, task_id)
    state_code = _adapter_state_code(current, worker_key)
    if state_code is None and binding is None:
        state_code = 'WORKER_DISPATCH_BINDING_INVALID'
    elif state_code is None and authorization_id is None:
        state_code = 'WORKER_DISPATCH_TRANSITION_NOT_FOUND'
    elif state_code is None and any(type(entry) is dict and entry.get('decision') == 'ALLOWED' and
             entry.get('authorization_id') == authorization_id and
             stored_worker_id(entry.get('worker_key')) == worker_key and
             entry.get('action') == action and
             _matches_assignment_binding(entry, binding)
             for entry in current.get('dispatch_audit', [])):
        state_code = 'WORKER_DISPATCH_AUTHORIZATION_CONSUMED'
    if state_code is not None:
        decision = PolicyDecision(worker_key, False, state_code, decision.policy_sha256)
    # #1019 A11 row 41: the adapter entry of a role retry is always phase ADAPTER,
    # allowed or blocked, with or without a transition found.
    entry = audit_entry(decision, action, binding=binding,
                        authorization_id=authorization_id,
                        retry_phase='ADAPTER' if action == 'ROLE_TIMEOUT_RETRY' else None)
    try:
        append = getattr(store, 'append_dispatch_audit')
        saved = append(task_id, entry, expected={
            'developer': current.get('developer'),
            'dispatch_audit': current.get('dispatch_audit'),
        })
    except WorkerDispatchDenied:
        raise
    except Exception:
        raise WorkerDispatchDenied('WORKER_DISPATCH_AUDIT_UNAVAILABLE') from None
    saved_entry = (saved.get('dispatch_audit', [])[-1]
                   if type(saved) is dict and saved.get('dispatch_audit') else None)
    if (type(saved_entry) is not dict or saved_entry.get('decision') != 'ALLOWED'):
        reason = (saved_entry.get('reason_code') if type(saved_entry) is dict else None)
        raise WorkerDispatchDenied(reason or decision.reason_code)
    return decision


def _adapter_state_code(record, worker_key):
    """Require the durable TaskStore claim to be in the adapter's dispatch phase."""
    if type(record) is not dict:
        return 'WORKER_ASSIGNMENT_NOT_DISPATCHING'
    developer = record.get('developer')
    if type(developer) is not dict:
        return 'WORKER_ASSIGNMENT_NOT_DISPATCHING'
    if worker_key == 'claude-reviewer':
        callback = developer.get('direct_result_callback')
        handoff = callback.get('review_handoff') if type(callback) is dict else None
        if type(handoff) is dict and handoff.get('dispatch_state') == 'DISPATCHING':
            return None
        return 'WORKER_ASSIGNMENT_NOT_DISPATCHING'
    if (developer.get('state') != 'DEVELOPER_DISPATCHING' or
            worker_key_for(developer.get('provider_profile')) != worker_key):
        return 'WORKER_ASSIGNMENT_NOT_DISPATCHING'
    return None


_DEVELOPER_IDENTITY_FIELDS = (
    'assignment_id', 'selection_source', 'provider_profile', 'provider_type',
    'model', 'backend_session_semantics', 'session_id', 'source_sha',
    'source_sha_binding', 'owner_assignment_ref',
)
_PROVIDER_TYPES = {
    'company-gw': 'openai-compatible',
    'codex': 'codex-cli',
    'opencode': 'opencode-cli',
    'claude': 'claude-cli',
    'agy': 'agy-cli',
    'gw-agent': 'gw-agent-cli',
}


def _initial_provider_binding(old_developer, new_developer):
    """Allow the first route identity to be recorded on a pending dispatch only."""
    return (
        old_developer.get('state') in ('DEVELOPER_PENDING', 'DEVELOPER_UNAVAILABLE') and
        new_developer.get('state') == 'DEVELOPER_DISPATCHING' and
        old_developer.get('assignment_id') == new_developer.get('assignment_id') and
        old_developer.get('provider_profile') == new_developer.get('provider_profile') and
        old_developer.get('provider_type') is None and old_developer.get('model') is None and
        new_developer.get('provider_type') == _PROVIDER_TYPES.get(
            new_developer.get('provider_profile')) and
        all(old_developer.get(field) == new_developer.get(field)
            for field in _DEVELOPER_IDENTITY_FIELDS
            if field not in ('provider_type', 'model'))
    )


def _gw_agent_served_model_binding(old_developer, new_developer):
    """Allow only a completed gw-agent result to replace its routing alias."""
    if (type(old_developer) is not dict or type(new_developer) is not dict or
            old_developer.get('provider_profile') != 'gw-agent' or
            new_developer.get('provider_profile') != 'gw-agent' or
            old_developer.get('state') != 'DEVELOPER_DISPATCHING' or
            new_developer.get('state') != 'DEVELOPER_RESPONDED' or
            old_developer.get('model') != 'gw'):
        return False
    served_model = new_developer.get('model')
    if type(served_model) is not str or not served_model or served_model == 'gw':
        return False
    if not all(old_developer.get(field) == new_developer.get(field)
               for field in _DEVELOPER_IDENTITY_FIELDS if field != 'model'):
        return False
    execution = new_developer.get('execution')
    if (new_developer.get('error_code') is not None or type(execution) is not dict or
            execution.get('status') != 'DONE' or
            type(execution.get('process_exit_code')) is not int or
            execution.get('process_exit_code') != 0 or
            execution.get('cleanup_status') != 'CONFIRMED'):
        return False
    return all(type(new_developer.get(field)) is str and
               re.fullmatch(r'[0-9a-f]{64}', new_developer[field]) is not None
               for field in ('audit_sha256', 'audit_copy_path_sha256'))


def _developer_identity_changed(old_developer, new_developer):
    changed = any(old_developer.get(field) != new_developer.get(field)
                  for field in _DEVELOPER_IDENTITY_FIELDS)
    return (changed and
            not _initial_provider_binding(old_developer, new_developer) and
            not _gw_agent_served_model_binding(old_developer, new_developer))


# #4344: the routes whose finished run may carry the D6's committed head. Claude
# carries on any Task (#1148); AGY, the home LLM (gw-agent), OpenCode and Codex
# carry only for an established spec correction original, which their
# delegates decide.
COMMITTED_CARRY_PROFILES = frozenset(('claude', 'agy', 'gw-agent', 'opencode', 'codex'))
# #4344: the status each carrying route records for a run that ended
# successfully. OpenCode keeps its own word, the only one the store accepts
# for it; the store's rule is unchanged.
_CARRY_SUCCESS_STATUS = {'opencode': 'SUCCEEDED'}
# Routes that store a launch record (RUNNING) before the run's result.
_CARRY_LAUNCH_RECORD_PROFILES = frozenset(('agy', 'opencode', 'codex'))


def _carry_old_execution_valid(old):
    """#4344: the dispatching record a carry replaces has no run result yet.

    Claude and gw-agent record none (None). AGY, OpenCode and Codex record only their
    launch (status RUNNING, no exit code) before the run's result is written."""
    execution = old.get('execution')
    if execution is None:
        return True
    return (old.get('provider_profile') in _CARRY_LAUNCH_RECORD_PROFILES and
            type(execution) is dict and
            execution.get('status') == 'RUNNING' and
            execution.get('process_exit_code') is None and
            type(execution.get('child_pid')) is int)


def _committed_carry_valid(current, changes, expected, old, new):
    """#1148: a finished Claude run with no new edit carries the D6's committed head.

    Only source_sha moves, from the launch head to the D6 base. The Claude route
    checks the Git facts (registered head, ancestry, committed paths) first.
    #4344: other routes also require a continuation without a repair packet.
    Claude and Codex name the D6 in the Developer record. The remaining
    routes bind it through the callback and completion."""
    head, base = old.get('source_sha'), new.get('source_sha')
    execution, artifact = new.get('execution'), new.get('artifact')
    callback = new.get('direct_result_callback')
    completion = changes.get('completion', current.get('completion'))
    profile = old.get('provider_profile')
    if profile not in COMMITTED_CARRY_PROFILES or new.get('provider_profile') != profile:
        return False
    if profile != 'claude' and (type(current.get('continues')) is not str or
                                not current.get('continues') or 'repair_packet' in current):
        return False
    if not (type(expected) is dict and expected.get('developer') == old and
            all(type(sha) is str and re.fullmatch(r'[0-9a-f]{40}', sha) for sha in (head, base)) and
            all(old.get(field) == new.get(field) for field in (
                'executor_task_id', 'read_paths', 'write_paths', 'acceptance',
                'context_sha256', 'egress_basis', 'input_bytes', 'created_at')) and
            set(changes) <= {'developer', 'completion'} and
            _carry_old_execution_valid(old) and type(execution) is dict and
            type(callback) is dict and type(completion) is dict and
            callback.get('state') == 'WAITING_EXECUTOR' and
            callback.get('pm_dispatch') == 'NOT_STARTED' and
            type(artifact) is str and artifact and new.get('error_code') is None and
            new.get('artifact_sha256') == hashlib.sha256(artifact.encode('utf-8')).hexdigest()):
        return False
    session, digest = execution.get('native_session_id'), execution.get('stdout_sha256')
    bound = {'task_id': current.get('task_id'), 'run_id': current.get('run_id'),
             'source_sha': base, 'result_head': head}
    executor = (new.get('executor_task_id')
                if profile in ('claude', 'codex') or 'executor_task_id' in new
                else callback.get('executor_task_id'))
    return (execution.get('status') == _CARRY_SUCCESS_STATUS.get(profile, 'DONE') and
            execution.get('cleanup_status') == 'CONFIRMED' and
            type(execution.get('process_exit_code')) is int and
            execution['process_exit_code'] == 0 and type(session) is str and bool(session) and
            type(digest) is str and re.fullmatch(r'[0-9a-f]{64}', digest) is not None and
            (profile == 'claude' or type(executor) is str) and
            callback.get('executor_task_id') == completion.get('executor_task_id') ==
            executor and
            all(type(item) is dict and all(item.get(key) == value for key, value in bound.items())
                for item in (callback.get('evidence'), completion.get('evidence'))) and
            callback['evidence'].get('carried_result') == {
                'mode': 'NO_RUN_CHANGES', 'assignment_id': old.get('assignment_id'),
                'd6_base': base, 'carried_head': head})


def _is_role_timeout_record(developer):
    """True only when developer's error_code is its own route's exact timeout code."""
    if type(developer) is not dict:
        return False
    route, code = developer.get('provider_profile'), developer.get('error_code')
    if (type(route) is not str or type(code) is not str or
            route not in role_timeout.ROUTE_TIMEOUT_CODES):
        return False
    return role_timeout.classify(route, code) == role_timeout.ROLE_TIMEOUT


_ROLE_TIMEOUT_SCOPE_FIELDS = ('executor_task_id', 'read_paths', 'write_paths', 'acceptance')


def _no_result_evidence(container):
    """True when a completion or callback carries no result and no carry.

    Design section 3.1 item 6. A result head is checked both at the top level
    of the evidence and in the canonical nested result (a stored completion
    keeps it at evidence.result.result_head, task_store.py). Any present
    nested result counts as result evidence, whatever its shape: a result
    without a head (an uncommitted worktree result) is still a result, and a
    malformed one cannot be shown to be empty. Anything unreadable fails."""
    if container is None:
        return True
    if type(container) is not dict:
        return False
    evidence = container.get('evidence')
    if evidence is None:
        return True
    return (type(evidence) is dict and
            evidence.get('result_head') is None and
            evidence.get('carried_result') is None and
            evidence.get('result') is None)


def _role_timeout_retry_valid(current, changes, expected, old, new):
    """Design section 3.1 and 3.3: a clean role timeout re-dispatched unchanged.

    The fresh D6 check of section 3.4 belongs to advance (PR 2); this checks
    the recorded evidence only. Any check that cannot be made fails."""
    if not (type(expected) is dict and 'developer' in expected and expected['developer'] == old and
            _is_role_timeout_record(old) and type(new) is dict and
            new.get('state') == 'DEVELOPER_DISPATCHING' and
            all(old.get(field) == new.get(field)
                for field in _DEVELOPER_IDENTITY_FIELDS + _ROLE_TIMEOUT_SCOPE_FIELDS) and
            _assignment_audit_binding(current, new) is not None):
        return False
    execution = old.get('execution')
    if not (type(execution) is dict and execution.get('status') == 'TIMEOUT' and
            execution.get('cleanup_status') == 'CONFIRMED' and
            type(execution.get('diff_base_sha')) is str and
            execution['diff_base_sha'] == old.get('source_sha') and
            type(execution.get('diff_sha256')) is str and
            execution['diff_sha256'] == _EMPTY_DIFF_SHA256):
        return False
    if not all(_no_result_evidence(item) for item in (
            current.get('completion'), changes.get('completion', current.get('completion')),
            old.get('direct_result_callback'), new.get('direct_result_callback'))):
        return False
    # No committed result carry (#1148) for this assignment; an entry without
    # an assignment counts as this one.
    assignment_id = old.get('assignment_id')
    return not any(type(item) is dict and item.get('action') == 'COMMITTED_RESULT_CARRY' and
                   item.get('decision') != 'BLOCKED' and
                   item.get('assignment_id') in (None, assignment_id)
                   for item in current.get('dispatch_audit', []))


# #2188 design section 3: the new developer of a start retry keeps these of D.
_START_RETRY_SAME_FIELDS = (
    'selection_source', 'provider_profile', 'backend_session_semantics', 'source_sha',
    'source_sha_binding', 'owner_assignment_ref', 'executor_task_id', 'read_paths',
    'write_paths', 'acceptance', 'egress_basis',
)
# ... and has none of these yet (a fresh PENDING assignment).
_START_RETRY_EMPTY_FIELDS = (
    'provider_type', 'model', 'artifact', 'execution', 'usage', 'error_code',
)


_START_RETRY_CLASSIFIERS = {
    'claude': start_failure.classify,
    'agy': start_failure.agy_classify,
    'gw-agent': start_failure.gw_agent_classify,
}


def _start_retry_same_identity(old, new, profile):
    """#3495 B1b: the identity fields a start-retry record must keep.

    The Claude route keeps design section 3: every field is required in both
    records with equal values. The AGY and gw-agent delegates do not write every
    field (at this base neither writes executor_task_id, and gw-agent does not
    write owner_assignment_ref), so for those routes an identity field may be
    absent from both records. A field present in only one record, or present in
    both with different values, refuses.
    """
    if profile == 'claude':
        return all(field in old and field in new and old[field] == new[field]
                   for field in _START_RETRY_SAME_FIELDS)
    for field in _START_RETRY_SAME_FIELDS:
        in_old, in_new = field in old, field in new
        if in_old != in_new:
            return False
        if in_old and old[field] != new[field]:
            return False
    return True


def _start_retry_read_widened(old, new):
    """#3925: True when new's read_paths are old's plus at least one new path, sorted.

    Both lists hold distinct strings; new keeps every old path. The delegate
    has already validated each path; this only binds the widening shape.
    """
    if type(old) is not dict or type(new) is not dict:
        return False
    before, after = old.get('read_paths'), new.get('read_paths')
    return (type(before) is list and type(after) is list and
            all(type(path) is str for path in before + after) and
            len(set(before)) == len(before) and len(set(after)) == len(after) and
            after == sorted(after) and set(before) < set(after))


def _start_retry_executor_bound(current, old, new):
    """#3495 B1b: bind the AGY/gw-agent retry executor Task through completion.

    Neither delegate writes executor_task_id, so the unchanged completion names
    the executor Task. A record that does name one must name that same Task.
    A direct-result callback, or callback evidence, that names an executor Task
    must name that same Task too, so a retry can never move the callback to
    another D6. The gate already requires the expected completion to equal the
    stored one and allows only developer and start_failures in the changes, so a
    write that would change the completion's executor Task is refused before
    this check.
    """
    completion = current.get('completion') if type(current) is dict else None
    executor = completion.get('executor_task_id') if type(completion) is dict else None
    if type(executor) is not str or not executor:
        return False
    for record in (old, new):
        if 'executor_task_id' in record and record['executor_task_id'] != executor:
            return False
        callback = record.get('direct_result_callback')
        if callback is None:
            continue
        if type(callback) is not dict:
            return False
        if ('executor_task_id' in callback and
                callback['executor_task_id'] != executor):
            return False
        evidence = callback.get('evidence')
        if evidence is None:
            continue
        if type(evidence) is not dict:
            return False
        if 'executor_task_id' in evidence and evidence['executor_task_id'] != executor:
            return False
    return True


def route_start_retry_record(record, worker_key):
    """Scope start-retry counts to the current route after a direct handoff (#3678 I6)."""
    developer = record.get('developer') if type(record) is dict else None
    if type(developer) is not dict or not developer.get('direct_handoffs'):
        return record
    profile = developer.get('provider_profile')
    stored = record.get('start_failures', [])
    audit = record.get('dispatch_audit', [])
    if type(stored) is not list or type(audit) is not list:
        return record
    filtered = dict(record)
    filtered['start_failures'] = [
        entry for entry in stored
        if type(entry) is not dict or
        type(entry.get('failed_developer')) is not dict or
        entry['failed_developer'].get('provider_profile') == profile
    ]
    filtered['dispatch_audit'] = [
        item for item in audit
        if type(item) is not dict or
        item.get('action') != 'START_RETRY' or
        stored_worker_id(item.get('worker_key')) == worker_key
    ]
    return filtered


def _start_retry_valid(current, changes, expected, old, new, d6_unchanged=None,
                       worker_key=None):
    """#2188 design section 3 / #3495 B1: a start failure D re-dispatched as a new assignment.

    Checks section 2 checks 1-6 for D's own route (claude, agy or gw-agent).
    Live D6 check 6 requires an injected d6_unchanged probe that returns True;
    an unknown, raising or failing probe refuses (fail closed). Any check that
    cannot be made fails."""
    probe = d6_unchanged
    if probe is None and type(expected) is dict:
        probe = expected.get('d6_unchanged')
    profile = old.get('provider_profile') if type(old) is dict else None
    classifier = _START_RETRY_CLASSIFIERS.get(profile)
    if worker_key is not None and worker_key_for(profile) != worker_key:
        return False
    try:
        valid_start = (classifier is not None and
                       classifier(current, probe).start_failure)
    except Exception:
        valid_start = False
    # #3925: a Claude no-change answer of a split child or REPLAN may be retried
    # with read-only paths added; every other identity field stays equal.
    identity_new = new
    if not valid_start and profile == 'claude' and _start_retry_read_widened(old, new):
        try:
            valid_start = start_failure.scope_stop_classify(current, probe).start_failure
        except Exception:
            valid_start = False
        if valid_start:
            identity_new = dict(new, read_paths=old['read_paths'])
    stored = current.get('start_failures', []) if type(current) is dict else None
    if type(stored) is not list:
        return False
    archive_full = len(stored) >= MAX_START_RETRIES_PER_TASK
    expected_changes = {'developer'} if archive_full else {'developer', 'start_failures'}
    if not (type(current) is dict and type(changes) is dict and
            type(old) is dict and type(new) is dict and
            type(expected) is dict and
            'developer' in expected and expected['developer'] == old and
            'completion' in expected and
            expected['completion'] == current.get('completion') and
            valid_start and
            set(changes) == expected_changes and
            new.get('state') == 'DEVELOPER_PENDING' and
            all(field in new and new[field] is None for field in _START_RETRY_EMPTY_FIELDS) and
            _start_retry_same_identity(old, identity_new, profile) and
            (profile == 'claude' or _start_retry_executor_bound(current, old, new)) and
            _assignment_audit_binding(current, new) is not None):
        return False
    assignment_id, session_id = new.get('assignment_id'), new.get('session_id')
    if not (type(assignment_id) is str and _TASK_ID.fullmatch(assignment_id) is not None and
            assignment_id != old.get('assignment_id') and
            type(session_id) is str and session_id != old.get('session_id')):
        return False
    for entry in stored:
        archived = entry.get('failed_developer') if type(entry) is dict else None
        if (type(archived) is not dict or
                assignment_id in (archived.get('assignment_id'),
                                  entry.get('retry_assignment_id')) or
                session_id == archived.get('session_id')):
            return False
    if archive_full:
        return True
    proposed = changes['start_failures']
    if not (type(proposed) is list and len(proposed) == len(stored) + 1 and
            proposed[:-1] == stored):
        return False
    added = proposed[-1]
    record_sha256 = current.get('record_sha256')
    return (type(added) is dict and added.get('failed_developer') == old and
            added.get('retry_assignment_id') == assignment_id and
            type(record_sha256) is str and added.get('record_sha256') == record_sha256)


def _timeout_cap_decision(decision, worker_key, audit, policy_code, limit_code):
    """Shared timeout budget (design section 3.3): logical attempts in this Task record.

    The cap is timeout_continuation_max(); an unreadable or non-int value
    refuses policy_code. A count that cannot be computed counts as used up."""
    limit = timeout_continuation_max()
    if type(limit) is not int or limit < 0:
        return PolicyDecision(worker_key, False, policy_code, decision.policy_sha256)
    try:
        used = role_timeout.count_timeout_attempts(audit)
    except role_timeout.RoleTimeoutError:
        used = None
    if used is None or used >= limit:
        return PolicyDecision(worker_key, False, limit_code, decision.policy_sha256)
    return decision


def task_store_attempts(current, changes):
    """Return every gated worker/action touched by one TaskStore transition."""
    old, new = current.get('developer'), changes.get('developer')
    callback = new.get('direct_result_callback') if type(new) is dict else None
    # A carry never starts a Reviewer handoff; such a write keeps the normal path.
    # #4344: all supported carries are classified here and validated
    # by the same gate below (_committed_carry_valid and the carry limit).
    if (type(old) is dict and type(callback) is dict and
            old.get('provider_profile') in COMMITTED_CARRY_PROFILES and
            not {'review_handoff', 'review_return'} & set(callback) and
            old.get('state') == 'DEVELOPER_DISPATCHING' and
            new.get('state') == 'DEVELOPER_RESPONDED' and
            old.get('source_sha') != new.get('source_sha') and
            all(old.get(field) == new.get(field)
                for field in _DEVELOPER_IDENTITY_FIELDS if field != 'source_sha')):
        return [(worker_key_for(old['provider_profile']), 'COMMITTED_RESULT_CARRY')]
    old_developer = current.get('developer')
    new_developer = changes.get('developer', old_developer)
    if type(new_developer) is not dict:
        return []

    attempts = []
    old_callback = (old_developer.get('direct_result_callback')
                    if type(old_developer) is dict else None)
    new_callback = new_developer.get('direct_result_callback')
    old_handoff = (old_callback.get('review_handoff')
                   if type(old_callback) is dict else None)
    new_handoff = (new_callback.get('review_handoff')
                   if type(new_callback) is dict else None)
    if (type(new_handoff) is dict and new_handoff.get('dispatch_state') == 'DISPATCHING' and
            (type(old_handoff) is not dict or old_handoff.get('dispatch_state') != 'DISPATCHING')):
        previous = current.get('dispatch_audit', [])
        action = ('REVIEWER_RETRY' if any(
            type(entry) is dict and entry.get('worker_key') == 'claude-reviewer'
            for entry in previous) else 'REVIEWER_HANDOFF')
        attempts.append(('claude-reviewer', action))

    if type(old_developer) is not dict:
        # Gw Agent's pending record is a durable one-shot claim, not provider
        # execution. Let it be recorded while the Owner switch is PAUSED; the
        # transition to DISPATCHING and the adapter launch remain gated.
        if (new_developer.get('provider_profile') == 'gw-agent' and
                new_developer.get('state') == 'DEVELOPER_PENDING'):
            return []
        worker = worker_key_for(new_developer.get('provider_profile'))
        attempts.append((worker or 'unknown', 'DISPATCH'))
        return attempts

    # A timed-out Codex run may continue only after its exact previous record
    # is compared and the committed D6 result head is registered. The policy
    # gate below performs those checks before this action is durably audited.
    if (old_developer.get('provider_profile') == 'codex' and
            old_developer.get('state') == 'DEVELOPER_OUTCOME_UNKNOWN' and
            old_developer.get('error_code') == 'CODEX_TIMEOUT_WITH_CHANGES' and
            new_developer.get('state') == 'DEVELOPER_DISPATCHING' and
            new_developer.get('assignment_id') != old_developer.get('assignment_id')):
        attempts.append(('codex-developer', 'TIMEOUT_CONTINUATION'))
        return attempts

    # #1019 A11 row 41: a route's own timeout re-dispatched to DISPATCHING. It
    # is a ROLE_TIMEOUT_RETRY, never a RETRY or RECOVERY. Identity and scope
    # are checked by the gate below, which refuses a changed field with
    # WORKER_ROLE_TIMEOUT_RETRY_PRECONDITION (design section 6, test 19).
    if (_is_role_timeout_record(old_developer) and
            old_developer.get('state') != 'DEVELOPER_DISPATCHING' and
            new_developer.get('state') == 'DEVELOPER_DISPATCHING'):
        worker = worker_key_for(old_developer.get('provider_profile'))
        attempts.append((worker or 'unknown', 'ROLE_TIMEOUT_RETRY'))
        return attempts

    # #2188 design section 3 / #3495 B1: a failed pre-spawn developer moved to
    # PENDING is a START_RETRY for claude (BLOCKED, or the remote no-free-place
    # #4088 / remote preparation #3962 stops), agy (BLOCKED with
    # start_failures in changes; without start_failures, BLOCKED -> PENDING
    # stays a REASSIGN) or gw-agent (DEVELOPER_UNAVAILABLE with start_failures
    # in changes; gw-agent RECOVERY without start_failures keeps its own branch
    # below).
    old_profile = old_developer.get('provider_profile')
    old_state = old_developer.get('state')
    stored_failures = current.get('start_failures')
    archive_full = (type(stored_failures) is list and
                    len(stored_failures) >= MAX_START_RETRIES_PER_TASK)
    same_profile = new_developer.get('provider_profile') == old_profile
    if (new_developer.get('state') == 'DEVELOPER_PENDING' and (
            (old_profile == 'claude' and
             (old_state == 'BLOCKED' or
              start_failure.is_remote_no_free_place_start(old_developer) or
              start_failure.is_remote_prepare_start(old_developer) or
              start_failure.is_claude_prepared_dispatching(old_developer)) and
             (same_profile or 'start_failures' in changes)) or
            (('start_failures' in changes or (archive_full and same_profile)) and (
                (old_profile == 'agy' and old_state == 'BLOCKED') or
                (old_profile == 'gw-agent' and old_state == 'DEVELOPER_UNAVAILABLE'))))):
        worker = worker_key_for(old_profile)
        attempts.append((worker or 'unknown', 'START_RETRY'))
        return attempts

    if _developer_identity_changed(old_developer, new_developer):
        worker = worker_key_for(new_developer.get('provider_profile'))
        attempts.append((worker or 'unknown', 'REASSIGN'))
        return attempts

    if (new_developer.get('state') == 'DEVELOPER_PENDING' and
            old_developer.get('state') != 'DEVELOPER_PENDING'):
        worker = worker_key_for(new_developer.get('provider_profile'))
        action = ('RECOVERY' if old_developer.get('state') == 'DEVELOPER_UNAVAILABLE'
                  else 'REPAIR' if old_developer.get('state') in (
                      'DEVELOPER_RESPONDED', 'DEVELOPER_OUTPUT_REJECTED') else 'RETRY')
        attempts.append((worker or 'unknown', action))
        return attempts

    if (new_developer.get('state') == 'DEVELOPER_DISPATCHING' and
            old_developer.get('state') != 'DEVELOPER_DISPATCHING'):
        worker = worker_key_for(new_developer.get('provider_profile'))
        action = ('RECOVERY' if old_developer.get('state') == 'DEVELOPER_UNAVAILABLE'
                  else 'REPAIR' if old_developer.get('state') in (
                      'DEVELOPER_RESPONDED', 'DEVELOPER_OUTPUT_REJECTED')
                  else 'RETRY' if old_developer.get('state') != 'DEVELOPER_PENDING'
                  else 'DISPATCH')
        attempts.append((worker or 'unknown', action))
    return attempts


def task_store_attempt(current, changes):
    """Return the first worker/action for compatibility with single-action callers."""
    attempts = task_store_attempts(current, changes)
    return attempts[0] if attempts else None


def worker_key_for(provider_profile):
    if provider_profile == 'company-gw':
        return 'company-gw'
    if provider_profile == 'gw-agent':
        return 'gw-agent'
    if provider_profile == 'opencode':
        return 'opencode-developer'
    if provider_profile == 'claude-reviewer':
        return 'claude-reviewer'
    if provider_profile == 'codex':
        return 'codex-developer'
    if provider_profile == 'agy':
        return 'agy'
    if provider_profile == 'claude':
        return 'claude-developer'
    return None


def authorize_task_store_change(current, changes, expected=None, d6_unchanged=None,
                                recovered_reassign=False):
    """Atomically audit every policy result before a TaskStore transition."""
    attempts = task_store_attempts(current, changes)
    if not attempts:
        return None
    old_developer = current.get('developer')
    new_developer = changes.get('developer', old_developer)
    owner_assignment_ref = (new_developer.get('owner_assignment_ref')
                            if type(new_developer) is dict else None)
    binding = _assignment_audit_binding(current, new_developer)
    audit = list(current.get('dispatch_audit', []))
    if len(audit) + len(attempts) > MAX_AUDIT_ENTRIES:
        raise WorkerDispatchDenied('WORKER_DISPATCH_AUDIT_LIMIT')
    entries = []
    decisions = []
    for worker_key, action in attempts:
        policy_task_id = current.get('task_id')
        # A bound Claude D6 assignment is authorized against the registered D6
        # identifier named by the Owner policy row. The llmtool Task has its own
        # random identifier and is deliberately not the dispatch authority key.
        if (worker_key == 'claude-developer' and
                type(new_developer) is dict and
                new_developer.get('provider_profile') == 'claude' and
                type(new_developer.get('executor_task_id')) is str):
            policy_task_id = new_developer['executor_task_id']
        decision = evaluate(worker_key, owner_assignment_ref, policy_task_id)
        if action == 'TIMEOUT_CONTINUATION':
            old_execution = (old_developer.get('execution')
                             if type(old_developer) is dict else None)
            new_completion = changes.get('completion', current.get('completion'))
            evidence = (new_completion.get('evidence')
                        if type(new_completion) is dict else None)
            result_head = (evidence.get('result_head')
                           if type(evidence) is dict else None)
            bound = (type(expected) is dict and 'developer' in expected and
                     expected['developer'] == old_developer)
            same_scope = (type(old_developer) is dict and
                          all(old_developer.get(field) == new_developer.get(field)
                              for field in ('provider_profile', 'executor_task_id',
                                            'source_sha', 'read_paths', 'write_paths',
                                            'acceptance')))
            valid_timeout = (
                type(old_execution) is dict and old_execution.get('status') == 'TIMEOUT' and
                old_execution.get('diff_base_sha') == old_developer.get('source_sha') and
                type(old_execution.get('diff_sha256')) is str and
                re.fullmatch(r'[0-9a-f]{64}', old_execution['diff_sha256']) is not None)
            valid_result = (type(result_head) is str and
                            re.fullmatch(r'[0-9a-f]{40}', result_head) is not None and
                            result_head != old_developer.get('source_sha') and
                            type(new_completion) is dict and
                            new_completion.get('executor_task_id') ==
                            new_developer.get('executor_task_id'))
            if not (bound and same_scope and valid_timeout and valid_result):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_TIMEOUT_CONTINUATION_PRECONDITION',
                                          decision.policy_sha256)
            # #1815 T3: an unreadable policy allows no continuation, under its own
            # code. #1019 A11 row 41: the cap counts logical timeout attempts of
            # this Task record, shared with role timeout retries (design 3.3).
            decision = _timeout_cap_decision(decision, worker_key, audit,
                                             'WORKER_TIMEOUT_CONTINUATION_POLICY_INVALID',
                                             'WORKER_TIMEOUT_CONTINUATION_LIMIT')
        if action == 'ROLE_TIMEOUT_RETRY':
            if not _role_timeout_retry_valid(current, changes, expected,
                                             old_developer, new_developer):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_ROLE_TIMEOUT_RETRY_PRECONDITION',
                                          decision.policy_sha256)
            decision = _timeout_cap_decision(decision, worker_key, audit,
                                             'WORKER_ROLE_TIMEOUT_RETRY_POLICY_INVALID',
                                             'WORKER_ROLE_TIMEOUT_RETRY_LIMIT')
        if action == 'START_RETRY':
            # #2188 design section 3: the Owner policy above, then the recorded
            # start failure, then the per-Task cap of earlier ALLOWED retries.
            if not _start_retry_valid(current, changes, expected,
                                      old_developer, new_developer,
                                      d6_unchanged=d6_unchanged,
                                      worker_key=worker_key):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_START_RETRY_PRECONDITION',
                                          decision.policy_sha256)
            prior = start_failure.count_true_start_retries(
                route_start_retry_record(current, worker_key),
                limit=MAX_START_RETRIES_PER_TASK)
            if prior >= MAX_START_RETRIES_PER_TASK:
                decision = PolicyDecision(worker_key, False, 'WORKER_START_RETRY_LIMIT',
                                          decision.policy_sha256)
            elif (decision.allowed and
                  start_failure.is_account_side_failure(old_developer)):
                decision = PolicyDecision(
                    worker_key, True, start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE,
                    decision.policy_sha256)
        if action == 'COMMITTED_RESULT_CARRY':
            # #2281 row 14 (basis #1148): the carry limit comes from the
            # committed_result_carries_max policy key (repair_policy); a policy
            # without the key keeps the hard-coded MAX_COMMITTED_CARRIES. An
            # unreadable or invalid policy refuses under its own code and is
            # never silently replaced by the old hard-coded value.
            from . import repair_policy
            try:
                limit = repair_policy.committed_result_carries_max()
            except LLMToolError:
                limit = None
            if type(limit) is not int or limit < 0:
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_COMMITTED_CARRY_POLICY_INVALID',
                                          decision.policy_sha256)
            else:
                prior = sum(1 for item in audit if type(item) is dict and
                            item.get('action') == action and
                            item.get('assignment_id') in (None,
                                                          old_developer.get('assignment_id')))
                reason = ('WORKER_COMMITTED_CARRY_LIMIT' if prior >= limit else
                          None if _committed_carry_valid(current, changes, expected,
                                                         old_developer, new_developer)
                          else 'WORKER_COMMITTED_CARRY_PRECONDITION')
                if reason is not None:
                    decision = PolicyDecision(worker_key, False, reason,
                                              decision.policy_sha256)
        if action in ('RETRY', 'RECOVERY', 'REPAIR') and type(old_developer) is dict:
            expected_old_state = {
                'RETRY': (),
                'RECOVERY': ('DEVELOPER_UNAVAILABLE',),
                'REPAIR': ('DEVELOPER_RESPONDED', 'DEVELOPER_OUTPUT_REJECTED'),
            }[action]
            if old_developer.get('state') not in expected_old_state:
                decision = PolicyDecision(worker_key, False, 'WORKER_REPLAY_FORBIDDEN',
                                          decision.policy_sha256)
            if action == 'REPAIR' and not _has_failed_review_repair(current):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_REPAIR_NOT_AUTHORIZED',
                                          decision.policy_sha256)
            limit = {'REPAIR': MAX_REPAIR_PER_ASSIGNMENT,
                     'RECOVERY': MAX_RECOVERY_PER_ASSIGNMENT}.get(action)
            if limit is not None:
                assignment_id = old_developer.get('assignment_id')
                # An entry recorded under the retired id counts too (#1502 WP-E):
                # the rename never resets a repair or recovery limit.
                prior_attempts = sum(
                    1 for item in audit
                    if type(item) is dict and
                    stored_worker_id(item.get('worker_key')) == worker_key and
                    item.get('action') == action and
                    item.get('assignment_id') in (None, assignment_id))
                if prior_attempts >= limit:
                    reason = ('WORKER_REPAIR_LIMIT_REACHED' if action == 'REPAIR' else
                              'WORKER_RECOVERY_LIMIT_REACHED')
                    decision = PolicyDecision(worker_key, False, reason,
                                              decision.policy_sha256)
            # #1019 A11 row 41: a role timeout never gets a second budget through
            # recovery.
            old_code = old_developer.get('error_code')
            if (action == 'RECOVERY' and type(old_code) is str and
                    old_code in role_timeout.ROLE_TIMEOUT_CODES):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_ROLE_TIMEOUT_NOT_RECOVERY',
                                          decision.policy_sha256)
        if action == 'REASSIGN':
            bound = (type(expected) is dict and 'developer' in expected and
                     expected['developer'] == old_developer)
            pending = old_developer.get('state') == 'DEVELOPER_PENDING'
            recovered = (recovered_reassign is True and
                         ((old_developer.get('state') == 'DEVELOPER_DISPATCHING' and
                           old_developer.get('dispatch_boundary') == 'PREPARED' and
                           old_developer.get('execution') is None) or
                          (old_developer.get('state') == 'DEVELOPER_OUTCOME_UNKNOWN' and
                           old_developer.get('dispatch_boundary') == 'STOPPED') or
                          (old_developer.get('state') in (
                              'BLOCKED', 'DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED') and
                           (old_developer.get('execution') is None or
                            (type(old_developer.get('execution')) is dict and
                             old_developer['execution'].get('status') != 'RUNNING')))) and
                         new_developer.get('state') == 'DEVELOPER_PENDING')
            if not (bound and (pending or recovered)):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_REASSIGN_PRECONDITION',
                                          decision.policy_sha256)
            elif old_developer.get('assignment_id') == new_developer.get('assignment_id'):
                decision = PolicyDecision(worker_key, False,
                                          'WORKER_REASSIGN_NEW_ASSIGNMENT_REQUIRED',
                                          decision.policy_sha256)
        entries.append(audit_entry(
            decision, action, binding=binding,
            retry_phase='TRANSITION' if action == 'ROLE_TIMEOUT_RETRY' else None))
        decisions.append(decision)
    current['dispatch_audit'] = audit + entries
    for decision in decisions:
        if not decision.allowed:
            return WorkerDispatchDenied(decision.reason_code)
    return None


def _has_failed_review_repair(record):
    developer = record.get('developer') if type(record) is dict else None
    callback = developer.get('direct_result_callback') if type(developer) is dict else None
    returned = callback.get('review_return') if type(callback) is dict else None
    return (type(returned) is dict and returned.get('state') == 'RETURNED' and
            returned.get('next_step') == 'RETURN_TO_DEVELOPER_ONCE')
