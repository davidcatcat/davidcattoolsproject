"""Synthetic-only tests for the all-paused policy builder (#2793)."""

import json
import unittest
from unittest import mock

from llmtool import policy_template, worker_dispatch


REPOSITORY = {
    'slug': 'example-org/example-repo',
    'dispatch_issue': 12,
    'dispatch_evidence_pr': 34,
}
ISSUE_EVIDENCE = (
    'https://github.com/example-org/example-repo/issues/12#issuecomment-7')
PULL_EVIDENCE = 'https://github.com/example-org/example-repo/pull/34'


class PolicyTemplateTests(unittest.TestCase):
    def setUp(self):
        self.policy = policy_template.build_all_paused_policy(
            REPOSITORY, ISSUE_EVIDENCE)
        self.patterns = worker_dispatch._build_reference_patterns(REPOSITORY)

    def test_every_worker_and_debug_worker_is_paused(self):
        self.assertEqual(self.policy['schema_version'],
                         worker_dispatch.POLICY_SCHEMA_VERSION)
        self.assertEqual(set(self.policy['workers']),
                         worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        self.assertEqual(
            {row['dispatch'] for row in self.policy['workers'].values()},
            {'PAUSED'})

    def test_existing_parser_accepts_the_result_unchanged(self):
        raw = json.dumps(self.policy, sort_keys=True).encode('utf-8')
        self.assertEqual(worker_dispatch._parse_policy(raw, self.patterns),
                         self.policy)

    def test_result_has_no_owner_assignments_or_copied_owner_references(self):
        for key, row in self.policy['workers'].items():
            with self.subTest(worker=key):
                self.assertNotIn('owner_assignments', row)
                self.assertEqual(
                    set(row),
                    {'dispatch', 'decided_by', 'decided_at', 'reason', 'evidence'})
        for key, row in self.policy['workers'].items():
            if key != 'gw-agent':
                self.assertEqual(row['evidence'], ISSUE_EVIDENCE)
                self.assertEqual(row['decided_by'], 'Owner')
        self.assertEqual(
            {row['evidence'] for row in self.policy['workers'].values()},
            {ISSUE_EVIDENCE, worker_dispatch._GW_AGENT_PAUSED_REF})

    def test_home_llm_entry_uses_the_parsers_only_paused_form(self):
        row = self.policy['workers']['gw-agent']
        self.assertEqual(row['dispatch'], 'PAUSED')
        self.assertEqual(row['decided_by'], 'PM')
        self.assertEqual(row['evidence'],
                         worker_dispatch._GW_AGENT_PAUSED_REF)
        self.assertEqual(
            worker_dispatch._parse_policy(
                json.dumps(self.policy).encode('utf-8'), self.patterns),
            self.policy)

    def test_pull_request_evidence_is_bound_to_the_same_repository(self):
        policy = policy_template.build_all_paused_policy(
            REPOSITORY, PULL_EVIDENCE)
        self.assertEqual(policy['workers']['company-gw']['evidence'],
                         PULL_EVIDENCE)
        self.assertEqual(
            worker_dispatch._parse_policy(
                json.dumps(policy).encode('utf-8'), self.patterns),
            policy)

    def test_unbound_evidence_is_refused(self):
        for evidence in (
                'https://github.com/example-org/other-repo/issues/12',
                'https://github.com/example-org/example-repo/issues/13',
                '', None):
            with self.subTest(evidence=evidence):
                with self.assertRaises(ValueError):
                    policy_template.build_all_paused_policy(REPOSITORY, evidence)

    def test_invalid_repository_input_is_refused(self):
        for repository in (
                None, {}, {'slug': 'example-org/example-repo'},
                {**REPOSITORY, 'dispatch_issue': '12'}):
            with self.subTest(repository=repository):
                with self.assertRaises(ValueError):
                    policy_template.build_all_paused_policy(
                        repository, ISSUE_EVIDENCE)

    def test_builder_reads_no_default_repository_configuration(self):
        with mock.patch.object(
                worker_dispatch, 'repository_config',
                side_effect=AssertionError('read the default config')):
            policy = policy_template.build_all_paused_policy(
                REPOSITORY, ISSUE_EVIDENCE)
        self.assertEqual(policy, self.policy)


if __name__ == '__main__':
    unittest.main()
