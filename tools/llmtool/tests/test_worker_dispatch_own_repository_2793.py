"""#2793: the dispatch gate matches Owner references against llmtool's own repository.

A selected project never moves Owner dispatch authority to its repository. The
policy file, the parser and the gate are real; only the repository readers are
replaced: ``repository_config`` (the reader used with no selection, as on main)
and ``load_own_repository_trust`` (llmtool's own trust reader).
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import patch

from llmtool import trust, worker_dispatch
from llmtool.config import RepositoryConfigError
from llmtool.trust import TrustError

OWN_SLUG = 'example/own-llmtool'
PROJECT_SLUG = 'example/selected-project'
ISSUE, PR = 289, 283
OWN_REPOSITORY = {'slug': OWN_SLUG, 'dispatch_issue': ISSUE, 'dispatch_evidence_pr': PR}
OWN_COMMENT = f'https://github.com/{OWN_SLUG}/issues/{ISSUE}#issuecomment-101'
PROJECT_COMMENT = f'https://github.com/{PROJECT_SLUG}/issues/{ISSUE}#issuecomment-101'
TASK_ID = '0123456789abcdef' * 2
ALLOWED_WORKER, PAUSED_WORKER, ASSIGNED_WORKER = 'company-gw', 'agy', 'claude-developer'


def _own_trust():
    return SimpleNamespace(repository={
        'slug': OWN_SLUG,
        'approval_refs': {'worker_dispatch_issue': ISSUE,
                          'worker_dispatch_evidence_pr': PR}})


def _policy():
    workers = {}
    for key in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS):
        state = {ALLOWED_WORKER: 'ALLOWED',
                 ASSIGNED_WORKER: 'OWNER_ASSIGNMENT_ONLY'}.get(key, 'PAUSED')
        workers[key] = {
            'dispatch': state, 'decided_by': 'Owner', 'decided_at': '2026-12-01',
            'reason': 'Synthetic test policy row.',
            'evidence': f'https://github.com/{OWN_SLUG}/issues/{ISSUE}',
        }
        if key == ASSIGNED_WORKER:
            workers[key]['owner_assignments'] = [
                {'task_id': TASK_ID, 'owner_assignment_ref': OWN_COMMENT}]
    return {'schema_version': 1, 'workers': workers}


class DispatchOwnRepositoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        home = self.root / 'home'
        home.mkdir()
        environment = patch.dict(os.environ, {'HOME': str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        os.environ.pop(trust.PROJECT_ENV, None)
        policy = self.root / 'worker-dispatch.json'
        policy.write_text(json.dumps(_policy()), encoding='utf-8')
        for patcher in (
                patch.object(worker_dispatch, '_POLICY_PATH', policy),
                patch.object(worker_dispatch, '_DEFAULT_POLICY_PATH', policy),
                patch.object(worker_dispatch, '_checkout_policy_path', return_value=policy),
                patch.object(worker_dispatch, '_policy_candidates', return_value=[policy])):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _decisions():
        return {
            'allowed': worker_dispatch.evaluate(ALLOWED_WORKER),
            'paused': worker_dispatch.evaluate(PAUSED_WORKER),
            'own_ref': worker_dispatch.evaluate(ASSIGNED_WORKER, OWN_COMMENT, TASK_ID),
            'project_ref': worker_dispatch.evaluate(ASSIGNED_WORKER, PROJECT_COMMENT, TASK_ID),
        }

    def _unselected(self, **reader):
        """Run with no selection; the main reader is the stand-in, own trust unused."""
        os.environ.pop(trust.PROJECT_ENV, None)
        with patch.object(worker_dispatch, 'repository_config', **reader) as main_reader, \
                patch.object(worker_dispatch, 'load_own_repository_trust',
                             side_effect=AssertionError('own trust read with no selection')):
            decisions = self._decisions()
            pattern = (worker_dispatch.owner_comment_ref().pattern
                       if 'return_value' in reader else None)
        self.assertGreater(main_reader.call_count, 0)
        return decisions, pattern

    def _selected(self, **own_reader):
        """Run with a project selected; the main (selection-following) reader is never used."""
        os.environ[trust.PROJECT_ENV] = 'alpha'
        with patch.object(worker_dispatch, 'repository_config',
                          side_effect=AssertionError('project repository read')), \
                patch.object(worker_dispatch, 'load_own_repository_trust',
                             **own_reader) as own:
            decisions = self._decisions()
            pattern = (worker_dispatch.owner_comment_ref()
                       if 'return_value' in own_reader else None)
        self.assertGreater(own.call_count, 0)
        return decisions, pattern

    def test_selected_project_gives_the_unselected_decision_for_every_dispatch_state(self):
        baseline, _ = self._unselected(return_value=OWN_REPOSITORY)
        selected, _ = self._selected(return_value=_own_trust())
        self.assertEqual(selected, baseline)
        self.assertEqual(
            {name: (d.allowed, d.reason_code) for name, d in selected.items()},
            {'allowed': (True, 'OWNER_POLICY_ALLOWED'),
             'paused': (False, 'OWNER_PAUSED'),
             'own_ref': (True, 'OWNER_ASSIGNMENT_MATCHED'),
             'project_ref': (False, 'OWNER_ASSIGNMENT_REQUIRED')})

    def test_owner_comment_pattern_under_selection_is_own_dispatch_issue(self):
        _, unselected = self._unselected(return_value=OWN_REPOSITORY)
        _, pattern = self._selected(return_value=_own_trust())
        self.assertEqual(pattern.pattern, unselected)
        self.assertIsNotNone(pattern.fullmatch(OWN_COMMENT))
        self.assertIsNone(pattern.fullmatch(PROJECT_COMMENT))

    def test_unreadable_own_trust_refuses_as_main_does_for_unreadable_repository(self):
        main, _ = self._unselected(side_effect=RepositoryConfigError('TRUST_MISSING'))
        selected, _ = self._selected(side_effect=TrustError('TRUST_MISSING'))
        self.assertEqual(selected, main)
        for decision in selected.values():
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason_code, 'WORKER_REPOSITORY_CONFIG_INVALID')
            self.assertIsNone(decision.policy_sha256)
        with patch.object(worker_dispatch, 'repository_config',
                          side_effect=AssertionError('project repository read')), \
                patch.object(worker_dispatch, 'load_own_repository_trust',
                             side_effect=TrustError('TRUST_MISSING')):
            with self.assertRaises(RepositoryConfigError) as refused:
                worker_dispatch.owner_comment_ref()
        self.assertEqual(refused.exception.code, 'TRUST_MISSING')

    def test_named_home_is_read_under_selection_and_without(self):
        other = str(self.root / 'other-home')
        with patch.object(worker_dispatch, 'repository_config',
                          return_value=OWN_REPOSITORY) as main_reader:
            self.assertEqual(worker_dispatch._dispatch_repository(other), OWN_REPOSITORY)
        main_reader.assert_called_once_with(other)
        os.environ[trust.PROJECT_ENV] = 'alpha'
        with patch.object(worker_dispatch, 'load_own_repository_trust',
                          return_value=_own_trust()) as own:
            self.assertEqual(worker_dispatch._dispatch_repository(other), OWN_REPOSITORY)
        own.assert_called_once_with(other)


if __name__ == '__main__':
    unittest.main()
