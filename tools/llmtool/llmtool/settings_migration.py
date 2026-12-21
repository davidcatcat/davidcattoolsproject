"""Installed settings-pair check and runtime legacy compatibility validation (#4197, #4203).

Run with --check to validate the installed pair without writing; it reports
only codes and role counts. The conversion and write modes (--dry-run,
--write, --to-legacy and --overwrite) are retired.
No place in this view is authority to launch a process.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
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


def legacy_commands(route, selection, config):
    if selection['route'] != 'remote':
        return False
    return selection.get('remote_commands') is True


def _new(root):
    files = {}
    for name in NEW:
        raw = catalogue._read_bytes(str(root / name))
        if raw is None:
            raise MigrationError('SETTINGS_PAIR_INCOMPLETE')
        files[name] = catalogue._parse_json(raw, INVALID)
    return _checked(files)


def _read_pair(root):
    """Validate the installed pair and both histories without recording bindings."""
    if any(_present(root / name) for name in OLD):
        raise SettingsFilesRetired()
    view = _new(root)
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
    except (SettingsFilesRetired, catalogue._Refused, remote_route_setting._Refused) as exc:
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
