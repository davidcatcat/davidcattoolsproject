"""#3830 T6. Exercise selection, durable review claims and arbitration offline."""
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch as dispatch, single_ai_mode
from llmtool.errors import LLMToolError
import test_agy_review_verdict_parse_3240 as agy
import test_dispute_arbitrate_launch as launch
from test_dispute_arbitrate_launch import setUpModule, tearDownModule  # noqa: F401
from test_claude_reviewer_synchronous_4203 import foreground
from test_single_ai_mode_t2_verdicts import _label, _task, _fail

CODEX = 'codex-reviewer'
CLAUDE = 'claude-reviewer'
MISSING = 'REVIEW_SAME_FAMILY_LABEL_MISSING'


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.task = _task('codex')
        self.allowed = {CODEX}
        self.held = set()
        self.chosen = None
        self.mode = True
        for p in (
                patch.object(single_ai_mode, 'enabled', side_effect=lambda: self.mode),
                patch.object(dispatch.reviewer_setting, 'reviewers',
                             side_effect=lambda kind: self.chosen),
                patch.object(dispatch.repair_policy, 'formal_reviewer_order', return_value=None),
                patch.object(dispatch.repair_policy, 'formal_reviewer_by_author_route',
                             return_value={}),
                patch.object(dispatch, '_policy', side_effect=lambda task, key:
                             SimpleNamespace(allowed=key in self.allowed)),
                patch.object(dispatch.worker_availability, 'fresh_quota_fail',
                             side_effect=lambda store, key: key in self.held)):
            p.start()
            self.addCleanup(p.stop)

    def pick(self, key=None, kind='formal'):
        return dispatch._select_reviewer(self.task, key, store=object(), kind=kind)

    def refused(self, code, key=None, kind='formal'):
        with self.assertRaises(LLMToolError) as caught:
            self.pick(key, kind)
        self.assertEqual(caught.exception.review_dispatch_code, code)

    def test_implicit_setting_and_named_selection(self):
        for chosen, named in ((None, None), ((CODEX, CLAUDE), None), (None, CODEX)):
            with self.subTest(chosen=chosen, named=named):
                self.chosen = chosen
                self.allowed = {CODEX}
                self.held.clear()
                self.assertEqual(self.pick(named), CODEX)
                self.allowed.add(CLAUDE)
                if named:
                    self.refused('REVIEWER_SAME_FAMILY', named)
                else:
                    self.assertEqual(self.pick(), CLAUDE)
                self.held.add(CLAUDE)
                self.refused('REVIEWER_SAME_FAMILY' if named else
                             dispatch.worker_availability.REFUSAL_CODE, named)

    def test_mode_off_and_security_refusals(self):
        for self.mode in (True, False):
            self.refused('SECURITY_REVIEWER_SAME_FAMILY', CODEX, 'security')
        self.refused('REVIEWER_NOT_ALLOWED')
        self.refused('REVIEWER_SAME_FAMILY', CODEX)
        self.chosen = (CODEX,)
        self.refused('REVIEWER_SAME_FAMILY')
        self.chosen = None
        self.allowed.add(CLAUDE)
        self.assertEqual(self.pick(), CLAUDE)


class DispatchTests(launch._ArbitrateLaunchCase):
    def _resolve_role(self, reviewer_key):
        role = super()._resolve_role(reviewer_key)
        if reviewer_key == 'agy-reviewer':
            role['provider'] = 'agy'
        return role

    def setUp(self):
        super().setUp()
        self.families = frozenset({'codex'})
        self.allowed = {CODEX}
        self.mode = True
        for p in (
                patch.object(single_ai_mode, 'enabled', side_effect=lambda: self.mode),
                patch.object(dispatch.task_completion, '_head_writer_families',
                             side_effect=lambda *args: self.families),
                patch.object(dispatch.reviewer_setting, 'reviewers', return_value=None),
                patch.object(dispatch, '_policy', side_effect=lambda task, key:
                             SimpleNamespace(allowed=key in self.allowed)),
                patch.object(dispatch.worker_availability, 'fresh_quota_fail', return_value=False),
                patch.object(dispatch, '_security_diff_section', return_value='diff'),
                patch('llmtool.codex_direct_developer.validate_profile'),
                patch('llmtool.task_submission_cli._screen_text', side_effect=lambda text, n: text)):
            p.start()
            self.addCleanup(p.stop)

    def review(self, body, word, key=CODEX, **options):
        def runner(**kwargs):
            return dict(thread_id=launch.THREAD_ID, review_text=body, verdict=word)

        return dispatch.dispatch_review(
            store=self.store, task_id=launch.TASK, executor_task=launch.EXECUTOR,
            pr_number=launch.PR, reviewer=key, create_d6=self.fake_create_d6,
            bind_session=self.fake_bind, prompt_renderer=lambda *args: 'Review',
            github_get=lambda path: ([{'filename': 'README.md'}] if '/files?' in path
                                     else self.fake_github_get(path)),
            codex_runner=runner, claude_runner=runner, agy_runner=runner, **options)

    def latest(self):
        return self.store.get(launch.TASK)['review_dispatch_claim'][-1]

    def test_labelled_pass_stored_and_reposted_verbatim(self):
        self._seed(claims=[], disputes=[])
        body = launch._verdict_text(actor='Codex', status='PASS', findings='').replace(
            launch.BINDING, 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n' + launch.BINDING)
        body += _label('codex', 'codex')
        result = self.review(body, 'PASS', post_clock=lambda: 1)
        self.assertEqual(result['review_text'], body)
        self.assertEqual(self.latest()['review_result']['review_text'], body)
        posted = []

        def post(root, pr, text):
            posted.append(text)
            return dict(id=2002, user=dict(login=launch.REVIEW_LOGIN), body=text)

        replay = self.review(body, 'PASS', post_clock=lambda: 2 + dispatch._VERDICT_POST_STALE_SECONDS,
                             comment_lister=lambda pr: [], comment_poster=post)
        self.assertEqual(replay['verdict_post']['state'], 'POSTED')
        self.assertEqual(posted, [body])

    def test_mode_off_skips_label_validation_even_for_a_writer(self):
        self.mode = False
        body = launch._verdict_text(actor='Codex')
        with patch('llmtool.same_family_verdict.accepted_label',
                   side_effect=AssertionError('Unexpected label check with mode off')):
            dispatch._require_formal_label(self.families, CODEX, body, 'FAIL')

    def test_supplied_runners_cannot_store_unlabelled_pass_or_fail(self):
        for key, actor, family in ((CODEX, 'Codex', 'codex'), (CLAUDE, 'Claude', 'claude'),
                                   ('agy-reviewer', 'AGY', 'claude')):
            self.allowed = {key}
            self.families = frozenset({family})
            for word in ('PASS', 'FAIL'):
                with self.subTest(key=key, word=word):
                    self._seed(claims=[], disputes=[])
                    body = launch._verdict_text(actor=actor, status=word)
                    if word == 'PASS':
                        body = body.replace(launch.FINDINGS, '').replace(
                            launch.BINDING, 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n' + launch.BINDING)
                    with self.assertRaises(LLMToolError) as caught:
                        self.review(body, word, key)
                    self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
                    self.assertIn(word, str(caught.exception))
                    self.assertIn(word, caught.exception.review_refusal['label'])
                    self.assertEqual(self.latest()['failure_reason'], MISSING)
                    self.assertNotIn('review_result', self.latest())

    def test_agy_parser_reports_the_missing_label_before_classification(self):
        from test_single_ai_mode_t2_verdicts import HEAD, RUN, TASK
        self.families = frozenset({'claude'})
        for label in (None, _label('claude', 'claude')):
            text = _fail('AGY', label, marker_status='FIX')
            raw = agy._cli(json.dumps(dict(task_id=TASK, run_id=RUN, head=HEAD,
                                           verdict='FAIL', review=text)))
            if label:
                parsed = dispatch._parse_agy_review(raw, task=_task('claude'), head=HEAD)
                self.assertEqual(parsed['review_text'], text)
            else:
                with self.assertRaises(LLMToolError) as caught:
                    dispatch._parse_agy_review(raw, task=_task('claude'), head=HEAD)
                self.assertEqual(caught.exception.review_failure_reason, MISSING)
                self.assertIn('FAIL', str(caught.exception))

    def arbitrate(self, key=CODEX, kind='formal', runner=None):
        text = 'Dispute explanation.'
        return dispatch.dispatch_arbiter(
            store=self.store, task_id=launch.TASK, executor_task=launch.EXECUTOR,
            pr_number=launch.PR, finding_id=launch.FINDING, review_kind=kind,
            review_version=91 if kind == 'security' else 1, disputed_head=launch.HEAD,
            reviewer_key=key, finding_section=launch.FINDINGS, dispute_text=text,
            dispute_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
            create_d6=self.fake_create_d6, bind_session=self.fake_bind, codex_runner=runner)

    def test_codex_arbiter_gets_label_contract_and_refuses_unlabelled_output(self):
        self._seed()
        prompts = []

        def run(prompt, parser, **kw):
            prompts.append(prompt)
            raw = launch._codex_jsonl(dict(task_id=launch.TASK, run_id=launch.RUN,
                                           head=launch.HEAD, outcome='UPHELD',
                                           ruling=launch._ruling_text()))
            return parser(raw, task_id=launch.TASK, run_id=launch.RUN,
                          contract_digest=launch.CONTRACT, head=launch.HEAD)

        with self.assertRaises(LLMToolError) as caught:
            self.arbitrate(runner=run)
        self.assertIn(launch.BINDING + '\n' + _label('codex', 'codex'), prompts[0])
        self.assertEqual(caught.exception.review_failure_reason, MISSING)
        self.assertEqual(self.latest()['failure_reason'], MISSING)
        self.assertNotIn('review_result', self.latest())

    def test_claude_ruling_records_the_label_reason(self):
        self._seed()
        self.allowed = {CLAUDE}
        self.families = frozenset({'claude'})
        payload = dict(task_id=launch.TASK, run_id=launch.RUN, head=launch.HEAD,
                       outcome='UPHELD', ruling=launch._ruling_text(actor='Claude'))
        with foreground(self, self.rev_root, self._resolve_role(CLAUDE),
                        launch.CLAUDE_SESSION, payload), self.assertRaises(LLMToolError):
            self.arbitrate(CLAUDE)
        self.assertEqual(self.latest()['failure_reason'], MISSING)

    def test_security_cross_family_available_and_mode_off_refuse_before_launch(self):
        self._seed()
        for self.mode, kind, self.allowed in (
                (True, 'security', {CODEX}), (False, 'security', {CODEX}),
                (True, 'formal', {CODEX, CLAUDE}), (False, 'formal', {CODEX})):
            with self.subTest(mode=self.mode, kind=kind), self.assertRaises(LLMToolError) as caught:
                self.arbitrate(kind=kind)
            self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')
        self.assertEqual(self.created_d6, [])
