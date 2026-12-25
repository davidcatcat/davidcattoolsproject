"""Tests for packed project guide pages and the read-only guide command (#2793)."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import llmtool
from llmtool import guide_cli, installed_package, user_config_plan
from llmtool.errors import LLMToolError


_TOOLS = Path(__file__).resolve().parents[1]
_NPM = _TOOLS / 'npm'
_GUIDE_PAGES = guide_cli.GUIDE_PAGES
_TITLE_PREFIX = 'Synthetic title for '
_PACKAGE_NAME = 'guide-fixture'
_PACKAGE_VERSION = '1.2.3'


def _load(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree = _load('_build_tree_guides_2793', _NPM / 'build_tree.py')
pack_manifest = _load('_pack_manifest_guides_2793', _NPM / 'pack_manifest.py')


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode('utf-8')
    path.write_bytes(data)


def _guide_bytes(page):
    title = _TITLE_PREFIX + page[:-3]
    return f'# {title}\n\nSynthetic guide body for {page}.\n'.encode('utf-8')


def _make_source_tree(base):
    repo = base / 'repo'
    src = repo / 'tools' / 'llmtool'
    _write(src / 'llmtool' / '__init__.py', '"""Synthetic package."""\n')
    for card in (
            'common-core.md', 'developer.md', 'reviewer.md',
            'formal-verdict.md', 'debug.md', 'debug-report.md'):
        _write(src / 'llmtool' / 'project_cards' / card, f'# Synthetic {card}\n')
    _write(src / 'scripts' / 'd6_worktree_lifecycle.py', '# synthetic lifecycle\n')
    _write(src / 'scripts' / 'claude_bg_dispatch.py', '# synthetic dispatch\n')
    treeguard = repo / 'tools' / 'treeguard' / 'treeguard'
    _write(treeguard / '__init__.py', '"""Synthetic TreeGuard."""\n')
    _write(treeguard / '__main__.py', 'raise SystemExit(0)\n')
    _write(src / 'policy.json', '{"schema_version": 1}\n')
    _write(
        src / 'pyproject.toml',
        '[project]\nname = "llmtool"\nversion = "0.1.0"\n',
    )
    for page in _GUIDE_PAGES:
        _write(repo / 'docs' / 'guides' / page, _guide_bytes(page))
    return src


def _git(repo, *args):
    proc = subprocess.run(
        ['git', '-C', str(repo),
         '-c', 'user.name=Guide Test',
         '-c', 'user.email=guide-test@example.invalid',
         '-c', 'commit.gpgsign=false',
         *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f'git {args[0]} failed: {proc.stderr}')
    return proc.stdout.strip()


def _commit_repo(repo, message):
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-q', '-m', message)
    return _git(repo, 'rev-parse', 'HEAD')


def _make_git_repo(base):
    repo = base / 'repo'
    src = _make_source_tree(base)
    _git(repo, 'init', '-q')
    commit = _commit_repo(repo, 'synthetic guide commit')
    return repo, src, commit


def _make_installed_tree(base):
    repo = base / 'repo'
    src = _make_source_tree(base)
    tree = base / 'tree'
    build_tree.build_tree(src, tree)
    _write(
        tree / 'package.json',
        json.dumps({'name': _PACKAGE_NAME, 'version': _PACKAGE_VERSION}),
    )
    digest = pack_manifest.write_manifest(str(tree))
    if len(digest) != 64:
        raise AssertionError(f'unexpected manifest result: {digest}')
    return repo, tree


def _make_checkout(base):
    repo = base / 'repo'
    _make_source_tree(base)
    return repo, repo / 'tools' / 'llmtool' / 'llmtool' / '__init__.py'


def _snapshot(root):
    found = {}
    for path in sorted(Path(root).rglob('*')):
        info = os.lstat(path)
        data = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        found[path.relative_to(root).as_posix()] = (info.st_mode, data)
    return found


class PackedGuidesBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def test_working_tree_build_holds_seven_pages_byte_for_byte(self):
        base = self.base / 'work'
        repo = base / 'repo'
        src = _make_source_tree(base)
        out = base / 'tree'

        written = build_tree.build_tree(src, out)

        packed = sorted(
            rel for rel in written if rel.startswith('python/llmtool/guides/')
        )
        self.assertEqual(
            packed,
            sorted('python/llmtool/guides/' + page for page in _GUIDE_PAGES),
        )
        for page in _GUIDE_PAGES:
            self.assertEqual(
                (out / 'python' / 'llmtool' / 'guides' / page).read_bytes(),
                (repo / 'docs' / 'guides' / page).read_bytes(),
            )

    def test_commit_build_holds_each_page_from_that_commit(self):
        base = self.base / 'commits'
        repo, src, first_commit = _make_git_repo(base)
        changed_page = 'ai-pm-for-your-project.md'
        changed_bytes = b'# Changed synthetic title\n\nChanged synthetic body.\n'
        _write(repo / 'docs' / 'guides' / changed_page, changed_bytes)

        first_out = base / 'first'
        build_tree.build_tree(src, first_out, commit=first_commit)
        for page in _GUIDE_PAGES:
            self.assertEqual(
                (first_out / 'python' / 'llmtool' / 'guides' / page).read_bytes(),
                _guide_bytes(page),
            )

        second_commit = _commit_repo(repo, 'change one guide page')
        second_out = base / 'second'
        build_tree.build_tree(src, second_out, commit=second_commit)
        for page in _GUIDE_PAGES:
            expected = changed_bytes if page == changed_page else _guide_bytes(page)
            self.assertEqual(
                (second_out / 'python' / 'llmtool' / 'guides' / page).read_bytes(),
                expected,
            )

    def test_missing_link_or_directory_for_a_guide_refuses_build(self):
        for case in ('missing', 'link', 'directory'):
            with self.subTest(case=case):
                base = self.base / ('working-' + case)
                repo = base / 'repo'
                src = _make_source_tree(base)
                target = repo / 'docs' / 'guides' / 'a13-github-checks.md'
                target.unlink()
                if case == 'link':
                    target.symlink_to('a13-first-project-task.md')
                elif case == 'directory':
                    target.mkdir()
                    _write(target / 'inside.txt', 'synthetic\n')
                out = base / 'tree'
                with self.assertRaises(build_tree.BuildTreeError):
                    build_tree.build_tree(src, out)
                self.assertFalse(out.exists())

        for case in ('missing', 'link'):
            with self.subTest(case='commit-' + case):
                base = self.base / ('commit-' + case)
                repo, src, _ = _make_git_repo(base)
                target = repo / 'docs' / 'guides' / 'a13-project-refusals.md'
                target.unlink()
                if case == 'link':
                    target.symlink_to('a13-first-project-task.md')
                commit = _commit_repo(repo, 'remove or link guide page')
                out = base / 'tree'
                with self.assertRaises(build_tree.BuildTreeError):
                    build_tree.build_tree(src, out, commit=commit)
                self.assertFalse(out.exists())


def _published_texts():
    """The README and every packed page as they are in this checkout."""
    guides = _TOOLS.parents[1] / 'docs' / 'guides'
    texts = {page: (guides / page).read_text(encoding='utf-8')
             for page in _GUIDE_PAGES}
    texts['README.md'] = (_NPM / 'README.md').read_text(encoding='utf-8')
    return texts


def _heading_anchors(text):
    """The heading links GitHub makes; a # line in a code block is no heading."""
    text = re.sub(r'^ *```.*?^ *```', '', text, flags=re.MULTILINE | re.DOTALL)
    anchors = set()
    for heading in re.findall(r'^#{1,6} (.+)$', text, re.MULTILINE):
        base = re.sub(r'[^\w\- ]', '', heading.strip().lower()).replace(' ', '-')
        anchor, number = base, 0
        while anchor in anchors:
            number += 1
            anchor = f'{base}-{number}'
        anchors.add(anchor)
    return anchors


class GuidePageLinkTests(unittest.TestCase):
    def test_packed_pages_link_only_to_packed_pages_or_the_web(self):
        texts = _published_texts()
        for page in _GUIDE_PAGES:
            for target in re.findall(r'\[[^\]\n]+\]\(([^)\s]+)\)', texts[page]):
                # A regular expression quoted in a page is no link.
                if target.startswith(('https://', '?:')):
                    continue
                with self.subTest(page=page, target=target):
                    name, _, anchor = target.partition('#')
                    name = name[2:] if name.startswith('./') else name or page
                    self.assertIn(name, _GUIDE_PAGES)
                    if anchor:
                        self.assertIn(anchor, _heading_anchors(texts[name]))


class GuidePageTextTests(unittest.TestCase):
    def test_no_page_holds_a_note_that_is_no_help_to_a_user(self):
        notes = {
            'pull request number': r'(?i)\bpull\s+requests?\s+#?\d{4}\b|\bPR #?\d{4}\b'
                                   r'|/pull/\d{4}\b|#\d{4}\b',
            # A refusal code that contains the word stays.
            'UNKNOWN as a heading or an answer': r'(?<![\w*])UNKNOWN(?![\w*])',
            'no next step': r'(?i)\bno (?:other |further |per-code |specific )?'
                            r'(?:next step|step|user action)\b[^.;|]*\b(?:shown|seen)\b',
        }
        for page, text in _published_texts().items():
            for note, pattern in notes.items():
                with self.subTest(page=page, note=note):
                    self.assertEqual(re.findall(pattern, text), [])

    def test_smallest_setup_input_of_the_install_guide_is_accepted(self):
        text = _published_texts()['install-guide.md']
        document = re.search(
            r'\*\*Smallest user-config input document.*?```json\n(.*?)```',
            text, re.DOTALL).group(1)
        with tempfile.TemporaryDirectory() as temp:
            home = str(Path(temp).resolve())
            plan = user_config_plan.build_user_config_plan(
                document.encode('utf-8'), env={}, home=home)
            self.assertIsNotNone(plan)
            self.assertEqual(os.listdir(home), [])

    def test_reviewer_not_allowed_is_explained(self):
        texts = _published_texts()
        rows = re.findall(r'^\| `REVIEWER_NOT_ALLOWED` \|.*$',
                          texts['a13-project-refusals.md'], re.MULTILINE)
        self.assertEqual(len(rows), 1)
        for part in ('codex-reviewer', 'claude-reviewer', 'worker-dispatch.json',
                     'single-ai-mode.json', 'not_required'):
            self.assertIn(part, rows[0])
        for page in ('a13-first-project-task.md', 'ai-pm-for-your-project.md'):
            self.assertIn('REVIEWER_NOT_ALLOWED', texts[page])


class GuideCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()

    def _assert_installed_list_and_pages(self, tree):
        package_file = tree / 'python' / 'llmtool' / '__init__.py'
        before = _snapshot(tree)
        with patch.object(llmtool, '__file__', str(package_file)), \
                patch('subprocess.run',
                      side_effect=AssertionError('program started')), \
                patch('subprocess.Popen',
                      side_effect=AssertionError('program started')):
            out = io.StringIO()
            code = guide_cli.run_guide(SimpleNamespace(name=None), stdout=out)
            self.assertEqual(code, 0)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), len(_GUIDE_PAGES))
            for line, page in zip(lines, _GUIDE_PAGES):
                self.assertIn(page, line)
                self.assertIn(_TITLE_PREFIX + page[:-3], line)

            for page in _GUIDE_PAGES:
                for given in (page, page[:-3]):
                    with self.subTest(page=page, given=given):
                        shown = io.StringIO()
                        code = guide_cli.run_guide(
                            SimpleNamespace(name=given), stdout=shown
                        )
                        self.assertEqual(code, 0)
                        self.assertEqual(
                            shown.getvalue(), _guide_bytes(page).decode('utf-8')
                        )
        self.assertEqual(_snapshot(tree), before)

    def test_installed_tree_lists_and_prints_every_page(self):
        _, tree = _make_installed_tree(self.base / 'installed')
        self._assert_installed_list_and_pages(tree)

    def test_checkout_lists_and_prints_every_page(self):
        _, package_file = _make_checkout(self.base / 'checkout')
        with patch.object(llmtool, '__file__', str(package_file)):
            out = io.StringIO()
            code = guide_cli.run_guide(SimpleNamespace(name=None), stdout=out)
            self.assertEqual(code, 0)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), len(_GUIDE_PAGES))
            for line, page in zip(lines, _GUIDE_PAGES):
                self.assertIn(page, line)
                self.assertIn(_TITLE_PREFIX + page[:-3], line)

            for page in _GUIDE_PAGES:
                for given in (page, page[:-3]):
                    with self.subTest(page=page, given=given):
                        shown = io.StringIO()
                        code = guide_cli.run_guide(
                            SimpleNamespace(name=given), stdout=shown
                        )
                        self.assertEqual(code, 0)
                        self.assertEqual(
                            shown.getvalue(), _guide_bytes(page).decode('utf-8')
                        )

    def test_changed_or_missing_packed_page_is_refused_without_output(self):
        # A changed or missing packed page leaves the verified package not FRESH,
        # so installed_package refuses with the present identity code.
        expected_code = installed_package.LLMTOOL_ARTIFACT_IDENTITY_MISMATCH
        for case in ('changed', 'missing'):
            with self.subTest(case=case):
                _, tree = _make_installed_tree(self.base / case)
                page = _GUIDE_PAGES[0]
                target = tree / 'python' / 'llmtool' / 'guides' / page
                if case == 'changed':
                    target.write_bytes(b'# Changed synthetic page\n')
                else:
                    target.unlink()
                package_file = tree / 'python' / 'llmtool' / '__init__.py'
                with patch.object(llmtool, '__file__', str(package_file)):
                    out = io.StringIO()
                    with self.assertRaises(LLMToolError) as caught:
                        guide_cli.run_guide(
                            SimpleNamespace(name=page), stdout=out
                        )
                    err = caught.exception
                    self.assertEqual(err.completion_code, expected_code)
                    self.assertEqual(out.getvalue(), '')
                    self.assertIn(expected_code, str(err))

                    listed = io.StringIO()
                    with self.assertRaises(LLMToolError) as caught_list:
                        guide_cli.run_guide(
                            SimpleNamespace(name=None), stdout=listed
                        )
                    self.assertEqual(
                        caught_list.exception.completion_code, expected_code
                    )
                    self.assertEqual(listed.getvalue(), '')

        # A package that was verified before its page changed gives the packed
        # file code from installed_package; the command passes it through.
        _, tree = _make_installed_tree(self.base / 'packed-read')
        package_file = tree / 'python' / 'llmtool' / '__init__.py'
        for code in (installed_package.PACKED_FILE_CHANGED,
                     installed_package.PACKED_FILE_MISSING):
            with self.subTest(read_code=code):
                error = LLMToolError(code)
                error.completion_code = code
                with patch.object(llmtool, '__file__', str(package_file)), \
                        patch.object(
                            installed_package, 'read_packed_file',
                            side_effect=error):
                    out = io.StringIO()
                    with self.assertRaises(LLMToolError) as caught:
                        guide_cli.run_guide(
                            SimpleNamespace(name=_GUIDE_PAGES[0]), stdout=out
                        )
                self.assertEqual(caught.exception.completion_code, code)
                self.assertEqual(out.getvalue(), '')

    def test_unknown_name_is_refused_with_hint_and_opens_no_file(self):
        names = (
            'unknown',
            'a13-install-guide-draft',
            'a13-install-guide-draft.md',
            'unknown.md',
            '../ai-pm-for-your-project.md',
            'docs/guides/ai-pm-for-your-project.md',
            'ai-pm-for-your-project.txt',
            '',
            'a13-first-project-task.md/',
        )
        for name in names:
            with self.subTest(name=name):
                with patch.object(
                        installed_package, 'installed_package',
                        side_effect=AssertionError('package consulted')), \
                        patch('builtins.open',
                              side_effect=AssertionError('file opened')), \
                        patch.object(
                            guide_cli.os, 'open',
                            side_effect=AssertionError('file opened')):
                    out = io.StringIO()
                    with self.assertRaises(LLMToolError) as caught:
                        guide_cli.run_guide(
                            SimpleNamespace(name=name), stdout=out
                        )
                err = caught.exception
                self.assertEqual(err.completion_code, guide_cli.GUIDE_UNKNOWN)
                self.assertEqual(out.getvalue(), '')
                self.assertIn(guide_cli.GUIDE_UNKNOWN, str(err))
                self.assertIn('llmtool guide', str(err))

    def test_cli_dispatches_guide_read_only_without_config(self):
        _, package_file = _make_checkout(self.base / 'cli')
        with patch.object(llmtool, '__file__', str(package_file)), \
                patch('llmtool.cli.resolve_config',
                      side_effect=AssertionError('config read')), \
                patch('llmtool.source_freshness.require_fresh_source',
                      side_effect=AssertionError('freshness checked')):
            parser = guide_cli_parser()
            self.assertEqual(parser.parse_args(['guide']).command, 'guide')
            self.assertEqual(
                parser.parse_args(['guide', 'a13-first-project-task']).name,
                'a13-first-project-task',
            )

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = _cli_main(['guide', 'a13-project-refusals'])
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), '')
            self.assertEqual(
                out.getvalue(),
                _guide_bytes('a13-project-refusals.md').decode('utf-8'),
            )

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = _cli_main(['guide', 'install-guide'])
            self.assertEqual((code, err.getvalue()), (0, ''))
            self.assertEqual(
                out.getvalue(), _guide_bytes('install-guide.md').decode('utf-8'))

            listed, err = io.StringIO(), io.StringIO()
            with redirect_stdout(listed), redirect_stderr(err):
                code = _cli_main(['guide'])
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), '')
            lines = listed.getvalue().splitlines()
            self.assertEqual(len(lines), len(_GUIDE_PAGES))
            for page in _GUIDE_PAGES:
                self.assertTrue(any(page in line for line in lines))

            bad_out, bad_err = io.StringIO(), io.StringIO()
            with redirect_stdout(bad_out), redirect_stderr(bad_err):
                code = _cli_main(['guide', '../a13-github-checks.md'])
            self.assertEqual(code, 1)
            self.assertEqual(bad_out.getvalue(), '')
            self.assertIn(guide_cli.GUIDE_UNKNOWN, bad_err.getvalue())
            self.assertIn('llmtool guide', bad_err.getvalue())


def guide_cli_parser():
    from llmtool.cli import parser_for_cli
    return parser_for_cli()


def _cli_main(argv):
    from llmtool.cli import main
    return main(argv)


if __name__ == '__main__':
    unittest.main()
