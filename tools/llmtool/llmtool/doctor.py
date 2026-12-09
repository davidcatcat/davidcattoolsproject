"""Offline configuration, executable-presence and read-only diagnostics inspection."""

from collections.abc import Mapping
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig

from .config import inspect_config
from .diagnostics_reader import DiagnosticsReader, ReaderError
from .diagnostics_settings import resolve_diagnostics_home
from .diagnostics_store import persistence_supported
from .errors import LLMToolError

COMPONENT_STATUSES = frozenset(('PASS', 'FAIL', 'NOT_RUN', 'SKIPPED'))
COMPONENT_REQUIREDNESS = frozenset(('required', 'optional'))
_COMPONENT_REQUIREDNESS = {
    'runtime': 'required',
    'platform': 'required',
    'install_mode': 'required',
    'git': 'required',
    'gh': 'optional',
    'agent_clis': 'required',
    'developer_routes': 'required',
    'dispatch_policy': 'required',
    'provider_probe': 'optional',
    'project_registry': 'optional',
    'config': 'required',
    'diagnostics_store': 'required',
}
_COMPONENT_REMEDIATIONS = {
    ('runtime', 'RUNTIME_PYTHON_UNSUPPORTED'): 'Upgrade to Python 3.9 or newer.',
    ('runtime', 'RUNTIME_PYYAML_MISSING'): 'Install PyYAML in the active Python environment.',
    ('platform', 'PLATFORM_UNSUPPORTED'): 'Run llmtool on a targeted operating system (macOS or Linux).',
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_MISSING'): (
        'Run from a git checkout or install a package with valid install-metadata.json.'
    ),
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_INVALID'): (
        'Fix or regenerate install-metadata.json with valid JSON and schema.'
    ),
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_CONFLICT'): (
        'Remove conflicting install-metadata.json from the source checkout or reinstall cleanly.'
    ),
    ('git', 'GIT_MISSING'): 'Install git and ensure it is available on PATH.',
    ('gh', 'GH_CLI_MISSING'): 'Install GitHub CLI (gh) if GitHub operations are needed.',
    ('gh', 'GH_AUTH_UNAUTHENTICATED'): 'Authenticate GitHub CLI using gh auth login.',
    ('gh', 'GH_AUTH_TIMEOUT'): 'Check GitHub CLI responsiveness and re-authenticate with gh auth login if needed.',
    ('gh', 'GH_AUTH_ERROR'): 'Verify GitHub CLI installation and permissions on PATH.',
    ('gh', 'GH_AUTH_NOT_RUN'): (
        'Presence check only for a supplied home; run llmtool doctor as that user to check gh auth.'
    ),
    ('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE'): (
        'Install at least one supported agent CLI (claude, codex, agy, or opencode) on PATH.'
    ),
    ('developer_routes', 'ROUTE_CONFIG_INVALID'): 'Fix the repository developer route configuration file.',
    ('developer_routes', 'DEVELOPER_ROUTES_INVALID'): 'Check and repair the developer route configuration.',
    ('dispatch_policy', 'WORKER_POLICY_MISSING'): 'Restore the repository worker-dispatch.json policy file.',
    ('dispatch_policy', 'WORKER_POLICY_INVALID'): 'Fix schema or field errors in worker-dispatch.json.',
    ('dispatch_policy', 'WORKER_POLICY_ENTRY_MISSING'): 'Add the missing worker entries to worker-dispatch.json.',
    ('dispatch_policy', 'WORKER_POLICY_AMBIGUOUS'): 'Resolve ambiguous worker-dispatch.json policy locations.',
    ('dispatch_policy', 'WORKER_POLICY_CHANGED'): 'Reload or reconcile the modified worker-dispatch.json policy.',
    ('dispatch_policy', 'WORKER_REPOSITORY_CONFIG_INVALID'): 'Fix the repository dispatch configuration.',
    ('provider_probe', 'PROVIDER_PROBE_NOT_RUN'): (
        'Offline check only; verify provider connectivity explicitly when needed.'
    ),
    ('project_registry', 'PROJECT_REGISTRY_ABSENT'): 'Register a project if project-scoped operations are needed.',
    ('project_registry', 'PROJECT_REGISTRY_MISSING'): 'Repair or recreate the missing project registry file.',
    ('project_registry', 'PROJECT_REGISTRY_PROJECTS_INVALID'): 'Fix or re-register invalid project trust files.',
    ('config', 'CONFIG_INVALID'): 'Fix the llmtool configuration file syntax and required fields.',
    ('diagnostics_store', 'STORE_UNSAFE'): 'Fix diagnostics store directory permissions or ownership.',
    ('diagnostics_store', 'STORE_UNAVAILABLE'): 'Ensure the diagnostics store directory is accessible and valid.',
}
_COMPONENT_DEFAULT_REMEDIATIONS = {
    'install_mode': 'Verify source checkout or installed package metadata.',
    'dispatch_policy': 'Check worker-dispatch.json and repository configuration.',
    'project_registry': 'Check project registry and trust file permissions, JSON syntax, and schema.',
    'diagnostics_store': 'Check diagnostics store accessibility and permissions.',
}
_AGENT_CLI_NAMES = ('claude', 'codex', 'agy', 'opencode')
_GH_AUTH_TIMEOUT_SECONDS = 10


class _Scope:
    """The supplied home and environment of one readiness call (#3094).

    ``None`` stands for the process values: every check then runs exactly as
    plain ``llmtool doctor`` does. A scope never changes the process
    environment or working directory; the environment is a private copy.
    """

    __slots__ = ('home', 'environ', 'cwd')

    def __init__(self, home=None, environ=None, cwd=None):
        self.home = home
        self.environ = environ
        self.cwd = cwd

    @property
    def supplied(self):
        return self.home is not None


_PROCESS = _Scope()


def _which(name, scope):
    """Executable lookup: the process PATH, or only the supplied PATH."""
    if not scope.supplied:
        return shutil.which(name)
    # Never fall back to the process PATH when the supplied one is absent.
    return shutil.which(name, path=scope.environ.get('PATH', os.defpath))


def _store_reader(scope):
    """The diagnostics reader for this scope.

    For a supplied scope the store location is resolved from the supplied
    environment and, when it names no state location, the supplied home
    (``resolve_diagnostics_home``); a location that cannot be resolved
    safely is STORE_UNSAFE, as the reader itself reports it.
    """
    if not scope.supplied or not persistence_supported():
        return DiagnosticsReader()
    try:
        location = resolve_diagnostics_home(environ=scope.environ, home=scope.home)
    except LLMToolError:
        raise ReaderError('STORE_UNSAFE') from None
    return DiagnosticsReader(home=location)


def doctor_output():
    """Buffer the complete safe projection before touching stdout.

    Returns the rendered report and whether diagnostics metadata is degraded.
    """
    return _doctor_output(_PROCESS)


def _doctor_output(scope):
    try:
        if scope.supplied:
            view = inspect_config(environ=scope.environ, cwd=scope.cwd, home=scope.home)
        else:
            view = inspect_config()
    except LLMToolError:
        # Do not render foreign/config strings, even if normally safe to show.
        raise LLMToolError('code=CONFIG_INVALID offline configuration invalid; details omitted') from None
    kind = view['provider_type']
    executable = 'not-applicable'
    if kind in ('claude-cli', 'codex-cli'):
        # Same lookup/absolute-path requirement as complete(); never invoke it.
        found = _which('claude' if kind == 'claude-cli' else 'codex', scope)
        executable = 'available' if found is not None and os.path.isabs(found) else 'missing'
    supported = persistence_supported()
    store = _store_reader(scope).inspect_store()
    degraded = store['metadata'] == 'degraded'
    settings = view['settings']
    lines = ['Offline checks only; authentication and inference unverified.',
             'persistence_supported=' + str(supported).lower(),
             'persist_metadata=' + str(settings.persist_metadata).lower()]
    lines.extend(key + '=' + str(getattr(settings, key)) for key in
                 ('max_runs', 'max_total_bytes', 'max_age_days', 'max_run_bytes'))
    readiness = view['readiness']
    credential = view['credential']
    credential_required = (kind == 'openai' or
                           (kind == 'openai-compatible' and
                            (credential != 'not-configured' or readiness != 'ready')))
    if kind in ('claude-cli', 'codex-cli'):
        credential = 'not-applicable'
    credential_ready = (not credential_required or
                        credential not in ('not-configured', 'env-configured-absent'))
    overall = ('ready' if readiness == 'ready' and executable != 'missing' and
               credential_ready else 'not-ready')
    lines.append('provider_type=' + kind + ' readiness=' + readiness +
                 ' executable=' + executable + ' credential=' + credential)
    lines.append('overall=' + overall)
    lines.append('store=' + store['state'] + ' run_count=' + str(store['run_count']) +
                 ' active_count=' + str(store['active_count']) +
                 ' unknown_count=' + str(store['unknown_count']) +
                 ' root_unknown_count=' + str(store['root_unknown_count']))
    capacity_blocked = (store['staging_scan_limited'] or
                        store['staging_bytes'] + store['root_unknown_bytes'] +
                        settings.max_run_bytes > settings.max_total_bytes)
    lines.append('staging_count=' + str(store['staging_count']) +
                 ' capacity=' + ('blocked' if capacity_blocked else 'ok'))
    if capacity_blocked:
        lines.append('nothing deleted; manual review required')
    lines.append('metadata=' + store['metadata'] + ' damaged_count=' +
                 str(store['damaged_count']))
    lines.append('Damaged diagnostics metadata reported; nothing repaired, '
                 'displayed or traced.' if degraded else
                 'Metadata validated read-only; trace evidence and write access unverified.')
    return '\n'.join(lines) + '\n', degraded, overall


def _component(name, code, status, details=None, requiredness=None, remediation=None):
    """Build one validated component readiness entry."""
    if status not in COMPONENT_STATUSES:
        raise ValueError(f'invalid component status: {status}')
    if requiredness is None:
        requiredness = _COMPONENT_REQUIREDNESS.get(name)
    if requiredness not in COMPONENT_REQUIREDNESS:
        raise ValueError(f'invalid component requiredness: {requiredness}')
    if remediation is None:
        if status == 'PASS':
            remediation = ''
        else:
            remediation = _COMPONENT_REMEDIATIONS.get(
                (name, code),
                _COMPONENT_DEFAULT_REMEDIATIONS.get(
                    name,
                    f'Resolve {name} issue ({code}).',
                ),
            )
    entry = {
        'name': name,
        'code': code,
        'status': status,
        'requiredness': requiredness,
        'remediation': remediation,
    }
    if details is not None:
        entry['details'] = details
    return entry


def _has_abs_executable(name, scope=_PROCESS):
    found = _which(name, scope)
    return found is not None and os.path.isabs(found), found


def _check_runtime():
    """Check Python >= 3.9 and PyYAML availability."""
    version_info = sys.version_info
    version_str = f'{version_info[0]}.{version_info[1]}.{version_info[2]}'
    if tuple(version_info[:2]) < (3, 9):
        return _component(
            'runtime',
            'RUNTIME_PYTHON_UNSUPPORTED',
            'FAIL',
            {'python_version': version_str, 'pyyaml': False},
        )
    try:
        importlib.import_module('yaml')
    except ImportError:
        return _component(
            'runtime',
            'RUNTIME_PYYAML_MISSING',
            'FAIL',
            {'python_version': version_str, 'pyyaml': False},
        )
    return _component(
        'runtime',
        'RUNTIME_OK',
        'PASS',
        {'python_version': version_str, 'pyyaml': True},
    )


def _machine_architecture():
    """Return the interpreter machine type without a subprocess or file read."""
    try:
        return os.uname().machine
    except (AttributeError, OSError):
        return platform.machine()


def _check_platform():
    """Report the observed operating-system family and machine architecture."""
    families = {'darwin': 'macOS', 'linux': 'Linux', 'win32': 'Windows'}
    os_family = families.get(sys.platform, sys.platform)
    details = {'os_family': os_family, 'architecture': _machine_architecture()}
    if sys.platform == 'darwin' or sys.platform.startswith('linux'):
        return _component('platform', 'PLATFORM_TARGETED', 'PASS', details)
    return _component('platform', 'PLATFORM_UNSUPPORTED', 'FAIL', details)


def _check_install_mode():
    """Check source-checkout vs installed-artifact mode via install_mode."""
    from .install_mode import InstallMode, decide_install_mode

    package_dir = Path(__file__).resolve().parent
    repo_root = package_dir.parents[2] if len(package_dir.parents) >= 3 else package_dir.parent
    has_git_dir = os.path.lexists(repo_root / '.git')
    candidates = (
        package_dir / 'install-metadata.json',
        package_dir.parent / 'install-metadata.json',
        Path(sysconfig.get_path('data')) / 'llmtool' / 'install-metadata.json',
    )
    metadata = None
    for candidate in candidates:
        if os.path.lexists(candidate):
            try:
                metadata = json.loads(candidate.read_text(encoding='utf-8'))
            except (OSError, UnicodeError, ValueError):
                return _component('install_mode', 'LLMTOOL_ARTIFACT_METADATA_INVALID', 'FAIL')
            break
    if metadata is None and has_git_dir:
        metadata = {'schema_version': 1, 'mode': InstallMode.SOURCE.value}
    try:
        decision = decide_install_mode(metadata, has_git_dir=has_git_dir)
    except LLMToolError as exc:
        code = getattr(exc, 'completion_code', None) or 'LLMTOOL_ARTIFACT_METADATA_INVALID'
        return _component('install_mode', code, 'FAIL')
    code = ('INSTALL_MODE_SOURCE' if decision.mode is InstallMode.SOURCE
            else 'INSTALL_MODE_INSTALLED')
    return _component('install_mode', code, 'PASS', {'mode': decision.mode.value})


def _check_git(scope=_PROCESS):
    """Check git executable presence without invoking it."""
    available, _ = _has_abs_executable('git', scope)
    if available:
        return _component('git', 'GIT_AVAILABLE', 'PASS', {'available': True})
    return _component('git', 'GIT_MISSING', 'FAIL', {'available': False})


def _check_gh(scope=_PROCESS):
    """Check gh executable presence and read-only gh auth status.

    For a supplied scope gh is looked up on the supplied PATH by presence only
    and never run: a program found through a caller-supplied PATH is not
    trusted to execute (CWE-426), and the readiness result for a supplied home
    runs no program and writes nothing. Its auth status is GH_AUTH_NOT_RUN,
    and ``_readiness`` then keeps the overall result not-ready, because the
    auth outcome plain doctor would report is unverified.
    Plain ``llmtool doctor`` (the process scope) is unchanged.
    """
    available, found = _has_abs_executable('gh', scope)
    if not available:
        return _component('gh', 'GH_CLI_MISSING', 'SKIPPED', {'available': False})
    if scope.supplied:
        return _component('gh', 'GH_AUTH_NOT_RUN', 'NOT_RUN',
                          {'available': True, 'auth_checked': False})
    try:
        proc = subprocess.run(
            [found, 'auth', 'status'],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_GH_AUTH_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _component('gh', 'GH_AUTH_TIMEOUT', 'FAIL', {'available': True})
    except OSError:
        return _component('gh', 'GH_AUTH_ERROR', 'FAIL', {'available': True})
    if proc.returncode == 0:
        return _component('gh', 'GH_AUTH_OK', 'PASS', {'available': True, 'authenticated': True})
    return _component(
        'gh',
        'GH_AUTH_UNAUTHENTICATED',
        'FAIL',
        {'available': True, 'authenticated': False},
    )


def _check_agent_clis(scope=_PROCESS):
    """Check agent CLI executables by presence only; never invoke them."""
    presence = {name: _has_abs_executable(name, scope)[0] for name in _AGENT_CLI_NAMES}
    present_count = sum(1 for available in presence.values() if available)
    if present_count == len(_AGENT_CLI_NAMES):
        return _component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS', presence)
    if present_count > 0:
        return _component('agent_clis', 'AGENT_CLIS_PARTIAL', 'PASS', presence)
    return _component('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE', 'FAIL', presence)


def _supplied_route_config_path(scope):
    """The routes file the loader's default resolution picks for this scope.

    Same resolver call as ``developer_routes._default_route_config_path``
    (``config_override.resolve_config_resource`` with the same name and
    shipped directories), with the supplied environment and home instead of
    the process ones. A resolver refusal is ROUTE_CONFIG_UNAVAILABLE, as
    there.
    """
    from . import developer_routes
    from .config_override import resolve_config_resource
    from .resource_locator import ResourceLocatorError

    module_path = Path(developer_routes.__file__).resolve()
    try:
        path, _source = resolve_config_resource(
            scope.environ, Path(scope.home), 'developer-routes.json',
            (module_path.parents[2], module_path.parents[1]))
    except (ResourceLocatorError, RuntimeError):
        raise developer_routes.RouteError('ROUTE_CONFIG_UNAVAILABLE') from None
    return path


def _check_developer_routes(scope=_PROCESS):
    """Validate developer routes using the real route configuration loader."""
    from .developer_routes import RouteError, load_route_config

    try:
        if scope.supplied:
            config = load_route_config(_supplied_route_config_path(scope))
        else:
            config = load_route_config()
    except (RouteError, OSError, ValueError, TypeError) as exc:
        if (isinstance(exc, RouteError) and (
                getattr(exc, 'code', None) == 'ROUTE_CONFIG_INVALID' or
                getattr(exc, 'completion_code', None) == 'ROUTE_CONFIG_INVALID' or
                'ROUTE_CONFIG_INVALID' in str(exc) or
                (exc.args and exc.args[0] == 'ROUTE_CONFIG_INVALID'))):
            code = 'ROUTE_CONFIG_INVALID'
        else:
            code = 'DEVELOPER_ROUTES_INVALID'
        return _component('developer_routes', code, 'FAIL')
    routes = sorted(config.get('routes', {}))
    roles = sorted(config.get('roles', {})) if 'roles' in config else []
    return _component(
        'developer_routes',
        'DEVELOPER_ROUTES_OK',
        'PASS',
        {'routes': routes, 'roles': roles},
    )


def _check_dispatch_policy(scope=_PROCESS):
    """Validate dispatch policy through the real worker_dispatch policy parser.

    A supplied scope asks the dispatch gate for that home and environment
    (``worker_dispatch.evaluate_for_home``), the decision the dispatcher would
    make there; the process scope asks ``worker_dispatch.evaluate``.
    """
    from . import worker_dispatch

    worker_keys = sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
    decisions = {}
    policy_sha256 = None
    parse_error_codes = {
        'WORKER_REPOSITORY_CONFIG_INVALID',
        'WORKER_POLICY_MISSING',
        'WORKER_POLICY_AMBIGUOUS',
        'WORKER_POLICY_CHANGED',
        'WORKER_POLICY_INVALID',
        'WORKER_POLICY_ENTRY_MISSING',
    }
    for key in worker_keys:
        if scope.supplied:
            decision = worker_dispatch.evaluate_for_home(
                key, home=scope.home, environ=scope.environ)
        else:
            decision = worker_dispatch.evaluate(key)
        if decision.reason_code in parse_error_codes:
            return _component('dispatch_policy', decision.reason_code, 'FAIL')
        if policy_sha256 is None and decision.policy_sha256 is not None:
            policy_sha256 = decision.policy_sha256
        decisions[key] = decision.reason_code
    return _component(
        'dispatch_policy',
        'DISPATCH_POLICY_OK',
        'PASS',
        {'policy_sha256': policy_sha256, 'workers': decisions},
    )


def _check_provider_probe():
    """Report that no provider probe or inference runs by default."""
    return _component(
        'provider_probe',
        'PROVIDER_PROBE_NOT_RUN',
        'NOT_RUN',
        {'probe_ran': False, 'inference_ran': False},
    )


def _check_project_registry(scope=_PROCESS):
    """Validate the A13.1 project registry and per-project trust files read-only."""
    from . import project_cli, project_files_read, project_listing
    from .project_key import ProjectKeyError
    from .trust import TrustError

    home = Path(scope.home) if scope.supplied else Path.home()
    try:
        registry_read = project_files_read.read_registry(home)
        if registry_read is None:
            if project_files_read.projects_directory_has_entries(home):
                return _component(
                    'project_registry',
                    project_cli.PROJECT_REGISTRY_MISSING,
                    'FAIL',
                )
            return _component(
                'project_registry',
                'PROJECT_REGISTRY_ABSENT',
                'SKIPPED',
            )
        registry = registry_read.document
        trust_files = {}
        read_errors = {}
        for key in registry['projects']:
            try:
                result = project_files_read.read_project_trust(home, key)
            except (TrustError, ProjectKeyError) as exc:
                if exc.code == project_listing.TRUST_MALFORMED:
                    trust_files[key] = project_cli._MALFORMED_SENTINEL
                elif exc.code == project_listing.TRUST_TOO_LARGE:
                    trust_files[key] = project_cli._TOO_LARGE_SENTINEL
                else:
                    read_errors[key] = exc.code
            else:
                if result is not None:
                    trust_files[key] = result.raw
        rows = project_listing.list_projects(registry, trust_files)
    except (TrustError, ProjectKeyError) as exc:
        return _component('project_registry', exc.code, 'FAIL')

    projects = {
        row.key: read_errors.get(row.key, row.status)
        for row in rows
    }
    if all(status == project_listing.OK for status in projects.values()):
        return _component(
            'project_registry',
            'PROJECT_REGISTRY_OK',
            'PASS',
            {'projects': projects},
        )
    return _component(
        'project_registry',
        'PROJECT_REGISTRY_PROJECTS_INVALID',
        'FAIL',
        {'projects': projects},
    )


def collect_doctor_components(scope=None):
    """Collect read-only readiness checks for all doctor components.

    ``scope`` is internal: None runs every check with the process values.
    """
    if scope is None or not scope.supplied:
        return [
            _check_runtime(),
            _check_platform(),
            _check_install_mode(),
            _check_git(),
            _check_gh(),
            _check_agent_clis(),
            _check_developer_routes(),
            _check_dispatch_policy(),
            _check_provider_probe(),
            _check_project_registry(),
        ]
    return [
        _check_runtime(),
        _check_platform(),
        _check_install_mode(),
        _check_git(scope),
        _check_gh(scope),
        _check_agent_clis(scope),
        _check_developer_routes(scope),
        _check_dispatch_policy(scope),
        _check_provider_probe(),
        _check_project_registry(scope),
    ]


def doctor_readiness(*, home=None, environ=None, cwd=None):
    """Return the complete doctor readiness result for one home and environment.

    Issue #3094. The result is the same dictionary ``llmtool doctor --json``
    prints (schema_version, offline_only, overall, degraded, components and
    summary), with every component, including the required ``config`` and
    ``diagnostics_store`` when they fail; ``doctor --json`` is built by this
    same code (``_readiness``), so the two cannot drift.

    ``home`` (an absolute path) and ``environ`` (a mapping) are given together:
    every home- or environment-dependent check then reads only them (the
    configuration, executable lookup, developer routes, the dispatch gate via
    ``worker_dispatch.evaluate_for_home``, the project registry and the
    diagnostics store location). Executables on the supplied PATH are checked
    by presence only and never run (gh auth status is ``GH_AUTH_NOT_RUN``);
    a gh found but not auth-checked keeps ``overall`` not-ready, so a
    supplied-home result never says ready where doctor --json, for the same
    home and environment, could say not-ready. ``cwd`` optionally names the directory whose
    project configuration is read; by default the current directory is read,
    never changed. With neither home nor environ the process values are used,
    exactly as ``doctor --json``.

    No process-wide state is changed: no environment variable, no working
    directory, no file or directory is written, and no program is executed.
    """
    if (home is None) != (environ is None):
        raise TypeError('home and environ are given together or not at all')
    if home is None:
        if cwd is not None:
            raise TypeError('cwd needs a supplied home and environ')
        return _readiness(_PROCESS)[0]
    if not isinstance(home, (str, os.PathLike)) or not os.path.isabs(os.fspath(home)):
        raise ValueError('home must be an absolute path')
    if not isinstance(environ, Mapping):
        raise TypeError('environ must be a mapping')
    # A private copy: a later change to the caller's mapping is never seen.
    scope = _Scope(Path(os.fspath(home)), dict(environ), cwd)
    return _readiness(scope)[0]


def _readiness(scope):
    """Build the readiness report; return (report, store_error)."""
    config_component = None
    store_component = None
    store_error = False
    degraded = False
    overall = 'not-ready'
    try:
        if scope.supplied:
            _, degraded, overall = _doctor_output(scope)
        else:
            _, degraded, overall = doctor_output()
    except ReaderError as exc:
        store_error = True
        code = getattr(exc, 'code', None) or 'STORE_UNAVAILABLE'
        store_component = _component('diagnostics_store', code, 'FAIL')
    except LLMToolError:
        config_component = _component('config', 'CONFIG_INVALID', 'FAIL')
        try:
            store = _store_reader(scope).inspect_store()
            degraded = store['metadata'] == 'degraded'
        except ReaderError as exc:
            store_error = True
            code = getattr(exc, 'code', None) or 'STORE_UNAVAILABLE'
            store_component = _component('diagnostics_store', code, 'FAIL')
        except BrokenPipeError:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            store_error = True
            store_component = _component('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL')
    except BrokenPipeError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        store_error = True
        store_component = _component('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL')
    if scope.supplied:
        components = list(collect_doctor_components(scope))
    else:
        components = list(collect_doctor_components())
    if config_component is not None:
        components.append(config_component)
    if store_component is not None:
        components.append(store_component)
    any_fail = any(item['status'] == 'FAIL' for item in components)
    # Security finding F2 (v92): for a supplied home gh auth status is never
    # run, so its outcome (which plain doctor --json may report as FAIL) is
    # unverified. An unverified auth never yields a ready result. The process
    # scope never reports GH_AUTH_NOT_RUN, so doctor --json is unchanged.
    auth_unverified = scope.supplied and any(
        item['name'] == 'gh' and item['code'] == 'GH_AUTH_NOT_RUN'
        for item in components)
    if any_fail or degraded or store_error or auth_unverified:
        overall = 'not-ready'
    report = {
        'schema_version': 1,
        'offline_only': True,
        'overall': overall,
        'degraded': degraded,
        'components': components,
        'summary': {
            'pass': sum(1 for item in components if item['status'] == 'PASS'),
            'fail': sum(1 for item in components if item['status'] == 'FAIL'),
            'not_run': sum(1 for item in components if item['status'] == 'NOT_RUN'),
            'skipped': sum(1 for item in components if item['status'] == 'SKIPPED'),
        },
    }
    return report, store_error


def _doctor_json_report():
    """Build the JSON readiness report and return (json_text, degraded, overall, any_fail, store_error)."""
    report, store_error = _readiness(_PROCESS)
    any_fail = any(item['status'] == 'FAIL' for item in report['components'])
    return (json.dumps(report, ensure_ascii=True, indent=2) + '\n', report['degraded'],
            report['overall'], any_fail, store_error)


def doctor_json_output():
    """Build the JSON readiness report and return (json_text, degraded, overall, any_fail)."""
    return _doctor_json_report()[:4]


def run_doctor(strict=False, json_output=False):
    try:
        if json_output:
            output, degraded, overall, any_fail, store_error = _doctor_json_report()
            sys.stdout.write(output)
            sys.stdout.flush()
            return 1 if degraded or store_error or (strict and (overall == 'not-ready' or any_fail)) else 0
        output, degraded, overall = doctor_output()
        sys.stdout.write(output)
        sys.stdout.flush()
        # A damaged-metadata finding is a real nonzero result, never a silent pass.
        return 1 if degraded or (strict and overall == 'not-ready') else 0
    except ReaderError as exc:
        print(exc.line(), file=sys.stderr)
        return 1
    except BrokenPipeError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        print(ReaderError('STORE_UNAVAILABLE').line(), file=sys.stderr)
        return 1
