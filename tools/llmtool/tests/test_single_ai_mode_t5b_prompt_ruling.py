"""#3830 T5b: formal prompt templates and the final arbitration write."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_dispute_arbitrate_rule as arbitration  # noqa: E402
import test_task_review_prompt as prompts  # noqa: E402
from llmtool import (  # noqa: E402
    dispute_arbiter, same_family_verdict, single_ai_mode, task_completion,
    task_submission_cli,
)
from llmtool.errors import LLMToolError  # noqa: E402


LABEL = 'LLMTOOL-SAME-FAMILY-REVIEW v1 author=codex reviewer=codex'
SHARED = frozenset({'gemini', 'codex'})


class PromptTests(unittest.TestCase):
    def render(self, enabled, families, version=1):
        with patch.object(single_ai_mode, 'enabled', return_value=enabled), \
                patch.object(task_completion, '_head_writer_families', return_value=families):
            return prompts.TaskReviewPromptTests().codex_prompt(version=version)

    def test_only_shared_formal_templates_gain_the_label(self):
        baseline = self.render(False, SHARED)
        self.assertNotIn(LABEL, baseline)
        self.assertEqual(self.render(True, frozenset({'gemini'})), baseline)
        security = self.render(False, SHARED, version=91)
        self.assertNotIn(LABEL, security)
        self.assertEqual(self.render(True, SHARED, version=91), security)

        labelled = self.render(True, SHARED)
        self.assertEqual(labelled.replace(LABEL + '\n', ''), baseline)
        lines = labelled.splitlines()
        start = lines.index('For PASS, use these exact lines:') + 1
        other = lines.index(
            'For every non-PASS verdict (FIX, FAIL or BLOCKED), use these exact lines:') + 1
        self.assertEqual([i for i, line in enumerate(lines) if line == LABEL],
                         [start + 4, other + 3])


class RulingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        arbitration.setUpModule()
        cls.addClassCleanup(arbitration.tearDownModule)

    def setUp(self):
        self.case = arbitration.DisputeArbitrateRuleTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def rule(self, families):
        with patch.object(single_ai_mode, 'enabled', return_value=True), \
                patch.object(task_completion, '_head_writer_families', return_value=families):
            return task_submission_cli.dispute_arbitrate(
                self.case.store, arbitration.TASK, pr=arbitration.PR,
                finding_id=arbitration.FINDING, current_head=lambda *_: arbitration.HEAD,
                github_get=self.case.fake_github_get, comment_lister=self.case.fake_lister,
                comment_poster=self.case.fake_poster, login_resolver=lambda: arbitration.REVIEW_LOGIN)

    def test_missing_label_refuses_before_post_or_record(self):
        self.case._seed_completed_codex()
        before = self.case._record_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self.rule(SHARED)
        self.assertEqual(caught.exception.dispute_code,
                         dispute_arbiter.DISPUTE_RULING_SAME_FAMILY_LABEL_MISSING)
        self.assertEqual(self.case.poster_calls, 0)
        self.assertEqual(self.case._record_bytes(), before)

    def test_shared_ruling_reports_both_families_on_write_and_replay(self):
        text = arbitration._ruling_text().splitlines()
        text.insert(3, LABEL)
        with patch.object(arbitration, '_ruling_text', return_value='\n'.join(text)):
            self.case._seed_completed_codex()
        result = self.rule(SHARED)
        self.assertEqual(result['state'], 'RULED')
        self.assertEqual(result[same_family_verdict.FIELD],
                         {'author': 'codex', 'reviewer': 'codex'})
        self.assertEqual(self.rule(SHARED), result)
        self.assertEqual(self.case.poster_calls, 1)

    def test_cross_family_ruling_keeps_original_result(self):
        self.case._seed_completed_codex()
        self.assertEqual(self.rule(frozenset({'gemini'})), {
            'task_id': arbitration.TASK, 'state': 'RULED', 'pr': arbitration.PR,
            'finding_id': arbitration.FINDING, 'head_sha': arbitration.HEAD,
            'outcome': 'WITHDRAWN', 'reviewer': 'codex-reviewer',
            'reviewer_task': arbitration.ARBITER_TASK,
            'reviewer_session': arbitration.CODEX_THREAD,
            'version': arbitration.ARBITER_VERSION, 'formal_pass_required': True,
        })
