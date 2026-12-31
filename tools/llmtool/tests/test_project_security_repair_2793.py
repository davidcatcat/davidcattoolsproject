"""#2793: the one repair after a security FAIL in a user's own project.

The stand-ins are those of test_project_review_repair_2793: a throwaway
project with real protected Git, and stand-ins for GitHub, the push, the
Developer and the Reviewer. The step decision, the recording of the result,
the repair, the publish and the merge are the real ones. Both values of the
formal review setting go the whole way.
"""

import contextlib
import copy
import io
from argparse import Namespace
from types import SimpleNamespace
from unittest import mock

from llmtool import (formal_review_setting, review_repair, task_advance, task_completion,
                     task_submission_cli, trust)

import test_project_publish_advance_2793 as base
import test_project_review_repair_2793 as formal

CHAIN = task_advance.PROJECT_REPAIR_CHAIN_UNSUPPORTED
REQUIRED = formal_review_setting.SECURITY_REVIEW_REQUIRED
FINDING = 'Finding: F1 [High] README correct the result'


class ProjectSecurityRepairTests(formal.ProjectRepairTests):
    # The formal chain has its own module; only its fixture is used here.
    test_one_repair_pass_and_merge_on_same_pull = None
    test_second_fail_and_extra_members_stop = None

    def setUp(self):
        super().setUp()
        # The project's registered settings are readable and name no security file.
        self.enterContext(mock.patch.object(trust, 'load_trust', return_value=SimpleNamespace(
            project_id=base.KEY, canonical_root=str(self.fx.repo),
            repository={'slug': base.SLUG}, security_files=())))
        self.setting = self.enterContext(mock.patch.object(formal_review_setting, 'required'))
        # The security reader forwards the store itself, by position.
        families = task_completion._head_writer_families.side_effect.func
        self.enterContext(mock.patch.object(
            task_completion, '_head_writer_families',
            side_effect=lambda task, store=None: families(task, self.db)))
        self.root.update(schema_version=2, pm_session_id='session', review_dispatch_claim=[])
        self.root['completion']['evidence'].update(root=self.fx.root, branch='task')
        self.comments.clear()
        self.security('FAIL')

    def security(self, word, **changes):
        """The next security review, stored as completed at the published commit."""
        head = self.remote['task']
        claims = self.root['review_dispatch_claim']
        version = 91 + sum(claim['review_kind'] == 'security' for claim in claims)
        text = '\n'.join([
            '<!-- activity: type=security_review_verdict actor=Codex target=PM '
            f'status={"PASS" if word == "PASS" else "FIX"} -->',
            f'Verdict: {word} | Version: v{version} | HEAD: {head}',
            *(['SECURITY ACCEPT'] if word == 'PASS' else []),
            f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={base.TASK_ID} run={base.RUN_ID} '
            f'contract={"d" * 64} head={head}',
            *([] if word == 'PASS' else [FINDING])])
        claims.append(dict(dict(
            executor_task=base.EXECUTOR, pr=17, head_sha=head, state='COMPLETED',
            version=version, review_kind='security', updated_at='2026-12-23T00:00:00Z',
            review_result=dict(task_id=base.TASK_ID, run_id=base.RUN_ID,
                               contract_digest='d' * 64, head=head, verdict=word,
                               review_text=text)), **changes))

    def plan(self):
        """The planned step and codes; a plan starts and writes nothing."""
        before = copy.deepcopy(self.records)
        started = self.delegate.call_count, self.push.call_count, self.dispatch.call_count
        planned = task_advance.plan_advance(task_id=base.TASK_ID, store=self.db)
        self.assertEqual(self.records, before)
        self.assertEqual((self.delegate.call_count, self.push.call_count,
                          self.dispatch.call_count), started)
        return planned['step'], planned['codes']

    def assert_refused(self, code):
        self.assertEqual(self.plan(), ('REFUSED', [code]))
        result = self.step()
        self.assertEqual((result['step'], result['codes']), ('REFUSED', [code]), result)
        self.assertNotIn('merge_attempt', self.root)
        return result

    def assert_repair_started(self):
        """One Developer run, bound to the review that failed, with its findings."""
        self.delegate.assert_called_once()
        packet = self.delegate.call_args.args[0].repair_packet
        self.assertEqual((packet['version'], packet['pr'], packet['failed_head']),
                         (91, 17, self.fx.start))
        self.assertIn(FINDING, packet['reviewer_text_excerpt_untrusted_data'])
        event, = self.root['completion_events']
        self.assertEqual((event['review_kind'], event['source_sha']),
                         ('security', self.fx.start))
        claim, = self.root['review_repair_claims']
        self.assertEqual((claim['version'], claim['state']), (91, 'DISPATCHED'))

    def repair_and_publish(self):
        self.assertEqual(self.plan(), ('REPAIR_REVIEW', []))
        result = self.step()
        self.assertEqual(result['step'], 'REPAIR_REVIEW', result)
        self.assert_repair_started()
        self.assertEqual(self.plan(), ('PUBLISH', []))
        published = self.step()
        self.assertEqual((published['step'], published.get('pr')), ('PUBLISH', 17), published)
        self.push.assert_called_once()
        self.assertNotEqual(self.remote['task'], self.fx.start)

    def whole_way(self, required):
        self.setting.return_value = required
        self.repair_and_publish()
        head = self.remote['task']
        # The start of the next review admits the repaired commit.
        self.assertTrue(task_submission_cli.result_head_admitted(
            self.root, self.db, self.root['completion']['evidence'],
            executor_task=base.EXECUTOR, root=self.fx.root, recorded_head=self.fx.start,
            head=head))
        message = self.assert_refused(REQUIRED)['message']
        self.assertIn(f'--executor-task {base.EXECUTOR} --pr 17 --version 92.', message)
        self.security('PASS')
        if required:
            self.assertEqual(self.step()['step'], 'DISPATCH_REVIEW')
            self.assertEqual(self.dispatch.call_args.kwargs['version'], 1)
            self.verdict('PASS')
        self.assertEqual(self.plan(), ('PROJECT_MERGED', []))
        merged = self.step()
        self.assertEqual(merged['step'], 'PROJECT_MERGED', merged)
        self.assertEqual(self.calls[-1][-1], 'sha=' + head)
        self.assertTrue(all(call[3] == 'GET' for call in self.calls[:-1]))
        self.delegate.assert_called_once()

    def test_whole_way_with_the_formal_review_required(self):
        self.whole_way(True)

    def test_whole_way_with_the_formal_review_not_required(self):
        self.whole_way(False)

    def test_a_second_fail_is_refused(self):
        self.setting.return_value = False
        self.repair_and_publish()
        self.security('FAIL')
        for required in (False, True):
            with self.subTest(required=required):
                self.setting.return_value = required
                self.assert_refused(CHAIN)
        # A formal FAIL after the repair of a security FAIL is a second one too.
        self.root['review_dispatch_claim'].pop()
        self.security('PASS')
        self.verdict('FAIL')
        self.assert_refused(CHAIN)
        self.delegate.assert_called_once()

    def test_a_repair_that_does_not_fit_its_review_is_refused(self):
        self.setting.return_value = False
        self.repair_and_publish()
        self.security('PASS')
        review = self.root['review_dispatch_claim'][0]
        claim = self.root['review_repair_claims'][0]
        for item, changes in (
                (claim, dict(version=92)), (claim, dict(version=1)), (claim, dict(pr=18)),
                (claim, dict(head_sha='9' * 40)), (claim, dict(comment_id=5)),
                (claim, dict(executor_task='other-worktree')),
                (review, dict(review_kind='formal')), (review, dict(state='UNKNOWN')),
                (review, dict(executor_task='other-worktree')),
                (review, dict(review_result=dict(review['review_result'], verdict='PASS')))):
            for required in (False, True):
                with self.subTest(changes=changes, required=required), \
                        mock.patch.dict(item, changes):
                    self.setting.return_value = required
                    result = self.step()
                    self.assertEqual(result['step'], 'REFUSED', result)
                    self.assertIn(result['codes'], ([CHAIN], ['PROJECT_REVIEW_INVALID']))
                    self.assertNotIn('merge_attempt', self.root)
        self.delegate.assert_called_once()

    def test_only_a_completed_bound_fail_starts_a_repair(self):
        claims = self.root['review_dispatch_claim']
        stored = claims[0]['review_result']
        for changes in (
                dict(state='DISPATCHED'),
                dict(review_result=dict(stored, verdict='BLOCKED')),
                dict(review_result=dict(stored, verdict='BLOCKED', review_text='')),
                dict(review_result=dict(stored, contract_digest='c' * 64)),
                dict(executor_task='other-worktree')):
            for required in (False, True):
                with self.subTest(changes=changes, required=required), \
                        mock.patch.dict(claims[0], changes):
                    self.setting.return_value = required
                    self.assert_refused(REQUIRED)
        # A newer review of the same commit that still runs replaces the FAIL.
        self.security('FAIL', state='DISPATCHED')
        self.assert_refused(REQUIRED)
        claims.pop()
        self.root['review_disputes'] = [dict(pr=17, head_sha=self.fx.start, state='OPEN')]
        self.assert_refused('REPAIR_DISPUTE_OPEN')
        self.delegate.assert_not_called()

    def test_the_repair_command_does_the_same_repair(self):
        for required in (False, True):
            with self.subTest(required=required):
                self.setting.return_value = required
                self.delegate.reset_mock()
                self.root.update(review_repair_claims=[], completion_events=[])
                with contextlib.redirect_stdout(io.StringIO()), \
                        mock.patch('llmtool.pm_caller.check_caller'):
                    task_submission_cli.run_task_repair(Namespace(
                        task_id=base.TASK_ID, executor_task=base.EXECUTOR, pr=17),
                        store=self.db)
                self.assert_repair_started()
                with self.assertRaises(task_advance.LLMToolError) as refused:
                    review_repair.repair_review(
                        store=self.db, task_id=base.TASK_ID, executor_task=base.EXECUTOR,
                        pr_number=17)
                self.assertEqual(refused.exception.review_repair_code, CHAIN)
                (self.fx.worktree / 'README').write_text('a\n', encoding='utf-8')
