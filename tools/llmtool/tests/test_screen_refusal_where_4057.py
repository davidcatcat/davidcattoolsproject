"""#4057: a refusal names each hit's file and whether its line is at the base.

Test data rule (Owner #763 A): no value here looks like a credential. Every
line is plain code, the rule-and-line locator is mocked to report the hits, and
a plain marker word in every line stands for the refused text. The base is a
real temporary Git repository.
"""

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import high_debug
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError

_MARK = 'moonmark'
_TASK_ID = 'a' * 32
_EXECUTOR = 'executor-d6-1'
_FAMILY = 'developer-output'
_RULE = 'keyword_assign'
_REF = 'https://github.com/example/project/issues/4057#issuecomment-1'
_BASE = f'first = {_MARK}\nlantern = {_MARK}\n'
# Output line 6 repeats a base line, 7 is new, 14 is in a file new to the base.
_DIFF = (
    'diff --git a/src.py b/src.py\n'
    '--- a/src.py\n'
    '+++ b/src.py\n'
    '@@ -1,2 +1,4 @@\n'
    f' first = {_MARK}\n'
    f'+lantern = {_MARK}\n'
    f'+harbour = {_MARK}\n'
    f' lantern = {_MARK}\n'
    'diff --git a/new.py b/new.py\n'
    'new file mode 100644\n'
    '--- /dev/null\n'
    '+++ b/new.py\n'
    '@@ -0,0 +1 @@\n'
    f'+lantern = {_MARK}\n'
)
_WHERE = [['src.py', 'AT_BASE'], ['src.py', 'NOT_AT_BASE'], ['new.py', 'NOT_AT_BASE']]


class _Store:
    def __init__(self, root):
        self.root = root
        self.records = {}

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def update(self, task_id, **changes):
        self.records[task_id].update(copy.deepcopy(changes))
        return self.get(task_id)


class ScreenRefusalWhereTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.d6 = base / 'd6'
        self.d6.mkdir()
        (self.d6 / 'src.py').write_text(_BASE, encoding='utf-8')
        self._git('init', '-q')
        self._git('add', 'src.py')
        self._git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                  'commit', '-q', '-m', 'base')
        self.state = base / 'state'
        self.store = _Store(self.state / 'tasks')
        self.store.records[_TASK_ID] = {
            'task_id': _TASK_ID,
            'developer': {'state': 'DEVELOPER_DISPATCHING', 'artifact': None,
                          'artifact_sha256': None, 'error_code': None,
                          'source_sha': self._git('rev-parse', 'HEAD').strip(),
                          'write_paths': ['src.py', 'new.py']},
            'completion': {'executor_task_id': _EXECUTOR,
                           'evidence': {'common_dir': str(self.d6 / '.git')}}}
        for target, name, fake in (
                (high_debug, '_screen_hits',
                 lambda _text: [(_RULE, 1), (_RULE, 2), (_RULE, 3)]),
                (submission_cli, 'TaskStore', lambda *_root: self.store),
                (submission_cli.task_completion, 'read_d6_registration',
                 lambda *_args, **_kwargs: SimpleNamespace(root=str(self.d6))),
                (submission_cli.task_completion, '_worktree_diff',
                 lambda *_args: (['src.py', 'new.py'], _DIFF.encode('utf-8')))):
            active = patch.object(target, name, side_effect=fake)
            active.start()
            self.addCleanup(active.stop)

    def _git(self, *args):
        return subprocess.run(['git', *args], cwd=self.d6, check=True,
                              capture_output=True, text=True).stdout

    def _refuse(self):
        return submission_cli._persist_developer_output_rejection(
            self.store, _TASK_ID, self.store.get(_TASK_ID)['developer'],
            'DEVELOPER_OUTPUT_SENSITIVE', None, _DIFF)

    def _event_path(self):
        history = self.state / 'high-debug-screen-history' / (_TASK_ID + '-' + _FAMILY)
        (path,) = history.glob('*-refusal.json')
        return path

    def _where(self):
        return json.loads(self._event_path().read_text(encoding='utf-8'))['where']

    def _gate(self):
        """The still-refusing gate's message and the lines shown beside it."""
        shown = io.StringIO()
        with contextlib.redirect_stderr(shown), self.assertRaises(LLMToolError) as raised:
            submission_cli._check_developer_screen_disposition(
                self.store, _TASK_ID, self.store.get(_TASK_ID)['developer'])
        self.assertTrue(str(raised.exception).startswith(
            'DELEGATE_SCREEN_DISPOSITION_REQUIRED: '))
        return str(raised.exception), shown.getvalue()

    @staticmethod
    def _shown(places):
        return ''.join(
            f'DELEGATE_SCREEN_WHERE: Task {_TASK_ID} rule={_RULE} line={line} '
            f'file={path} base={state}\n'
            for line, (path, state) in zip((6, 7, 14), places))

    def test_added_and_base_lines_are_recorded_and_shown(self):
        self._refuse()
        self.assertEqual(self._where(), _WHERE)
        self.assertEqual(self._gate()[1], self._shown(_WHERE))

    def test_no_refused_text_is_recorded_shown_or_returned(self):
        with patch.object(high_debug, '_SCREEN_HIT_LIMIT', 2):
            outputs = [json.dumps(self._refuse()), *self._gate()]
            pending = high_debug.screen_recovery_pending(
                _TASK_ID, _FAMILY, _EXECUTOR, root=self.store.root)
            self.assertEqual(pending['where'], _WHERE[:2])
            confirmed = high_debug.confirm_screen_batch(
                _TASK_ID, _FAMILY, _EXECUTOR, 1, [(_RULE, 6), (_RULE, 7)],
                'FALSE_POSITIVE', _REF, root=self.store.root)
        outputs += [json.dumps(pending), json.dumps(confirmed)]
        files = [path for path in self.state.rglob('*') if path.is_file()]
        self.assertTrue(files)
        outputs += [path.read_text(encoding='utf-8') for path in files]
        for text in outputs:
            for part in (_MARK, 'lantern', 'harbour', 'first'):
                self.assertNotIn(part, text)

    def test_record_without_places_is_read_as_before(self):
        self._refuse()
        path = self._event_path()
        event = json.loads(path.read_text(encoding='utf-8'))
        del event['where']
        path.write_text(json.dumps(event), encoding='utf-8')
        message, shown = self._gate()
        self.assertTrue(message.endswith(' lines=6,7,14') or ' more=' in message)
        self.assertEqual(shown, '')
        high_debug.record_screen_disposition(
            _TASK_ID, _FAMILY, [(_RULE, 6), (_RULE, 7), (_RULE, 14)],
            'FALSE_POSITIVE', _REF, root=self.store.root)
        self.assertIsNone(submission_cli._check_developer_screen_disposition(
            self.store, _TASK_ID, self.store.get(_TASK_ID)['developer']))

    def test_unknown_file_or_base_is_a_fixed_value_and_still_refuses(self):
        developer = self.store.records[_TASK_ID]['developer']
        developer['source_sha'] = '0' * 40
        developer['write_paths'] = ['src.py']
        expected = [['src.py', 'BASE_UNKNOWN'], ['src.py', 'BASE_UNKNOWN'],
                    ['FILE_UNKNOWN', 'BASE_UNKNOWN']]
        self._refuse()
        self.assertEqual(self._where(), expected)
        self.assertEqual(self._gate()[1], self._shown(expected))


if __name__ == '__main__':
    unittest.main()
