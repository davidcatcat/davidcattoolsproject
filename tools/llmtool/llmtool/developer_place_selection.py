"""One settings snapshot per Developer run, one command decision per attempted place."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re

from . import deployment_setting as deployment
from . import place_catalogue, remote_route_setting as legacy, settings_migration as migration
from . import remote_sandbox_evidence, test_request
from .worker_dispatch import worker_key_for

# #4202: the structural answer for a position whose command decision can only
# come from the proof of the run itself.
NEEDS_PROOF = 'needs_proof'
SettingsFilesRetired = migration.SettingsFilesRetired
# #4202: fixed codes of a decision from the host's returned evidence.
COMMAND_POSITION_INVALID = 'COMMAND_POSITION_INVALID'
HOST_PROOF_INVALID = 'COMMAND_HOST_PROOF_INVALID'
HOST_PROOF_DISAGREES = 'COMMAND_HOST_PROOF_DISAGREES'
# #4202: the fixed code of a local run's proof that is missing, not verified
# or not of the shape a boundary's verify returns.
RUN_PROOF_INVALID = 'COMMAND_RUN_PROOF_INVALID'
# The proof facts a local boundary may report; each must be a literal bool.
_RUN_PROOF_FACTS = ('writes_confined', 'reads_confined', 'git_protected',
                    'network_confined')
# The points the host must always prove; the network is asked of the rule.
_ALWAYS_PROVED = frozenset(('writes', 'reads', 'git'))
# Stands in for a digest only when asking the setting's rule a question.
# Never recorded, never returned and never part of a decision.
_RULE_QUESTION_DIGEST = '0' * 64


def probe_boundary(route, place, spec, proof=None):
    """Bind a boundary proof to its profile and the facts it actually proved.

    Without a proof, nothing is attested. The host's later bwrap /true
    checks startup only. It does not test write_paths, protected reads, Git
    or egress. A catalogue declaration is not a probe or a policy digest.
    """
    proof = proof if isinstance(proof, dict) else {}
    facts = dict(
        writes_confined=proof.get('writes_confined') is True,
        reads_confined=proof.get('reads_confined') is True,
        git_protected=proof.get('git_protected') is True,
        network_confined=proof.get('network_confined') is True,
        probe_verified=proof.get('verified') is True)
    profile = proof.get('policy_sha256')
    digest = ''
    if type(profile) is str and re.fullmatch('[0-9a-f]{64}', profile):
        payload = json.dumps(dict(policy_sha256=profile, **facts), sort_keys=True)
        digest = hashlib.sha256(payload.encode('utf-8')).hexdigest()
    return deployment.BoundaryEvidence(
        place, route, spec.get('confinement') or 'none', digest, **facts)


def _host_evidence(value):
    """A copy of the host's evidence when it parses exactly as returned, else None."""
    if type(value) is not dict:
        return None
    try:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True,
                         separators=(',', ':')).encode('ascii')
        parsed = remote_sandbox_evidence.parse_evidence(raw)
    except Exception:
        return None
    return parsed if parsed == value else None


def _run_proof(value):
    """A plain copy of a local run's checked proof, else None.

    The proof must be a mapping whose ``verified`` is literally True and
    whose ``policy_sha256`` is 64 lower-case hex; any confinement fact it
    carries must be a literal bool. A fact it does not carry is not proved.
    """
    if not isinstance(value, Mapping):
        return None
    proof = dict(value)
    profile = proof.get('policy_sha256')
    if (proof.get('verified') is not True or type(profile) is not str or
            not re.fullmatch('[0-9a-f]{64}', profile) or
            any(name in proof and type(proof[name]) is not bool
                for name in _RUN_PROOF_FACTS)):
        return None
    return proof


@dataclass(frozen=True)
class Decision:
    source: str
    evidence: deployment.BoundaryEvidence
    ability: deployment.Ability

    @property
    def refusal(self):
        return None if self.ability.decision in ('on', 'off') else self.ability.decision

    @property
    def enabled(self):
        return self.ability.decision == 'on'


@dataclass
class Selection:
    route: str
    entries: tuple = ()
    overflow_to_local: bool = False
    error: str | None = None
    view: migration.View | None = None
    names: tuple = ()
    stated: bool | None = None
    legacy_enabled: bool = False
    several: bool = False
    first: Decision | None = None

    def decide(self, position):
        if position == 0 and self.first is not None:
            return self.first
        remote = position < len(self.entries)
        if self.view is None:
            name = f'run-{position + 1}' if remote else 'local'
            spec = {'confinement': 'place'} if remote or self.route == 'claude' else {}
            evidence = probe_boundary(self.route, name, spec)
            enabled = remote and self.legacy_enabled
            return Decision('legacy', evidence, deployment.Ability('on' if enabled else 'off'))
        name = self.names[position]
        spec = self.view.places[name]['routes'][self.route]
        evidence = probe_boundary(self.route, name, spec)
        ability = deployment.command_ability(
            self.view.setting, worker_key_for(self.route), self.route, name, evidence=evidence)
        return Decision('deployment', evidence, ability)

    # #4202: three answers for the remote delegate. They read only this
    # selection's settings snapshot and leave decide() and record() unchanged.

    def _place(self, position):
        """(place, kind) for a position of the new files, else None."""
        if (self.view is None or type(position) is not int or
                not 0 <= position < len(self.names)):
            return None
        name = self.names[position]
        spec = self.view.places[name]['routes'][self.route]
        return name, spec.get('confinement') or 'none'

    def _ability(self, name, evidence):
        return deployment.command_ability(
            self.view.setting, worker_key_for(self.route), self.route, name,
            evidence=evidence)

    def _rule_answer(self, name, kind, *, network):
        """Ask the setting's rule what it answers if only ``network`` were open.

        Every other fact stands in as proved, so the answer tells whether the
        rule could ever give on here. Never used as, or kept in, a decision.
        """
        question = deployment.BoundaryEvidence(
            name, self.route, kind, _RULE_QUESTION_DIGEST, writes_confined=True,
            reads_confined=True, git_protected=True, network_confined=network,
            probe_verified=True)
        return self._ability(name, question).decision

    def command_need(self, position):
        """#4202: the structural answer for a position; looks at no evidence.

        ``'off'`` when the role's commands are not configured for the place
        (as decide() answers on main); ``NEEDS_PROOF`` when only the proof of
        the run can decide; else the refusal code of a fault no proof could
        mend (no usable boundary kind, the route not of the role).
        None with the old settings, whose decision stays decide()'s.
        ``COMMAND_POSITION_INVALID`` for a position this selection does not
        hold. Never raises.
        """
        if self.view is None:
            return None
        try:
            place = self._place(position)
            if place is None:
                return COMMAND_POSITION_INVALID
            name, kind = place
            unproved = self._ability(name, None).decision
            if unproved == 'off':
                return 'off'
            if unproved != deployment._CANNOT_CONFINE:
                return unproved
            answer = self._rule_answer(name, kind, network=True)
            return NEEDS_PROOF if answer == 'on' else answer
        except Exception:
            return COMMAND_POSITION_INVALID

    def required_points(self, position):
        """#4202: the host probe points that must be proved for a remote position.

        A frozenset of names from remote_sandbox_evidence.EVIDENCE_POINTS:
        writes, reads and Git always, and the network unless the setting's own
        rule (the ability function, asked here) lets the Owner's recorded
        acceptance stand in for it for this role and place. None when the
        position is not remote or command_need() is not ``NEEDS_PROOF``.
        """
        if (type(position) is not int or not 0 <= position < len(self.entries) or
                self.command_need(position) != NEEDS_PROOF):
            return None
        name, kind = self._place(position)
        if self._rule_answer(name, kind, network=False) == 'on':
            return frozenset(_ALWAYS_PROVED)
        return frozenset(_ALWAYS_PROVED | {'network'})

    def decide_from_host(self, position, sandbox_evidence, launch_state):
        """#4202: the decision for a remote position from the host's evidence.

        ``sandbox_evidence`` is the host probe's evidence exactly as
        remote_sandbox_evidence parses it (four points and a digest) and
        ``launch_state`` the remote result's own. Each fact is True only
        when the host's point is literally True; the digest is the host's
        and the kind the place's. The unchanged ability function is asked.
        The decision (in the form record() stores) is on only when the host
        launched the run and the ability function answers on. A launched run
        it refuses, or an unlaunched one it would allow, carries
        ``HOST_PROOF_DISAGREES``; missing or malformed evidence, or a
        position that does not need the proof, carries
        ``HOST_PROOF_INVALID``. A structural off or refusal is decide()'s.
        Never raises.
        """
        try:
            need = self.command_need(position)
            if need not in (None, NEEDS_PROOF, COMMAND_POSITION_INVALID):
                return self.decide(position)
            place = self._place(position)
            remote = type(position) is int and 0 <= position < len(self.entries)
            if need != NEEDS_PROOF or place is None or not remote:
                return self._invalid_host_proof(place)
            name, kind = place
            evidence = _host_evidence(sandbox_evidence)
            if evidence is None:
                return self._invalid_host_proof(place)
            mapped = deployment.BoundaryEvidence(
                name, self.route, kind, evidence['digest'],
                writes_confined=evidence['writes'] is True,
                reads_confined=evidence['reads'] is True,
                git_protected=evidence['git'] is True,
                network_confined=evidence['network'] is True,
                probe_verified=True)
            ability = self._ability(name, mapped)
            from . import remote_developer_run
            launched = (type(launch_state) is str and
                        launch_state == remote_developer_run.LAUNCH_STATE_LAUNCHED)
            if launched != (ability.decision == 'on'):
                ability = deployment.Ability(HOST_PROOF_DISAGREES)
            return Decision('deployment', mapped, ability)
        except Exception:
            return self._invalid_host_proof(None)

    def _invalid_host_proof(self, place):
        return self._unproved(place, HOST_PROOF_INVALID)

    def _unproved(self, place, code):
        name, kind = place if place is not None else ('', 'none')
        evidence = deployment.BoundaryEvidence(
            name, self.route, kind, '', writes_confined=False, reads_confined=False,
            git_protected=False, network_confined=False, probe_verified=False)
        return Decision('deployment', evidence, deployment.Ability(code))

    def _local_place(self, position):
        """(place, kind) when the position is this selection's local place, else None."""
        place = self._place(position)
        if place is None or position != len(self.entries):
            return None
        name = place[0]
        if (self.view.places[name].get('kind') != 'local' or
                name not in self.view.setting.local_ids):
            return None
        return place

    def decide_from_run_proof(self, position, proof):
        """#4202: the decision for the local position from this run's own proof.

        ``proof`` is the checked proof the shared runner hands its
        ``command_decision`` callback. It maps to evidence through
        probe_boundary() and the unchanged ability function decides, so a
        fact counts only when the proof holds it literally True and the
        network only by a proved fact or the Owner's acceptance the rule
        admits for this role and kind of place. A structural off or refusal
        is decide()'s. A position that is not the local place, the old
        settings, or a position that does not need the proof carry
        ``COMMAND_POSITION_INVALID``; a missing, unverified or malformed
        proof carries ``RUN_PROOF_INVALID``. Never raises.
        """
        try:
            need = self.command_need(position)
            if need not in (None, NEEDS_PROOF, COMMAND_POSITION_INVALID):
                return self.decide(position)
            place = self._local_place(position)
            if need != NEEDS_PROOF or place is None:
                return self._unproved(place, COMMAND_POSITION_INVALID)
            checked = _run_proof(proof)
            if checked is None:
                return self._unproved(place, RUN_PROOF_INVALID)
            name, _kind = place
            spec = self.view.places[name]['routes'][self.route]
            evidence = probe_boundary(self.route, name, spec, checked)
            return Decision('deployment', evidence, self._ability(name, evidence))
        except Exception:
            return self._unproved(None, RUN_PROOF_INVALID)

    def run_proof_callback(self, position, *, on_decision=None):
        """#4202: the shared runner's ``command_decision`` for the local position.

        None (give the runner no callback, so it behaves as on main) unless
        this is the local position of the new files and command_need() is
        ``NEEDS_PROOF``. Otherwise a callable that takes the runner's copy of
        the proof and answers 'on' only when decide_from_run_proof() is on,
        else that decision's refusal code; it never answers 'off'.
        ``on_decision`` (optional) receives the Decision before the answer,
        for example to record it; what it raises reaches the runner, which
        refuses the run.
        """
        if self.command_need(position) != NEEDS_PROOF or self._local_place(position) is None:
            return None

        def command_decision(proof):
            decision = self.decide_from_run_proof(position, proof)
            if on_decision is not None:
                on_decision(decision)
            if decision.enabled:
                return 'on'
            return decision.refusal or RUN_PROOF_INVALID
        return command_decision

    def in_run_tests(self):
        """#4199: may the prompt tell this run to test inside its run directory?

        None with the old settings (or a refused read): the prompts keep the
        text of main. With the new pair, True only when the role's commands
        are on at one place or more and test_request.resolve_test_route
        answers TESTS_IN_RUN_DIRECTORY for every such place, from this
        selection's own settings snapshot (no file is read again). Otherwise
        False, also when an input is refused. Never raises.
        """
        if self.view is None:
            return None
        try:
            setting = self.view.setting
            places = sorted(setting.assignment(worker_key_for(self.route)).commands)
            in_run = setting.tests.in_run
            return bool(places) and all(
                test_request.resolve_test_route(True, name, in_run) ==
                test_request.TESTS_IN_RUN_DIRECTORY for name in places)
        except Exception:
            return False

    def test_place(self, position):
        """#4199: the test place for a test request of a run at this position.

        None with the old settings, a position this selection does not hold,
        commands off at the place, a place listed in ``tests.in_run``, no
        usable first ``tests.exact_head`` place, or any refusal or failure.
        The answer comes only from this selection's settings snapshot.
        """
        if self.view is None:
            return None
        try:
            if type(position) is not int or not 0 <= position < len(self.names):
                return None
            name = self.names[position]
            setting = self.view.setting
            commands = setting.assignment(worker_key_for(self.route)).commands
            if name not in commands:
                return None
            if (test_request.resolve_test_route(True, name, setting.tests.in_run) !=
                    test_request.TEST_REQUEST):
                return None
            return test_request.test_place_for_request(
                setting.tests.exact_head, self.view.places)
        except Exception:
            return None

    # The name that mirrors test_request.test_place_for_request.
    test_place_for_request = test_place

    def result(self):
        """Compatibility with the delegates' public five-part selectors."""
        code = self.error or self.first.refusal
        claude = self.route == 'claude'
        if code:
            return 'REFUSED', None, code, False, None if claude else False
        commands = self.stated if claude and self.view is None else self.first.enabled
        if not self.entries:
            return 'MAC', None, None, False, commands
        entries = self.entries
        if not claude:
            entries = list(entries) if self.several else entries[0]
        return 'REMOTE', entries, None, self.overflow_to_local, commands


def _legacy_selection(route, setting, config):
    if type(setting) is not dict:
        raise migration.MigrationError(legacy.ROUTE_SETTING_UNREADABLE)
    if setting.get('ok') is not True:
        raise migration.MigrationError(setting.get('code'))
    entries = ()
    if (setting.get('route'), setting.get('code')) == ('remote', legacy.ROUTE_SETTING_REMOTE):
        entries = setting.get('host_entries', [setting['host_entry']])
        if (type(setting['host_entry']) is not dict or type(entries) is not list or not entries or
                any(type(entry) is not dict for entry in entries)):
            raise migration.MigrationError(legacy.ROUTE_SETTING_UNREADABLE)
    elif (setting.get('route'), setting.get('code')) != ('mac', legacy.ROUTE_SETTING_MAC):
        raise migration.MigrationError(legacy.ROUTE_SETTING_UNREADABLE)
    stated = setting.get('remote_commands')
    return Selection(route, tuple(entries), bool(entries) and setting.get('full_to_mac') is True,
                     stated=stated if type(stated) is bool else None,
                     legacy_enabled=migration.legacy_commands(route, setting, config),
                     several='host_entries' in setting)


def _host(place, route, account):
    spec = place['routes'][route]
    signin = spec['signin']
    if isinstance(signin, dict):
        entry = migration._entry(place, route)
        if route == 'opencode' and 'opencode_data_dir' not in entry:
            dirs = entry['config_dirs']
            if len(dirs) == 1:
                entry['opencode_data_dir'] = next(iter(dirs.values()))
    else:
        entry = {key: place[key] for key in ('host', 'user', 'repo_path', 'ssh_config')}
        entry.update(executable=spec['executable'], places=place['capacity'],
                     config_dirs={account or route: signin})
        if route == 'opencode':
            entry['opencode_data_dir'] = signin
    return entry


def _deployment_selection(route, view, account):
    assignment = view.setting.assignment(worker_key_for(route))
    names = assignment.places
    if assignment.overflow:
        names += (assignment.overflow,)
    entries = []
    for name in names:
        place = view.places[name]
        if route not in place.get('routes', {}):
            raise migration.MigrationError('DEPLOYMENT_ROUTE_UNAVAILABLE')
        if place['kind'] == 'local':
            # The local executor has no "full, nothing started" outcome.
            # Nothing following it can be reached by either route.
            break
        # The gateway's checked catalogue entry has an environment reference,
        # not a config directory. It cannot be a legacy CLI launch entry.
        entries.append(place if route == 'gw-agent' else _host(place, route, account))
    if entries and route != 'gw-agent':
        entries = legacy._checked_entries(entries)
    return Selection(route, tuple(entries), bool(entries) and len(entries) < len(names),
                     view=view, names=names, several=len(entries) > 1)


def check_unpaired(path):
    """Stop before binding the worktree if this installation needs conversion."""
    try:
        migration.paired(Path(legacy._checked_path(path)).parent)
    except (legacy._Refused, OSError):
        # Leave other path errors to the normal selection refusal.
        pass


def select(route, path, *, config=None, account=None, commands_only=False):
    """In commands_only mode return None when no deployment commands are requested.

    The local gateway has no legacy place selector. Even a migrated catalogue
    can omit its route entirely when it has no command assignment.
    """
    try:
        view = migration.developer_view(path)
        if commands_only:
            assignment = (view.setting.roles.get(worker_key_for(route))
                          if isinstance(view, migration.View) else None)
            if not assignment or not assignment.commands:
                return None
        if isinstance(view, migration.View):
            selection = _deployment_selection(route, view, account)
        else:
            selection = _legacy_selection(route, view, config)
        selection.first = selection.decide(0)
        return selection
    except (SettingsFilesRetired, legacy._Refused, place_catalogue._Refused) as exc:
        code = exc.code
    except (migration.MigrationError, deployment._Invalid) as exc:
        code = str(exc)
    except ValueError as exc:
        code = str(exc) if str(exc) == 'DEPLOYMENT_LOCAL_UNRESOLVED' else migration.INVALID
    except Exception:
        code = legacy.ROUTE_SETTING_UNREADABLE
    if not isinstance(code, str) or not re.fullmatch('[A-Z0-9_]{1,64}', code):
        code = legacy.ROUTE_SETTING_UNREADABLE
    return Selection(route, error=code)


def select_hosts_for_doctor(route, path):
    """Return ``(route_kind, host_entries, refusal, needs_proof)`` for doctor.

    ``route_kind`` is ``'MAC'``, ``'REMOTE'`` or ``'REFUSED'``.
    ``host_entries`` is always a tuple of validated host entry dicts when
    ``route_kind`` is ``'REMOTE'`` (whether one host or several), else None.
    When the only reason the selection refuses the first remote place is that
    only each run's host proof can decide commands there, ``route_kind`` is
    ``'REMOTE'``, ``host_entries`` is ``selection.entries``, ``refusal`` is
    None, and ``needs_proof`` is True.
    """
    selection = select(route, path)
    kind, _entries, refusal = selection.result()[:3]
    deferred = (not selection.error and bool(selection.entries) and
                selection.command_need(0) == NEEDS_PROOF)
    if deferred:
        return 'REMOTE', selection.entries, None, True
    if kind == 'REMOTE':
        return 'REMOTE', selection.entries, None, False
    return kind, None, refusal, False


def record(store, task, developer, decision, *, withheld=None):
    """Atomic admission record beside the strict Task, keyed by assignment.

    Only structural evidence. Never copy a host, account or path into it.
    """
    if decision is None or not hasattr(store, '_write_sidecar_at'):
        return
    assignment = developer['assignment_id']
    if not re.fullmatch('[a-zA-Z0-9_-]{1,128}', assignment):
        raise ValueError('COMMAND_RECORD_INVALID')
    data = dict(task_id=task['task_id'], run_id=task['run_id'], assignment_id=assignment,
                source_sha=developer['source_sha'], **asdict(decision),
                command_tool=decision.enabled and withheld is None, withheld=withheld)
    directory = store._dirfd()
    try:
        store._write_sidecar_at(directory, 'command-ability-' + assignment + '.json',
                                json.dumps(data, sort_keys=True).encode() + b'\n',
                                code='COMMAND_RECORD')
    finally:
        os.close(directory)
