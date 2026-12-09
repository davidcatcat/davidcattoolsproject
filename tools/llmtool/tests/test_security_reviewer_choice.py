"""Owner 2026-12-10: the user chooses which AI does a security review."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch, review_result, reviewer_setting, worker_availability
from llmtool.errors import LLMToolError

import review_trust_fixture
import test_security_review_bound_dispatch_3628 as fixtures
from test_security_review_bound_dispatch_3628 import EXECUTOR, HEAD, PR, RUN, TASK, _verdict_text

ALLOWED = SimpleNamespace(allowed=True, reason_code='ALLOWED')
PAUSED = SimpleNamespace(allowed=False, reason_code='OWNER_PAUSED')
MODEL = 'claude-sonnet-5-5'
SESSION = '01234567-89ab-4cde-8f01-23456789abcd'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class ChoiceCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.setting = Path(temp.name) / 'reviewers.json'
        patcher = patch.object(reviewer_setting, 'setting_path', return_value=self.setting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def choose(self, **kinds):
        self.setting.write_text(json.dumps({'schema_version': 1, **kinds}), encoding='utf-8')

    def select(self, families=('other',), requested=None, kind='security', paused=(), quota=()):
        with patch.object(review_dispatch.task_completion, '_head_writer_families',
                          return_value=frozenset(families)), \
                patch.object(review_dispatch, '_policy',
                             lambda _task, key: PAUSED if key in paused else ALLOWED), \
                patch.object(worker_availability, 'fresh_quota_fail',
                             lambda _store, key: key in quota):
            return review_dispatch._select_reviewer(
                {'developer': {'provider_profile': 'agy'}}, requested,
                store=object(), kind=kind)

    def refused(self, code, **kwargs):
        with self.assertRaises(LLMToolError) as caught:
            self.select(**kwargs)
        self.assertEqual(caught.exception.review_dispatch_code, code)


class SelectionTests(ChoiceCase):
    def test_the_user_decides_who_does_a_security_review(self):
        self.choose(security=['claude-reviewer'])
        self.assertEqual(self.select(), 'claude-reviewer')
        self.choose(security=['agy-reviewer', 'codex-reviewer'])
        self.assertEqual(self.select(), 'agy-reviewer')
        self.assertEqual(self.select(quota=('agy-reviewer',)), 'codex-reviewer')
        # Only the chosen Reviewers are used, also when none of them is usable.
        self.refused('REVIEWER_NOT_ALLOWED', paused=('agy-reviewer', 'codex-reviewer'))

    def test_the_user_decides_who_does_a_general_review(self):
        self.assertEqual(self.select(kind='formal'), 'codex-reviewer')
        self.choose(formal=['claude-reviewer', 'codex-reviewer'])
        self.assertEqual(self.select(kind='formal'), 'claude-reviewer')
        self.assertEqual(self.select(), 'codex-reviewer')

    def test_without_a_choice_another_ai_takes_over_when_codex_cannot(self):
        self.assertEqual(self.select(), 'codex-reviewer')
        self.assertEqual(self.select(quota=('codex-reviewer',)), 'claude-reviewer')
        self.assertEqual(self.select(paused=('codex-reviewer',)), 'claude-reviewer')
        self.assertEqual(self.select(families=('codex',)), 'claude-reviewer')
        self.refused(worker_availability.REFUSAL_CODE,
                     quota=('codex-reviewer', 'claude-reviewer'))

    def test_no_ai_reviews_its_own_family(self):
        self.choose(security=['claude-reviewer', 'agy-reviewer'])
        self.refused('SECURITY_REVIEWER_SAME_FAMILY', families=('claude',))
        self.refused('SECURITY_REVIEWER_SAME_FAMILY', families=('claude',),
                     requested='claude-reviewer')

    def test_naming_a_reviewer_the_user_did_not_choose_is_refused(self):
        self.choose(security=['claude-reviewer'])
        with self.assertRaises(LLMToolError) as caught:
            review_dispatch.dispatch_review(
                store=None, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=91, reviewer='codex-reviewer')
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_NOT_ALLOWED')

    def test_an_unclear_setting_is_refused(self):
        for text in ('', '[]', '{"schema_version": 2}', '{"schema_version": true}',
                     '{"schema_version": 1, "security": []}',
                     '{"schema_version": 1, "security": ["nobody"]}',
                     '{"schema_version": 1, "security": ["claude-reviewer", "claude-reviewer"]}',
                     '{"schema_version": 1, "other": ["claude-reviewer"]}',
                     '{"schema_version": 1, "schema_version": 1}'):
            with self.subTest(text):
                self.setting.write_text(text, encoding='utf-8')
                self.refused(reviewer_setting.SETTING_INVALID)


class ClaudeRunTests(ChoiceCase):
    """One Claude security review run, with only the process replaced."""

    def run_claude(self, reply, *, returncode=0, **envelope):
        task = fixtures._make_task_record(profile='agy')
        self.digest = task['task_binding']['contract_digest']
        output = {'type': 'result', 'subtype': 'success', 'is_error': False,
                  'session_id': SESSION, 'result': reply(self.digest),
                  'usage': {'input_tokens': 5, 'output_tokens': 7},
                  'modelUsage': {MODEL: {'outputTokens': 7}}, **envelope}
        usage = {}
        with patch.object(review_dispatch, '_review_model', return_value=MODEL), \
                patch.object(review_dispatch.developer_routes, 'role_timeout', return_value=60), \
                patch.object(review_dispatch.subprocess, 'run', return_value=SimpleNamespace(
                    returncode=returncode, stdout=json.dumps(output).encode(), stderr=b'')) as run:
            result = review_dispatch._dispatch_claude_security(
                reviewer_root='/reviewer', prompt='PROMPT', task=task, head=HEAD, version=91,
                model=MODEL, effort='high', config_dir='/account', usage_out=usage)
        self.argv, self.call = run.call_args.args[0], run.call_args.kwargs
        return result, usage

    @staticmethod
    def reply(digest, *, verdict='PASS', actor='Claude'):
        return json.dumps({
            'task_id': TASK, 'run_id': RUN, 'head': HEAD, 'verdict': verdict,
            'review': _verdict_text(digest=digest, verdict=verdict, actor=actor)})

    def test_a_verdict_is_accepted_from_a_read_only_run(self):
        for verdict in ('PASS', 'FAIL'):
            with self.subTest(verdict):
                result, usage = self.run_claude(lambda d: self.reply(d, verdict=verdict))
                self.assertEqual((result['verdict'], result['thread_id']), (verdict, SESSION))
                self.assertEqual(usage['usage']['total_tokens'], 12)
        self.assertEqual(self.argv[self.argv.index('--tools') + 1], 'Read,Glob,Grep')
        self.assertEqual(self.call['input'], b'PROMPT')
        self.assertNotIn('PROMPT', self.argv)
        self.assertEqual(self.call['env']['CLAUDE_CONFIG_DIR'], '/account')

    def test_anything_else_is_not_a_verdict(self):
        cases = {
            'another actor': dict(reply=lambda d: self.reply(d, actor='Codex')),
            'no verdict': dict(reply=lambda d: 'looks fine'),
            'failed run': dict(reply=self.reply, returncode=1),
            'error result': dict(reply=self.reply, is_error=True),
            'another model': dict(reply=self.reply,
                                  modelUsage={'claude-other': {'outputTokens': 7}}),
        }
        for label, case in cases.items():
            with self.subTest(label), self.assertRaises(LLMToolError):
                self.run_claude(**case)


class BindingTests(unittest.TestCase):
    def test_a_claude_security_verdict_binds_only_for_another_family(self):
        for profile, bound in (('agy', True), ('claude', False)):
            task = fixtures._make_task_record(profile=profile)
            with self.subTest(profile):
                read = review_result._security_verdict(
                    _verdict_text(digest=task['task_binding']['contract_digest'], actor='Claude'),
                    head=HEAD, version=91, task=task)
                self.assertEqual(read is not None and read[2] == 'REVIEW_PASS', bound)


if __name__ == '__main__':
    unittest.main()
