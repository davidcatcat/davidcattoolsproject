"""scripts/installed_copy_walk.py --until-push (#2793): the end of a Developer run
and the walk on to the local commit.

No walk runs here and llmtool is not started: its answers are made up. Only Git
runs, on a small repository in a temporary folder.
"""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'installed_copy_walk.py'
_SPEC = importlib.util.spec_from_file_location('_installed_copy_walk_local_2793', _SCRIPT)
walk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(walk)

CONSTANT = 'EXECUTOR_EVIDENCE_NOT_ATTACHED'
DENIED = 'PROJECT_PERMISSION_DENIED'
STEPS = ['build', 'vendor-pyyaml', 'install', 'setup', 'allow-worker', 'git-project',
         'register-project', 'consent', 'record-task', 'worktree', 'developer-start',
         'delivery-record', 'advance-to-pull-request', 'reviewer-start', 'merge']
OPERATIONS = ['branch_push', 'pull_request_write', 'issue_write', 'merge']


def _view(gates=None):
    """A Task as `task delegate` prints it, with the word that is always there."""
    developer = {'execution_result': {'code': CONSTANT, 'status': 'UNVERIFIED'}}
    if gates is not None:
        developer['direct_result_callback'] = {'missing_gates': gates}
    return json.dumps({'developer': developer}, sort_keys=True, separators=(',', ':')) + '\n'


class LocalAdvanceTests(unittest.TestCase):
    def _prepared(self, *route, **options):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        place = walk.Place(Path(temp.name).resolve())
        place.make()
        return walk.Walk(_SCRIPT.parents[1], place, walk.Signals(), None, *route, **options)

    def test_the_end_of_the_run_is_named_with_the_first_missing_gate(self):
        gates = ['PROJECT_TESTS_NOT_WIRED', 'SECOND_GATE']
        ledger = 'OPENCODE_SKILL_LEDGER_OUTCOME_UNKNOWN: EXAMPLE_CARD_CODE\n'
        for status, text, state, code in (
                (1, _view(gates), walk.REFUSED, 'PROJECT_TESTS_NOT_WIRED'),
                (1, 'A line before.\n' + _view(gates), walk.REFUSED, 'PROJECT_TESTS_NOT_WIRED'),
                (1, ledger + _view(gates), walk.REFUSED, 'EXAMPLE_CARD_CODE'),
                (1, _view(['/srv/private']), walk.REFUSED, walk.CODE_UNKNOWN),
                (1, _view([]), walk.REFUSED, walk.CODE_UNKNOWN),
                (1, _view(), walk.REFUSED, walk.CODE_UNKNOWN),
                (3, 'llmtool: EXAMPLE_CODE\n', walk.REFUSED, 'EXAMPLE_CODE'),
                (0, _view([]), walk.DONE, None)):
            with self.subTest(text=text):
                prepared = self._prepared()
                prepared.delegated = status, text
                outcome = prepared.delivery_record()
                self.assertEqual((outcome.state, outcome.exit_code, outcome.code),
                                 (state, status, code))

    def test_only_the_option_adds_the_step_and_takes_the_push_away(self):
        added = STEPS[:12] + ['advance-until-push'] + STEPS[12:]
        for route in walk.WORKERS:
            for options, names, push in (({}, STEPS, True),
                                         ({'until_push': True}, added, False)):
                with self.subTest(route=route, options=options):
                    prepared = self._prepared(route, **options)
                    self.assertEqual([step.name for step in prepared.steps()], names)
                    self.assertEqual(prepared._project_document()['permissions'], dict(
                        dict.fromkeys(OPERATIONS + ['worktree_write'], True), branch_push=push))
                    prepared.llmtool = mock.Mock(return_value=(0, ''))
                    prepared.consent()
                    argv = prepared.llmtool.call_args.args
                    self.assertEqual(
                        [value for name, value in zip(argv, argv[1:]) if name == '--operation'],
                        OPERATIONS if push else OPERATIONS[1:])

    def test_the_command_line_gives_the_option_to_the_walk(self):
        self.addCleanup(os.umask, os.umask(0o077))  # main() sets the umask.
        for argv, given in (([], False), (['--until-push'], True)):
            with self.subTest(argv=argv), \
                    mock.patch.object(walk, 'account_home', return_value=Path('/')), \
                    mock.patch.object(walk, 'walk', return_value=0) as walked, \
                    mock.patch.object(walk, 'Walk') as made:
                self.assertEqual(walk.main(argv), 0)
                walked.call_args.args[2]('place', 'signals')
                self.assertIs(made.call_args.kwargs['until_push'], given)

    def test_the_step_needs_a_started_developer_and_not_its_delivery_record(self):
        for started, state in ((walk.DONE, 'done'), (walk.REFUSED, 'not reached')):
            with self.subTest(started=started):
                steps = self._prepared(until_push=True).steps()
                for step in steps:
                    outcome = walk.Outcome({'developer-start': started,
                                            'delivery-record': walk.REFUSED}.get(
                                                step.name, walk.DONE))
                    step.run = lambda outcome=outcome: outcome
                lines = []
                walk.run_steps(steps, lines.append)
                self.assertEqual(lines[12:], [
                    'advance-until-push | ' + state + ' | exit - | -',
                    'advance-to-pull-request | not possible here | exit - | '
                    'WALK_PUSH_NEEDS_REAL_GITHUB',
                    'reviewer-start | not reached | exit - | -',
                    'merge | not reached | exit - | -'])

    def _advanced(self, *, code=DENIED, commits=1, line=walk.CHANGED_LINE, record='head'):
        """The step after a made-up answer; ``commits`` and ``record`` say what
        `task advance` left in the worktree and in its record."""
        prepared = self._prepared(until_push=True)
        (prepared.work / 'tmp').mkdir()
        prepared.git_project()
        prepared.task_id = 'example'
        worktree = prepared.tasks / walk.WORKTREE
        prepared.git('worktree', 'add', '--quiet', '-b', walk.BRANCH, worktree,
                     prepared.base_sha, cwd=prepared.checkout)
        calls = []

        def llmtool(*argv, **options):
            calls.append(argv)
            for _ in range(commits):
                with open(worktree / walk.CHANGED_FILE, 'a', encoding='utf-8') as stream:
                    stream.write(line)
                prepared.git('-c', 'user.name=Example', '-c', 'user.email=example@example.invalid',
                             'commit', '--quiet', '-a', '-m', 'Change', cwd=worktree)
            if record is not None:
                registry = prepared.checkout / '.git' / 'llmtool-worktrees'
                registry.mkdir()
                head = (prepared.base_sha if record == 'start' else
                        prepared.git('rev-parse', 'HEAD', cwd=worktree))
                (registry / (walk.WORKTREE + '.json')).write_text(
                    json.dumps({'head_sha': head}), encoding='utf-8')
            return 1, json.dumps({'codes': [code], 'task_id': 'example'}) + '\n'

        prepared.llmtool = llmtool
        outcome = prepared.advance_until_push()
        self.assertEqual(calls, [('task', 'advance', 'example')])
        return walk.format_line('advance-until-push', outcome)

    def test_done_only_with_the_answer_the_commit_and_the_record(self):
        self.assertEqual(self._advanced(), 'advance-until-push | done | exit 1 | ' + DENIED)
        for case in ({'commits': 0}, {'commits': 2}, {'line': 'Another line.\n'},
                     {'record': None}, {'record': 'start'}, {'code': 'PUBLISH_COMMAND_FAILED'}):
            with self.subTest(case=case):
                self.assertEqual(self._advanced(**case),
                                 'advance-until-push | refused | exit 1 | ' +
                                 case.get('code', DENIED))


if __name__ == '__main__':
    unittest.main()
