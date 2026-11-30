"""#2793: the all-paused worker dispatch policy template is pure and parseable."""

import json
import unittest
from datetime import date
from unittest.mock import patch

from llmtool import policy_template, worker_dispatch

REPOSITORY = {
    'slug': 'example-org/repo.name',
    'dispatch_issue': 12,
    'dispatch_evidence_pr': 34,
}
EVIDENCE = 'https://github.com/example-org/repo.name/issues/12#issuecomment-7'


class PolicyTemplateTests(unittest.TestCase):
    def build(self, **kwargs):
        return policy_template.build_all_paused_policy(REPOSITORY, EVIDENCE, **kwargs)

    def test_every_worker_and_debug_worker_is_paused_with_the_user_reference(self):
        policy = self.build()
        self.assertEqual(set(policy), {'schema_version', 'workers'})
        self.assertEqual(policy['schema_version'], worker_dispatch.POLICY_SCHEMA_VERSION)
        self.assertEqual(set(policy['workers']),
                         worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        for key, entry in policy['workers'].items():
            with self.subTest(worker=key):
                self.assertEqual(set(entry), {'dispatch', 'decided_by', 'decided_at',
                                              'reason', 'evidence'})
                self.assertEqual(entry['dispatch'], 'PAUSED')
                self.assertEqual(entry['decided_by'], 'Owner')
                self.assertEqual(entry['evidence'], EVIDENCE)
                self.assertTrue(entry['reason'])
                self.assertEqual(date.fromisoformat(entry['decided_at']).isoformat(),
                                 entry['decided_at'])

    def test_gw_agent_entry_is_owner_paused_with_the_shared_user_reference(self):
        entry = self.build()['workers']['gw-agent']
        self.assertEqual(entry['dispatch'], 'PAUSED')
        self.assertEqual(entry['decided_by'], 'Owner')
        self.assertEqual(entry['evidence'], EVIDENCE)
        self.assertNotEqual(entry['evidence'], worker_dispatch._GW_AGENT_PAUSED_REF)
        self.assertNotEqual(entry['evidence'], worker_dispatch._GW_AGENT_OWNER_REF)

    def test_generated_document_has_no_owner_value_and_no_fixed_issue_reference(self):
        raw = json.dumps(self.build())
        for forbidden in (worker_dispatch._GW_AGENT_PAUSED_REF,
                          worker_dispatch._GW_AGENT_OWNER_REF):
            self.assertNotIn(forbidden, raw)
        self.assertNotIn('issues/120', raw)
        self.assertNotIn('owner_assignments', raw)

    def test_existing_parser_accepts_the_generated_document_unchanged(self):
        raw = json.dumps(self.build()).encode('utf-8')
        with patch.object(worker_dispatch, 'repository_config', return_value=REPOSITORY):
            self.assertEqual(worker_dispatch._parse_policy(raw), self.build())

    def test_builder_refuses_an_invalid_evidence_reference(self):
        for evidence in ('https://example.invalid/reference', '', None,
                         'https://github.com/example-org/repo.name/issues/13'):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                policy_template.build_all_paused_policy(REPOSITORY, evidence)

    def test_builder_refuses_an_invalid_repository_or_decision_date(self):
        for repository in (None, {}, {'slug': 'example-org/repo.name'}):
            with self.subTest(repository=repository), self.assertRaises(ValueError):
                policy_template.build_all_paused_policy(repository, EVIDENCE)
        for decided_at in ('not-a-date', '', None, 7):
            with self.subTest(decided_at=decided_at), self.assertRaises(ValueError):
                policy_template.build_all_paused_policy(REPOSITORY, EVIDENCE, decided_at)


if __name__ == '__main__':
    unittest.main()
