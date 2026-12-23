"""#2793: a user's own dispatch decision, valid in an installed copy only.

The layout check, reader, parser and gate are real: each test places a fixture
module in an installed or a source layout under a temporary directory. Only the
trusted repository identity is injected.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import policy_template, worker_dispatch

REPOSITORY = {'slug': 'example-org/example-repo',
              'dispatch_issue': 12, 'dispatch_evidence_pr': 34}
LINK = 'https://github.com/example-org/example-repo/issues/12'
OWNER_SLUG = 'davidcatcat/davidcattoolsproject'
HOME_LLM_PAUSED_LINK, HOME_LLM_ALLOWED_LINK = worker_dispatch._gw_agent_refs(
    REPOSITORY['slug'])
WORKER, OTHER_WORKER, HOME_LLM = 'claude-developer', 'agy', 'gw-agent'
TASK_ID = '0123456789abcdef' * 2
ASSIGNMENT = {'task_id': TASK_ID, 'owner_assignment_ref': LINK + '#issuecomment-7'}
INVALID = (False, 'WORKER_POLICY_INVALID')
PAUSED = (False, 'OWNER_PAUSED')
ALLOWED = (True, 'OWNER_POLICY_ALLOWED')


def _row(dispatch='ALLOWED', decided_by='User', evidence='local-setting', **changes):
    row = {'dispatch': dispatch, 'decided_by': decided_by, 'decided_at': '2026-12-23',
           'reason': 'synthetic test row', 'evidence': evidence}
    row.update(changes)
    return row


class LocalSettingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        environment = patch.dict(os.environ, {'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        self.site = self.root / 'site-packages'
        for patcher in (
                patch.object(worker_dispatch.sysconfig, 'get_path', side_effect=self._get_path),
                patch.object(worker_dispatch, 'repository_config', return_value=REPOSITORY)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._use_layout('installed')

    def _get_path(self, name):
        return str(self.root / 'prefix' if name == 'data' else self.site)

    def _use_layout(self, layout):
        """Place the module and its policy file; the policy is the layout's own."""
        if layout == 'installed':
            package = self.site / 'llmtool'
            self.policy_path = self.home / '.config' / 'llmtool' / 'worker-dispatch.json'
        else:
            package = self.root / 'repo' / 'tools' / 'llmtool' / 'llmtool'
            self.policy_path = package.parent / 'worker-dispatch.json'
        package.mkdir(parents=True, exist_ok=True)
        self.policy_path.parent.mkdir(parents=True, exist_ok=True)
        for name, value in (('__file__', str(package / 'worker_dispatch.py')),
                            ('_DEFAULT_POLICY_PATH', self.policy_path),
                            ('_POLICY_PATH', self.policy_path)):
            patcher = patch.object(worker_dispatch, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(worker_dispatch._installed_layout(), layout == 'installed')

    def _write(self, rows):
        """Write the all-paused template with ``rows`` applied."""
        policy = policy_template.build_all_paused_policy(REPOSITORY, LINK)
        policy['workers'].update(rows)
        self.policy_path.write_text(json.dumps(policy), encoding='utf-8')

    def _decide(self, worker=WORKER, *binding):
        decision = worker_dispatch.evaluate(worker, *binding)
        return decision.allowed, decision.reason_code

    def test_installed_copy_accepts_local_rows(self):
        self._write({WORKER: _row(), OTHER_WORKER: _row('PAUSED'), HOME_LLM: _row('PAUSED')})
        self.assertEqual(self._decide(), ALLOWED)
        self.assertEqual(self._decide(OTHER_WORKER), PAUSED)
        self.assertEqual(self._decide(HOME_LLM), PAUSED)

    def test_source_checkout_refuses_a_local_row_and_every_worker(self):
        self._use_layout('source')
        for state in ('ALLOWED', 'PAUSED'):
            with self.subTest(state=state):
                self._write({WORKER: _row(state), OTHER_WORKER: _row('ALLOWED', 'Owner', LINK)})
                self.assertEqual(self._decide(), INVALID)
                self.assertEqual(self._decide(OTHER_WORKER), INVALID)

    def test_undecidable_layout_refuses_a_local_row(self):
        self._write({WORKER: _row()})
        # A path other than the default needs no checkout copy: this reaches the parser.
        with patch.object(worker_dispatch, '_DEFAULT_POLICY_PATH', self.root / 'other.json'):
            self.assertEqual(self._decide(), ALLOWED)
            with patch.object(worker_dispatch.sysconfig, 'get_path', side_effect=KeyError):
                self.assertEqual(self._decide(), INVALID)

    def test_one_bad_row_refuses_the_whole_file(self):
        for label, bad in {
                'user with a link': _row(evidence=LINK),
                'owner with local evidence': _row(decided_by='Owner'),
                'pm with local evidence': _row('PAUSED', 'PM'),
                'near evidence text': _row(evidence='local-setting '),
                'assignment only': _row('OWNER_ASSIGNMENT_ONLY', owner_assignments=[ASSIGNMENT]),
                'assignment without a link': _row(owner_assignments=[
                    {'task_id': TASK_ID, 'owner_assignment_ref': 'local-setting'}]),
                'no reason': _row(reason=''),
                'no date': _row(decided_at=''),
        }.items():
            with self.subTest(case=label):
                self._write({WORKER: _row(), OTHER_WORKER: bad})
                self.assertEqual(self._decide(), INVALID)
                self.assertEqual(self._decide(OTHER_WORKER), INVALID)

    def test_installed_copy_never_allows_the_home_llm(self):
        for label, row in {
                'local': _row(),
                'trusted link': _row('ALLOWED', 'Owner', LINK),
                'fixed link': _row('ALLOWED', 'Owner', HOME_LLM_ALLOWED_LINK),
        }.items():
            with self.subTest(case=label):
                self._write({HOME_LLM: row})
                self.assertEqual(self._decide(HOME_LLM), INVALID)

    def test_linked_rows_decide_as_before_in_both_layouts(self):
        rows = {WORKER: _row('OWNER_ASSIGNMENT_ONLY', 'Owner', LINK,
                             owner_assignments=[ASSIGNMENT]),
                OTHER_WORKER: _row('ALLOWED', 'Owner', LINK),
                HOME_LLM: _row('ALLOWED', 'Owner', HOME_LLM_ALLOWED_LINK)}
        for layout, home_llm in (('installed', INVALID), ('source', ALLOWED)):
            with self.subTest(layout=layout):
                self._use_layout(layout)
                self._write(rows)
                self.assertEqual(self._decide(OTHER_WORKER), ALLOWED)
                self.assertEqual(self._decide(), (False, 'OWNER_ASSIGNMENT_REQUIRED'))
                self.assertEqual(
                    self._decide(WORKER, ASSIGNMENT['owner_assignment_ref'], TASK_ID),
                    (True, 'OWNER_ASSIGNMENT_MATCHED'))
                self.assertEqual(self._decide(HOME_LLM), home_llm)
                if layout == 'installed':
                    self.policy_path.unlink()

    def test_checkout_accepts_the_fixed_pair_of_its_trusted_repository_only(self):
        self._use_layout('source')
        for slug, paused, allowed in (
                (REPOSITORY['slug'], PAUSED, ALLOWED),
                (OWNER_SLUG, INVALID, INVALID)):
            paused_link, allowed_link = worker_dispatch._gw_agent_refs(slug)
            for row, expected in (
                    (_row('PAUSED', 'PM', paused_link), paused),
                    (_row('ALLOWED', 'Owner', allowed_link), allowed)):
                with self.subTest(slug=slug, dispatch=row['dispatch']):
                    self._write({HOME_LLM: row})
                    self.assertEqual(self._decide(HOME_LLM), expected)

    def test_all_paused_template_is_valid_in_both_layouts(self):
        for layout in ('installed', 'source'):
            with self.subTest(layout=layout):
                self._use_layout(layout)
                self._write({})
                for worker in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS):
                    self.assertEqual(self._decide(worker), PAUSED)
                self.policy_path.unlink()


class RealTrustLocalSettingTests(unittest.TestCase):
    """Real trust-file reading with no repository-identity stand-in."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir(parents=True, exist_ok=True)
        environment = patch.dict(os.environ, {'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        os.environ.pop('LLMTOOL_PROJECT', None)
        self.site = self.root / 'site-packages'
        patcher = patch.object(
            worker_dispatch.sysconfig, 'get_path', side_effect=self._get_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._use_layout('installed')

    def _get_path(self, name):
        return str(self.root / 'prefix' if name == 'data' else self.site)

    def _use_layout(self, layout):
        if layout == 'installed':
            package = self.site / 'llmtool'
            self.policy_path = self.home / '.config' / 'llmtool' / 'worker-dispatch.json'
        else:
            package = self.root / 'repo' / 'tools' / 'llmtool' / 'llmtool'
            self.policy_path = package.parent / 'worker-dispatch.json'
        package.mkdir(parents=True, exist_ok=True)
        self.policy_path.parent.mkdir(parents=True, exist_ok=True)
        for name, value in (('__file__', str(package / 'worker_dispatch.py')),
                            ('_DEFAULT_POLICY_PATH', self.policy_path),
                            ('_POLICY_PATH', self.policy_path)):
            patcher = patch.object(worker_dispatch, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(worker_dispatch._installed_layout(), layout == 'installed')

    def _write(self, rows):
        policy = policy_template.build_all_paused_policy(REPOSITORY, LINK)
        policy['workers'].update(rows)
        self.policy_path.write_text(json.dumps(policy), encoding='utf-8')

    def _decide(self, worker=WORKER, *binding):
        decision = worker_dispatch.evaluate_for(
            worker, *binding, home=self.home, environ=os.environ)
        return decision.allowed, decision.reason_code

    def test_no_trust_file_with_paused_template(self):
        self._write({})
        for worker in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS):
            self.assertEqual(self._decide(worker), PAUSED)

    def test_no_trust_file_with_allowed_local_row(self):
        self._write({WORKER: _row(), OTHER_WORKER: _row('PAUSED'), HOME_LLM: _row('PAUSED')})
        self.assertEqual(self._decide(), ALLOWED)
        self.assertEqual(self._decide(OTHER_WORKER), PAUSED)
        self.assertEqual(self._decide(HOME_LLM), PAUSED)
        self._write({HOME_LLM: _row('ALLOWED')})
        self.assertEqual(self._decide(HOME_LLM), INVALID)

    def test_no_trust_file_with_linked_row_that_allows(self):
        self._write({WORKER: _row(), OTHER_WORKER: _row('ALLOWED', 'Owner', LINK)})
        self.assertEqual(self._decide(), INVALID)
        self.assertEqual(self._decide(OTHER_WORKER), INVALID)
        self._write({HOME_LLM: _row('ALLOWED', 'Owner', HOME_LLM_ALLOWED_LINK)})
        self.assertEqual(self._decide(HOME_LLM), INVALID)

    def test_no_trust_file_accepts_no_fixed_home_llm_link(self):
        # The Owner pause of a new user's policy is valid; a PM pause needs the
        # fixed link, and without trust settings no repository has one.
        for decided_by, link, expected in (
                ('Owner', LINK, ALLOWED),
                ('PM', HOME_LLM_PAUSED_LINK, INVALID),
                ('PM', LINK, INVALID)):
            with self.subTest(decided_by=decided_by, link=link):
                self._write({WORKER: _row(), HOME_LLM: _row('PAUSED', decided_by, link)})
                self.assertEqual(self._decide(), expected)
                self.assertFalse(self._decide(HOME_LLM)[0])

    def test_no_trust_file_with_linked_assignment(self):
        for assignments in ([ASSIGNMENT], []):
            with self.subTest(assignments=assignments):
                self._write({
                    WORKER: _row(),
                    OTHER_WORKER: _row('OWNER_ASSIGNMENT_ONLY', 'Owner', LINK,
                                       owner_assignments=assignments),
                })
                self.assertEqual(self._decide(), INVALID)
                self.assertEqual(self._decide(OTHER_WORKER), INVALID)

    def test_malformed_trust_file_refuses_every_worker(self):
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(config_dir, 0o700)
        trust_path = config_dir / 'trust.json'
        trust_path.write_text('{malformed', encoding='utf-8')
        os.chmod(trust_path, 0o600)
        self._write({WORKER: _row()})
        self.assertEqual(self._decide(), (False, 'WORKER_REPOSITORY_CONFIG_INVALID'))

    def test_unsafe_trust_dir_with_trust_file_refuses_every_worker(self):
        config_dir = self.home / '.config' / 'llmtool'
        config_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(config_dir, 0o755)
        trust_path = config_dir / 'trust.json'
        trust_path.write_text('{}', encoding='utf-8')
        os.chmod(trust_path, 0o600)
        self._write({WORKER: _row()})
        self.assertEqual(self._decide(), (False, 'WORKER_REPOSITORY_CONFIG_INVALID'))

    def test_source_checkout_without_trust_file_refuses_every_worker(self):
        self._use_layout('source')
        self._write({})
        self.assertEqual(self._decide(), (False, 'WORKER_REPOSITORY_CONFIG_INVALID'))

    def test_selected_project_without_own_trust_file(self):
        with patch.dict(os.environ, {'LLMTOOL_PROJECT': 'example-project'}):
            self._write({WORKER: _row()})
            self.assertEqual(self._decide(), ALLOWED)
            self._write({WORKER: _row(), OTHER_WORKER: _row('ALLOWED', 'Owner', LINK)})
            self.assertEqual(self._decide(), INVALID)
            self.assertEqual(self._decide(OTHER_WORKER), INVALID)


if __name__ == '__main__':
    unittest.main()
