"""#4152: the same finding id in a later verdict of one PR is another finding.

Reviewers number findings in each verdict from F1, so a ruling settles only
the finding of the verdict it was made on. A later verdict's F1 can be
disputed and deferred, and arbitrate and withdraw act on the newest verdict's
dispute. Every store write goes through the real task_store dispute
validators (test_review_disputes.DisputeStore). No test data here is
credential-shaped (Owner #763 A).
"""

import unittest
from pathlib import Path

from llmtool import review_repair, task_store, task_submission_cli
from llmtool.errors import LLMToolError

import test_review_disputes as trd
from test_review_disputes import HEAD, NEW_HEAD, PR, TASK, _Case, _entry, _review_claim

# The later verdict numbers its findings afresh: its F1 is Low, its F2 High.
LATER_FINDINGS = ('Finding: F1 [Low] b.py:1 another issue\n'
                  'Finding: F2 [High] b.py:2 another guard\n')


def setUpModule():
    trd.setUpModule()


def tearDownModule():
    trd.tearDownModule()


class SameIdLaterVerdictTests(_Case):
    def use(self, record):
        # The store sits one level inside the test's temporary directory, so
        # the verdict-post receipts (kept beside the store root) stay in it too.
        root = Path(self.temp.name) / 'tasks'
        root.mkdir(exist_ok=True)
        self.store = trd.DisputeStore(root, record)
        self.base_claims = list(record.get('review_dispatch_claim') or [])
        return self.store

    def ruled_then_later_fail(self, head, version=3):
        """v1 F1 RULED on HEAD (arbiter claim v2), then a later FAIL v3 on head naming F1."""
        later = _review_claim(head=head, version=version, session='review-session-3',
                              findings=LATER_FINDINGS)
        self.use_arbitrate_ruled([_review_claim(), later], outcome='UPHELD')
        self.ruled = self.disputes()[0]
        self.live(head={'sha': head})

    def test_a_later_verdicts_finding_can_be_disputed_and_deferred(self):
        for head in (NEW_HEAD, HEAD):   # a pushed repair, or a re-review of the same head
            with self.subTest(head=head):
                self.ruled_then_later_fail(head)
                # Severity is the later verdict's: its F2 is High, so not deferrable.
                self.refused('DEFER_BLOCKING_REFUSED', self.defer, 'F2', head=head)
                self.assertEqual(self.defer('F1', head=head)['severity'], 'Low')
                self.ruled_then_later_fail(head)
                result = self.open(head=head)
                self.assertEqual((result['state'], result['severity']), ('OPEN', 'Low'))
                [ruled, opened] = self.disputes()
                self.assertEqual(ruled, self.ruled)
                self.assertEqual((opened['head_sha'], opened['review_version']), (head, 3))
                # The later verdict's dispute is itself refused a second time.
                self.refused('DISPUTE_ALREADY_OPEN', self.open, head=head)

    def test_withdraw_acts_on_the_open_dispute_not_the_old_ruling(self):
        self.ruled_then_later_fail(HEAD)
        self.open()
        result = self.withdraw()
        self.assertEqual((result['state'], result['replay']), ('WITHDRAWN', False))
        [ruled, withdrawn] = self.disputes()
        self.assertEqual(ruled, self.ruled)
        self.assertEqual((withdrawn['state'], withdrawn['review_version']), ('WITHDRAWN', 3))
        # The replay reads the newest verdict's entry, not the older ruling.
        self.assertTrue(self.withdraw()['replay'])

    def withdraw(self):
        return task_submission_cli.dispute_withdraw(self.store, TASK, pr=PR,
                                                    finding_id='F1', head=HEAD)

    def test_arbitrate_rules_the_open_dispute_and_stores_the_ruling_on_it_alone(self):
        self.ruled_then_later_fail(NEW_HEAD)
        self.open(head=NEW_HEAD)
        # The arbiter run of the new dispute has COMPLETED (arbiter claim v4 of
        # a fresh Reviewer D6 at NEW_HEAD); arbitrate posts and rules it.
        record = self.store.get(TASK)
        ruled, opened = record['review_disputes']
        text = trd._ruling_body('F1', 'WITHDRAWN', head=NEW_HEAD, version=3)
        ac = trd._arbiter_claim('F1', 'WITHDRAWN', head=NEW_HEAD, version=4, text=text,
                                reviewer_task='arbiter-d6-2', session='arbiter-session-2',
                                verdict='RULING',
                                source={'kind': 'CODEX_JSONL', 'output_sha256': 'c' * 64})
        ac['review_result']['outcome'] = 'WITHDRAWN'
        ac.update(purpose='dispute_ruling', reviewer='codex-reviewer', rules_sha256='9' * 64,
                  dispute={'pr': PR, 'finding_id': 'F1', 'head_sha': NEW_HEAD,
                           'review_version': 3, 'dispute_text_sha256': '0' * 64})
        opened = dict(opened, arbiter_claim={'reviewer_task': 'arbiter-d6-2', 'version': 4})
        self.use(trd._task(claims=record['review_dispatch_claim'] + [ac],
                           disputes=[ruled, opened]))
        self.d6['arbiter-d6-2'] = trd._registration(task='arbiter-d6-2',
                                                    session='arbiter-session-2', head=NEW_HEAD)
        result = self.arbitrate_new()
        self.assertEqual((result['state'], result['head_sha'], result['outcome'],
                          result['reviewer_task']),
                         ('RULED', NEW_HEAD, 'WITHDRAWN', 'arbiter-d6-2'))
        self.assertEqual(len(self.posted), 1)
        [old, newly] = self.disputes()
        self.assertEqual(old, self.ruled)
        self.assertEqual((newly['state'], newly['ruling']['review_version'],
                          newly['ruling']['head_sha']), ('RULED', 3, NEW_HEAD))
        # The new ruling withdraws F1 from v3 only; v1 keeps its UPHELD ruling.
        record = self.store.get(TASK)
        self.assertEqual(review_repair.withdrawn_findings(record, PR, NEW_HEAD, 3), {'F1'})
        self.assertEqual(review_repair.withdrawn_findings(record, PR, HEAD, 1), frozenset())
        # Arbitrate again replays the newest ruling; open again is refused as ruled.
        self.assertEqual(self.arbitrate_new(), result)
        self.assertEqual(len(self.posted), 1)
        self.refused('DISPUTE_ALREADY_RULED', self.open, head=NEW_HEAD)

    def arbitrate_new(self):
        def poster(_root, pr_num, body):
            comment = {'id': trd.RULING_ID, 'user': {'login': trd.REVIEW_LOGIN}, 'body': body,
                       'created_at': trd._now(), 'updated_at': trd._now(),
                       'issue_url': f'https://api.github.com/repos/{trd.REPOSITORY}/issues/{pr_num}'}
            self.posted.append(comment)
            self.github[f'issues/comments/{trd.RULING_ID}'] = dict(comment)
            return comment

        return task_submission_cli.dispute_arbitrate(
            self.store, TASK, pr=PR, finding_id='F1', current_head=trd._head(NEW_HEAD),
            github_get=self._github_get, comment_poster=poster,
            comment_lister=lambda _pr: [dict(item) for item in self.posted],
            login_resolver=lambda: trd.REVIEW_LOGIN)


class PerVerdictStoreTests(unittest.TestCase):
    def check(self, disputes):
        task_store._validate_review_disputes({'review_disputes': disputes})

    def refused(self, disputes):
        with self.assertRaises(LLMToolError) as caught:
            self.check(disputes)
        self.assertEqual(caught.exception.task_store_error_code, 'REVIEW_DISPUTE_INVALID')

    def test_entries_are_unique_per_verdict_and_one_open_per_head(self):
        ruled = _entry(state='RULED', ruling='UPHELD')
        later = dict(_entry(), review_version=3)
        # A ruled v1 F1 and an open v3 F1, on the same head or a later one.
        self.check([ruled, later])
        self.check([ruled, dict(later, head_sha=NEW_HEAD)])
        # Within one verdict, as before: a ruled finding is never open or ruled again.
        self.refused([ruled, _entry()])
        self.refused([ruled, dict(ruled)])
        # ... whatever head the later entry of that verdict's finding names.
        self.refused([ruled, dict(_entry(), head_sha=NEW_HEAD)])
        self.refused([ruled, dict(ruled, head_sha=NEW_HEAD)])
        # Two OPEN disputes of one id on one head are refused, whatever the verdict.
        self.refused([_entry(), later])


if __name__ == '__main__':
    unittest.main()
