"""Developer command admission with temporary settings and injected providers."""

from dataclasses import asdict, replace
import hashlib
import json
import subprocess
from unittest.mock import patch

from llmtool import deployment_setting, developer_place_selection as selection
from llmtool import settings_migration, task_store, task_completion, test_request

import test_opencode_remote_route_3987 as opencode
import test_opencode_several_hosts_4028 as hosts
import test_remote_claude_route_wiring_3718 as claude
from test_opencode_host_commands_4139 import BASH, _tree
from test_claude_host_commands_4139 import (
    COMMAND_TOOL_ARGS, FILE_TOOLS_ARGS, _CommandTransport, _tools, _with_config)
from test_claude_several_hosts_3718 import FIRST, _run_with_full

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule
DIGEST = hashlib.sha256(b'complete boundary for this run').hexdigest()


class _ProofTransport(_CommandTransport):
    """Report the probe before either refusing or starting the scripted CLI."""

    def __init__(self, *, network=True):
        super().__init__()
        self.evidence = dict(writes=True, reads=True, git=True, network=network, digest=DIGEST)
        self.probes = []

    def __call__(self, argv, script, timeout):
        if argv[-1] == '-':
            payload = claude._payload(script)
            if 'required_points' in payload:
                self.probes.append(payload)
                raw = json.dumps(self.evidence).encode()
                frame = b'P %d\n' % len(raw) + raw
                if not all(self.evidence[key] for key in payload['required_points']):
                    return subprocess.CompletedProcess(
                        argv, 0, claude.STARTED + b'B boot-1\n' + frame +
                        b'R BOUNDARY_UNPROVED\n', b'')
                result = super().__call__(argv, script, timeout)
                result.stdout = result.stdout.replace(b'S\n', frame + b'S\n', 1)
                return result
        return super().__call__(argv, script, timeout)


def _complete(route, place, spec):
    return deployment_setting.BoundaryEvidence(
        place, route, spec['confinement'], DIGEST, writes_confined=True,
        reads_confined=True, git_protected=True, network_confined=True, probe_verified=True)


def _put(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')
    path.chmod(0o600)


def _legacy_remote(run, route, value):
    """Inject the converter's route answer without installing an old runtime file."""
    if route == 'claude':
        _with_config(run, value)
        entry = claude._host_entry()
    else:
        entry = opencode._host_entry()
    path = run.setting_path.parent / 'converter-input.json'
    data = dict(route='remote', host_entry=entry)
    if route == 'opencode':
        data['remote_commands'] = value
    _put(path, data)
    return _legacy_view(path)


def _legacy_view(path):
    answer = settings_migration.remote_route_setting.read_legacy_route_setting(
        path, several_hosts=True, full_to_mac=True, remote_commands=True)
    return patch.object(settings_migration, 'developer_view', return_value=answer)


def _deploy(run, route, *, commands=(), order=('first',), overflow=None):
    root = run.setting_path.parent
    entry = claude._host_entry() if route == 'claude' else opencode._host_entry()
    signin = entry['config_dirs'] if route == 'claude' else entry['opencode_data_dir']
    common = dict(capacity=1, routes={route: dict(
        executable=entry['executable'], signin=signin, confinement='place')})
    places = [dict(common, id='local', kind='local')]
    for name in ('first', 'second'):
        places.append(dict(common, id=name, kind='ssh', host=name + '-host.example',
                           user='runner', repo_path='/srv/repo', python='/usr/bin/python3'))
    role = dict(places=list(order), commands={name: 'on' for name in commands})
    if overflow:
        role['overflow'] = overflow
    _put(root / 'places.json', {'places': places})
    _put(root / 'deployment.json', {'roles': {route + '-developer': role}})


def _deploy_tests(run, route, *, commands=('first',), order=('first', 'second'),
                  in_run=(), exact_head=('first',), local_ack=False):
    _deploy(run, route, commands=commands, order=order)
    path = run.setting_path.parent / 'deployment.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    tests = {'in_run': list(in_run)}
    if exact_head is not None:
        tests['exact_head'] = list(exact_head)
    if local_ack:
        tests['local_risk_acknowledged'] = True
    data['tests'] = tests
    _put(path, data)


def _with_records(run, root):
    """Exercise the real atomic writer alongside the injected Task store."""
    files = task_store.TaskStore(root)
    run.store._dirfd = files._dirfd
    run.store._write_sidecar_at = files._write_sidecar_at
    run.records = files.root
    return run


class _OpenCodeDispatch(opencode._Dispatch):
    """Keep the delegate and runner together, scripting only the remote answers."""

    def __init__(self, tmp, *, name):
        super().__init__(tmp, name=name)
        # Legacy proof cases write a single route here. Keep it separate from
        # deployment.json so paired cases still exercise the real pair reader.
        self.setting_path = self.setting_path.with_name('converter-input.json')
        self.runner = hosts.odd.run
        self.requests = []
        self.started = []
        self.evidence = dict(writes=True, reads=True, git=True, network=True, digest=DIGEST)
        self.busy = False
        self.returned = None

    def dispatch(self, **kwargs):
        if self.setting_path.exists():
            with _legacy_view(self.setting_path):
                return super().dispatch(**kwargs)
        return super().dispatch(**kwargs)

    def _remote(self, **kwargs):
        self.requests.append(kwargs)
        if self.busy and len(self.requests) == 1:
            return dict(ok=False, code='REMOTE_HOST_BUSY', launch_state='NOT_LAUNCHED')
        if not all(self.evidence[key] for key in kwargs.get('required_points', ())):
            return dict(ok=False, code='REMOTE_BOUNDARY_UNPROVED', launch_state='NOT_LAUNCHED',
                        sandbox_evidence=self.evidence)
        self.started.append(kwargs['host_entry']['host'])
        return dict(hosts._DONE, sandbox_evidence=(
            self.evidence if self.returned is None else self.returned))

    def _provider_run(self, **kwargs):
        self.runs.append(kwargs)
        root = self.setting_path.parent / 'd6'
        root.mkdir()
        (root / 'src.py').write_text('VALUE = 1\n', encoding='utf-8')
        with patch.object(hosts.rdr, 'run_remote_developer', side_effect=self._remote), \
                patch.object(hosts.odd.worker_dispatch, 'authorize_dispatch'), \
                patch.object(task_completion, '_git', return_value=_tree(root, 'src.py')):
            return self.runner(**dict(kwargs, root=root, spawn_authorization=lambda: None))


class _AdmissionCase(claude._TmpCase):
    def _opencode(self, name):
        return _with_records(_OpenCodeDispatch(self.tmp, name=name), self.tmp / ('records-' + name))

    def _run(self, route, name='a'):
        if route == 'claude':
            run = claude._Run(self.tmp, name=name, dir_transport=claude._DirTransport(),
                              process_transport=_CommandTransport())
            run.dispatch = run.run
        else:
            run = opencode._Dispatch(self.tmp, name=name)
        return _with_records(run, self.tmp / ('records-' + name))

    def _record(self, run):
        assignment = run.store.task['developer']['assignment_id']
        path = run.records / ('command-ability-' + assignment + '.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(data['assignment_id'], assignment)
        self.assertEqual(data['task_id'], run.store.task['task_id'])
        return data


class AdmissionTests(_AdmissionCase):
    def _refused(self, run, route, code):
        self.assertEqual(run.dispatch(), 1)
        self.assertEqual(run.store.task['developer']['error_code'], code)
        if route == 'claude':
            self.assertEqual(run.dir_transport.ops, [])
            self.assertEqual(run.process_transport.runs, [])
            run.for_platform.assert_not_called()
        else:
            self.assertEqual(run.runs, [])

    def _tool(self, run, route, enabled):
        self.assertEqual(run.dispatch(), 0)
        if route == 'claude':
            args = run.process_transport.runs[0]['args']
            self.assertEqual(_tools(args), COMMAND_TOOL_ARGS if enabled else FILE_TOOLS_ARGS)
        elif isinstance(run, _OpenCodeDispatch):
            self.assertIs(BASH in run.requests[0]['opencode_settings']['permissions'], enabled)
        else:
            self.assertEqual(run.runs[0].get('remote_commands', False), enabled)
        record = self._record(run)
        self.assertIs(record['command_tool'], enabled)
        return record

    def test_legacy_on_has_no_unproved_confinement_claims(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route):
                run = self._run(route, name)
                with _legacy_remote(run, route, 'on'), patch.object(
                        deployment_setting, 'command_ability',
                        side_effect=AssertionError('legacy must decide independently')):
                    record = self._tool(run, route, True)
                self.assertEqual(record['source'], 'legacy')
                for key in ('writes_confined', 'reads_confined', 'git_protected',
                            'network_confined', 'probe_verified'):
                    self.assertIs(record['evidence'][key], False)
                self.assertIsNone(record['ability']['boundary'])
                self.assertIsNone(record['ability']['digest'])

    def test_local_and_first_host_refuse_without_launch_or_fallback(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            for local in (True, False):
                with self.subTest(route=route, local=local):
                    run = (self._opencode(name + 'c') if route == 'opencode' and not local
                           else self._run(route, name if local else name + 'c'))
                    order = ('local',) if local else ('first', 'second')
                    _deploy(run, route, commands=order[:1], order=order,
                            overflow=None if local else 'local')
                    if not local:
                        self._host_refused(run)
                    else:
                        self._refused(run, route, 'PLACE_CANNOT_CONFINE_COMMANDS')
                    self.assertFalse(self._record(run)['command_tool'])

    def _host_refused(self, run):
        if isinstance(run, _OpenCodeDispatch):
            run.evidence['network'] = False
            self.assertEqual(run.dispatch(), 1)
            self.assertEqual(run.store.task['developer']['error_code'], 'REMOTE_BOUNDARY_UNPROVED')
            self.assertEqual(len(run.requests), 1)
            self.assertEqual(run.started, [])
            return
        run.process_transport = _ProofTransport(network=False)
        self.assertEqual(run.dispatch(), 1)
        self.assertEqual(run.developer['error_code'], 'REMOTE_BOUNDARY_UNPROVED')
        self.assertEqual(len(run.process_transport.probes), 1)
        self.assertEqual(run.process_transport.runs, [])
        run.for_platform.assert_not_called()

    def test_complete_probe_grants_and_records_boundary(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route), patch.object(selection, 'probe_boundary', _complete):
                run = self._opencode(name) if route == 'opencode' else self._run(route, name)
                _deploy(run, route, commands=('first',))
                if route == 'claude':
                    run.process_transport = _ProofTransport()
                record = self._tool(run, route, True)
                self.assertEqual(record['source'], 'deployment')
                self.assertEqual(record['ability'], dict(decision='on', boundary='place',
                                                         digest=DIGEST))

    def test_one_missing_point_refuses_and_preserves_partial_evidence(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route):
                run = self._opencode(name) if route == 'opencode' else self._run(route, name)
                _deploy(run, route, commands=('first',), order=('first', 'second'))
                evidence = replace(_complete(route, 'first', {'confinement': 'place'}),
                                   network_confined=False)
                with patch.object(selection, 'probe_boundary', return_value=evidence) as probe:
                    self._host_refused(run)
                probe.assert_called_once()
                record = self._record(run)
                self.assertEqual(record['evidence'], asdict(evidence))
                self.assertFalse(record['command_tool'])

    def test_unlisted_place_is_file_only_even_with_a_capable_boundary(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route), patch.object(selection, 'probe_boundary', _complete):
                run = self._run(route, name)
                _deploy(run, route, commands=('second',), order=('first', 'second'))
                record = self._tool(run, route, False)
                self.assertEqual(record['evidence']['place'], 'first')

    def test_full_host_does_not_decide_the_next_hosts_permission(self):
        run = self._run('claude')
        _deploy(run, 'claude', commands=('second',), order=('first', 'second'))
        run.process_transport = _ProofTransport()
        self.assertEqual(_run_with_full(run, FIRST), 0)
        self.assertEqual(_tools(run.process_transport.runs[0]['args']), COMMAND_TOOL_ARGS)
        self.assertEqual(self._record(run)['evidence']['place'], 'second')

    def test_conflicting_sources_stop_both_routes(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route):
                run = self._run(route, name)
                _put(run.setting_path.with_name(route + '-route.json'), dict(route='mac'))
                _deploy(run, route)
                self._refused(run, route, settings_migration.CONFLICT)


class TestPlaceTests(claude._TmpCase):
    def _plan(self, route, name, **settings):
        if route == 'claude':
            run = claude._Run(self.tmp, name=name, dir_transport=claude._DirTransport(),
                              process_transport=_CommandTransport())
        else:
            run = opencode._Dispatch(self.tmp, name=name)
        _deploy_tests(run, route, **settings)
        return run, selection.select(route, run.setting_path)

    def test_commands_on_at_an_unlisted_place_answers_the_ssh_exact_head(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route):
                run, plan = self._plan(route, name)
                self.assertEqual(plan.test_place(0), {
                    'user': 'runner', 'host': 'first-host.example',
                    'repo_path': '/srv/repo'})

    def test_every_refused_or_absent_case_gives_none(self):
        cases = [
            ('commands off at the place', dict(commands=())),
            ('place in the in-run list', dict(in_run=('first',))),
            ('no exact-head place', dict(exact_head=None)),
            ('first exact-head place of another kind',
             dict(exact_head=('local',), local_ack=True)),
        ]
        for index, (case, settings) in enumerate(cases):
            for route, name in (('claude', 'c'), ('opencode', 'd')):
                with self.subTest(case=case, route=route):
                    run, plan = self._plan(route, name + str(index), **settings)
                    self.assertIsNone(plan.test_place(0))
        for route, name in (('claude', 'e'), ('opencode', 'f')):
            with self.subTest(case='position not held', route=route):
                run, plan = self._plan(route, name)
                for position in (-1, 2, '0', None):
                    self.assertIsNone(plan.test_place(position))

    def test_old_settings_give_none(self):
        for route, name in (('claude', 'g'), ('opencode', 'h')):
            with self.subTest(route=route):
                if route == 'claude':
                    run = claude._Run(self.tmp, name=name,
                                      dir_transport=claude._DirTransport(),
                                      process_transport=_CommandTransport())
                else:
                    run = opencode._Dispatch(self.tmp, name=name)
                plan = selection.select(route, run.setting_path)
                self.assertIsNone(plan.test_place(0))

    def test_a_refused_or_failing_answer_gives_none(self):
        run, plan = self._plan('opencode', 'i')
        with patch.object(test_request, 'resolve_test_route',
                          side_effect=test_request.TestRequestError()):
            self.assertIsNone(plan.test_place(0))
        with patch.object(test_request, 'test_place_for_request',
                          side_effect=RuntimeError('boom')):
            self.assertIsNone(plan.test_place(0))

    def test_the_answer_uses_the_snapshot_after_the_files_are_removed(self):
        run, plan = self._plan('opencode', 'j')
        root = run.setting_path.parent
        (root / 'places.json').unlink()
        (root / 'deployment.json').unlink()
        self.assertEqual(plan.test_place(0), {
            'user': 'runner', 'host': 'first-host.example',
            'repo_path': '/srv/repo'})


class OpenCodeHostTests(hosts._RunCase):
    def _remote(self, **kwargs):
        self.calls.append(kwargs['host_entry']['host'])
        self.rules = kwargs['opencode_settings']['permissions']
        if len(self.calls) == 1:
            return dict(ok=False, code='REMOTE_HOST_BUSY', launch_state='NOT_LAUNCHED')
        self.points = kwargs['required_points']
        evidence = dict(writes=True, reads=True, git=True, network=self.network, digest=DIGEST)
        if not self.network:
            return dict(ok=False, code='REMOTE_BOUNDARY_UNPROVED', launch_state='NOT_LAUNCHED',
                        sandbox_evidence=evidence)
        return dict(hosts._DONE, sandbox_evidence=evidence)

    def _attempt(self):
        run = opencode._Dispatch(self.tmp)
        _deploy(run, 'opencode', commands=('second',), order=('first', 'second'))
        plan = selection.select('opencode', run.setting_path)
        return self._run(selection=plan, host_entry=plan.entries[0],
                         more_host_entries=plan.entries[1:],
                         record_decision=lambda decision, withheld=None: None)

    def test_refusal_after_full_host_comes_from_second_host(self):
        self.network = False
        with patch.object(task_completion, '_git', return_value=_tree(self.root, 'src.py')), \
                self.assertRaises(hosts.odd.DirectOpenCodeError) as caught:
            self._attempt()
        self.assertEqual(caught.exception.direct_opencode_code, 'REMOTE_BOUNDARY_UNPROVED')
        self.assertEqual(self.calls, [FIRST, 'second-host.example'])
        self.assertIn('network', self.points)
        self.assertFalse(caught.exception.attempted)

    def test_only_second_host_gets_command_permission_after_complete_probe(self):
        self.network = True
        with patch.object(selection, 'probe_boundary', _complete), patch.object(
                task_completion, '_git', return_value=_tree(self.root, 'src.py')):
            result = self._attempt()
        self.assertEqual(self.calls, [FIRST, 'second-host.example'])
        self.assertIn(BASH, self.rules)
        self.assertEqual(result.commands, [])
