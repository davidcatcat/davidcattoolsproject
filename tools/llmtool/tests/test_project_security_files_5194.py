"""#5194: the files a user's own project names for a security review.

``MergeTests`` runs the real merge step of a made-up project with GitHub and
the registered settings as stand-ins. ``SettingsTests`` keeps real settings
files in a temporary home, changes them with the real settings update and asks
the real decision. No network and no credential-shaped string.
"""

import hashlib
import json
import os
import unittest
from unittest import mock

from llmtool import own_repository_trust, project_settings_update as update
from llmtool import project_listing, review_result, trust

import test_project_publish_advance_2793 as base
from test_project_security_gate_2793 import LISTED, PR, REQUIRED, UNKNOWN, _Gate
from test_trust import TrustFixture

NAMED = ('src/sign_in.py', '.github/workflows/')
HEAD = 'a' * 40
KEY = 'alpha'


def _entry(filename, status='modified', previous=None):
    entry = {'filename': filename, 'status': status}
    return entry if previous is None else dict(entry, previous_filename=previous)


class MergeTests(_Gate):
    def test_a_named_file_needs_a_pass_before_the_merge(self):
        self.settings.security_files = NAMED
        for entry in (_entry('src/sign_in.py'),
                      _entry('src/sign_in.py', 'removed'),
                      _entry('.github/workflows/deep/build.yml', 'added'),
                      _entry('notes.txt', 'renamed', 'src/sign_in.py'),
                      _entry('.github/workflows/build.yml', 'renamed', 'notes.txt')):
            with self.subTest(entry=entry):
                self.files = [_entry('notes.txt'), entry]
                self.new_task()
                self.assertIn("a file that the project's settings name",
                              self.assert_refused(REQUIRED)['message'])
                self.security_review()
                self.assert_merges()

    def test_a_file_that_is_not_named_merges(self):
        self.settings.security_files = NAMED
        # The last file looks like settings of the project; it is only a file.
        self.files = [_entry(name) for name in (
            'src/sign_in.py.txt', 'lib/src/sign_in.py', 'src/sign_in.py/other',
            '.github/workflows.md', 'docs/.github/workflows/build.yml', LISTED,
            '.config/llmtool/projects/example-project/trust.json')]
        self.assert_merges()

    def test_a_rule_file_needs_the_review_whatever_the_field_holds(self):
        self.files = [_entry('.claude/skills/build/SKILL.md')]
        for named in ((), NAMED):
            with self.subTest(named=named):
                self.settings.security_files = named
                self.new_task()
                self.assert_refused(REQUIRED)

    def test_refused_settings_stop_the_merge_also_after_a_pass(self):
        self.load.side_effect = trust.TrustError('PROJECT_TRUST_DIGEST_MISMATCH')
        self.assert_refused(UNKNOWN)
        self.security_review()
        self.assert_refused(UNKNOWN)
        # Settings of another project are not those of the Task's project.
        self.load.side_effect = None
        self.settings.project_id = 'other-project'
        self.assert_refused(UNKNOWN)


class SettingsTests(TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for patcher in (
                mock.patch.dict(os.environ, {
                    'HOME': str(self.home), trust.PROJECT_ENV: KEY,
                    'XDG_CONFIG_HOME': str(self.config),
                    'XDG_STATE_HOME': str(self.home / '.local' / 'state')}),
                mock.patch.object(trust.pwd, 'getpwuid',
                                  return_value=mock.Mock(pw_dir=str(self.home))),
                mock.patch.object(own_repository_trust, 'load_own_repository_trust',
                                  return_value=mock.Mock(
                                      canonical_root=str(self.home / 'llmtool-own'),
                                      repository={'slug': base.OWN_SLUG}))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config_path = self.home / 'update.json'
        self.registry = self.trust_dir / 'registry.json'
        folder = self.trust_dir / 'projects' / KEY
        folder.parent.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        self.settings = folder / 'trust.json'
        self.document = dict(
            self.data, project_id=KEY,
            repository={'slug': 'example/alpha', 'allowed_origins': [
                'https://github.com/example/alpha.git']},
            repository_identity={'host': 'github.com', 'repository_id': 12},
            root_identity={name: {'device': 1, 'inode': 2}
                           for name in ('canonical_root', 'git_dir')},
            target_branch='main', github_identity={'login': 'example', 'user_id': 3},
            permissions=dict.fromkeys(('worktree_write', 'branch_push', 'pull_request_write',
                                       'issue_write', 'merge'), False),
            checks=[], ci_trust=None)
        self.register(self.document)

    def write(self, path, value):
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return raw

    def register(self, document):
        raw = self.write(self.settings, document)
        self.write(self.registry, {
            'schema_version': 1, 'legacy_migration': None,
            'projects': {KEY: {'trust_sha256': hashlib.sha256(raw).hexdigest()}}})

    def plan(self, value):
        self.write(self.config_path, {'security_files': value})
        return update.build_settings_update_plan(
            KEY, str(self.config_path), home=str(self.home))

    def set(self, value):
        plan = self.plan(value)
        update.commit_settings_update_plan(
            plan, plan.plan_digest, str(self.config_path), home=str(self.home))
        return plan.text.splitlines()

    def required(self, *names):
        """The decision of a new command, which reads the settings again."""
        trust._TRUST_CACHE = None
        return review_result.security_required(
            {'project_id': KEY}, PR, HEAD, github_get=lambda path: (
                [_entry(name) for name in names] if '/files?' in path else
                {'number': PR, 'head': {'sha': HEAD}}))

    def row(self):
        return project_listing.list_projects(
            json.loads(self.registry.read_bytes()), {KEY: self.settings.read_bytes()})[0]

    def test_the_update_sets_changes_and_empties_the_field(self):
        for declared in ({}, {'data_class': 'INTERNAL', 'allowed_providers': ['claude']}):
            with self.subTest(declared=declared):
                self.register({**self.document, **declared})
                row = self.row()
                self.assertEqual(row.status, project_listing.OK)
                self.assertIs(self.required('src/sign_in.py'), False)
                before = '(not set)'
                for value, first, second in ((['src/sign_in.py'], True, False),
                                             (['deploy/'], False, True),
                                             ([], False, False)):
                    after = json.dumps(value)
                    lines = self.set(value)
                    self.assertIn('security_files before=' + before, lines)
                    self.assertIn('security_files after=' + after, lines)
                    before = after
                    self.assertIs(self.required('src/sign_in.py'), first)
                    self.assertIs(self.required('deploy/run.sh'), second)
                    self.assertIs(self.required('AGENTS.md'), True)
                    self.assertEqual(self.row(), row)

    def test_a_wrong_entry_is_refused_and_nothing_is_written(self):
        files = (self.settings, self.registry)
        before = [path.read_bytes() for path in files]
        for value in (None, 'src/', {}, [1], [''], ['/'], ['/etc/hosts'], ['..'],
                      ['src/../other'], ['../other/'], ['src\\sign_in.py'],
                      ['src/', 'notes.txt', 'src/'], ['./src/'], ['src//sign_in.py']):
            with self.subTest(value=value):
                with self.assertRaises(update.SettingsUpdateError) as caught:
                    self.plan(value)
                self.assertEqual(caught.exception.code, 'TRUST_SCHEMA_INVALID')
                self.assertEqual([path.read_bytes() for path in files], before)
                self.assertEqual(sorted(os.listdir(self.settings.parent)), ['trust.json'])
        # The same file, registered as it is, is refused by every reader.
        self.register(dict(self.document, security_files=['../other']))
        self.assertEqual(self.row().status, 'TRUST_SCHEMA_INVALID')
        self.assertIsNone(self.required('notes.txt'))

    def test_settings_that_are_not_the_registered_ones_decide_nothing(self):
        self.set(['src/'])
        self.write(self.settings, self.document)
        self.assertIsNone(self.required('src/sign_in.py'))
        self.settings.unlink()
        self.assertIsNone(self.required('notes.txt'))


if __name__ == '__main__':
    unittest.main()
