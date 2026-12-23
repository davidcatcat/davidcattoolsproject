"""#3560 A13.2: configured checks -> merge-gate input through existing modules.

Every repository, commit, check name, workflow path and id here is synthetic.
The GitHub read answer is produced by the existing reader over an in-memory
fake read; no network, file, Git, ``gh``, environment, process or credential
access is used.
"""

import re
import unittest
from urllib.parse import unquote

from llmtool import github_check_flow
from llmtool import local_check_gate
from llmtool import remote_check_gate
from llmtool.check_evidence_assembly import (
    CHECK_EVIDENCE_ASSEMBLY_READY,
    CHECK_EVIDENCE_KIND_UNDECIDED,
    CHECK_EVIDENCE_RESULT_MISSING,
    CheckEvidenceAssembly,
    assemble_check_evidence,
)
from llmtool.github_check_reader import DEFAULT_MAX_BYTES, read_check_result
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    ConfiguredCheck,
    FormalPass,
    HumanAcceptance,
    decide_merge_gate,
)
from llmtool.not_tested_gate import build_not_tested_status

REPO = 'example-owner/example-repo'
HEAD = 'a' * 40
APP = 15368
WORKFLOW_PATH = '.github/workflows/synthetic-a.yml'
GITHUB_CHECK = 'synthetic-a-check'
GITHUB_NAME = 'own-github'
LOCAL_NAME = 'own-local'
REMOTE_NAME = 'own-remote'
REMOTE_MODE = 'remote'
SUITE = 8001
RUN = 101
SCOPE = 'synthetic scope'
REASON = 'synthetic reason'

_EMPTY_DIGEST = StreamDigest(
    sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)


def _fake_read(path, max_bytes=None):
    """In-memory synthetic GitHub answers for one passing push-workflow run."""
    if 'check-runs' in path:
        name = unquote(re.search(r'[?&]check_name=([^&]*)', path).group(1))
        runs = []
        if name == GITHUB_CHECK:
            runs = [{
                'id': RUN, 'name': GITHUB_CHECK, 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success',
                'app': {'id': APP}, 'check_suite': {'id': SUITE},
            }]
        return {'total_count': len(runs), 'check_runs': runs}
    if 'actions/runs' in path:
        return {'total_count': 1, 'workflow_runs': [{
            'id': 500 + SUITE, 'check_suite_id': SUITE, 'head_sha': HEAD,
            'event': 'push', 'path': WORKFLOW_PATH,
            'repository': {'full_name': REPO},
            'head_repository': {'full_name': REPO},
        }]}
    raise AssertionError('synthetic unexpected read path')


def _github_answer():
    return read_check_result(_fake_read, REPO, HEAD, GITHUB_CHECK, APP,
                             WORKFLOW_PATH, DEFAULT_MAX_BYTES)


def _local_result(execution_mode=LOCAL_EXECUTION_MODE):
    return LocalCheckResult(
        status=STATUS_EXITED, exit_code=0, duration_seconds=0.1,
        stdout=_EMPTY_DIGEST, stderr=_EMPTY_DIGEST,
        execution_mode=execution_mode)


def _check(name, mode):
    return ConfiguredCheck(name=name, mode=mode, tests=(name,))


def _configured():
    return (_check(GITHUB_NAME, 'github'), _check(LOCAL_NAME, LOCAL_EXECUTION_MODE))


def _results():
    return {GITHUB_NAME: _github_answer(), LOCAL_NAME: _local_result()}


def _assemble(configured_checks, results, scope=None, reason=None):
    return assemble_check_evidence(
        project=REPO, head=HEAD, configured_checks=configured_checks,
        results=results, scope=scope, reason=reason)


class EvidenceFromExistingModulesTest(unittest.TestCase):
    def test_github_and_local_checks_give_their_modules_evidence(self):
        github, local = _configured()
        answer_in = _github_answer()
        local_in = _local_result()
        answer = _assemble(_configured(),
                           {GITHUB_NAME: answer_in, LOCAL_NAME: local_in})
        self.assertEqual(answer.code, CHECK_EVIDENCE_ASSEMBLY_READY)
        self.assertEqual(answer.required_checks, (
            github_check_flow.build_required_check_evidence(
                REPO, HEAD, github, answer_in.result, answer_in.binding),
            local_check_gate.build_required_check_evidence(
                REPO, HEAD, local, local_in),
        ))
        self.assertEqual([item.state for item in answer.required_checks],
                         ['passed', 'passed'])
        self.assertEqual(answer.not_tested,
                         build_not_tested_status(list(_configured()), None, None))
        self.assertFalse(answer.not_tested.active)

    def test_remote_check_gives_its_modules_evidence(self):
        remote = _check(REMOTE_NAME, REMOTE_MODE)
        for mode, state in ((REMOTE_MODE, 'passed'),
                            (LOCAL_EXECUTION_MODE, 'unknown')):
            with self.subTest(result_mode=mode):
                result = _local_result(mode)
                answer = _assemble(_configured() + (remote,),
                                   dict(_results(), **{REMOTE_NAME: result}))
                self.assertEqual(answer.code, CHECK_EVIDENCE_ASSEMBLY_READY)
                self.assertEqual(
                    answer.required_checks[-1],
                    remote_check_gate.build_required_check_evidence(
                        REPO, HEAD, remote, result))
                self.assertEqual(
                    [item.state for item in answer.required_checks],
                    ['passed', 'passed', state])

    def test_remote_result_never_stands_for_a_local_check(self):
        answer = _assemble(_configured(), dict(
            _results(), **{LOCAL_NAME: _local_result(REMOTE_MODE)}))
        self.assertEqual([item.state for item in answer.required_checks],
                         ['passed', 'unknown'])

    def test_empty_list_gives_the_not_tested_status_its_module_builds(self):
        answer = _assemble((), {}, SCOPE, REASON)
        self.assertEqual(answer.code, CHECK_EVIDENCE_ASSEMBLY_READY)
        self.assertEqual(answer.required_checks, ())
        self.assertEqual(answer.not_tested,
                         build_not_tested_status([], SCOPE, REASON))
        self.assertTrue(answer.not_tested.active)


class MergeGateAcceptsTest(unittest.TestCase):
    def _decide(self, configured_checks, answer, merge_kind, acceptance=None):
        return decide_merge_gate(
            merge_kind=merge_kind, project=REPO, head=HEAD,
            formal_pass=FormalPass(passed=True, head=HEAD),
            configured_checks=configured_checks,
            required_checks=answer.required_checks,
            not_tested=answer.not_tested,
            human_acceptance=acceptance)

    def test_assembled_input_is_accepted_by_the_decision(self):
        configured = _configured()
        decision = self._decide(configured, _assemble(configured, _results()),
                                'automatic')
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.code, MERGE_ALLOWED)

        acceptance = HumanAcceptance(accepted=True, project=REPO, head=HEAD,
                                     authorized=True)
        decision = self._decide((), _assemble((), {}, SCOPE, REASON),
                                'manual', acceptance)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.code, MERGE_ALLOWED)


class RefusalTest(unittest.TestCase):
    def _assert_refused(self, answer, code):
        self.assertEqual(answer, CheckEvidenceAssembly(
            code=code, required_checks=(), not_tested=None))
        self.assertFalse(answer.ready)

    def test_undecided_kind_is_refused_and_never_passed(self):
        configured = _configured() + (
            _check('own-other', 'synthetic-undecided-kind'),)
        results = dict(_results(), **{'own-other': _local_result()})
        self._assert_refused(_assemble(configured, results),
                             CHECK_EVIDENCE_KIND_UNDECIDED)

    def test_configured_check_without_result_is_refused(self):
        results = _results()
        del results[LOCAL_NAME]
        self._assert_refused(_assemble(_configured(), results),
                             CHECK_EVIDENCE_RESULT_MISSING)

        configured = _configured() + (_check(REMOTE_NAME, REMOTE_MODE),)
        self._assert_refused(_assemble(configured, _results()),
                             CHECK_EVIDENCE_RESULT_MISSING)


if __name__ == '__main__':
    unittest.main()
