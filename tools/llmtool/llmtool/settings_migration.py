"""Installed settings-pair check and runtime legacy compatibility validation (#4197, #4203).

Run with --check to validate the installed pair without writing; it reports
only codes and role counts. The conversion and write modes (--dry-run,
--write, --to-legacy and --overwrite) are retired.
No place in this view is authority to launch a process.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys

from . import ci_profile
from . import remote_route_setting, selfdev_test_backend as backend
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
    return selection.get('remote_commands') is True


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
        if test_setting['backend'] == backend.BACKEND_SSH:
            tests['exact_head'] = ids
    if test_setting['backend'] == backend.BACKEND_CI:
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', required=True)
    parser.parse_args(argv)
    return _check_pair()


if __name__ == '__main__':
    sys.exit(main())
