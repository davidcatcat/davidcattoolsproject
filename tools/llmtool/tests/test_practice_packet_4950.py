"""#4950: the two facts of a Claude host run are written and shown to the PM.

Pins: how many started commands the full list leaves out, and that the run had
a practice repository, go into the Developer record of that run only and into
the PM's packet; both are dropped, never the result, when they do not fit.
Nothing turns a practice repository on yet, so a test sets the route's
attribute itself, after the run, as the later piece will.

No SSH, network, host access or provider process: the host runs go through the
injected transports of test_claude_host_commands_4139, the refusals through the
real TaskStore harnesses of the tests they are named after. Commands are fixed,
harmless words and the refused text is a plain marker word (Owner #763 A).
"""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import claude_run_commands as commands
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import RouteError
from llmtool.developer_routes.claude import ClaudeRoute

import test_claude_auth_refusal_3840 as auth
import test_claude_committed_carry as carry
import test_claude_host_commands_4139 as host
import test_claude_screen_refusal_3450 as screen
import test_stopped_run_record_4190 as stopped

setUpModule = host.setUpModule
tearDownModule = host.tearDownModule

LIST, MORE, PRACTICE = commands.FIELD, commands.NOT_LISTED_FIELD, commands.PRACTICE_FIELD
FULL = [{'command': 'make build', 'end': commands.END_SUCCEEDED}] * commands.MAX_COMMANDS
HOST = {'where': 'HOST', 'position': 1}
MAC = {'where': 'MAC'}
PRACTICE_PART = {'text': (
    'This run had a practice repository on its host. Commits made there stayed there: '
    'they were not checked and are not published. llmtool makes the one commit of the '
    'result itself.')}


def _started(count):
    return [host._bash('call-%d' % number, 'make step-%d' % number) for number in range(count)]


def _listed(count):
    return [{'command': 'make step-%d' % number, 'end': commands.END_NO_RESULT}
            for number in range(count)]


def _packet(developer):
    """The PM's packet of a direct result with this Developer record."""
    task = {'task_id': 'a' * 32, 'run_id': 'b' * 32, 'request': 'request',
            'response': 'response', 'pm_assignment': None,
            'task_binding': {'contract_digest': 'c' * 64}}
    evidence = {'executor_identity': 'claude-developer', 'executor_session_ref': 'session-ref',
                'executor_native_session': 'VERIFIED', 'tests': [],
                'result': {'source_sha': 'd' * 40, 'changed_paths': ['src.py'],
                           'diff_sha256': 'f' * 64},
                'review_pr_ci': {'stage': 'EXECUTOR_RESULT'}}
    execution = developer.get('execution') or {
        'native_session_id': None, 'usage_source': 'UNKNOWN'}
    return cli._direct_result_packet(
        task, dict(developer, execution=execution), 'executor-d6', evidence)


def _check_store(developer):
    """The store's own checks of the fields these tests are about."""
    task_store._check_developer_run_place(developer)
    task_store._check_developer_commands(developer)
    task_store._check_developer_practice(developer)


def _full_route():
    """Stand in for the stream of a run that started 65 commands."""
    return mock.patch.multiple(
        ClaudeRoute, run_commands=lambda _self: [dict(item) for item in FULL],
        commands_not_listed=lambda _self: 1)


class HostRunTests(host._TmpCase):
    def _run(self, name, events, *, practice=False, result=host.RESULT_EVENT,
             remove=None):
        """One real delegate run on a scripted host whose CLI prints ``events``."""
        run = host._with_records(host._Run(
            self.tmp, name=name, setting=host._remote(commands_on=True),
            dir_transport=host._DirTransport(remove=remove),
            process_transport=host._ProofTransport()),
            self.tmp / ('records-' + name))
        real = cli.run_remote_claude

        def remote(route, *args, **kwargs):
            outcome = real(route, *args, **kwargs)
            self.assertIs(route.practice_repository, False)
            route.practice_repository = practice
            return outcome

        with mock.patch.object(host, '_command_stream',
                               return_value=host._lines([*events, result])), \
                mock.patch.object(cli, 'run_remote_claude', side_effect=remote):
            status = run.run()
        _check_store(run.developer)
        return status, run.developer

    def test_65_commands_give_64_listed_and_1_not_listed(self):
        status, developer = self._run('a', _started(65))
        self.assertEqual((status, developer['state']), (0, 'DEVELOPER_RESPONDED'))
        self.assertEqual(developer[LIST], _listed(64))
        self.assertEqual(developer[MORE], 1)
        self.assertNotIn(PRACTICE, developer)
        packet = _packet(developer)
        self.assertEqual(packet['developer_commands'], {
            'label': 'Developer-runtime, unverified', 'commands': _listed(64), MORE: 1})
        self.assertNotIn('developer_practice_repository', packet)

    def test_the_practice_fact_of_a_host_run_is_stored_and_shown(self):
        # A result, a known failure, and an outcome that is not known because
        # the host's directory was not confirmed as removed.
        failed = dict(host.RESULT_EVENT, is_error=True, subtype='error_during_execution')
        for name, result, remove, state in (
                ('a', host.RESULT_EVENT, None, 'DEVELOPER_RESPONDED'),
                ('b', failed, None, 'BLOCKED'),
                ('c', host.RESULT_EVENT, 'FAIL', 'DEVELOPER_OUTCOME_UNKNOWN')):
            with self.subTest(state=state):
                _status, developer = self._run(
                    name, _started(65), practice=True, result=result, remove=remove)
                self.assertEqual((developer['state'], developer[MORE]), (state, 1))
                self.assertEqual(developer['run_place'], HOST)
                self.assertIs(developer[PRACTICE], True)
                self.assertEqual(
                    _packet(developer)['developer_practice_repository'], PRACTICE_PART)

    def test_a_refused_sign_in_on_a_host_keeps_neither_list_nor_number(self):
        refused = dict(host.RESULT_EVENT, is_error=True, api_error_status=401)
        status, developer = self._run('a', _started(65), result=refused)
        self.assertEqual((status, developer['error_code']), (1, auth._AUTH))
        self.assertNotIn(LIST, developer)
        self.assertNotIn(MORE, developer)

    def test_a_run_on_the_own_machine_never_has_the_practice_fact(self):
        requests = []
        edit = host._local_runner(requests)

        def runner(route, request, **kwargs):
            route.practice_repository = True
            return edit(route, request, **kwargs)

        run = host._Run(self.tmp, setting=json.dumps({'route': 'mac'}).encode('utf-8'),
                        route_runner=runner, dir_transport=host._never,
                        process_transport=host._never)
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer['run_place'], MAC)
        self.assertNotIn(PRACTICE, run.developer)
        self.assertNotIn('developer_practice_repository', _packet(run.developer))

    def test_a_stopped_run_with_a_full_list_says_the_number_is_not_known(self):
        run = host._with_records(host._Run(
            self.tmp, setting=host._remote(commands_on=True), dir_transport=stopped._Counts(),
            process_transport=stopped._proved(stopped._stopped_stream(
                '_ClaudeStreamFilter', host._lines(_started(65)), last=100))),
            self.tmp / 'records')
        self.assertEqual(run.run(), 1)
        developer = run.developer
        self.assertEqual(developer['error_code'], 'CLAUDE_TIMEOUT')
        self.assertEqual(developer[LIST], _listed(64))
        self.assertNotIn(MORE, developer)
        _check_store(developer)
        self.assertEqual(_packet(developer)['developer_commands'][MORE], 'UNKNOWN')


class RouteTests(unittest.TestCase):
    def test_the_number_and_the_practice_fact_are_of_the_last_run_only(self):
        route = ClaudeRoute({'executable': host.LOCAL_EXECUTABLE})
        self.assertIsNone(route.commands_not_listed())
        self.assertIs(route.practice_repository, False)

        def parse(count, command_tool=True):
            route._command_tool = command_tool
            route.parse_output(host._lines([*_started(count), host.RESULT_EVENT]), b'', '')
            return route.commands_not_listed()

        self.assertEqual([parse(65), parse(3), parse(65, command_tool=False)], [1, 0, None])
        self.assertEqual(parse(65), 1)
        route.practice_repository = True
        # A new request, even one that is refused.
        with self.assertRaises(RouteError):
            route.validate_request({})
        self.assertIsNone(route.run_commands())
        self.assertIsNone(route.commands_not_listed())
        self.assertIs(route.practice_repository, False)


class RecordTests(unittest.TestCase):
    def _attach(self, developer, value, number):
        cli._attach_run_commands(developer, SimpleNamespace(
            run_commands=lambda: value, commands_not_listed=number))
        _check_store(developer)
        return developer

    def test_a_second_run_leaves_no_fact_of_the_first(self):
        developer = {'provider_profile': 'claude'}
        self._attach(developer, FULL, lambda: 1)
        cli._record_run_place(developer, HOST, SimpleNamespace(practice_repository=True))
        self.assertEqual((developer[MORE], developer[PRACTICE]), (1, True))
        self._attach(developer, FULL[:2], lambda: 0)
        cli._record_run_place(developer, HOST, SimpleNamespace(practice_repository=False))
        self.assertEqual(developer, {
            'provider_profile': 'claude', LIST: FULL[:2], 'run_place': HOST})
        for place in (MAC, None):
            with self.subTest(place=place):
                changed = dict(developer, **{PRACTICE: True})
                cli._record_run_place(changed, place, SimpleNamespace(practice_repository=True))
                self.assertNotIn(PRACTICE, changed)

    def test_a_number_that_does_not_fit_is_left_out_and_the_list_stays(self):
        def fails():
            raise RuntimeError('no number')

        cases = [(FULL, lambda value=value: value) for value in (
            None, 0, -1, True, 1.0, '1', commands.MAX_NOT_LISTED + 1)]
        cases += [(FULL, fails), (FULL[1:], lambda: 1)]
        for value, number in cases:
            with self.subTest(length=len(value)):
                self.assertEqual(self._attach({'provider_profile': 'claude'}, value, number),
                                 {'provider_profile': 'claude', LIST: value})

    def test_an_old_record_gives_the_packet_as_before(self):
        developer = {'provider_profile': 'claude', 'model': host.MODEL, 'session_id': 'dev-test',
                     'usage': None, 'run_place': HOST}
        before = _packet(developer)
        self.assertEqual({key for key in before if key.startswith('developer')}, {'developer'})
        self.assertEqual(_packet(dict(developer, commands=FULL[1:])), dict(
            before, developer_commands={
                'label': 'Developer-runtime, unverified', 'commands': FULL[1:]}))


class CarryTests(unittest.TestCase):
    def test_a_carried_result_has_the_number_of_its_own_run(self):
        with _full_route():
            status, task, _event = carry.ClaudeCommittedCarryTests.run_case(self)
        developer = task['developer']
        self.assertEqual((status, developer['state']), (0, 'DEVELOPER_RESPONDED'))
        self.assertIn('carried_result', developer['direct_result_callback']['evidence'])
        self.assertEqual((developer[LIST], developer[MORE]), (FULL, 1))


class SignInRefusalTests(auth._Harness):
    """Through a real TaskStore."""

    def test_a_refused_sign_in_stores_its_record_without_list_and_number(self):
        failed = auth._process(1, auth._error_cli(500))
        for number, process, kept in ((1, failed, True), (2, auth._auth_process(), False)):
            with self.subTest(kept=kept):
                task_id = self.task(number)
                with _full_route():
                    status, _launches, _printed = self.start(task_id, process, observe=False)
                self.assertEqual(status, 1)
                developer = self.store.get(task_id)['developer']
                self.assertEqual(developer['error_code'],
                                 'CLAUDE_STATUS_FAILED' if kept else auth._AUTH)
                self.assertEqual((LIST in developer, developer.get(MORE)),
                                 (kept, 1 if kept else None))


class PrivateTextRefusalTests(unittest.TestCase):
    """Through a real TaskStore; the store's output check is injected."""

    _d6 = screen.ClaudeScreenRefusalTests._d6
    _store = screen.ClaudeScreenRefusalTests._store
    _run = screen.ClaudeScreenRefusalTests._run
    _diff_patch = screen.ClaudeScreenRefusalTests._diff_patch
    _refused_run = screen.ClaudeScreenRefusalTests._refused_run

    def test_a_refusal_for_private_text_stores_its_record_without_list_and_number(self):
        # The refusal's own record, and the one kept when that cannot be saved.
        unsaved = mock.patch.object(cli, '_persist_developer_output_rejection',
                                    side_effect=screen.evidence._InjectedFailure('injected'))
        for code, extra in (('DEVELOPER_OUTPUT_SENSITIVE', None),
                            ('CLAUDE_RESULT_PERSISTENCE_REJECTED', unsaved)):
            with self.subTest(code=code), _full_route():
                if extra is not None:
                    extra.start()
                    self.addCleanup(extra.stop)
                status, store, _printed = self._refused_run()
                self.assertEqual(status, 1)
                developer = store.get(screen.evidence._TASK_ID)['developer']
                self.assertEqual(developer['error_code'], code)
                self.assertNotIn(LIST, developer)
                self.assertNotIn(MORE, developer)


if __name__ == '__main__':
    unittest.main()
