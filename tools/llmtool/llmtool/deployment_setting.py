"""Checked deployment assignments (#4196). No dispatch or launch authority."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Mapping

from . import place_catalogue as catalogue
from .worker_dispatch import DEBUG_WORKERS, WORKERS, worker_key_for

_ROLES = WORKERS | DEBUG_WORKERS | {'pm'}
_INVALID = 'DEPLOYMENT_SHAPE_INVALID'
_CANNOT_CONFINE = 'PLACE_CANNOT_CONFINE_COMMANDS'
# O-11: the home LLM route reaches its model through the network, so the
# Owner may accept that network use, only for this role at local places.
# #4202: the Claude CLI must reach its model service from a remote host, so
# the Owner may accept that network use, only for this role at ssh places.
# The Owner also accepted the same terms for the OpenCode Developer at ssh
# places. No other role may carry the list.
_NETWORK_ACCEPT_KIND = MappingProxyType({
    'gw-agent': 'local',
    'claude-developer': 'ssh',
    'opencode-developer': 'ssh',
})
_NETWORK_ACCEPTED = 'command_network_accepted'


@dataclass(frozen=True)
class Assignment:
    places: tuple[str, ...]
    overflow: str | None
    commands: frozenset[str]
    # Only from the Owner's setting file; never defaulted or from evidence.
    network_accepted: frozenset[str] = frozenset()


@dataclass(frozen=True)
class TestPlaces:
    exact_head: tuple[str, ...] = ()
    in_run: tuple[str, ...] = ()
    local_risk_acknowledged: bool = False


@dataclass(frozen=True)
class Deployment:
    roles: Mapping[str, Assignment]
    tests: TestPlaces
    boundaries: Mapping[tuple[str, str], str]
    local_ids: tuple[str, ...]
    remote_ids: tuple[str, ...] = ()

    def assignment(self, role: str) -> Assignment:
        """Resolve an omitted role only to an unambiguous local place."""
        if role not in _ROLES:
            raise ValueError('DEPLOYMENT_UNKNOWN_ROLE')
        if role in self.roles:
            return self.roles[role]
        if len(self.local_ids) != 1:
            raise ValueError('DEPLOYMENT_LOCAL_UNRESOLVED')
        return Assignment(self.local_ids, None, frozenset())


@dataclass(frozen=True)
class BoundaryEvidence:
    """Caller attestation for this run's probe or the route's declaration.

    Report the full §3.3 scope, including private state, protected reads,
    Git and network reach. A successful write-only probe is insufficient.
    """
    place: str
    route: str
    kind: str
    digest: str
    writes_confined: bool
    reads_confined: bool
    git_protected: bool
    network_confined: bool
    probe_verified: bool = False


@dataclass(frozen=True)
class Ability:
    decision: str
    boundary: str | None = None
    digest: str | None = None


def command_ability(setting: Deployment, role: str, route: str, place: str,
                    *, evidence: BoundaryEvidence | None = None) -> Ability:
    """Return on with evidence, off, or a refusal that must stop launch."""
    if role not in _ROLES:
        return Ability('DEPLOYMENT_UNKNOWN_ROLE')
    assignment = setting.roles.get(role)
    if assignment is None or place not in assignment.commands:
        return Ability('off')
    kind = setting.boundaries.get((place, route))
    # The setting check admits the acceptance only for gw-agent at local
    # places and claude-developer or opencode-developer at remote places;
    # re-check both here so no other path can widen it.
    accept_kind = _NETWORK_ACCEPT_KIND.get(role)
    kind_ids = {'local': setting.local_ids, 'ssh': setting.remote_ids}
    network_accepted = (accept_kind is not None and
                        place in kind_ids[accept_kind] and
                        place in assignment.network_accepted)
    if (kind not in ('place', 'route') or
            (role != 'pm' and worker_key_for(route) != role) or
            evidence is None or
            (evidence.place, evidence.route, evidence.kind) != (place, route, kind) or
            type(evidence.digest) is not str or
            not re.fullmatch(r'[0-9a-f]{64}', evidence.digest) or
            evidence.writes_confined is not True or
            evidence.reads_confined is not True or
            evidence.git_protected is not True or
            (evidence.network_confined is not True and not network_accepted) or
            (kind == 'place' and evidence.probe_verified is not True)):
        return Ability(_CANNOT_CONFINE)
    return Ability('on', kind, evidence.digest)


class _Invalid(Exception):
    pass


def _place_id(value: Any, places: dict) -> str:
    if type(value) is not str:
        raise _Invalid(_INVALID)
    if value not in places:
        raise _Invalid('DEPLOYMENT_UNKNOWN_PLACE')
    return value


def _ids(values: Any, places: dict) -> tuple[str, ...]:
    if type(values) is not list:
        raise _Invalid(_INVALID)
    ids = tuple(_place_id(value, places) for value in values)
    if len(set(ids)) != len(ids):
        raise _Invalid('DEPLOYMENT_DUPLICATE_PLACE')
    return ids


def _assignment(role: str, entry: Any, places: dict) -> Assignment:
    if role not in _ROLES:
        raise _Invalid('DEPLOYMENT_UNKNOWN_ROLE')
    if (type(entry) is not dict or
            entry.keys() - {'places', 'overflow', 'commands', _NETWORK_ACCEPTED}):
        raise _Invalid(_INVALID)
    ordered = _ids(entry.get('places'), places)
    if not ordered:
        raise _Invalid(_INVALID)
    overflow = None
    if 'overflow' in entry:
        overflow = _place_id(entry['overflow'], places)
        if overflow in ordered:
            raise _Invalid('DEPLOYMENT_DUPLICATE_PLACE')
    commands = entry.get('commands', {})
    if type(commands) is not dict:
        raise _Invalid(_INVALID)
    for name, value in commands.items():
        _place_id(name, places)
        if value != 'on' or (name not in ordered and name != overflow):
            raise _Invalid(_INVALID)
    is_read_only = role in DEBUG_WORKERS or role.endswith('-reviewer')
    if commands and is_read_only:
        raise _Invalid('DEPLOYMENT_READ_ONLY_COMMANDS')
    assigned_places = ordered if overflow is None else ordered + (overflow,)
    if is_read_only and any(places[name]['kind'] != 'local' for name in assigned_places):
        raise _Invalid('DEPLOYMENT_READ_ONLY_LOCAL_ONLY')
    return Assignment(ordered, overflow, frozenset(commands),
                      _network_accepted(role, entry, commands, places))


def _network_accepted(role: str, entry: dict, commands: dict,
                      places: dict) -> frozenset[str]:
    """Read the Owner's O-11 acceptance; absent means none.

    Every fault refuses the whole setting as invalid, as an unknown key does:
    another role, an unknown place, a place of the wrong kind for the role
    (gw-agent: local; claude-developer and opencode-developer: ssh), or a
    place where this role's commands are not on.
    """
    if _NETWORK_ACCEPTED not in entry:
        return frozenset()
    names = entry[_NETWORK_ACCEPTED]
    accept_kind = _NETWORK_ACCEPT_KIND.get(role)
    if (accept_kind is None or type(names) is not list or not names or
            any(type(name) is not str for name in names) or
            len(set(names)) != len(names) or
            any(name not in places or places[name]['kind'] != accept_kind or
                name not in commands for name in names)):
        raise _Invalid(_INVALID)
    return frozenset(names)


def _tests(entry: Any, places: dict) -> TestPlaces:
    if (type(entry) is not dict or
            entry.keys() - {'exact_head', 'in_run', 'local_risk_acknowledged'}):
        raise _Invalid(_INVALID)
    exact = _ids(entry.get('exact_head', []), places)
    inside = _ids(entry.get('in_run', []), places)
    ack = entry.get('local_risk_acknowledged', False)
    if type(ack) is not bool or ('exact_head' in entry and not exact):
        raise _Invalid(_INVALID)
    if not ack and any(places[name]['kind'] == 'local' for name in exact + inside):
        raise _Invalid('DEPLOYMENT_LOCAL_ACK_REQUIRED')
    return TestPlaces(exact, inside, ack)


def _checked(data: Any, places: dict) -> Deployment:
    if (type(data) is not dict or data.keys() - {'roles', 'tests'} or
            type(data.get('roles')) is not dict):
        raise _Invalid(_INVALID)
    roles = {role: _assignment(role, entry, places)
             for role, entry in data['roles'].items()}
    boundaries = {
        (name, route): spec['confinement']
        for name, place in places.items()
        for route, spec in place.get('routes', {}).items()
        if spec['can_confine_commands']
    }
    local = tuple(name for name, place in places.items() if place['kind'] == 'local')
    remote = tuple(name for name, place in places.items() if place['kind'] == 'ssh')
    return Deployment(MappingProxyType(roles), _tests(data.get('tests', {}), places),
                      MappingProxyType(boundaries), local, remote)


def check_planned_deployment(raw: bytes, places: dict) -> dict[str, Any]:
    """Check planned deployment bytes against already checked places.

    Uses the reader's own size, strict JSON and deployment checks, and writes
    nothing. Returns the same result shape as ``read_deployment_setting``.
    """
    try:
        if len(raw) > catalogue.MAX_CATALOGUE_BYTES:
            raise _Invalid('DEPLOYMENT_TOO_LARGE')
        data = catalogue._parse_json(raw, 'DEPLOYMENT_JSON_INVALID')
        setting = _checked(data, places)
    except catalogue._Refused as exc:
        code = exc.code.replace('PLACE_CATALOGUE_', 'DEPLOYMENT_', 1)
    except _Invalid as exc:
        code = str(exc)
    else:
        return {'ok': True, 'code': 'DEPLOYMENT_OK', 'setting': setting}
    return {'ok': False, 'code': code, 'setting': None}


def default_path() -> Path:
    return Path.home() / '.config' / 'llmtool' / 'deployment.json'


def read_deployment_setting(path: str | Path | None = None, *,
                            catalogue_path: str | Path | None = None) -> dict[str, Any]:
    """Read deployment.json and the adjacent places.json unless overridden.

    Only DEPLOYMENT_OK carries a setting. Absence is distinct from refusal.
    The catalogue reader maintains its own endpoint history as usual.
    """
    try:
        # Share the catalogue's bounded, owner-only file and strict JSON checks.
        checked = catalogue._checked_path(default_path() if path is None else path)
        raw = catalogue._read_bytes(checked)
        if raw is None:
            return {'ok': True, 'code': 'DEPLOYMENT_ABSENT', 'setting': None}
        data = catalogue._parse_json(raw, 'DEPLOYMENT_JSON_INVALID')
        if catalogue_path is None:
            catalogue_path = Path(checked).with_name('places.json')
        try:
            result = catalogue.read_place_catalogue(catalogue_path)
        except TypeError:
            # The catalogue's confinement membership check can receive a
            # JSON array or object. Neither can describe a boundary.
            raise _Invalid('PLACE_CATALOGUE_SHAPE_INVALID') from None
        if result['code'] != catalogue.PLACE_CATALOGUE_OK:
            raise _Invalid(result['code'])
        setting = _checked(data, result['places'])
    except catalogue._Refused as exc:
        code = exc.code.replace('PLACE_CATALOGUE_', 'DEPLOYMENT_', 1)
    except _Invalid as exc:
        code = str(exc)
    else:
        return {'ok': True, 'code': 'DEPLOYMENT_OK', 'setting': setting}
    return {'ok': False, 'code': code, 'setting': None}
