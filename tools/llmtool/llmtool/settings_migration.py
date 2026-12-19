"""Offline legacy view and two-way settings converter (#4197).

Run with --dry-run, --write, --to-legacy or --check. Only --overwrite permits replacement.
--check validates the installed pair without writing and reports only codes and role counts.
The preview contains private configuration and is intended for the user only.
No place in this view is authority to launch a process.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from . import ci_profile
from . import claude_run_commands, remote_route_setting, selfdev_test_backend as backend
from . import deployment_setting as deployment
from . import place_catalogue as catalogue
from . import task_store
from .errors import LLMToolError

CONFLICT = 'SETTINGS_LEGACY_CONFLICT'
INVALID = 'SETTINGS_MIGRATION_INVALID'
UNSUPPORTED = 'SETTINGS_NOT_REPRESENTABLE'
ROUTES = ('claude', 'opencode')
REMOTE = 'remote-test.json'
BACKEND = 'selfdev-test-backend.json'
RETIRED = ('claude-route.json', 'opencode-route.json', REMOTE)
OLD = (*RETIRED, BACKEND)
NEW = ('places.json', 'deployment.json')
WORKFLOW = ci_profile.HOSTED_TEST_WORKFLOW_PATH
# The catalogue requires a nonempty route even for a test-only SSH place.
# These references cannot launch a CLI and declare no confinement.
UNAVAILABLE = {'executable': '/dev/null', 'signin': '/dev/null'}
EXTRA_PATHS = ('base', 'opencode_data_dir', 'agy_data_dir')


class SettingsFilesRetired(backend.SelfdevTestBackendError):
    """One refusal shared by route, place and test-host readers."""

    prelaunch_refusal = True
    CODE = code = completion_code = remote_route_setting.SETTINGS_FILES_RETIRED
    message = remote_route_setting.RETIRED_MESSAGE

    def __init__(self):
        LLMToolError.__init__(self, self.code)


class MigrationError(ValueError):
    """A fixed code, safe to report without configuration values."""


@dataclass
class View:
    files: dict
    places: dict
    setting: deployment.Deployment
    aliases: dict[str, str]

    def resolve(self, name):
        return self.places[self.aliases.get(name, name)]


def _present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def paired(root):
    """A partial pair still goes to pair validation. Never open an unpaired old file."""
    if any(_present(root / name) for name in NEW):
        return True
    if any(_present(root / name) for name in RETIRED):
        raise SettingsFilesRetired()
    return False


def _encode(doc):
    return json.dumps(doc, separators=(',', ':'), ensure_ascii=False).encode() + b'\n'


def _checked(files):
    places = catalogue._checked_catalogue(files[NEW[0]])
    setting = deployment._checked(files[NEW[1]], places)
    aliases = {}
    for name, place in places.items():
        if place['kind'] == 'ssh' and re.fullmatch(r'test-[1-9][0-9]{0,2}', name):
            alias = 'ec2-' + name[5:]
            if alias in places:
                raise MigrationError(CONFLICT)
            aliases[alias] = name
    return View(files, places, setting, aliases)


def _check_history(root, view):
    history = catalogue._read_history(root / catalogue.PLACE_HISTORY_NAME)
    for name, place in view.places.items():
        if name in history and history[name] != catalogue._endpoint(place):
            raise MigrationError(catalogue.PLACE_CATALOGUE_ENDPOINT_CHANGED)
    hosts = {alias: view.places[name] for alias, name in view.aliases.items()}
    if hosts:
        if len({tuple(task_store._host_endpoint(p)) for p in hosts.values()}) != len(hosts):
            raise MigrationError(INVALID)
        task_store.bind_remote_test_host_names(root / REMOTE, hosts, record=False)


def _preview_hosts(path):
    """Mirror the outer envelope only. The normal multi-host read writes history."""
    raw = catalogue._read_bytes(str(path))
    if raw is None or len(raw) > 4096 or path.lstat().st_nlink != 1:
        raise MigrationError(INVALID)
    doc = json.loads(raw.decode())
    keys = task_store.REMOTE_TEST_HOST_KEYS
    if type(doc) is dict and set(doc) == keys:
        task_store.check_remote_test_host(doc, keys)
        name = task_store.REMOTE_TEST_DEFAULT_HOST
        return name, {name: doc}
    if (type(doc) is not dict or set(doc) != {'default', 'hosts'} or
            type(doc['hosts']) is not list or not 1 <= len(doc['hosts']) <= 16):
        raise MigrationError(INVALID)
    hosts = {}
    last = 0
    for item in doc['hosts']:
        task_store.check_remote_test_host(item, keys | {'name'})
        name = item.pop('name')
        if (not task_store._valid_host_name(name) or int(name[4:]) <= last or
                any(task_store._host_endpoint(other) == task_store._host_endpoint(item)
                    for other in hosts.values())):
            raise MigrationError(INVALID)
        last = int(name[4:])
        hosts[name] = item
    if doc['default'] not in hosts:
        raise MigrationError(INVALID)
    return doc['default'], hosts


def _route_spec(entry):
    # Keep the auxiliary directories distinct from account directories for
    # rollback. Reserve these map labels only in the converter's own format.
    signin = dict(entry['config_dirs'])
    for key in EXTRA_PATHS:
        label = '@legacy-' + key
        if label in signin:
            raise MigrationError(UNSUPPORTED)
        if entry.get(key) is not None:
            signin[label] = entry[key]
    return {'executable': entry['executable'], 'signin': signin, 'confinement': 'place'}


def legacy_commands(route, selection, config):
    if selection['route'] != 'remote':
        return False
    stated = selection.get('remote_commands')
    if route == 'claude':
        return claude_run_commands.command_tool_wanted(stated, config)
    return stated is True


def _build(selections, default, hosts, test_setting, config):
    local = {'id': 'local', 'kind': 'local', 'capacity': 1,
             'routes': {route: UNAVAILABLE for route in ROUTES}}
    places = [local]
    runs = {}
    roles = {}
    for route, selection in selections.items():
        assignment = roles[route + '-developer'] = {'places': []}
        if selection['route'] == 'mac':
            assignment['places'].append('local')
            continue
        enabled = legacy_commands(route, selection, config)
        for entry in selection.get('host_entries', [selection['host_entry']]):
            connection = {k: entry[k] for k in ('host', 'user', 'repo_path')}
            connection.update(ssh_config=entry.get('ssh_config', False),
                              capacity=entry.get('places', 1))
            key = tuple(connection.values())
            if key not in runs:
                place = dict(connection, id=f'run-{len(runs) + 1}', kind='ssh',
                             python='/usr/bin/python3', routes={})
                runs[key] = place
                places.append(place)
            place = runs[key]
            place['routes'][route] = _route_spec(entry)
            assignment['places'].append(place['id'])
            if enabled:
                assignment.setdefault('commands', {})[place['id']] = 'on'
        if selection.get('full_to_mac'):
            assignment['overflow'] = 'local'

    tests = {'in_run': [place['id'] for place in runs.values()]}
    # Keep the default first even when another backend is active, so rollback
    # can recover it. Legacy list order is increasing by name number.
    if hosts:
        ordered = [default] + [name for name in hosts if name != default]
        ids = ['test-' + name[4:] for name in ordered]
        for name in ids:
            places.append(dict(hosts['ec2-' + name[5:]], id=name, kind='ssh',
                               capacity=1, routes={'claude': UNAVAILABLE}))
        if test_setting['backend'] == backend.BACKEND_EC2:
            tests['exact_head'] = ids
    if test_setting['backend'] == backend.BACKEND_GITHUB_HOSTED:
        places.append({'id': 'suite', 'kind': 'ci', 'workflow': WORKFLOW})
        tests['exact_head'] = ['suite']
    if test_setting['backend'] == backend.BACKEND_LOCAL:
        tests.update(exact_head=['local'], local_risk_acknowledged=test_setting[backend.LOCAL_RISK_KEY])
    return _checked({NEW[0]: {'places': places},
                     NEW[1]: {'roles': roles, 'tests': tests}})


def _legacy(root, *, preview):
    selections = {}
    for route in ROUTES:
        result = remote_route_setting.read_legacy_route_setting(
            root / (route + '-route.json'), several_hosts=True,
            full_to_mac=True, remote_commands=True)
        if not result['ok']:
            raise MigrationError(result['code'])
        selections[route] = result
    test_setting = backend.read_legacy_setting(root / BACKEND)
    default, hosts = None, {}
    if _present(root / REMOTE):
        reader = _preview_hosts if preview else task_store.read_legacy_remote_test_hosts
        default, hosts = reader(root / REMOTE)
    config_path = Path(__file__).resolve().parents[1] / 'developer-routes.json'
    config = json.loads(config_path.read_text(encoding='utf-8'))
    return _build(selections, default, hosts, test_setting, config)


def _new(root):
    files = {}
    for name in NEW:
        raw = catalogue._read_bytes(str(root / name))
        if raw is None:
            raise MigrationError('SETTINGS_PAIR_INCOMPLETE')
        files[name] = catalogue._parse_json(raw, INVALID)
    return _checked(files)


def _agree(left, right):
    if left.setting != right.setting or left.places != right.places:
        raise MigrationError(CONFLICT)


def read_settings(directory=None):
    """Return checked values, refusing a partial pair or conflicting sources."""
    root = catalogue.default_path().parent if directory is None else Path(directory).absolute()
    view = read_new_settings(root, optional=True)
    if view is None:
        defaults = {route: remote_route_setting._mac() for route in ROUTES}
        view = _build(defaults, None, {}, backend.read_legacy_setting(root / BACKEND), {})
        _check_history(root, view)
    return view


def _read_pair(root):
    """Validate the installed pair and both histories without recording bindings."""
    view = _new(root)
    if any(_present(root / name) for name in OLD):
        _agree(view, _legacy(root, preview=True))
    _check_history(root, view)
    return view


def read_new_settings(root, *, optional=False):
    """Only a completely unconfigured route and host may use defaults."""
    if not paired(root):
        if optional:
            return None
        raise MigrationError('SETTINGS_PAIR_INCOMPLETE')
    view = _read_pair(root)
    catalogue._bind_place_ids(str(root / NEW[0]), view.places)
    return view


def _check_pair():
    root = catalogue.default_path().parent
    try:
        if not any(_present(root / name) for name in NEW):
            raise MigrationError('SETTINGS_PAIR_ABSENT')
        view = _read_pair(root)
    except (catalogue._Refused, remote_route_setting._Refused) as exc:
        code = exc.code
    except (MigrationError, deployment._Invalid) as exc:
        code = str(exc)
    except ValueError:
        code = INVALID
    except (OSError, TypeError, KeyError, RecursionError, task_store.LLMToolError):
        # Match Developer selection without exposing underlying exception text.
        code = remote_route_setting.ROUTE_SETTING_UNREADABLE
    else:
        counts = [
            f'{role} commands={len(entry.commands)} network_accepted={len(entry.network_accepted)}'
            for role, entry in sorted(view.setting.roles.items()) if entry.commands
        ]
        print('OK', *counts)
        return 0
    print(code, file=sys.stderr)
    return 1


def recorded_place_kind(root, name):
    """Look up only the kind, including places removed since the recorded run."""
    entry = catalogue._read_history(root / catalogue.PLACE_HISTORY_NAME).get(name)
    return entry[0] if entry else None


def developer_view(path):
    """Only an unconfigured machine can use the default local route."""
    root = Path(remote_route_setting._checked_path(path)).parent
    return read_new_settings(root, optional=True) or remote_route_setting._mac()


def _entry(place, route):
    spec = place['routes'][route]
    signin = dict(spec['signin'])
    entry = {k: place[k] for k in ('host', 'user', 'repo_path')}
    entry.update(executable=spec['executable'], config_dirs=signin)
    if place['capacity'] != 1:
        entry['places'] = place['capacity']
    if place['ssh_config']:
        entry['ssh_config'] = True
    for key in EXTRA_PATHS:
        label = '@legacy-' + key
        if label in signin:
            entry[key] = signin.pop(label)
    return entry


def _reverse(root, view):
    """Only emit settings whose checked forward projection is lossless."""
    files = {}
    selections = {}
    for route in ROUTES:
        assignment = view.setting.assignment(route + '-developer')
        if assignment.places == ('local',):
            doc = {'route': 'mac'}
        else:
            entries = [_entry(view.places[name], route) for name in assignment.places]
            doc = {'route': 'remote', 'remote_commands': 'on' if assignment.commands else 'off'}
            if len(entries) == 1:
                doc['host_entry'] = entries[0]
            else:
                doc['host_entries'] = entries
            if assignment.overflow:
                doc['full_to_mac'] = 'on'
        selections[route] = remote_route_setting._selection(doc, True, True, True)
        files[route + '-route.json'] = doc

    hosts = {}
    for alias, name in view.aliases.items():
        place = view.places[name]
        keys = task_store.REMOTE_TEST_HOST_KEYS | set(task_store.REMOTE_TEST_HOST_OPTIONS)
        hosts[alias] = {k: place[k] for k in keys if place.get(k) is not None}
        task_store.check_remote_test_host(hosts[alias], task_store.REMOTE_TEST_HOST_KEYS)
    exact = view.setting.tests.exact_head
    default = next(iter(hosts), None)
    if exact == ('local',):
        test_setting = {'backend': backend.BACKEND_LOCAL, backend.LOCAL_RISK_KEY: True}
    elif exact == ('suite',):
        test_setting = {'backend': backend.BACKEND_GITHUB_HOSTED}
    else:
        test_setting = {'backend': backend.BACKEND_EC2}
        if exact:
            default = 'ec2-' + exact[0][5:]
    if hosts:
        if default not in hosts or len(hosts) > 16:
            raise MigrationError(UNSUPPORTED)
        ordered = sorted(hosts, key=lambda name: int(name[4:]))
        hosts = {name: hosts[name] for name in ordered}
        files[REMOTE] = {'default': default, 'hosts': [
            dict(entry, name=name) for name, entry in hosts.items()]}
        if (len(hosts) == 1 and default == 'ec2-1' and
                set(hosts[default]) == task_store.REMOTE_TEST_HOST_KEYS):
            files[REMOTE] = hosts[default]
    elif _present(root / REMOTE):
        # Restoring this view would require deleting an existing setting.
        raise MigrationError(CONFLICT)
    files[BACKEND] = test_setting
    _agree(view, _build(selections, default, hosts, test_setting, {}))
    return files


def _write(root, files, overwrite):
    data = {root / name: _encode(doc) for name, doc in files.items()}
    for path, raw in data.items():
        if len(raw) > (4096 if path.name in (REMOTE, BACKEND) else catalogue.MAX_CATALOGUE_BYTES):
            raise MigrationError(UNSUPPORTED)
        if _present(path):
            if not overwrite:
                raise MigrationError('SETTINGS_FILE_EXISTS')
            if not stat.S_ISREG(path.lstat().st_mode):
                raise MigrationError(INVALID)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path, raw in data.items():
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                if overwrite:
                    os.replace(temporary, path)
                else:
                    os.link(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)


def convert(directory=None, *, write=False, to_legacy=False, overwrite=False):
    """Return the output documents. With no flags, create no files or history."""
    root = catalogue.default_path().parent if directory is None else Path(directory).absolute()
    view = _new(root) if to_legacy else _legacy(root, preview=True)
    _check_history(root, view)
    files = _reverse(root, view) if to_legacy else view.files
    if write or to_legacy:
        _write(root, files, overwrite)
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for flag in ('--dry-run', '--write', '--to-legacy', '--check'):
        group.add_argument(flag, action='store_true')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args(argv)
    if args.check:
        return _check_pair()
    try:
        files = convert(write=args.write, to_legacy=args.to_legacy, overwrite=args.overwrite)
        if args.dry_run:
            print(json.dumps(files, indent=2))
    except MigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, RecursionError, task_store.LLMToolError,
            catalogue._Refused, deployment._Invalid, remote_route_setting._Refused):
        print(INVALID, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
