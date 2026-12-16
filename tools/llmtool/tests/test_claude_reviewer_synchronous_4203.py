"""Foreground Claude runs and fixtures for the retained bridge refusal tests."""
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import place_run, review_dispatch as dispatch
from llmtool.errors import LLMToolError


@contextmanager
def legacy_bridge_failure(store, *, registered=False):
    """Inject the old receipt reader so bridge failures still exercise claim handling."""
    def launch(*, task, prompt, model, reviewer_root, config_dir, session_out=None, **kw):
        claim = store.get(task['task_id'])['review_dispatch_claim'][-1]
        return dispatch._dispatch(
            task_id=claim['reviewer_task'], prompt=prompt, model=model,
            repo_root=reviewer_root, env={'CLAUDE_CONFIG_DIR': config_dir},
            authorization_task_id=task['task_id'], session_out=session_out)

    with ExitStack() as stack:
        if not registered:
            stack.enter_context(patch.object(
                dispatch.task_completion, 'read_d6_registration',
                return_value=SimpleNamespace(root='/repo/reviewer')))
        stack.enter_context(patch.object(dispatch, '_security_diff_section', return_value=''))
        stack.enter_context(patch.object(dispatch, '_dispatch_claude_foreground', launch))
        yield


def formal_answer(task, head, version, session='native-session', **kw):
    binding = task['task_binding']['contract_digest']
    text = (
        '<!-- activity: type=review_verdict actor=Claude target=PM status=PASS -->\n'
        f'Verdict: PASS | Version: v{version} | HEAD: {head}\n'
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
        f'LLMTOOL-REVIEW-BINDING v1 task={task["task_id"]} run={task["run_id"]} '
        f'contract={binding} head={head}')
    return dict(thread_id=session, verdict='PASS', review_text=text)


@contextmanager
def foreground(case, root, role, session, payload):
    """Observe the real local executor, substituting only the Claude process."""
    observed = []
    run = place_run.run
    process = subprocess.run

    def observe(request, executor):
        record = run(request, executor)
        observed.append((request, record))
        return record

    calls = []

    def respond(argv, **kw):
        if argv[0] != 'claude':
            return process(argv, **kw)
        calls.append((argv, kw))
        raw = dict(type='result', subtype='success', is_error=False, session_id=session,
                   usage=dict(input_tokens=3, output_tokens=2),
                   modelUsage={role['model']: dict(outputTokens=2)},
                   result=json.dumps(payload))
        return subprocess.CompletedProcess(argv, 0, json.dumps(raw).encode(), b'')

    with patch.object(dispatch, '_dispatch') as background, \
            patch.object(dispatch.developer_routes, 'role_timeout', return_value=1234), \
            patch.object(place_run, 'run', side_effect=observe), \
            patch.object(dispatch.subprocess, 'run', side_effect=respond):
        yield calls
    background.assert_not_called()
    (request, record), = observed
    case.assertEqual(record['executor'], place_run.EXECUTOR_LOCAL)
    case.assertEqual(request.role, 'claude-reviewer')
    case.assertEqual(request.write_paths, ())
    case.assertEqual(request.d6_root, str(root))
    (argv, kwargs), = calls
    case.assertEqual(kwargs['timeout'], 1234)
    case.assertEqual(kwargs['cwd'], str(root))
    case.assertEqual(kwargs['env']['CLAUDE_CONFIG_DIR'], role['config_dir'])
    case.assertEqual(argv[argv.index('--model') + 1], role['model'])
    case.assertEqual(argv[argv.index('--tools') + 1], 'Read,Glob,Grep')
    case.assertIn('--no-session-persistence', argv)
    case.assertIn('--restricted', argv)
    case.assertNotIn('--bg', argv)


class ClaudeReviewTests(unittest.TestCase):
    def setUp(self):
        import test_review_dispatch as fixtures
        fixtures.review_trust_fixture.start_module()
        self.addCleanup(fixtures.review_trust_fixture.stop_module)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name).resolve()
        self.root = base / 'reviewer'
        self.root.mkdir()
        self.store, self.task_id = fixtures._real_store(base / 'tasks')
        self.task = self.store.get(self.task_id)
        self.role = dict(source='roles', config_dir=str(base / 'account'),
                         model=fixtures.CLAUDE_REVIEW_MODEL, effort='medium')

        def git(*args):
            return subprocess.check_output(
                ['/usr/bin/git', '-c', 'core.hooksPath=/dev/null',
                 '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 '-c', 'commit.gpgsign=false', *args], cwd=self.root,
                env={'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1',
                     'GIT_CONFIG_GLOBAL': '/dev/null'}).decode().strip()

        def commit(value):
            (self.root / 'change').write_text(value + '\n')
            git('add', 'change')
            git('commit', '-qm', value)
            return git('rev-parse', 'HEAD')

        git('init', '-q')
        self.base = commit('base')
        self.head = commit('real change')
        replacement = commit('replacement change')
        git('checkout', '-q', '--detach', self.head)
        git('replace', self.head, replacement)
        self.assertIn('+replacement change', git('diff', self.base, self.head))
        executor = SimpleNamespace(common_dir=str(self.root / '.git'), root=str(self.root))
        for p in (
                patch.object(dispatch, '_preflight', return_value=(
                    self.task, executor, self.head, self.base, 'claude-reviewer')),
                patch.object(dispatch, '_policy', return_value=SimpleNamespace(allowed=True)),
                patch.object(dispatch, '_resolve_reviewer_role', return_value=self.role),
                patch.object(dispatch, '_resolve_github_login', return_value='reviewer'),
                patch.object(dispatch, '_review_rules', return_value=('rules\n', 'e' * 64)),
                patch.object(dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root=str(self.root)))):
            p.start()
            self.addCleanup(p.stop)
        self.github_get = fixtures._no_rule_files_github_get(head=self.head)

    def dispatch(self):
        return dispatch.dispatch_review(
            store=self.store, task_id=self.task_id, executor_task='executor-d6',
            pr_number=42, create_d6=lambda **kw: None, bind_session=lambda **kw: None,
            github_get=self.github_get, prompt_renderer=lambda *_: 'review')

    def test_formal_run_uses_real_commits_and_completes(self):
        session = '11111111-1111-4111-8111-111111111111'
        answer = formal_answer(self.task, self.head, 1)
        payload = dict(task_id=self.task_id, run_id=self.task['run_id'], head=self.head,
                       verdict='PASS', review=answer['review_text'])
        with foreground(self, self.root, self.role, session, payload) as calls:
            result = self.dispatch()
        prompt = calls[0][1]['input']
        self.assertIn(b'+real change', prompt)
        self.assertNotIn(b'+replacement change', prompt)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(result['verdict_post']['state'], 'CALLER_POSTING')
        claim, = self.store.get(self.task_id)['review_dispatch_claim']
        self.assertEqual(claim['review_result']['source']['kind'], 'CLAUDE_JSON')
        self.assertEqual(claim['usage']['total_tokens'], 5)
        self.assertEqual(claim['rules_sha256'], 'e' * 64)

    def test_oversize_diff_refused_before_launch(self):
        with patch.object(dispatch, '_SECURITY_DIFF_MAX', 1), \
                patch.object(dispatch, '_review_process') as launch, \
                self.assertRaises(LLMToolError) as caught:
            self.dispatch()
        launch.assert_not_called()
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_PROMPT_TOO_LARGE')
        claim, = self.store.get(self.task_id)['review_dispatch_claim']
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'REVIEW_PROMPT_REFUSED')
