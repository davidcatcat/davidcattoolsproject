"""scripts/installed_copy_walk.py --route (#2793): the Developer route of the walk.

No walk runs here. The commands of the steps are recorded and not run; only the
stand-in program for claude is started, in a temporary folder.
"""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import project_provider_allowance, worker_dispatch
from llmtool.developer_routes import ClaudeRoute

_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'installed_copy_walk.py'
_SPEC = importlib.util.spec_from_file_location('_installed_copy_walk_route_2793', _SCRIPT)
walk = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(walk)


class InstalledCopyWalkRouteTests(unittest.TestCase):
    def _prepared(self, *route):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        place = walk.Place(Path(temp.name).resolve())
        place.make()
        return walk.Walk(_SCRIPT.parents[1], place, walk.Signals(), None, *route)

    def _main(self, *argv):
        """The Walk arguments that the command line gives; nothing is walked."""
        self.addCleanup(os.umask, os.umask(0o077))  # main() sets the umask.
        with mock.patch.object(walk, 'account_home', return_value=Path('/')), \
                mock.patch.object(walk, 'walk', return_value=0) as walked, \
                mock.patch.object(walk, 'Walk') as made:
            self.assertEqual(walk.main(list(argv)), 0)
            walked.call_args.args[2]('place', 'signals')
        return made.call_args.args

    def test_each_choice_gives_the_matching_worker_provider_and_task_route(self):
        for argv, route in (((), 'opencode'), (('--route', 'opencode'), 'opencode'),
                            (('--route', 'claude'), 'claude')):
            with self.subTest(argv=argv):
                self.assertEqual(self._main(*argv)[-1], route)
                prepared = self._prepared(route)
                worker = worker_dispatch.worker_key_for(route)
                calls = []

                def command(argv, **options):
                    calls.append(([str(part) for part in argv], options))
                    return 0, '{"task_id": "example"}'

                prepared.command = command
                prepared.base_sha = 'example'
                prepared.config.mkdir(parents=True)
                prepared._policy().write_text('{"workers": {}}', encoding='utf-8')
                prepared.marker.touch()  # No stand-in runs to leave its mark.
                for step in (prepared.allow_worker, prepared.record_task,
                             prepared.worktree, prepared.developer_start):
                    self.assertEqual(step().state, walk.DONE)
                checked, recorded, made, started = calls

                policy = json.loads(prepared._policy().read_text(encoding='utf-8'))
                self.assertEqual(list(policy['workers']), [worker])
                self.assertEqual(checked[0][-2:], ['dispatch-check', worker])
                document = prepared._project_document()
                self.assertEqual(document['allowed_providers'], [route])
                self.assertTrue(project_provider_allowance.project_provider_allowance(
                    document, worker).allowed)
                response = json.loads(json.loads(recorded[1]['stdin'])['response'])
                self.assertEqual(response['developer_assignment']['route'], route)
                self.assertEqual(made[0][made[0].index('--agent-id') + 1], worker)
                self.assertEqual(started[0][started[0].index('--provider') + 1], route)
                # llmtool takes a Claude Developer only with the direct mode.
                self.assertEqual('--mode' in started[0], route == 'claude')

    def test_another_value_is_refused_by_the_option(self):
        errors = io.StringIO()
        with mock.patch.object(walk, 'walk', self.fail), \
                contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as stop:
            walk.main(['--route', 'codex'])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn('--route', errors.getvalue())

    def test_the_claude_stand_in_gives_an_answer_that_llmtool_accepts(self):
        # The second time the mark cannot be written, as under the write
        # protection of llmtool on macOS; the start must still be seen.
        for mark_refused in (False, True):
            with self.subTest(mark_refused=mark_refused):
                prepared = self._prepared('claude')
                prepared.make_stand_ins()
                worktree = prepared.tasks / walk.WORKTREE
                worktree.mkdir(parents=True)
                (worktree / walk.CHANGED_FILE).write_text('Start.\n', encoding='utf-8')
                if mark_refused:
                    prepared.marker = prepared.work / 'absent'
                    (prepared.work / 'ai-started').mkdir()
                self.assertFalse(prepared._stand_in_started())
                route = ClaudeRoute({})
                argv = route.build_argv(str(prepared.bin / 'claude'), {
                    'model': 'claude-example', 'effort': 'high', 'prompt': 'Example.'})
                ended = subprocess.run(
                    argv, cwd=worktree, env=prepared.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                self.assertEqual((ended.returncode, ended.stderr), (0, b''))

                collector = route.stdout_collector()
                collector.feed(ended.stdout)
                parsed = route.parse_output(collector.finish(), ended.stderr, '')
                route.validate_status(parsed)
                self.assertEqual(parsed['status'], 'DONE')
                self.assertEqual(route.verified_model('', 'claude-example'), 'claude-example')
                self.assertEqual(route.provider_basis(parsed), 'CLI_USAGE')
                self.assertTrue(parsed['summary'].startswith('Changed: ' + walk.CHANGED_FILE))

                self.assertEqual([path.name for path in worktree.iterdir()], [walk.CHANGED_FILE])
                self.assertEqual((worktree / walk.CHANGED_FILE).read_text(encoding='utf-8'),
                                 'Start.\n' + walk.CHANGED_LINE)
                self.assertEqual(prepared.marker.exists(), not mark_refused)
                self.assertTrue(prepared._stand_in_started())


if __name__ == '__main__':
    unittest.main()
