"""#4111: a dispute of a finding of a recorded security FAIL reaches an arbiter.

The first Reviewer of a security claim is read from its own verdict marker, so
a claim whose account mode is the role-based one is not unknown. The arbiter
is chosen by the existing rule and launched in the security review kind; its
ruling resolves the security finding. The launch is stubbed at the same
boundary the existing arbitrate tests use (the Codex process run and the D6
lifecycle). No test data here is credential-shaped (Owner #763 A).
"""

import hashlib
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import review_classify, review_dispatch, review_repair, task_submission_cli  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

import review_trust_fixture  # noqa: E402
import test_dispute_arbitrate_launch as tdal  # noqa: E402

TASK, RUN, CONTRACT, HEAD, PR = tdal.TASK, tdal.RUN, tdal.CONTRACT, tdal.HEAD, tdal.PR
FINDING = 'F1'
SECURITY_VERSION = 91
# A Task whose Developer ran a Claude model: its family is claude.
CLAUDE_DEVELOPER_MODEL = 'claude-sonnet-5-5-medium'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _security_text(*, actor='Codex', version=SECURITY_VERSION):
    return (
        f'<!-- activity: type=security_review_verdict actor={actor} target=PM status=FIX -->\n'
        f'Verdict: FAIL | Version: v{version} | HEAD: {HEAD}\n'
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={CONTRACT} head={HEAD}\n'
        f'{tdal.FINDINGS}'
    )


def _security_claim(*, actor='Codex', account_mode='ROLES'):
    """A COMPLETED security FAIL claim by the Codex Reviewer, account mode ROLES."""
    claim = tdal._formal_claim(version=SECURITY_VERSION, actor=actor,
                               account_mode=account_mode)
    claim['review_kind'] = review_classify.KIND_SECURITY
    claim['review_result'] = dict(claim['review_result'], verdict='FAIL', head=HEAD,
                                  review_text=_security_text(actor=actor))
    return claim


def _claude_developer():
    return dict(tdal._default_developer(), model=CLAUDE_DEVELOPER_MODEL)


class SecurityDisputeArbiterTests(tdal._ArbitrateLaunchCase):
    def _seed_security(self, disputes=()):
        """Seed the Task, then record the security claim through the store's own steps.

        The store never creates a Task with a security claim, so the claim is
        appended CLAIMED and then completed, as a security review run does.
        """
        rec = self._seed(developer=_claude_developer(), claims=[], disputes=[])
        completed = _security_claim()
        claimed = {key: value for key, value in completed.items()
                   if key not in ('review_result', 'usage', 'usage_unknown')}
        claimed.update(state='CLAIMED', native_session_id=None)
        rec = self.store.compare_and_update(
            TASK, expected={'record_sha256': rec['record_sha256']},
            review_dispatch_claim=[claimed])
        rec = self.store.compare_and_update(
            TASK, expected={'record_sha256': rec['record_sha256']},
            review_dispatch_claim=[completed])
        if disputes:
            rec = self.store.compare_and_update(
                TASK, expected={'record_sha256': rec['record_sha256']},
                review_disputes=list(disputes))
        return rec

    def test_open_names_a_cross_family_arbiter_and_excludes_the_first_session(self):
        # A1, A2: Claude-authored, security review by Codex (ROLES): the only
        # cross-family Reviewer is Codex, again, in a fresh session.
        self._seed_security()
        opened = task_submission_cli.dispute_open(
            self.store, TASK, pr=PR, finding_id=FINDING, evidence_ref=tdal.EVIDENCE_REF,
            current_head=lambda _r, _p: HEAD)
        self.assertEqual(opened['arbiter'], {'reviewer': 'codex-reviewer', 'family': 'codex',
                                             'fresh_session': True})
        record = self.store.get(TASK)
        [entry] = record['review_disputes']
        self.assertEqual(entry['review_version'], SECURITY_VERSION)
        [claim] = record['review_dispatch_claim']
        chosen = task_submission_cli._dispute_arbiter(record, claim)
        self.assertNotEqual(chosen['family'], 'claude')
        self.assertEqual(chosen['excluded_session'], claim['native_session_id'])

    def test_arbitrate_launches_in_the_security_kind_and_the_ruling_resolves_the_finding(self):
        # A3, A4.
        entry = dict(tdal.tdrcr._dispute_entry(), evidence_ref=tdal.EVIDENCE_REF,
                     review_version=SECURITY_VERSION)
        self._seed_security(disputes=[entry])
        ruling_text = tdal._ruling_text(actor='Codex', marker_status='WITHDRAWN',
                                        header_outcome='WITHDRAWN', version=SECURITY_VERSION)
        raw_jsonl = tdal._codex_jsonl({'task_id': TASK, 'run_id': RUN, 'head': HEAD,
                                       'outcome': 'WITHDRAWN', 'ruling': ruling_text})
        posted = []
        posted_comment_id = 2002

        def comment_get(path):
            if path == f'issues/comments/{tdal.DISPUTE_COMMENT_ID}':
                return tdal._dispute_comment(body='Dispute body for F1')
            if path == f'issues/comments/{posted_comment_id}':
                return {'id': posted_comment_id, 'body': posted[0]['body'],
                        'issue_url': f'https://api.github.com/repos/{tdal.REPOSITORY}/issues/{PR}',
                        'created_at': '2026-11-23T00:05:00Z',
                        'updated_at': '2026-11-23T00:05:00Z'}
            raise AssertionError(f'unexpected github_get: {path}')

        def fake_poster(_root, pr_num, body):
            comment = {'id': posted_comment_id, 'user': {'login': tdal.REVIEW_LOGIN},
                       'body': body, 'pr': pr_num}
            posted.append(comment)
            return comment

        preflight = patch.object(review_dispatch, '_preflight', wraps=review_dispatch._preflight)
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=raw_jsonl,
                                                       stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'), \
             preflight as spy:
            result = task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=FINDING,
                current_head=lambda _r, _p: HEAD, github_get=comment_get,
                create_d6=self.fake_create_d6, bind_session=self.fake_bind,
                comment_lister=lambda _pr: [dict(c) for c in posted],
                comment_poster=fake_poster, login_resolver=lambda: tdal.REVIEW_LOGIN)

        # The launch checked the disputed version in the security kind only.
        launch_kinds = [call.kwargs.get('kind') for call in spy.call_args_list
                        if len(call.args) > 4 and call.args[4] == SECURITY_VERSION]
        self.assertGreaterEqual(len(launch_kinds), 1)
        self.assertEqual(set(launch_kinds), {review_classify.KIND_SECURITY})
        self.assertEqual(len(self.created_d6), 1)
        self.assertEqual(self.created_d6[0]['reviewer_key'], 'codex-reviewer')

        self.assertEqual((result['state'], result['outcome'], result['reviewer']),
                         ('RULED', 'WITHDRAWN', 'codex-reviewer'))
        stored = self.store.get(TASK)
        [arbiter_claim] = [c for c in stored['review_dispatch_claim']
                           if c.get('purpose') == 'dispute_ruling']
        self.assertTrue(review_classify.version_fits_kind(
            arbiter_claim['version'], review_classify.KIND_SECURITY))
        self.assertGreater(arbiter_claim['version'], SECURITY_VERSION)
        self.assertNotEqual(arbiter_claim['native_session_id'],
                            stored['review_dispatch_claim'][0]['native_session_id'])
        self.assertEqual(arbiter_claim['dispute']['dispute_text_sha256'],
                         hashlib.sha256(b'Dispute body for F1').hexdigest())
        [ruled] = stored['review_disputes']
        self.assertEqual(ruled['state'], 'RULED')
        self.assertEqual(ruled['ruling']['review_version'], SECURITY_VERSION)
        self.assertEqual(review_repair.withdrawn_findings(stored, PR, HEAD, SECURITY_VERSION),
                         frozenset({FINDING}))


class SecurityFirstReviewerTests(unittest.TestCase):
    def test_role_based_security_claim_is_read_from_its_marker(self):
        self.assertEqual(review_repair.claim_reviewer(_security_claim()), 'codex-reviewer')

    def test_marker_without_a_known_actor_and_unknown_account_mode_refuses(self):
        # A6: no known actor in the marker, and an account mode of no known Reviewer.
        claim = {'account_mode': 'BUILTIN_DEFAULT',
                 'review_result': {'review_text': _security_text(actor='Someone')}}
        first = review_repair.claim_reviewer(claim)
        self.assertIsNone(first)
        with self.assertRaises(LLMToolError) as caught:
            review_repair.choose_arbiter(
                developer_family=review_repair.developer_family(
                    {'provider_profile': 'agy', 'model': CLAUDE_DEVELOPER_MODEL}),
                first_reviewer=first, first_review_session='first-review-session')
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
