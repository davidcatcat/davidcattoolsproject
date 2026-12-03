"""#3349: an upper-case code named in a spec is searched as text in the test paths.

A test that pins the code, also under another route prefix, is flagged with
TEST_LOCKS_CHANGE unless it is already in read or write. scripts/spec_preflight.py
shows the same advice items as advisory lines that never change its result.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from llmtool import read_scope_advice as advice  # noqa: E402

SCRIPT = ROOT / 'scripts' / 'spec_preflight.py'
_SPEC = importlib.util.spec_from_file_location('spec_preflight_3349', SCRIPT)
spec_preflight = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(spec_preflight)

TESTS = 'tools/llmtool/tests/'
PKG = 'tools/llmtool/llmtool/'
ROUTE = PKG + 'developer_routes/claude.py'
START = PKG + 'start_failure.py'
PIN_FAKE = TESTS + 'test_pin_fake_route.py'
PIN_EXACT = TESTS + 'test_pin_exact_code.py'
PIN_OTHER = TESTS + 'test_pin_other_code.py'
PIN_START = TESTS + 'test_start_failure.py'
READ_ONLY = TESTS + 'test_read_helper.py'
CODE = 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT'


def _git(root, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
    subprocess.run(['git', '-C', root, '-c', 'commit.gpgsign=false', *args], check=True,
                   capture_output=True, env=env)


class _Recorder:
    """A runner that records each git grep pattern and runs the real command."""

    def __init__(self):
        self.patterns = []

    def __call__(self, argv, **kwargs):
        if 'grep' in argv:
            self.patterns.extend(argv[index + 1] for index, value in enumerate(argv)
                                 if value == '-e')
        return subprocess.run(argv, **kwargs)


class CodePinTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        files = {
            ROUTE: ('def build():\n    return 1\n'),
            START: ('START_FAILURE_CODES = frozenset(("A_B",))\n'),
            PIN_FAKE: ('def test_pin():\n'
                       '    assert code == "FAKE_GIT_STATE_CHANGED_SNAPSHOT"\n'),
            PIN_EXACT: ('def test_pin():\n'
                        '    assert code == "CLAUDE_GIT_STATE_CHANGED_SNAPSHOT"\n'),
            PIN_OTHER: ('def test_pin():\n'
                        '    assert code == "CLAUDE_GIT_STATE_CHANGED_OTHER"\n'),
            PIN_START: ('from llmtool import start_failure\n\n\n'
                        'def test_codes():\n'
                        '    assert start_failure.START_FAILURE_CODES\n'),
            READ_ONLY: ('from llmtool.developer_routes import claude\n\n\n'
                        'def test_x():\n    assert claude.build() == 1\n'),
        }
        subprocess.run(['git', 'init', '-q', self.root], check=True)
        for name, text in files.items():
            Path(self.root, name).parent.mkdir(parents=True, exist_ok=True)
            Path(self.root, name).write_text(text)
        _git(self.root, 'add', '-A')
        _git(self.root, 'commit', '-qm', 'base')

    def refs(self, texts, write=(ROUTE,), read=(), runner=None):
        return advice.referencing_tests(root=self.root, commit='HEAD', read_paths=list(read),
                                        write_paths=list(write), texts=texts, runner=runner)

    @staticmethod
    def kinds(items):
        return [(entry['kind'], entry['path']) for entry in items]


class CodeSearchTest(CodePinTestBase):
    def test_code_flags_exact_and_other_route_prefix_pins(self):
        items = self.refs(['Refuse with ' + CODE + ' when the state changes.'])
        self.assertEqual(self.kinds(items), [(advice.TEST_LOCKS_CHANGE, PIN_EXACT),
                                             (advice.TEST_LOCKS_CHANGE, PIN_FAKE)])
        self.assertIn(CODE, items[0]['note'])

    def test_code_with_other_suffix_is_not_flagged(self):
        paths = [entry['path'] for entry in self.refs(['Refuse with ' + CODE + '.'])]
        self.assertNotIn(PIN_OTHER, paths)

    def test_backticked_code_is_searched(self):
        items = self.refs(['Change `' + CODE + '` to a new value.'])
        self.assertEqual([entry['path'] for entry in items], [PIN_EXACT, PIN_FAKE])

    def test_defined_name_in_a_written_module_is_still_flagged(self):
        items = self.refs(['Update START_FAILURE_CODES with a new code.'], write=[START])
        self.assertEqual(self.kinds(items), [(advice.TEST_LOCKS_CHANGE, PIN_START)])
        self.assertIn('START_FAILURE_CODES', items[0]['note'])

    def test_defined_code_does_not_flag_a_test_that_is_read_or_written(self):
        text = ['Update START_FAILURE_CODES.']
        self.assertEqual(self.refs(text, write=[START], read=[PIN_START]), [])
        self.assertEqual(self.refs(text, write=[START, PIN_START]), [])

    def test_test_in_read_or_write_is_not_flagged_for_a_code(self):
        text = ['Refuse with ' + CODE + '.']
        self.assertEqual([entry['path'] for entry in self.refs(text, read=[PIN_FAKE])],
                         [PIN_EXACT])
        self.assertEqual([entry['path'] for entry in self.refs(text, write=[ROUTE, PIN_EXACT])],
                         [PIN_FAKE])
        self.assertEqual(self.refs(text, read=[PIN_FAKE], write=[ROUTE, PIN_EXACT]), [])

    def test_prose_words_and_stop_words_are_not_searched(self):
        recorder = _Recorder()
        text = ['Please ADD the NEW_ITEM and keep UPPER words and a NOTE out; also THE_LIST, '
                'UPPER_WORDS and SOME_PROSE_COMPOUND are prose.']
        items = self.refs(text, runner=recorder)
        joined = '\n'.join(recorder.patterns)
        for word in ('ADD', 'NEW_ITEM', 'UPPER', 'NOTE', 'THE_LIST', 'UPPER_WORDS',
                     'SOME_PROSE_COMPOUND'):
            self.assertNotIn(word, joined)
        # No searched name: the module-level list is kept.
        self.assertNotIn(advice.TEST_LOCKS_CHANGE, [entry['kind'] for entry in items])

    def test_code_without_a_test_keeps_the_module_level_list(self):
        items = self.refs(['Add the code `SOMETHING_NOBODY_PINS`.'])
        self.assertEqual(self.kinds(items), [(advice.TEST_REFERENCES_WRITE, READ_ONLY)])

    def test_code_search_keeps_the_identifier_limit(self):
        codes = ['CLAUDE_NUMBER_%02d' % number
                 for number in range(advice.MAX_PRECISE_IDENTIFIERS + 1)]
        items = self.refs([' '.join(codes)])
        self.assertEqual(items[0]['kind'], advice.TEST_REFERENCES_CAPPED)
        self.assertIn('identifier limit', items[0]['note'])

    def test_code_search_keeps_the_grep_limit(self):
        recorder = _Recorder()
        codes = ['CLAUDE_NUMBER_%02d' % number
                 for number in range(advice.MAX_PRECISE_IDENTIFIERS)]
        self.refs([' '.join(codes)], runner=recorder)
        self.assertLessEqual(len(recorder.patterns), advice.MAX_PRECISE_GREPS)

    def test_code_names_helper(self):
        self.assertEqual(
            advice._code_names('Use `AB_CD` and "EF_GH2", not PLAIN or ab_cd or X_y.'),
            ['AB_CD', 'EF_GH2'])
        self.assertEqual(advice._code_names('Use AGY_AB_CD and FAKE_EF_GH.'),
                         ['AGY_AB_CD', 'FAKE_EF_GH'])
        self.assertEqual(advice._code_names('ADD_NEW and NOT_ONLY and UPPER_WORDS'), [])
        self.assertEqual(advice._code_names('`ADD_NEW` and `NOT_ONLY`'), [])
        self.assertEqual(advice._code_suffix(CODE), 'GIT_STATE_CHANGED_SNAPSHOT')
        self.assertIsNone(advice._code_suffix('CLAUDE_TIMEOUT'))
        self.assertIsNone(advice._code_suffix('START_FAILURE_CODES'))

    def test_delegate_time_record_shape_is_unchanged(self):
        items = self.refs(['Refuse with ' + CODE + '.'])
        for entry in items:
            self.assertEqual(sorted(entry), ['kind', 'note', 'path'])
        recorded = advice.entry(items, None, 'abc')
        self.assertEqual(sorted(recorded), ['at', 'items', 'pm_reason', 'source_sha'])


class PreflightAdviceTest(CodePinTestBase):
    def spec(self, **extra):
        value = {
            'request': 'Change the refusal code.',
            'summary': 'Refusal code change.',
            'goal': 'Refuse with ' + CODE + ' when the snapshot changes.',
            'acceptance': ['The code ' + CODE + ' is returned.'],
            'read': [READ_ONLY],
            'write': [ROUTE],
        }
        value.update(extra)
        return value

    def run_main(self, spec, *extra):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'spec.json'
            path.write_text(json.dumps(spec), encoding='utf-8')
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = spec_preflight.main([str(path), *extra])
            return status, out.getvalue(), err.getvalue()

    def test_advice_lines_name_the_pinning_tests(self):
        lines = spec_preflight.scope_advice_lines(self.spec(), Path(self.root))
        prefix = 'SPEC_PREFLIGHT_ADVICE:TEST_LOCKS_CHANGE '
        self.assertTrue(any(line.startswith(prefix + PIN_EXACT + ':') for line in lines))
        self.assertTrue(any(line.startswith(prefix + PIN_FAKE + ':') for line in lines))
        self.assertFalse(any(PIN_OTHER in line for line in lines))

    def test_advice_is_advisory_on_stderr_only(self):
        status, out, err = self.run_main(self.spec(), '--repo', self.root)
        self.assertEqual((status, out), (0, 'SPEC_PREFLIGHT_OK\n'))
        self.assertIn('SPEC_PREFLIGHT_ADVICE:TEST_LOCKS_CHANGE ' + PIN_EXACT, err)
        self.assertIn('SPEC_PREFLIGHT_ADVICE:TEST_LOCKS_CHANGE ' + PIN_FAKE, err)

    def test_status_and_stdout_do_not_depend_on_the_advice(self):
        quiet = self.spec(goal='Change the refusal text only.',
                          acceptance=['The text is returned.'])
        with_advice = self.run_main(self.spec(), '--repo', self.root)
        without = self.run_main(quiet, '--repo', self.root)
        self.assertEqual(with_advice[:2], without[:2])
        self.assertNotIn('SPEC_PREFLIGHT_ADVICE', without[2])

    def test_failure_line_is_unchanged_when_the_spec_fails(self):
        status, out, _err = self.run_main(self.spec(read=[]), '--repo', self.root)
        self.assertEqual((status, out), (1, 'SPEC_PREFLIGHT_FAIL:read_no_test_module\n'))

    def test_without_repo_no_advice_is_printed(self):
        status, out, err = self.run_main(self.spec())
        self.assertEqual((status, out, err), (0, 'SPEC_PREFLIGHT_OK\n', ''))

    def test_advice_errors_never_change_the_result(self):
        original = advice.spec_advice_items

        def broken(**_kwargs):
            raise RuntimeError('boom')

        advice.spec_advice_items = broken
        self.addCleanup(setattr, advice, 'spec_advice_items', original)
        status, out, err = self.run_main(self.spec(), '--repo', self.root)
        self.assertEqual((status, out), (0, 'SPEC_PREFLIGHT_OK\n'))
        self.assertNotIn('SPEC_PREFLIGHT_ADVICE', err)


if __name__ == '__main__':
    unittest.main()
