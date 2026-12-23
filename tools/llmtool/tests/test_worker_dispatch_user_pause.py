"""#2793: a user repository can pause gw-agent with its own policy evidence.

Every repository identity and reference here is synthetic, except where a test
checks this repository's shipped policy and fixed gw-agent rows. The product
names no repository, so this repository's slug is stated here.
"""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import worker_dispatch
import worker_policy_fixture

USER_REPOSITORY = {'slug': 'example-org/example-repo',
                   'dispatch_issue': 12, 'dispatch_evidence_pr': 34}
THIS_SLUG = 'davidcatcat/davidcattoolsproject'
THIS_PAUSED_REF, THIS_OWNER_REF = worker_dispatch._gw_agent_refs(THIS_SLUG)
USER_ISSUE = 'https://github.com/example-org/example-repo/issues/12'
USER_PULL = 'https://github.com/example-org/example-repo/pull/34'
USER_COMMENT = USER_ISSUE + '#issuecomment-7'
USER_EVIDENCE = (USER_ISSUE, USER_COMMENT, USER_PULL, USER_PULL + '#issuecomment-8')
OTHER_EVIDENCE = (
    # Another repository, with the same issue and pull numbers.
    'https://github.com/example-org/other-repo/issues/12',
    'https://github.com/other-org/example-repo/issues/12#issuecomment-7',
    'https://github.com/other-org/other-repo/pull/34',
    # Look-alikes of the trusted repository.
    'https://github.com/example-org/example-repo-fork/issues/12',
    'https://github.example.invalid/example-org/example-repo/issues/12',
    'http://github.com/example-org/example-repo/issues/12',
    # The trusted repository, but not its policy evidence reference.
    'https://github.com/example-org/example-repo/issues/13',
    'https://github.com/example-org/example-repo/issues/121',
    'https://github.com/example-org/example-repo/pull/35',
    USER_ISSUE + '#issuecomment-0',
    USER_ISSUE + '/',
    USER_COMMENT + '\n',
    '',
)
INVALID = 'WORKER_POLICY_INVALID'


def _row(dispatch, decided_by, evidence):
    return {'dispatch': dispatch, 'decided_by': decided_by, 'decided_at': '2026-01-02',
            'reason': 'synthetic test row', 'evidence': evidence}


def _all_paused_policy():
    keys = worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS
    return {'schema_version': worker_dispatch.POLICY_SCHEMA_VERSION,
            'workers': {key: _row('PAUSED', 'Owner', USER_ISSUE) for key in sorted(keys)}}


class _UserRepositoryCase(unittest.TestCase):
    def setUp(self):
        self.policy_path = worker_policy_fixture.install(self)
        repository_patch = patch.object(worker_dispatch, 'repository_config',
                                        return_value=dict(USER_REPOSITORY))
        repository_patch.start()
        self.addCleanup(repository_patch.stop)
        self.patterns = worker_dispatch._build_reference_patterns(USER_REPOSITORY)
        self.policy = _all_paused_policy()

    def _evaluate(self, worker='gw-agent'):
        worker_policy_fixture.write(self.policy_path, self.policy)
        return worker_dispatch.evaluate(worker)

    def _parse(self):
        return worker_dispatch._parse_policy(
            json.dumps(self.policy).encode('utf-8'), self.patterns)

    def assertRefused(self):
        with self.assertRaises(ValueError):
            self._parse()
        decision = self._evaluate()
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason_code, INVALID)


class UserRepositoryPauseTests(_UserRepositoryCase):
    def test_all_paused_user_policy_parses_and_refuses_every_worker(self):
        self.assertEqual(self._parse(), self.policy)
        for key in sorted(self.policy['workers']):
            with self.subTest(worker=key):
                decision = self._evaluate(key)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason_code, 'OWNER_PAUSED')

    def test_paused_gw_agent_accepts_each_trusted_evidence_form(self):
        for evidence in USER_EVIDENCE:
            with self.subTest(evidence=evidence):
                self.policy['workers']['gw-agent'] = _row('PAUSED', 'Owner', evidence)
                self.assertEqual(self._parse(), self.policy)
                decision = self._evaluate()
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason_code, 'OWNER_PAUSED')

    def test_paused_gw_agent_refuses_any_other_reference(self):
        for evidence in OTHER_EVIDENCE:
            for decided_by in ('Owner', 'PM'):
                with self.subTest(evidence=evidence, decided_by=decided_by):
                    self.policy['workers']['gw-agent'] = _row('PAUSED', decided_by, evidence)
                    self.assertRefused()

    def test_paused_gw_agent_with_trusted_evidence_needs_the_owner_label(self):
        for decided_by in ('PM', 'Worker', None):
            with self.subTest(decided_by=decided_by):
                self.policy['workers']['gw-agent'] = _row('PAUSED', decided_by, USER_ISSUE)
                self.assertRefused()

    def test_trusted_evidence_never_allows_or_assigns_gw_agent(self):
        for dispatch in ('ALLOWED', 'OWNER_ASSIGNMENT_ONLY'):
            for decided_by in ('Owner', 'PM'):
                for evidence in USER_EVIDENCE:
                    with self.subTest(dispatch=dispatch, decided_by=decided_by,
                                      evidence=evidence):
                        self.policy['workers']['gw-agent'] = _row(
                            dispatch, decided_by, evidence)
                        self.assertRefused()

    def test_fixed_issue_of_the_trusted_repository_only_carries_a_pm_pause(self):
        paused, _allowed = worker_dispatch._gw_agent_refs(USER_REPOSITORY['slug'])
        for dispatch, decided_by in (('PAUSED', 'Owner'), ('ALLOWED', 'Owner'),
                                     ('ALLOWED', 'PM')):
            with self.subTest(dispatch=dispatch, decided_by=decided_by):
                self.policy['workers']['gw-agent'] = _row(dispatch, decided_by, paused)
                self.assertRefused()
        self.policy['workers']['gw-agent'] = _row('PAUSED', 'PM', paused)
        decision = self._evaluate()
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason_code, 'OWNER_PAUSED')

    def test_fixed_decision_in_another_repository_is_refused(self):
        # The same Issue and comment count only in the trusted repository.
        for slug in (THIS_SLUG, 'example-org/other-repo', 'example-org/example-repo-fork'):
            paused, allowed = worker_dispatch._gw_agent_refs(slug)
            for row in (_row('PAUSED', 'PM', paused), _row('ALLOWED', 'Owner', allowed)):
                with self.subTest(slug=slug, dispatch=row['dispatch']):
                    self.policy['workers']['gw-agent'] = row
                    self.assertRefused()

    def test_owner_assignment_row_does_not_make_gw_agent_assignable(self):
        row = _row('OWNER_ASSIGNMENT_ONLY', 'Owner', USER_ISSUE)
        row['owner_assignments'] = [{'task_id': '1' * 32,
                                     'owner_assignment_ref': USER_COMMENT}]
        self.policy['workers']['gw-agent'] = row
        self.assertRefused()

    def test_pm_pause_stays_limited_to_gw_agent(self):
        for key in ('agy', 'company-gw'):
            with self.subTest(worker=key):
                self.policy = _all_paused_policy()
                self.policy['workers'][key] = _row('PAUSED', 'PM', USER_ISSUE)
                self.assertRefused()


class ThisRepositoryUnchangedTests(unittest.TestCase):
    def setUp(self):
        self.repository = {'slug': THIS_SLUG,
                           'dispatch_issue': 289, 'dispatch_evidence_pr': 283}
        self.patterns = worker_dispatch._build_reference_patterns(self.repository)

    def _parse(self, value):
        return worker_dispatch._parse_policy(
            json.dumps(value).encode('utf-8'), self.patterns)

    def test_shipped_policy_parses_unchanged(self):
        raw = Path(worker_dispatch._DEFAULT_POLICY_PATH).read_bytes()
        self.assertEqual(worker_dispatch._parse_policy(raw, self.patterns),
                         json.loads(raw.decode('utf-8')))

    def test_fixed_paused_and_owner_allowed_rows_stay_valid(self):
        for row in (_row('PAUSED', 'PM', THIS_PAUSED_REF),
                    _row('ALLOWED', 'Owner', THIS_OWNER_REF)):
            with self.subTest(dispatch=row['dispatch']):
                value = worker_policy_fixture.policy()
                value['workers']['gw-agent'] = row
                self.assertEqual(self._parse(value)['workers']['gw-agent'], row)

    def test_allowed_gw_agent_still_needs_the_exact_owner_reference(self):
        base = 'https://github.com/' + self.repository['slug'] + '/issues/289'
        for evidence in (base, base + '#issuecomment-7',
                         THIS_PAUSED_REF,
                         THIS_OWNER_REF + '0',
                         THIS_OWNER_REF.replace('/issues/120#', '/issues/121#'),
                         worker_dispatch._gw_agent_refs('example-org/example-repo')[1]):
            with self.subTest(evidence=evidence):
                value = worker_policy_fixture.policy()
                value['workers']['gw-agent'] = _row('ALLOWED', 'Owner', evidence)
                with self.assertRaises(ValueError):
                    self._parse(value)


if __name__ == '__main__':
    unittest.main()
