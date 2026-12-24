"""#4199: the test line of the Claude and OpenCode Developer prompts.

With the new settings pair, a run is told it may run the project's tests in its
run directory only when every place where its role's commands are on is listed
in ``tests.in_run`` (test_request.resolve_test_route). With the old settings
both prompts keep main's text, pinned here as literals.

The runs go through the injected transports and providers of the existing
delegate harnesses; no SSH, network or provider process. No credential-shaped
text (Owner #763 A).
"""

from __future__ import annotations

import json
from unittest.mock import patch

from llmtool import developer_place_selection as selection
from llmtool import task_submission_cli as cli
from llmtool import test_request

import test_opencode_remote_route_3987 as opencode
import test_remote_claude_route_wiring_3718 as claude
from test_claude_host_commands_4139 import (
    COMMAND_TOOL_ARGS, FILE_TOOLS_ARGS, _CommandTransport, _ProofTransport, _tools,
    _with_records)
from test_developer_place_selection_4198 import _OpenCodeDispatch, _deploy, _put
from test_opencode_host_commands_4139 import BASH

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule

# The prompts' text, character for character. Git in the practice repository is
# bound to the command tool; publication is forbidden in every case (#4950).
CLAUDE_GIT = (
    'When a command tool is offered, your run directory holds a practice repository: '
    'you may use Git in it, and only in it, commits included, to compare, save and go '
    'back; only the finished files are taken, committed or not. Without a command tool, '
    'do not use Git. In every case, do not add a remote address, push, publish in any '
    'other way, or use network services. ')
MAIN_CLAUDE_HEAD = ('You are the Claude Developer for this bounded llmtool Task. Work only '
                    'in the registered D6 worktree. Read only read_paths and edit only '
                    'write_paths. ')
MAIN_CLAUDE_COMMANDS = (
    'Use your file tools. If a command tool is offered (only on a remote host), you may '
    'use it to build what you need and run the project\'s tests inside your run '
    'directory; otherwise do not run tests. ' + CLAUDE_GIT)
MAIN_CLAUDE_FILES = ('Use only your file tools. Do not run tests, use Git, publish, or use '
                     'network services. ')
MAIN_CLAUDE_TAIL = ('Make the requested changes directly in the worktree. Follow the '
                    'REQUIRED_SKILL text below; these limits override any conflicting '
                    'skill text. ')
MAIN_OPENCODE = (
    'You are the OpenCode Developer for this bounded llmtool Task. Make the '
    'smallest code change that satisfies the goal and acceptance criteria. '
    'Read only the listed paths and edit only write_paths. Only if the host '
    'provides Bash, run relevant commands and tests inside the run directory. '
    'Report each test and its outcome, or state that no tests ran and why '
    '(including when no command tool was available). Do not use Git, network, '
    'MCP, integrations, subagents, or other tools. Do not include secrets or '
    'private data. Use symbol or line hints and targeted reads instead of reading '
    'whole large files. Plan so read rounds + edit rounds + inspection rounds + '
    '1 final round fit the step budget, and keep at least 3 rounds after reading '
    'for a one-edit task. At the end, briefly summarize the change and any uncertainty; '
    'do not claim tests, review, commits, or PRs that did not occur. ')
# The words that would let a run test: neither prompt may hold them when
# in-run tests are not allowed.
MAY_TEST = ("run the project's tests", 'commands and tests inside')
NO_TESTS = ('Do not run tests; state in your report that no tests ran, because this '
            'deployment does not let this run test inside its run directory.')
# OpenCode states no precedence of its own on main, so its no-tests text says
# that the limit wins over the role cards that follow it (security F1, #4242).
OPENCODE_OVERRIDE = ('This deployment limit overrides any role-card or skill text '
                     'below that allows tests.')
# Fixture role cards holding the Developer card's own Tests sentence, which
# allows tests with a command tool and so conflicts with the no-tests limit.
CONFLICTING_CARDS = (
    '\nREQUIRED_SKILL_BEGIN path=.claude/skills/role-cards/developer.md\n'
    '## Tests\n'
    "- With the command tool, you may run commands and the Task's tests only in "
    'your run directory.\n'
    'REQUIRED_SKILL_END path=.claude/skills/role-cards/developer.md')


def _deploy_tests(run, route, *, commands, order=('first', 'second'), in_run=None):
    _deploy(run, route, commands=commands, order=order)
    if in_run is not None:
        path = run.setting_path.parent / 'deployment.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['tests'] = {'in_run': list(in_run)}
        _put(path, data)


class _Case(claude._TmpCase):
    def _run(self, route, name):
        if route == 'claude':
            return claude._Run(self.tmp, name=name, dir_transport=claude._DirTransport(),
                               process_transport=_CommandTransport())
        return opencode._Dispatch(self.tmp, name=name)

    def _prompt(self, run, route, commands_on):
        """Dispatch and return the prompt the provider received."""
        if route == 'claude':
            self.assertEqual(run.run(), 0)
            args = run.process_transport.runs[0]['args']
            self.assertEqual(_tools(args), COMMAND_TOOL_ARGS if commands_on else FILE_TOOLS_ARGS)
            return args[-1]
        self.assertEqual(run.dispatch(), 0)
        self.assertIs(run.runs[0]['selection'].decide(0).enabled, commands_on)
        return run.prompts[0]

    def _deployed_prompt(self, route, name, **settings):
        run = (_OpenCodeDispatch(self.tmp, name=name) if route == 'opencode'
               else self._run(route, name))
        _deploy_tests(run, route, **settings)
        _with_records(run, self.tmp / ('records-' + name))
        if route == 'claude':
            run.process_transport = _ProofTransport()
            return self._prompt(run, route, True)
        self.assertEqual(run.dispatch(), 0)
        [request] = run.requests
        self.assertTrue(request['required_points'])
        self.assertIn(BASH, request['opencode_settings']['permissions'])
        return request['prompt'].decode('utf-8')

    def _assert_may_test(self, route, prompt):
        if route == 'claude':
            self.assertIn(MAIN_CLAUDE_HEAD + MAIN_CLAUDE_COMMANDS + MAIN_CLAUDE_TAIL, prompt)
        else:
            self.assertTrue(prompt.startswith(MAIN_OPENCODE + cli.TEST_DATA_RULE))

    def _assert_no_tests(self, route, prompt):
        for words in MAY_TEST:
            self.assertNotIn(words, prompt)
        self.assertIn(NO_TESTS + (' ' + CLAUDE_GIT + MAIN_CLAUDE_TAIL
                                  if route == 'claude' else ''), prompt)
        self.assertNotIn('test request', prompt.lower().split('required_skill')[0])


class NewSettingsTests(_Case):
    def test_commands_on_at_a_listed_place_allow_tests_as_on_main(self):
        for route, name in (('claude', 'a'), ('opencode', 'b')):
            with self.subTest(route=route):
                prompt = self._deployed_prompt(route, name, commands=('first',),
                                               in_run=('first',))
                self._assert_may_test(route, prompt)

    def test_commands_on_at_an_unlisted_place_say_not_to_test(self):
        cases = [
            ('default empty list', dict(commands=('first',))),
            ('other place listed', dict(commands=('first',), in_run=('second',))),
            ('one of two places unlisted', dict(commands=('first', 'second'),
                                                in_run=('first',))),
        ]
        for route, name in (('claude', 'c'), ('opencode', 'd')):
            for index, (case, settings) in enumerate(cases):
                with self.subTest(route=route, case=case):
                    prompt = self._deployed_prompt(route, name + str(index), **settings)
                    self._assert_no_tests(route, prompt)
                    if route == 'opencode':
                        self.assertIn(NO_TESTS + ' ' + OPENCODE_OVERRIDE, prompt)

    def test_opencode_no_tests_prompt_with_the_real_card_conflict_in_full(self):
        # The whole delivered text, cards included: the deployment's no-tests
        # limit is stated before the cards and given precedence over them.
        task = {'task_id': 'task-a', 'run_id': 'run-a',
                'task_binding': {'contract_digest': 'digest-a'}}
        prompt = cli._opencode_developer_prompt(
            task, source_sha='d' * 40, read_paths=['example.py'],
            write_paths=['example.py'], acceptance=['ok'], pm_goal='g',
            card_prefix=CONFLICTING_CARDS, in_run_tests=False)
        expected = (
            'You are the OpenCode Developer for this bounded llmtool Task. Make the '
            'smallest code change that satisfies the goal and acceptance criteria. '
            'Read only the listed paths and edit only write_paths. Only if the host '
            'provides Bash, run relevant commands inside the run directory. Do not run '
            'tests; state in your report that no tests ran, because this deployment does '
            'not let this run test inside its run directory. This deployment limit '
            'overrides any role-card or skill text below that allows tests. Do not use '
            'Git, network, MCP, integrations, subagents, or other tools. Do not include '
            'secrets or private data. Use symbol or line hints and targeted reads instead '
            'of reading whole large files. Plan so read rounds + edit rounds + inspection '
            'rounds + 1 final round fit the step budget, and keep at least 3 rounds after '
            'reading for a one-edit task. At the end, briefly summarize the change and any '
            'uncertainty; do not claim tests, review, commits, or PRs that did not occur. '
            + cli.TEST_DATA_RULE + CONFLICTING_CARDS + '\nTASK_PACKET_JSON='
            '{"acceptance":["ok"],"goal":"g","read_paths":["example.py"],'
            '"run_id":"run-a","source_sha":"' + 'd' * 40 + '",'
            '"task_contract_digest":"digest-a","task_id":"task-a",'
            '"write_paths":["example.py"]}')
        self.assertEqual(prompt, expected)

    def test_equal_inputs_and_settings_give_equal_prompts(self):
        base = self.tmp
        self.addCleanup(setattr, self, 'tmp', base)
        for route in ('claude', 'opencode'):
            for in_run in (('first',), ()):
                with self.subTest(route=route, in_run=in_run):
                    prompts = []
                    # The same run name (the harness derives ids from it) in
                    # two fresh directories.
                    for build in ('one', 'two'):
                        self.tmp = base / f'{route}-{len(in_run)}-{build}'
                        self.tmp.mkdir()
                        prompts.append(self._deployed_prompt(
                            route, 'e', commands=('first',), in_run=in_run))
                    self.assertEqual(prompts[0], prompts[1])


class OldSettingsTests(_Case):
    def test_both_prompts_equal_main_without_the_settings_pair(self):
        # The default local answer: a local run with the file tools only.
        requests = []
        run = claude._Run(self.tmp, name='a', route_runner=claude._local_runner(requests),
                          dir_transport=claude._never, process_transport=claude._never)
        self.assertEqual(run.run(), 0)
        self.assertTrue(requests[0][0]['prompt'].startswith(
            MAIN_CLAUDE_HEAD + MAIN_CLAUDE_FILES + MAIN_CLAUDE_TAIL + cli.TEST_DATA_RULE))
        prompt = self._prompt(opencode._Dispatch(self.tmp, name='b'), 'opencode', False)
        self.assertTrue(prompt.startswith(MAIN_OPENCODE + cli.TEST_DATA_RULE))


class DecisionSourceTests(_Case):
    def test_the_answer_comes_from_resolve_test_route_and_the_snapshot(self):
        run = opencode._Dispatch(self.tmp, name='a')
        _deploy_tests(run, 'opencode', commands=('first', 'second'), in_run=('first',))
        plan = selection.select('opencode', run.setting_path)
        calls = []
        real = test_request.resolve_test_route

        def spy(*args):
            calls.append(args)
            return real(*args)
        with patch.object(test_request, 'resolve_test_route', side_effect=spy), \
                patch.object(selection.migration, 'developer_view',
                             side_effect=AssertionError('settings read again')):
            self.assertIs(plan.in_run_tests(), False)
        self.assertEqual(calls, [(True, 'first', ('first',)), (True, 'second', ('first',))])

    def test_old_settings_give_no_answer(self):
        run = opencode._Dispatch(self.tmp, name='b')
        self.assertIsNone(selection.select('opencode', run.setting_path).in_run_tests())
