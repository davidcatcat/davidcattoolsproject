"""#3202: a review repair that cannot succeed stops before any claim or count.

Two PM misses became llmtool checks:
- a finding names a repository file outside the repair's read list (the read
  list cannot grow in a repair, #2503), short paths included (#3154);
- a completed structured FAIL with no finding line (#2991), which task advance
  already stops as REVIEW_NO_CODE_FINDING but a manual repair used to spend.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import inspect
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import cli, read_scope_advice, review_repair, review_result, task_advance
from llmtool.errors import LLMToolError

TRACKED = [
    'tools/llmtool/llmtool/developer_routes/__init__.py',
    'tools/llmtool/llmtool/developer_routes/base.py',
    'tools/llmtool/llmtool/role_config.py',
    'tools/llmtool/llmtool/base.py',
    'docs/design/a13-5-route-loader-constraints.md',
]


def _git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@e',
                                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@e',
                                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
                          ).stdout.strip()


def _repo(test):
    temp = tempfile.TemporaryDirectory()
    test.addCleanup(temp.cleanup)
    root = Path(temp.name) / 'repo'
    root.mkdir()
    _git(root, 'init', '-q')
    for path in TRACKED:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('x\n', encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-q', '-m', 'fixture')
    return root, _git(root, 'rev-parse', 'HEAD')


VERDICT = (
    '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\n'
    'Verdict: FAIL | Version: v1 | HEAD: ' + 'a' * 40 + '\n'
    'Finding: F1 [Medium] docs/design/a13-5-route-loader-constraints.md:15 The note does '
    'not inspect developer_routes/base.py, although load_route_config() imports it.\n'
    'Finding: F2 [Low] tools/llmtool/llmtool/role_config.py:3 wording.\n'
    'A1 MET: see tools/llmtool/llmtool/developer_routes/__init__.py.\n'
)


class ResolveNamedPathsTests(unittest.TestCase):
    def test_full_and_short_paths_resolve_to_one_tracked_file(self):
        resolved, ambiguous = read_scope_advice.resolve_named_paths(
            ['see tools/llmtool/llmtool/role_config.py:12 and developer_routes/base.py'],
            TRACKED)
        self.assertEqual(resolved, ['tools/llmtool/llmtool/role_config.py',
                                    'tools/llmtool/llmtool/developer_routes/base.py'])
        self.assertEqual(ambiguous, [])

    def test_ambiguous_short_path_is_reported_not_guessed(self):
        resolved, ambiguous = read_scope_advice.resolve_named_paths(
            ['llmtool/base.py is wrong'], TRACKED + ['other/llmtool/base.py'])
        self.assertEqual(resolved, [])
        self.assertEqual(ambiguous, ['llmtool/base.py'])

    def test_unknown_bare_and_parent_paths_are_ignored(self):
        resolved, ambiguous = read_scope_advice.resolve_named_paths(
            ['missing/nothing.py, base.py, ../tools/llmtool/llmtool/base.py'], TRACKED)
        self.assertEqual((resolved, ambiguous), ([], []))

    def test_git_tracked_files_lists_the_commit(self):
        root, head = _repo(self)
        self.assertEqual(sorted(read_scope_advice.git_tracked_files(root, head)),
                         sorted(TRACKED))
        with self.assertRaises(OSError):
            read_scope_advice.git_tracked_files(root, 'b' * 40)


class FindingLinesTests(unittest.TestCase):
    def test_only_blocking_finding_lines_after_the_header(self):
        self.assertEqual(review_repair._blocking_finding_lines(VERDICT), [
            'Finding: F1 [Medium] docs/design/a13-5-route-loader-constraints.md:15 The note does '
            'not inspect developer_routes/base.py, although load_route_config() imports it.'])
        self.assertEqual(review_repair._blocking_finding_lines('a\nb\n- see x/y.py'), [])
        self.assertEqual(review_repair._blocking_finding_lines('a\nb\n[P1] x/y.py'), ['[P1] x/y.py'])
        self.assertEqual(review_repair._blocking_finding_lines(None), [])

    def test_inline_structured_finding_is_a_finding_line(self):
        # #3121: "Formal review of the specified diff. Finding: F1 [Medium] ..."
        text = ('a\nb\nFormal review. Finding: F1 [Medium] docs/x.md:4 claim is wrong.\n'
                'Intro. Finding: F2 [Low] docs/x.md:5 wording.\n'
                'Mentions the word Finding: without an ID.')
        self.assertEqual(review_repair._blocking_finding_lines(text),
                         ['Finding: F1 [Medium] docs/x.md:4 claim is wrong.'])


class ReadScopeGateTests(unittest.TestCase):
    def setUp(self):
        self.root, self.head = _repo(self)
        self.packet = {'failed_head': self.head}
        self.registration = SimpleNamespace(root=str(self.root))

    def _gate(self, read_paths, text=VERDICT, registered=None):
        developer = {'read_paths': read_paths,
                     'write_paths': ['docs/design/a13-5-route-loader-constraints.md']}
        side = registered or (lambda _task, _executor: (self.registration, None))
        with patch.object(review_repair, '_registered_d6', side_effect=side) as reg:
            review_repair._read_scope_gate({}, developer, self.packet, 'd6', text)
        return reg

    def test_finding_outside_read_refuses_with_the_paths(self):
        with self.assertRaises(LLMToolError) as caught:
            self._gate(['tools/llmtool/llmtool/developer_routes/__init__.py'])
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_READ_SCOPE_MISSING')
        self.assertEqual(caught.exception.review_repair_paths,
                         ('tools/llmtool/llmtool/developer_routes/base.py',))

    def test_finding_inside_read_passes(self):
        self._gate(['tools/llmtool/llmtool/developer_routes/__init__.py',
                    'tools/llmtool/llmtool/developer_routes/base.py'])

    def test_low_findings_and_non_finding_lines_are_not_gated(self):
        text = VERDICT.replace('Finding: F1 [Medium]', 'Finding: F1 [Advisory]')
        self._gate([], text=text)

    def test_text_without_any_path_reads_no_registration(self):
        reg = self._gate([], text='h1\nh2\nFinding: F1 [High] off by one')
        reg.assert_not_called()

    def test_unreadable_registration_or_head_does_not_decide(self):
        def broken(_task, _executor):
            raise LLMToolError('no D6')
        self._gate([], registered=broken)
        self.packet['failed_head'] = 'c' * 40
        self._gate([])


class NoCodeFindingTests(unittest.TestCase):
    def _task(self, state):
        return {'review_dispatch_claim': [
            {'pr': 7, 'head_sha': 'a' * 40, 'version': 1, 'state': state}]}

    def test_completed_fail_with_zero_findings_refuses_before_counting(self):
        packet = {'pr': 7, 'failed_head': 'a' * 40, 'version': 1, 'findings_count': 0,
                  'reviewer_text_excerpt_untrusted_data': 'x'}
        with self.assertRaises(LLMToolError) as caught:
            review_repair._review_gate(self._task('COMPLETED'), [], packet, 'pr-7', {})
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_NO_CODE_FINDING')

    def test_other_shapes_are_not_no_code(self):
        base = {'pr': 7, 'failed_head': 'a' * 40, 'version': 1, 'findings_count': 0}
        self.assertFalse(review_repair._no_code_finding(self._task('DISPATCHED'), base))
        self.assertFalse(review_repair._no_code_finding(
            self._task('COMPLETED'), dict(base, findings_count=1)))
        self.assertFalse(review_repair._no_code_finding(
            self._task('COMPLETED'), dict(base, version=2)))
        self.assertTrue(review_repair._no_code_finding(self._task('COMPLETED'), base))


class InlineFindingCountTests(unittest.TestCase):
    """#3121: the verdict finding count sees a structured finding written mid-line."""

    def _count(self, finding_line):
        head = 'a' * 40
        body = ('<!-- activity: type=review_verdict actor=PM target=PM status=FIX -->\n'
                'Verdict: FAIL | Version: v2 | HEAD: ' + head + '\n' + finding_line + '\n')
        comment = {'id': 5, 'body': body, 'created_at': 't', 'updated_at': 't'}
        task = {'task_id': 'b' * 32, 'run_id': 'c' * 32, 'developer': None,
                'task_binding': {'contract_digest': 'd' * 64}}
        result = review_result._comment_verdict(comment, head=head, version=2, task=task)
        self.assertIsNotNone(result)
        self.assertEqual(result[2], 'REVIEW_FAIL')
        return result[3]

    def test_mid_line_finding_counts(self):
        self.assertEqual(self._count(
            'Formal review of the specified diff. Finding: F1 [Medium] docs/x.md:42 '
            'the note is wrong.'), 1)

    def test_prose_without_structured_finding_still_counts_zero(self):
        self.assertEqual(self._count('No code defect found; Finding: none.'), 0)

    def test_completed_claim_with_mid_line_finding_is_not_no_code(self):
        task = {'review_dispatch_claim': [
            {'pr': 7, 'head_sha': 'a' * 40, 'version': 2, 'state': 'COMPLETED'}]}
        packet = {'pr': 7, 'failed_head': 'a' * 40, 'version': 2,
                  'findings_count': self._count('Lead. Finding: F1 [High] a.md:1 x')}
        self.assertFalse(review_repair._no_code_finding(task, packet))


class WiringTests(unittest.TestCase):
    def test_gate_runs_after_the_review_gate_before_the_claim(self):
        source = inspect.getsource(review_repair.repair_review)
        gate = source.index('_read_scope_gate(')
        self.assertLess(source.index('_review_gate('), gate)
        self.assertLess(gate, source.index("'state': 'CLAIMED'"))

    def test_advance_stops_on_both_codes(self):
        source = inspect.getsource(task_advance)
        self.assertIn("elif code in ('REPAIR_READ_SCOPE_MISSING', 'REPAIR_NO_CODE_FINDING'):",
                      source)

    def test_cli_names_the_missing_files(self):
        error = LLMToolError('Review repair refused; details omitted')
        error.review_repair_code = 'REPAIR_READ_SCOPE_MISSING'
        error.review_repair_paths = ('tools/llmtool/llmtool/developer_routes/base.py',)
        args = SimpleNamespace(command='task', action='repair')
        stdout, stderr = StringIO(), StringIO()
        function_name, needs_fresh = cli.TASK_ACTIONS['repair']
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                cli, 'parser_for_cli',
                return_value=SimpleNamespace(parse_args=lambda _argv: args)))
            stack.enter_context(redirect_stdout(stdout))
            stack.enter_context(redirect_stderr(stderr))
            if needs_fresh:
                stack.enter_context(patch('llmtool.source_freshness.require_fresh_source'))
            stack.enter_context(patch.object(cli.task_submission_cli, function_name,
                                             side_effect=error))
            exit_code = cli.main([])
        self.assertEqual(exit_code, 1)
        self.assertEqual(stderr.getvalue(),
                         'llmtool: repair refused: REPAIR_READ_SCOPE_MISSING '
                         '(read_missing=tools/llmtool/llmtool/developer_routes/base.py)\n')


if __name__ == '__main__':
    unittest.main()
