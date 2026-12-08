"""Offline configuration, executable-presence and read-only diagnostics inspection."""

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


def _which(name, environ=None):
    """Look up an executable on PATH from the supplied environment, never invoking it.

    With no supplied environment this is exactly ``shutil.which(name)`` (the
    process PATH). With one, only that mapping's PATH is searched; a missing
    PATH uses ``os.defpath``. Nothing process-wide is read or changed.
    """
    if environ is None:
        return shutil.which(name)
    path = environ.get('PATH')
    return shutil.which(name, path=os.defpath if path is None else path)


def _diagnostics_reader(environ=None):
    """Return a read-only diagnostics reader for the supplied environment.

    With no supplied environment the reader resolves its location from the
    process environment, as before. With one, the location is resolved from
    that mapping only, so the process environment is never consulted or set.
    """
    if environ is None or not persistence_supported():
        # An unsupported platform reports without resolving any location.
        return DiagnosticsReader()
    from .diagnostics_settings import resolve_diagnostics_home
    try:
        path = resolve_diagnostics_home(environ=environ)
    except LLMToolError:
        # Same fixed code the reader uses for an unusable location.
        raise ReaderError('STORE_UNSAFE') from None
    return DiagnosticsReader(home=path)


def doctor_output(*, environ=None, cwd=None, home=None):
    """Buffer the complete safe projection before touching stdout.

    Returns the rendered report and whether diagnostics metadata is degraded.
    ``environ``, ``cwd`` and ``home`` default to the process values; supplied
    values are used instead, without changing any process-wide state.
    """
    try:
        view = inspect_config(environ=environ, cwd=cwd, home=home)
    except LLMToolError:
        # Do not render foreign/config strings, even if normally safe to show.
        raise LLMToolError('code=CONFIG_INVALID offline configuration invalid; details omitted') from None
    kind = view['provider_type']
    executable = 'not-applicable'
    if kind in ('claude-cli', 'codex-cli'):
        # Same lookup/absolute-path requirement as complete(); never invoke it.
        found = _which('claude' if kind == 'claude-cli' else 'codex', environ)
        executable = 'available' if found is not None and os.path.isabs(found) else 'missing'
    supported = persistence_supported()
    store = _diagnostics_reader(environ).inspect_store()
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


def _has_abs_executable(name, environ=None):
    found = _which(name, environ)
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


def _check_git(environ=None):
    """Check git executable presence without invoking it."""
    available, _ = _has_abs_executable('git', environ)
    if available:
        return _component('git', 'GIT_AVAILABLE', 'PASS', {'available': True})
    return _component('git', 'GIT_MISSING', 'FAIL', {'available': False})


def _check_gh(environ=None):
    """Check gh executable presence and read-only gh auth status.

    With a supplied environment the child gets that environment (a copy),
    exactly as it would inherit the process environment otherwise.
    """
    available, found = _has_abs_executable('gh', environ)
    if not available:
        return _component('gh', 'GH_CLI_MISSING', 'SKIPPED', {'available': False})
    options = {} if environ is None else {'env': {key: environ[key] for key in environ}}
    try:
        proc = subprocess.run(
            [found, 'auth', 'status'],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_GH_AUTH_TIMEOUT_SECONDS,
            check=False,
            **options,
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


def _check_agent_clis(environ=None):
    """Check agent CLI executables by presence only; never invoke them."""
    presence = {name: _has_abs_executable(name, environ)[0] for name in _AGENT_CLI_NAMES}
    present_count = sum(1 for available in presence.values() if available)
    if present_count == len(_AGENT_CLI_NAMES):
        return _component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS', presence)
    if present_count > 0:
        return _component('agent_clis', 'AGENT_CLIS_PARTIAL', 'PASS', presence)
    return _component('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE', 'FAIL', presence)


def _check_developer_routes():
    """Validate developer routes using the real route configuration loader."""
    from .developer_routes import RouteError, load_route_config

    try:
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


def _check_dispatch_policy():
    """Validate dispatch policy through the real worker_dispatch policy parser."""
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


def _check_project_registry(home=None):
    """Validate the A13.1 project registry and per-project trust files read-only.

    ``home`` defaults to the process home; a supplied home is used instead.
    """
    from . import project_cli, project_files_read, project_listing
    from .project_key import ProjectKeyError
    from .trust import TrustError

    home = Path.home() if home is None else Path(home)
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


def collect_doctor_components(*, home=None, environ=None):
    """Collect read-only readiness checks for all doctor components.

    ``home`` and ``environ`` default to the process values. Supplied values
    reach the executable lookups (PATH), the gh child environment and the
    project registry. The developer route and dispatch policy loaders take no
    home or environment parameter, so those two checks still read the process
    values.
    """
    return [
        _check_runtime(),
        _check_platform(),
        _check_install_mode(),
        _check_git(environ),
        _check_gh(environ),
        _check_agent_clis(environ),
        _check_developer_routes(),
        _check_dispatch_policy(),
        _check_provider_probe(),
        _check_project_registry(home),
    ]


def _readiness_report(*, home=None, environ=None, cwd=None):
    """Build the complete readiness report dict (see doctor_readiness)."""
    config_component = None
    store_component = None
    store_error = False
    degraded = False
    overall = 'not-ready'
    try:
        _, degraded, overall = doctor_output(environ=environ, cwd=cwd, home=home)
    except ReaderError as exc:
        store_error = True
        code = getattr(exc, 'code', None) or 'STORE_UNAVAILABLE'
        store_component = _component('diagnostics_store', code, 'FAIL')
    except LLMToolError:
        config_component = _component('config', 'CONFIG_INVALID', 'FAIL')
        try:
            store = _diagnostics_reader(environ).inspect_store()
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
    components = list(collect_doctor_components(home=home, environ=environ))
    if config_component is not None:
        components.append(config_component)
    if store_component is not None:
        components.append(store_component)
    any_fail = any(item['status'] == 'FAIL' for item in components)
    if any_fail or degraded or store_error:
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
    return report


def doctor_readiness(*, home=None, environ=None, cwd=None):
    """Return the complete doctor readiness result as a dict.

    This is the same report ``doctor --json`` prints (``doctor --json`` is
    built from it): every component, including the required ``config`` and
    ``diagnostics_store`` entries when they fail, with the same overall
    result. ``home`` (user home for config and the project registry),
    ``environ`` (environment mapping for configuration, PATH lookups, the gh
    child and the diagnostics location) and ``cwd`` (project config
    directory) default to the process values. Supplied values are used
    directly: no environment variable, working directory or other
    process-wide state is changed, so concurrent calls do not interfere.

    Limit: the developer route and dispatch policy checks use loaders without
    a home or environment parameter, so they still read the process values.
    """
    return _readiness_report(home=home, environ=environ, cwd=cwd)


def _doctor_json_report():
    """Build the JSON readiness report and return (json_text, degraded, overall, any_fail, store_error)."""
    report = doctor_readiness()
    components = report['components']
    any_fail = any(item['status'] == 'FAIL' for item in components)
    # Only a diagnostics store failure adds this component to the report.
    store_error = any(item['name'] == 'diagnostics_store' for item in components)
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
