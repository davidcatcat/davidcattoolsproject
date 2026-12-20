import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import authorization_workflow_grant as grant
from llmtool import sensitive_paths

GRANT_PATH = 'tools/llmtool/workflow-grants.json'

# The committed rule file: Owner-approved CI option A of Issue #2787, the
# Linux CI test-shard change of Issue #4631 and the Linux CI pull-request
# base comparison change of Issue #4680.
CI_ISSUE = 2787
CI_OWNER_RECORD = ('https://github.com/davidcatcat/davidcattoolsproject/'
                   'issues/2787#issuecomment-7428044628')
CI_PATHS = ('.github/workflows/llmtool-linux-ci.yml',
            '.github/workflows/llmtool-mac-ci.yml')
LINUX_CI_ISSUE = 4631
LINUX_CI_OWNER_RECORD = ('https://github.com/davidcatcat/davidcattoolsproject/'
                         'issues/4631#issuecomment-7867378224')
LINUX_CI_PATHS = ('.github/workflows/llmtool-linux-ci.yml',)
PR_BASE_CI_ISSUE = 4680
PR_BASE_CI_OWNER_RECORD = ('https://github.com/davidcatcat/davidcattoolsproject/'
                           'issues/4680#issuecomment-7885329345')
PR_BASE_CI_PATHS = ('.github/workflows/llmtool-linux-ci.yml',)
EXPECTED_REAL_GRANTS = [
    {'issue': CI_ISSUE, 'owner_record_url': CI_OWNER_RECORD,
     'mode': mode, 'paths': list(CI_PATHS)}
    for mode in ('read', 'write')
] + [
    {'issue': LINUX_CI_ISSUE, 'owner_record_url': LINUX_CI_OWNER_RECORD,
     'mode': mode, 'paths': list(LINUX_CI_PATHS)}
    for mode in ('read', 'write')
] + [
    {'issue': PR_BASE_CI_ISSUE, 'owner_record_url': PR_BASE_CI_OWNER_RECORD,
     'mode': mode, 'paths': list(PR_BASE_CI_PATHS)}
    for mode in ('read', 'write')
]
EXPECTED_PARSED_REAL_GRANTS = (
    {(CI_ISSUE, mode, CI_PATHS) for mode in ('read', 'write')}
    | {(LINUX_CI_ISSUE, mode, LINUX_CI_PATHS) for mode in ('read', 'write')}
    | {(PR_BASE_CI_ISSUE, mode, PR_BASE_CI_PATHS) for mode in ('read', 'write')}
)
OTHER_WORKFLOW_PATHS = (
    '.github/workflows/ci.yml',
    '.github/workflows/llmtool-windows-ci.yml',
    '.github/workflows/release.yml',
)
PREFIX_SHARING_PATHS = (
    '.github/workflows/llmtool-linux-ci.yml/extra',
    '.github/workflows/llmtool-linux-ci.yml.bak',
    '.github/workflows/llmtool-linux-ci.yml.yml',
    '.github/workflows/llmtool-linux-ci.yaml',
    '.github/workflows/llmtool-linux-ci2.yml',
    '.github/workflows/llmtool-linux.yml',
    '.github/workflows/llmtool-linux',
    '.github/workflows/llmtool-mac-ci.yml/extra',
    '.github/workflows/llmtool-mac-ci.yml.bak',
    '.github/workflows/llmtool-mac-ci-extra.yml',
    '.github/workflows/llmtool-mac.yml',
    '.github/workflows/LLMTOOL-linux-ci.yml',
    '.github/workflows',
    '.github',
)


def _repository_git(repository, *arguments):
    """Run a read-only Git query in the real repository that holds this test."""
    return subprocess.run(
        ['git', '-C', str(repository), *arguments],
        check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=grant.GIT_TIMEOUT_SECONDS)


class WorkflowGrantTests(unittest.TestCase):
    ISSUE = 2281
    PATH = '.github/workflows/ci.yml'
    OWNER = ('https://github.com/davidcatcat/davidcattoolsproject/'
             'issues/2281#issuecomment-1')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self._git('init', '-q')

    def tearDown(self):
        self.temp.cleanup()

    def _git(self, *arguments):
        return subprocess.run(
            ['git', '-C', str(self.root),
             '-c', 'user.name=Workflow Grant Test',
             '-c', 'user.email=test@example.invalid',
             '-c', 'commit.gpgsign=false', *arguments],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _write(self, entries):
        path = self.root / GRANT_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema_version': 1, 'grants': entries}),
                        encoding='utf-8')

    def _commit(self, entries):
        self._write(entries)
        self._git('add', '--', GRANT_PATH)
        self._git('commit', '-q', '-m', 'fixture')
        return self._head()

    def _commit_raw(self, raw):
        path = self.root / GRANT_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        self._git('add', '--', GRANT_PATH)
        self._git('commit', '-q', '-m', 'fixture')
        return self._head()

    def _commit_without_grant_file(self):
        path = self.root / GRANT_PATH
        if path.exists():
            path.unlink()
        readme = self.root / 'README.md'
        readme.write_text('fixture\n', encoding='utf-8')
        self._git('add', '-A')
        self._git('commit', '-q', '-m', 'fixture')
        return self._head()

    def _head(self):
        return self._git('rev-parse', 'HEAD').stdout.decode('ascii').strip()

    def _entry(self, paths=None, issue=None, mode='write', owner=OWNER):
        return {
            'issue': self.ISSUE if issue is None else issue,
            'owner_record_url': owner,
            'mode': mode,
            'paths': list(paths or (self.PATH,)),
        }

    def _decide(self, base_commit, issue=None, path=None, mode='write'):
        return grant.evaluate_workflow_grant(
            base_commit=base_commit,
            issue=self.ISSUE if issue is None else issue,
            path=self.PATH if path is None else path,
            mode=mode,
            root=self.root)

    def test_real_rule_file_grants_only_issue_2787_4631_and_4680_ci_workflows(self):
        rule = json.loads(grant._grant_list_path().read_text(encoding='utf-8'))
        self.assertEqual(rule, {
            'schema_version': 1,
            'grants': EXPECTED_REAL_GRANTS,
        })

    def test_real_rule_file_passes_verifier_format_checks(self):
        parsed = grant._parse_grants(grant._grant_list_path().read_bytes())
        self.assertEqual(
            {(item.issue, item.mode, item.paths) for item in parsed},
            EXPECTED_PARSED_REAL_GRANTS)

    def _assert_ci_grant_answers(self, base_commit, root):
        def decide(issue, path, mode):
            return grant.evaluate_workflow_grant(
                base_commit=base_commit, issue=issue, path=path, mode=mode,
                root=root)

        grants = (
            (CI_ISSUE, CI_PATHS),
            (LINUX_CI_ISSUE, LINUX_CI_PATHS),
            (PR_BASE_CI_ISSUE, PR_BASE_CI_PATHS),
        )
        for mode in ('read', 'write'):
            for issue, paths in grants:
                for path in paths:
                    with self.subTest(granted=(issue, mode, path)):
                        decision = decide(issue, path, mode)
                        self.assertTrue(decision.allowed)
                        self.assertIs(decision.code, grant.WorkflowGrantCode.GRANTED)
        refused = []
        for mode in ('read', 'write'):
            for path in CI_PATHS:
                for issue in (CI_ISSUE - 1, CI_ISSUE + 1,
                              LINUX_CI_ISSUE - 1, LINUX_CI_ISSUE + 1,
                              PR_BASE_CI_ISSUE - 1, PR_BASE_CI_ISSUE + 1,
                              2281, 1):
                    refused.append(('other issue', issue, path, mode))
            for issue in (LINUX_CI_ISSUE, PR_BASE_CI_ISSUE):
                refused.append(('ungranted mac workflow', issue,
                                '.github/workflows/llmtool-mac-ci.yml', mode))
            for issue, _paths in grants:
                for path in OTHER_WORKFLOW_PATHS:
                    refused.append(('other workflow', issue, path, mode))
                for path in PREFIX_SHARING_PATHS:
                    refused.append(('shared prefix', issue, path, mode))
        for label, issue, path, mode in refused:
            with self.subTest(case=label, issue=issue, path=path, mode=mode):
                decision = decide(issue, path, mode)
                self.assertFalse(decision.allowed)
                self.assertIsNot(decision.code, grant.WorkflowGrantCode.GRANTED)

    def test_committed_rule_file_grants_issue_2787_4631_and_4680_ci_workflows(self):
        # The rule file under test is the committed blob at the real HEAD of
        # the repository that holds this test, not the working-tree file and
        # not a temporary copy. Nothing in the verifier is patched: it reads
        # that blob from the real Git object store at the real HEAD commit and
        # runs its base-commit check, parsing, format validation, symlink
        # check against the real repository root and matching unchanged. An
        # uncommitted working-tree edit therefore cannot make this test pass.
        repository = grant._repository_root()
        self.assertEqual(grant._grant_list_path(), repository / GRANT_PATH)
        if not (repository / '.git').exists():
            self.skipTest('repository checkout has no Git metadata')
        head = _repository_git(repository, 'rev-parse', '--verify',
                               'HEAD^{commit}').stdout.decode('ascii').strip()
        committed = _repository_git(
            repository, 'cat-file', 'blob', f'{head}:{GRANT_PATH}').stdout
        self.assertEqual(json.loads(committed.decode('utf-8')), {
            'schema_version': 1,
            'grants': EXPECTED_REAL_GRANTS,
        })
        self.assertEqual(
            {(item.issue, item.mode, item.paths)
             for item in grant._parse_grants(committed)},
            EXPECTED_PARSED_REAL_GRANTS)
        # The verifier itself reads the same committed blob at HEAD.
        self.assertEqual(grant._source_bytes(repository, head), committed)
        # root=None makes the verifier use the real repository root.
        self._assert_ci_grant_answers(head, None)

    def test_rule_file_content_grants_issue_2787_4631_and_4680_ci_workflows(self):
        commit = self._commit_raw(grant._grant_list_path().read_bytes())
        self._assert_ci_grant_answers(commit, self.root)

    def test_real_rule_file_is_an_exact_sensitive_path(self):
        self.assertTrue(
            sensitive_paths.is_sensitive('tools/llmtool/workflow-grants.json'))

    def test_exact_path_is_granted_for_issue_and_mode_only(self):
        commit = self._commit([
            self._entry(),
            self._entry(['.github/workflows/release.yml'], mode='read'),
        ])
        allowed = self._decide(commit)
        read_allowed = self._decide(
            commit, path='.github/workflows/release.yml', mode='read')
        cases = (
            ('wrong mode', self._decide(commit, mode='read')),
            ('wrong write path', self._decide(
                commit, path='.github/workflows/release.yml')),
            ('other path', self._decide(
                commit, path='.github/workflows/other.yml')),
            ('other issue', self._decide(commit, issue=self.ISSUE + 1)),
        )
        self.assertTrue(allowed.allowed)
        self.assertIs(allowed.code, grant.WorkflowGrantCode.GRANTED)
        self.assertTrue(read_allowed.allowed)
        self.assertIs(read_allowed.code, grant.WorkflowGrantCode.GRANTED)
        for label, decision in cases:
            with self.subTest(case=label):
                self.assertFalse(decision.allowed)
                self.assertIs(decision.code, grant.WorkflowGrantCode.GRANT_NOT_FOUND)

    def test_grant_source_is_bound_to_the_base_commit(self):
        first = self._commit([self._entry()])
        # An uncommitted working-tree edit must not change the answer.
        self._write([])
        self.assertTrue(self._decide(first).allowed)
        second = self._commit([])
        self.assertIs(self._decide(second).code,
                      grant.WorkflowGrantCode.GRANT_NOT_FOUND)
        self.assertTrue(self._decide(first).allowed)

    def test_invalid_base_commit_is_refused(self):
        commit = self._commit([self._entry()])
        with self.subTest(case='unknown commit'):
            decision = self._decide('0' * 40)
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_BASE_COMMIT_INVALID)
        for value in (None, '', 'a' * 39, 'A' * 40, 'g' * 40, 123, True):
            with self.subTest(value=value):
                decision = self._decide(value)
                self.assertFalse(decision.allowed)
                self.assertIs(decision.code,
                              grant.WorkflowGrantCode.GRANT_BASE_COMMIT_INVALID)
        self.assertTrue(self._decide(commit).allowed)

    def test_unavailable_git_source_is_refused(self):
        commit = self._commit([self._entry()])
        with patch.object(grant, '_git', side_effect=OSError('git missing')):
            decision = self._decide(commit)
        self.assertFalse(decision.allowed)
        self.assertIs(decision.code,
                      grant.WorkflowGrantCode.GRANT_SOURCE_UNAVAILABLE)

    def test_case_confusion_is_refused(self):
        commit = self._commit([self._entry(['.github/workflows/CI.yml'])])
        decision = self._decide(commit, path='.github/workflows/ci.yml')
        self.assertFalse(decision.allowed)
        self.assertIs(decision.code, grant.WorkflowGrantCode.GRANT_PATH_CONFUSION)

    def test_unicode_normalization_confusion_is_refused(self):
        commit = self._commit([
            self._entry(['.github/workflows/caf\u00e9.yml']),
        ])
        decision = self._decide(
            commit, path='.github/workflows/cafe\u0301.yml')
        self.assertFalse(decision.allowed)
        self.assertIs(decision.code, grant.WorkflowGrantCode.GRANT_PATH_INVALID)

    def test_duplicate_and_dot_components_are_refused(self):
        commit = self._commit([self._entry()])
        decisions = (
            self._decide(commit, path='.github//workflows/ci.yml'),
            self._decide(commit, path='.github/./workflows/ci.yml'),
            self._decide(commit,
                         path='.github/workflows/../workflows/ci.yml'),
            self._decide(commit, path='/github/workflows/ci.yml'),
        )
        for decision in decisions:
            with self.subTest(code=decision.code):
                self.assertFalse(decision.allowed)
                self.assertIs(decision.code,
                              grant.WorkflowGrantCode.GRANT_PATH_INVALID)

    def test_only_top_level_workflow_files_are_paths(self):
        bad_paths = (
            '.github/workflows/nested/ci.yml',
            '.github/workflows/ci',
            '.github/workflows/ci.yml.bak',
            '.github/workflows/.yml',
            '.github/workflows/ci.YML',
        )
        commit = self._commit([self._entry()])
        for path in bad_paths:
            with self.subTest(query=path):
                decision = self._decide(commit, path=path)
                self.assertFalse(decision.allowed)
                self.assertIs(decision.code,
                              grant.WorkflowGrantCode.GRANT_PATH_INVALID)
        for path in bad_paths:
            with self.subTest(entry=path):
                bad_commit = self._commit([self._entry([path])])
                decision = self._decide(bad_commit)
                self.assertFalse(decision.allowed)
                self.assertIs(decision.code,
                              grant.WorkflowGrantCode.GRANT_FILE_MALFORMED)

    def test_prefix_and_cross_path_are_refused(self):
        commit = self._commit([self._entry()])
        prefixed = self._decide(commit, path=self.PATH + '/extra')
        cross_path = self._decide(
            commit, path='.github/workflows/other.yml')
        directory_grant = self._decide(
            commit, path='.github/workflows')
        self.assertFalse(prefixed.allowed)
        self.assertIs(prefixed.code, grant.WorkflowGrantCode.GRANT_PATH_INVALID)
        self.assertFalse(cross_path.allowed)
        self.assertIs(cross_path.code, grant.WorkflowGrantCode.GRANT_NOT_FOUND)
        self.assertFalse(directory_grant.allowed)
        self.assertIs(directory_grant.code,
                      grant.WorkflowGrantCode.GRANT_PATH_INVALID)

    def test_symlinked_component_is_refused(self):
        commit = self._commit([self._entry()])
        target = self.root / 'target'
        (target / 'workflows').mkdir(parents=True)
        (target / 'workflows' / 'ci.yml').write_text(
            'name: ci\n', encoding='utf-8')
        (self.root / '.github').symlink_to(target, target_is_directory=True)
        decision = self._decide(commit)
        self.assertFalse(decision.allowed)
        self.assertIs(decision.code, grant.WorkflowGrantCode.GRANT_PATH_SYMLINK)

    def test_missing_and_malformed_grant_files_are_refused(self):
        valid_entry = self._entry()
        malformed = (
            ('bad json', b'{'),
            ('top level list', b'[]'),
            ('wrong version', {'schema_version': 2, 'grants': []}),
            ('boolean version', {'schema_version': True, 'grants': []}),
            ('grants not a list', {'schema_version': 1, 'grants': {}}),
            ('unknown top field', {'schema_version': 1, 'grants': [],
                                   'extra': 1}),
            ('unknown entry field', {'schema_version': 1, 'grants': [
                {**valid_entry, 'extra': 1}]}),
            ('missing mode', {'schema_version': 1, 'grants': [
                {key: value for key, value in valid_entry.items()
                 if key != 'mode'}]}),
            ('bad issue', {'schema_version': 1, 'grants': [
                {**valid_entry, 'issue': True}]}),
            ('bad mode', {'schema_version': 1, 'grants': [
                {**valid_entry, 'mode': 'admin'}]}),
            ('empty paths', {'schema_version': 1, 'grants': [
                {**valid_entry, 'paths': []}]}),
            ('bad entry path', {'schema_version': 1, 'grants': [
                {**valid_entry, 'paths': ['docs/ci.yml']}]}),
            ('duplicate grant', {'schema_version': 1, 'grants': [
                valid_entry, valid_entry]}),
            ('colliding paths', {'schema_version': 1, 'grants': [
                {**valid_entry,
                 'paths': [self.PATH, '.github/workflows/CI.yml']}]}),
        )
        missing = self._commit_without_grant_file()
        results = []
        for label, content in malformed:
            with self.subTest(case=label):
                raw = content if isinstance(content, bytes) else json.dumps(
                    content).encode('utf-8')
                results.append(self._decide(self._commit_raw(raw)))
        missing_decision = self._decide(missing)
        self.assertFalse(missing_decision.allowed)
        self.assertIs(missing_decision.code,
                      grant.WorkflowGrantCode.GRANT_FILE_MISSING)
        for decision in results:
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_FILE_MALFORMED)

    def test_owner_record_url_is_required(self):
        cases = (
            ('missing key', {key: value for key, value in self._entry().items()
                             if key != 'owner_record_url'}),
            ('empty', self._entry(owner='')),
            ('null', self._entry(owner=None)),
        )
        missing = []
        for label, entry in cases:
            with self.subTest(case=label):
                missing.append(self._decide(self._commit([entry])))
        invalid = []
        for value in ('owner-record', 'http://github.com/owner/record',
                      'https://github.com/'):
            with self.subTest(value=value):
                invalid.append(self._decide(
                    self._commit([self._entry(owner=value)])))
        for decision in missing:
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_OWNER_RECORD_MISSING)
        for decision in invalid:
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_OWNER_RECORD_INVALID)

    def test_invalid_issue_and_mode_are_refused(self):
        commit = self._commit([self._entry()])
        bad_issues = [
            grant.evaluate_workflow_grant(
                base_commit=commit, issue=value, path=self.PATH, mode='write',
                root=self.root)
            for value in (True, 0, -1, '2281', None)
        ]
        bad_modes = [
            grant.evaluate_workflow_grant(
                base_commit=commit, issue=self.ISSUE, path=self.PATH, mode=value,
                root=self.root)
            for value in ('', 'admin', None)
        ]
        for decision in bad_issues:
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_ISSUE_INVALID)
        for decision in bad_modes:
            self.assertFalse(decision.allowed)
            self.assertIs(decision.code,
                          grant.WorkflowGrantCode.GRANT_MODE_INVALID)


if __name__ == '__main__':
    unittest.main()
