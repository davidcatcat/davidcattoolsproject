"""#3369: read-only classification of pull request conflicts against main."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from llmtool import pr_conflict
from llmtool.errors import LLMToolError


class Repo:
    def __init__(self, case):
        temp = tempfile.TemporaryDirectory()
        case.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'work'
        self.root.mkdir()
        home = self.base / 'home'
        home.mkdir()
        config = self.base / 'xdg-config'
        config.mkdir()
        state = self.base / 'xdg-state'
        state.mkdir()
        self.env = dict(
            os.environ,
            HOME=str(home),
            XDG_CONFIG_HOME=str(config),
            XDG_STATE_HOME=str(state),
            GIT_CONFIG_GLOBAL='/dev/null',
            GIT_CONFIG_NOSYSTEM='1',
            GIT_TERMINAL_PROMPT='0',
            GIT_AUTHOR_NAME='test',
            GIT_AUTHOR_EMAIL='test@example.invalid',
            GIT_COMMITTER_NAME='test',
            GIT_COMMITTER_EMAIL='test@example.invalid',
        )
        self.git('init', '-q', '-b', 'main')

    def git(self, *args):
        result = subprocess.run(
            ['git', *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True)
        if result.returncode != 0:
            raise AssertionError(result.stderr.decode('utf-8', 'replace'))
        return result.stdout.decode('utf-8', 'strict').strip()

    def write(self, path, data):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def remove(self, path):
        (self.root / path).unlink()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def checkout(self, *args):
        self.git('checkout', '-q', *args)


def _files(base, *, skip_git=False):
    found = {}
    for directory, names, filenames in os.walk(base):
        names.sort()
        filenames.sort()
        if skip_git and Path(directory) == base and '.git' in names:
            names.remove('.git')
        for name in names + filenames:
            path = Path(directory) / name
            relative = path.relative_to(base).as_posix()
            if path.is_symlink():
                found[relative] = ('link', os.readlink(path))
            elif path.is_dir():
                found[relative] = ('dir',)
            elif path.is_file():
                found[relative] = ('file', path.read_bytes())
    return found


def _repository_state(root):
    git_dir = root / '.git'
    packed = git_dir / 'packed-refs'
    return {
        'refs': _files(git_dir / 'refs'),
        'head': (git_dir / 'HEAD').read_bytes(),
        'packed_refs': packed.read_bytes() if packed.exists() else None,
        'index': (git_dir / 'index').read_bytes() if (git_dir / 'index').exists() else None,
        'worktree': _files(root, skip_git=True),
        'objects': _files(git_dir / 'objects'),
    }


class PRConflictTests(unittest.TestCase):
    def assert_unchanged(self, repo, action):
        before = _repository_state(repo.root)
        result = action()
        self.assertEqual(_repository_state(repo.root), before)
        return result

    def classify(self, repo, head, main):
        return self.assert_unchanged(
            repo, lambda: pr_conflict.classify(str(repo.root), head, main))

    def refusal(self, repo, head, main):
        before = _repository_state(repo.root)
        with self.assertRaises(LLMToolError) as caught:
            pr_conflict.classify(str(repo.root), head, main)
        self.assertEqual(_repository_state(repo.root), before)
        self.assertEqual(caught.exception.code, pr_conflict.REFUSAL_CODE)
        self.assertEqual(caught.exception.completion_code, pr_conflict.REFUSAL_CODE)
        return caught.exception

    def test_one_file_of_each_kind(self):
        repo = Repo(self)
        repo.write('conflict.txt', b'line one\nbase\n')
        repo.write('clean.txt', b'first\nbase\nlast\n')
        repo.write('head_only.txt', b'base\n')
        repo.write('main_only.txt', b'base\n')
        repo.write('untouched.txt', b'base\n')
        base = repo.commit('base')
        repo.write('conflict.txt', b'line one\nmain change\n')
        repo.write('clean.txt', b'first\nbase\nmain last\n')
        repo.write('main_only.txt', b'main changed\n')
        main = repo.commit('main')
        repo.checkout('-b', 'head', base)
        repo.write('conflict.txt', b'line one\nhead change\n')
        repo.write('clean.txt', b'head first\nbase\nlast\n')
        repo.write('head_only.txt', b'head changed\n')
        head = repo.commit('head')
        self.assertEqual(
            self.classify(repo, head, main),
            (['conflict.txt'], ['clean.txt'], ['head_only.txt']))
        repo.checkout('main')
        self.assertEqual(
            self.classify(repo, head, main),
            (['conflict.txt'], ['clean.txt'], ['head_only.txt']))

    def test_deleted_file_against_changed_file(self):
        for head_deletes in (True, False):
            with self.subTest(head_deletes=head_deletes):
                repo = Repo(self)
                repo.write('gone.txt', b'base\n')
                base = repo.commit('base')
                if head_deletes:
                    repo.write('gone.txt', b'main changed\n')
                    main = repo.commit('main')
                    repo.checkout('-b', 'head', base)
                    repo.remove('gone.txt')
                    head = repo.commit('head')
                else:
                    repo.remove('gone.txt')
                    main = repo.commit('main')
                    repo.checkout('-b', 'head', base)
                    repo.write('gone.txt', b'head changed\n')
                    head = repo.commit('head')
                self.assertEqual(
                    self.classify(repo, head, main), (['gone.txt'], [], []))

    def test_new_file_on_both_sides_with_other_content(self):
        repo = Repo(self)
        repo.write('base.txt', b'base\n')
        base = repo.commit('base')
        repo.write('added.txt', b'main content\n')
        main = repo.commit('main')
        repo.checkout('-b', 'head', base)
        repo.write('added.txt', b'head content\n')
        head = repo.commit('head')
        self.assertEqual(
            self.classify(repo, head, main), (['added.txt'], [], []))

    def test_head_without_conflict(self):
        repo = Repo(self)
        repo.write('both.txt', b'first\nbase\nlast\n')
        repo.write('head_only.txt', b'base\n')
        base = repo.commit('base')
        repo.write('both.txt', b'first\nbase\nmain last\n')
        main = repo.commit('main')
        repo.checkout('-b', 'head', base)
        repo.write('both.txt', b'head first\nbase\nlast\n')
        repo.write('head_only.txt', b'head changed\n')
        head = repo.commit('head')
        self.assertEqual(
            self.classify(repo, head, main),
            ([], ['both.txt'], ['head_only.txt']))

    def test_missing_commit_is_refused(self):
        repo = Repo(self)
        repo.write('base.txt', b'base\n')
        base = repo.commit('base')
        repo.write('base.txt', b'main\n')
        main = repo.commit('main')
        repo.checkout('-b', 'head', base)
        repo.write('base.txt', b'head\n')
        head = repo.commit('head')
        self.refusal(repo, head, 'f' * 40)
        self.refusal(repo, 'f' * 40, main)
        self.refusal(repo, head, 'not-a-commit-id')

    def test_no_common_base_is_refused(self):
        repo = Repo(self)
        repo.write('main.txt', b'main\n')
        main = repo.commit('main')
        repo.checkout('--orphan', 'isolated')
        repo.git('rm', '-q', '-rf', '.')
        repo.write('isolated.txt', b'head\n')
        head = repo.commit('isolated')
        self.refusal(repo, head, main)

    def test_multiple_common_bases_are_refused(self):
        repo = Repo(self)
        repo.write('shared.txt', b'base\n')
        base = repo.commit('base')
        repo.checkout('-b', 'left', base)
        repo.write('shared.txt', b'left\n')
        left = repo.commit('left')
        repo.checkout('-b', 'right', base)
        repo.write('shared.txt', b'right\n')
        right = repo.commit('right')
        repo.checkout('left')
        repo.checkout('--detach')
        repo.git('merge', '-q', '--no-edit', '-s', 'ours', 'right')
        head = repo.git('rev-parse', 'HEAD')
        repo.checkout('right')
        repo.git('merge', '-q', '--no-edit', '--no-ff', '-s', 'ours', 'left')
        main = repo.git('rev-parse', 'HEAD')
        self.assertEqual(
            sorted(repo.git('merge-base', '--all', head, main).splitlines()),
            sorted([left, right]))
        self.refusal(repo, head, main)

    def test_invalid_utf8_path_is_refused(self):
        repo = Repo(self)
        repo.write('base.txt', b'base\n')
        base = repo.commit('base')
        repo.write('main.txt', b'main\n')
        main = repo.commit('main')
        repo.checkout('-b', 'head', base)
        blob = subprocess.run(
            ['git', 'hash-object', '-w', '--stdin'], cwd=repo.root, env=repo.env,
            input=b'head\n', capture_output=True, check=True).stdout.decode('ascii').strip()
        subprocess.run(
            [b'git', b'update-index', b'--add', b'--cacheinfo',
             b'100644', blob.encode('ascii'), b'bad\xff-name'],
            cwd=repo.root, env=repo.env, stdin=subprocess.DEVNULL,
            capture_output=True, check=True)
        repo.git('commit', '-q', '-m', 'head')
        head = repo.git('rev-parse', 'HEAD')
        self.assertRegex(head, r'^[0-9a-f]{40}$')
        tree = subprocess.run(
            ['git', 'ls-tree', '-z', head], cwd=repo.root, env=repo.env,
            stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout
        entries = {}
        for record in tree.split(b'\x00'):
            if record:
                meta, name = record.split(b'\t', 1)
                entries[name] = meta
        self.assertEqual(
            entries.get(b'bad\xff-name'),
            b'100644 blob ' + blob.encode('ascii'))
        self.assertEqual(self.classify(repo, base, main), ([], [], []))
        self.refusal(repo, head, main)


if __name__ == '__main__':
    unittest.main()
