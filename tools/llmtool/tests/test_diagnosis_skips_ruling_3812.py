"""#3812: the diagnosis readers never pick a dispute ruling claim.

``review_result.diagnosis_review_body`` and ``diagnosis_findings`` choose the
review text at a PR head that AI Debug, repair explain and start-failure
diagnosis read. A ruling claim answers one finding of a formal FAIL and holds
no blocking findings, so it is never a candidate: the readers choose among
formal verdict claims, with the bound security claim fallback (#3783) when no
formal claim binds the head. An explicit version still selects that version.

The shape of Task 71488b36 (PR 3722): a formal v2 FAIL with two findings, then
a v3 ruling claim at the same head that withdrew one of them. When the rulings
withdraw every blocking finding of the FAIL, ``diagnosis_findings`` gives None
and the AI Debug FAIL requirement is not met, as the repair gate refuses such a
FAIL REPAIR_NO_BLOCKING_FINDING. That withdrawal rule binds a current read only;
a historical read (``before`` set) keeps the findings that stood at that time.

The fixtures are synthetic claim shapes held in memory; nothing is written.
No string here is credential-shaped: the IDs are readable labels and the hex
values are repeated single characters.
"""

import unittest

from llmtool import high_debug, review_classify, review_result


TASK = 'task-3812'
RUN = 'run-3812'
EXECUTOR = 'developer-d6'
PR = 3722
HEAD = 'ab' * 20
OTHER_HEAD = 'cd' * 20
T_FORMAL = '2026-12-01T00:00:00Z'
T_RULING = '2026-12-02T00:00:00Z'
T_NEWER = '2026-12-03T00:00:00Z'

FORMAL_TEXT = ('Verdict: FAIL | Version: v2 | HEAD: ' + HEAD +
               '\nFinding: F1 [High] a.py:2 guard missing'
               '\nFinding: F2 [High] b.py:7 check skipped')
FORMAL_FINDINGS = ('High a.py:2 guard missing', 'High b.py:7 check skipped')
NEWER_TEXT = ('Verdict: FAIL | Version: v4 | HEAD: ' + HEAD +
              '\nFinding: F1 [High] c.py:5 another gap')
NEWER_FINDINGS = ('High c.py:5 another gap',)
SECURITY_TEXT = ('Verdict: FAIL | Version: v91 | HEAD: ' + HEAD +
                 '\nFinding: F1 [High] d.py:3 synthetic security gap')
SECURITY_FINDINGS = ('High d.py:3 synthetic security gap',)
RULING_TEXT = 'Ruling: WITHDRAWN\nsynthetic arbiter text'

# Ruling versions inside (1 to 90) and above the formal version range.
RULING_VERSIONS = (3, 90, 91, 95)


def _formal(version=2, at=T_FORMAL, verdict='FAIL', text=FORMAL_TEXT, **changes):
    """A COMPLETED formal claim with its stored verdict."""
    claim = {'review_kind': 'formal', 'state': 'COMPLETED', 'executor_task': EXECUTOR,
             'pr': PR, 'head_sha': HEAD, 'version': version, 'updated_at': at,
             'review_result': {'head': HEAD, 'task_id': TASK, 'verdict': verdict,
                               'review_text': text}}
    claim.update(changes)
    return claim


def _security(at=T_FORMAL):
    """A COMPLETED bound security claim at the head (#3783 fallback)."""
    return _formal(version=91, at=at, text=SECURITY_TEXT, review_kind='security')


def _ruling(version=3, at=T_RULING, verdict='RULING', text=RULING_TEXT):
    """A stored dispute ruling claim on finding F2 of the formal v2 FAIL."""
    claim = {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
             'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': at,
             'dispute': {'pr': PR, 'finding_id': 'F2', 'head_sha': HEAD,
                         'review_version': 2, 'dispute_text_sha256': 'd' * 64},
             'review_result': {'head': HEAD, 'task_id': TASK, 'verdict': verdict,
                               'review_text': text}}
    return claim


def _dispute(finding_id, outcome='WITHDRAWN', review_version=2, head=HEAD):
    """A RULED dispute entry on one finding of the formal v2 FAIL."""
    return {'pr': PR, 'head_sha': head, 'finding_id': finding_id, 'state': 'RULED',
            'review_version': review_version,
            'ruling': {'outcome': outcome, 'head_sha': head,
                       'review_version': review_version, 'path': 'arbitrate'}}


def _task(*claims, disputes=None):
    task = {'task_id': TASK, 'run_id': RUN, 'task_binding': {'contract_digest': 'e' * 64},
            'review_dispatch_claim': list(claims)}
    if disputes is not None:
        task['review_disputes'] = list(disputes)
    return task


def _read(task, **kwargs):
    """(text, findings) from both readers, with and without the PR filter."""
    results = set()
    for pr in (None, PR):
        results.add((
            review_result.diagnosis_review_body(task, HEAD, EXECUTOR, pr=pr, **kwargs),
            review_result.diagnosis_findings(task, HEAD, EXECUTOR, pr=pr, **kwargs)))
    assert len(results) == 1, results
    return results.pop()


class _Base(unittest.TestCase):
    def ruling(self, version, **kwargs):
        claim = _ruling(version, **kwargs)
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_RULING)
        self.assertEqual(review_classify.classify_item_version(claim), version)
        return claim


class FormalFailThenRulingTests(_Base):
    def test_the_formal_fail_is_read_for_every_ruling_version(self):
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                task = _task(_formal(), self.ruling(version))
                self.assertEqual(_read(task), (FORMAL_TEXT, FORMAL_FINDINGS))

    def test_a_ruling_storing_a_fail_word_is_still_skipped(self):
        for version in RULING_VERSIONS:
            for verdict in ('FAIL', 'FIX'):
                with self.subTest(version=version, verdict=verdict):
                    ruling = self.ruling(version, verdict=verdict, text=NEWER_TEXT)
                    self.assertEqual(_read(_task(_formal(), ruling)),
                                     (FORMAL_TEXT, FORMAL_FINDINGS))

    def test_claim_order_does_not_matter(self):
        task = _task(self.ruling(3), _formal())
        self.assertEqual(_read(task), (FORMAL_TEXT, FORMAL_FINDINGS))


class RulingOnlyTests(_Base):
    def test_a_ruling_alone_reads_as_a_head_with_no_claim(self):
        empty = _read(_task())
        self.assertEqual(empty, (None, None))
        for version in RULING_VERSIONS:
            for verdict, text in (('RULING', RULING_TEXT), ('FAIL', NEWER_TEXT)):
                with self.subTest(version=version, verdict=verdict):
                    task = _task(self.ruling(version, verdict=verdict, text=text))
                    self.assertEqual(_read(task), empty)

    def test_a_ruling_without_a_timestamp_does_not_stop_the_reader(self):
        ruling = self.ruling(3)
        ruling['updated_at'] = None
        self.assertEqual(_read(_task(ruling)), _read(_task()))
        self.assertEqual(_read(_task(_formal(), ruling)), (FORMAL_TEXT, FORMAL_FINDINGS))

    def test_a_ruling_does_not_block_the_security_fallback(self):
        # #3783: with no formal claim at the head, the bound security claim is
        # read; a ruling claim at the head changes nothing.
        alone = _read(_task(_security()))
        self.assertEqual(alone, (SECURITY_TEXT, SECURITY_FINDINGS))
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                ruling = self.ruling(version, at=T_NEWER)
                self.assertEqual(_read(_task(_security(), ruling)), alone)
        # A formal claim still wins over the security claim.
        self.assertEqual(_read(_task(_formal(), _security(at=T_NEWER), self.ruling(3))),
                         (FORMAL_TEXT, FORMAL_FINDINGS))


class NewerFormalAfterRulingTests(_Base):
    def test_the_newest_formal_claim_is_read(self):
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                task = _task(_formal(), self.ruling(version),
                             _formal(version=4, at=T_NEWER, text=NEWER_TEXT))
                self.assertEqual(_read(task), (NEWER_TEXT, NEWER_FINDINGS))

    def test_a_newer_formal_pass_still_wins(self):
        task = _task(_formal(), self.ruling(3),
                     _formal(version=4, at=T_NEWER, verdict='PASS',
                             text='Verdict: PASS | Version: v4'))
        self.assertEqual(_read(task), (None, None))


class ExplicitVersionTests(_Base):
    def test_an_explicit_version_selects_exactly_that_version(self):
        task = _task(_formal(), self.ruling(3),
                     _formal(version=4, at=T_NEWER, text=NEWER_TEXT))
        self.assertEqual(_read(task, version=2), (FORMAL_TEXT, FORMAL_FINDINGS))
        self.assertEqual(_read(task, version=4), (NEWER_TEXT, NEWER_FINDINGS))
        # The ruling's own version has no formal claim: no text, as for a
        # version with no claim at all.
        self.assertEqual(_read(task, version=3), (None, None))
        self.assertEqual(_read(task, version=5), (None, None))


class AiDebugFailRequirementTests(_Base):
    """The #2602 (a) requirement read by AI Debug, with the 71488b36 shape."""

    def test_formal_fail_then_ruling_satisfies_the_requirement(self):
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                task = _task(_formal(), self.ruling(version))
                self.assertTrue(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))

    def test_a_ruling_alone_or_another_head_does_not(self):
        self.assertFalse(high_debug._review_fail_at_head(
            _task(self.ruling(3)), HEAD, EXECUTOR, PR))
        self.assertFalse(high_debug._review_fail_at_head(
            _task(_formal(), self.ruling(3)), OTHER_HEAD, EXECUTOR, PR))

    def test_one_finding_withdrawn_still_satisfies_the_requirement(self):
        # The 71488b36 record: F2 withdrawn by the ruling, F1 still standing.
        # The readers keep the whole formal FAIL and all its findings.
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                task = _task(_formal(), self.ruling(version), disputes=[_dispute('F2')])
                self.assertTrue(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))
                self.assertEqual(_read(task), (FORMAL_TEXT, FORMAL_FINDINGS))


class EveryFindingWithdrawnTests(_Base):
    """A ruling withdrew every blocking finding: no FAIL is left to explain.

    Consistent with the repair gate's REPAIR_NO_BLOCKING_FINDING (#1502 WP-D
    D13): the formal text is still read, but no blocking finding stands.
    """

    ALL_WITHDRAWN = (_dispute('F1'), _dispute('F2'))

    def test_the_ai_debug_requirement_is_not_met(self):
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                task = _task(_formal(), self.ruling(version), disputes=self.ALL_WITHDRAWN)
                self.assertFalse(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))
                self.assertEqual(_read(task), (FORMAL_TEXT, None))
                self.assertEqual(_read(task, version=2), (FORMAL_TEXT, None))

    def test_an_upheld_finding_still_stands(self):
        task = _task(_formal(), self.ruling(3),
                     disputes=[_dispute('F1'), _dispute('F2', outcome='UPHELD')])
        self.assertTrue(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))
        self.assertEqual(_read(task), (FORMAL_TEXT, FORMAL_FINDINGS))

    def test_withdrawals_on_another_version_or_head_do_not_count(self):
        for disputes in ([_dispute('F1', review_version=1), _dispute('F2', review_version=1)],
                         [_dispute('F1', head=OTHER_HEAD), _dispute('F2', head=OTHER_HEAD)]):
            with self.subTest(disputes=disputes):
                task = _task(_formal(), self.ruling(3), disputes=disputes)
                self.assertTrue(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))
                self.assertEqual(_read(task), (FORMAL_TEXT, FORMAL_FINDINGS))

    def test_a_newer_formal_fail_is_read_with_its_own_findings(self):
        # The withdrawals bind review version 2 only; the newer v4 FAIL stands.
        task = _task(_formal(), self.ruling(3),
                     _formal(version=4, at=T_NEWER, text=NEWER_TEXT),
                     disputes=self.ALL_WITHDRAWN)
        self.assertTrue(high_debug._review_fail_at_head(task, HEAD, EXECUTOR, PR))
        self.assertEqual(_read(task), (NEWER_TEXT, NEWER_FINDINGS))
        self.assertEqual(_read(task, version=2), (FORMAL_TEXT, None))


class HistoricalReadTests(_Base):
    """A read bounded by ``before`` keeps the findings that stood at that time.

    review_repair, start_failure.inherited_rca and task_submission_cli read the
    findings an RCA explained with ``before=<RCA recorded_at>``. A withdrawal
    recorded later must not change that historical result (security v91 F1).
    """

    RCA_AT = '2026-12-02T12:00:00Z'

    def test_a_historical_read_ignores_the_withdrawals(self):
        for version in RULING_VERSIONS:
            with self.subTest(version=version):
                bare = _task(_formal(), self.ruling(version))
                withdrawn = _task(_formal(), self.ruling(version),
                                  disputes=(_dispute('F1'), _dispute('F2')))
                prior = _read(bare, before=self.RCA_AT)
                self.assertEqual(prior, (FORMAL_TEXT, FORMAL_FINDINGS))
                self.assertEqual(_read(withdrawn, before=self.RCA_AT), prior)
                self.assertEqual(_read(withdrawn, before=self.RCA_AT, version=2), prior)
                # The current read still applies the withdrawals.
                self.assertEqual(_read(withdrawn), (FORMAL_TEXT, None))

    def test_a_historical_read_before_the_fail_has_no_text(self):
        task = _task(_formal(), self.ruling(3), disputes=(_dispute('F1'), _dispute('F2')))
        self.assertEqual(_read(task, before='2026-11-30T00:00:00Z'), (None, None))


if __name__ == '__main__':
    unittest.main()
