"""#369 PR-10a guard: production Python gains no new Owner-specific literal.

Scans every ``.py`` file under ``tools/llmtool/llmtool``,
``tools/llmtool/scripts``, ``tools/llmtool/npm`` and
``tools/treeguard/treeguard`` plus ``tools/llmtool/llmtool.py``, the skill
files packed by ``npm/build_tree.py``, ``npm/bin/llmtool.js`` and
``npm/package.json``.
``tests/``, ``eval/`` and ``build/`` are not scanned. Files are located from
this test file, never from the cwd or HOME. The test reads no trust.json,
starts no subprocess and uses no network. Only the separate fingerprint
cross-check reads owner anchors through the reader.

Today's hits sit on an exact, labelled allowlist. A new hit fails, and so does
an allowlist entry that no longer matches any line. The list only shrinks,
apart from llmtool's public name and repository in ``npm/package.json``
and the public release URL of the API Agent Gateway used by llmtool.
"""

import hashlib
import re
import unittest
from pathlib import Path

from llmtool import owner_anchors


# In reader order (owner, AI). The scan never depends on local configuration.
_LOGIN_FINGERPRINTS = (
    (11, 'c7f8f3271beb0f6dd2e4eb6aa9d23ed734b680aae295e402d9a46b97c140af61'),
    (14, 'bbe19f650d66c7422364d4ee64786b70599ed455a537d9c8a98983d8b8669648'),
)


_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
_REPO_PREFIX = 'tools/llmtool/'
_TREEGUARD_REPO_PREFIX = 'tools/treeguard/treeguard/'
_SCAN_DIRS = ('llmtool', 'scripts')
_NPM_PYTHON_DIR = 'npm'
_SCAN_FILES = ('llmtool.py',)
_SKIP_PARTS = frozenset(('__pycache__',))
# Packed skill and project-card files use the same patterns as npm/build_tree.py, not a name list.
_PACKED_SKILL_GLOB = 'llmtool/skills/*/SKILL.md'
_PACKED_PROJECT_CARD_GLOB = 'llmtool/project_cards/*.md'
# Other files packed into the npm package. policy.json is also packed by
# npm/build_tree.py, but another guard covers it, so it is left out here.
_NPM_FILES = ('npm/bin/llmtool.js', 'npm/package.json')

# Hit rules. Each matches a concrete Owner-specific literal on one line.
_STATIC_RULES = (
    # An Owner home path.
    re.compile(r'/Users/|/home/'),
    # A concrete GitHub repository URL or SSH origin: github.com (also the
    # regex spelling github\.com) followed by a literal owner/name.
    re.compile(r'github\\*\.com[/:][A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'),
    # A fixed issue reference: issues/ followed by a digit or by a regex
    # alternation group of issue numbers.
    re.compile(r'issues/(?:[0-9]|\(\?:)'),
    # A runner name.
    re.compile(r'-self-runner|-self-action'),
)

RETAIN_RELEASE_REFS = 'RETAIN_RELEASE_REFS'
LABELS = frozenset((RETAIN_RELEASE_REFS,))

# Exact (repository-relative path, stripped line text) -> label.
_WORKER_DISPATCH = 'tools/llmtool/llmtool/worker_dispatch.py'
_GITHUB_IDENTITY = 'tools/llmtool/llmtool/github_identity.py'
_D6_LIFECYCLE = 'tools/llmtool/scripts/d6_worktree_lifecycle.py'
_PACKAGE_JSON = 'tools/llmtool/npm/package.json'

ALLOWLIST = {
    (_D6_LIFECYCLE,
     r'r"https://github\.com/" + re.escape(trust["slug"]) + r"/issues/(?:" +'):
        RETAIN_RELEASE_REFS,
    # The public name and the public repository of the product.
    (_PACKAGE_JSON, '"name": "@davidcatcat/llmtool",'): RETAIN_RELEASE_REFS,
    (_PACKAGE_JSON, '"url": "git+https://github.com/davidcatcat/llmtool.git"'):
        RETAIN_RELEASE_REFS,
    # The gateway publisher hosts the release wheel for all llmtool users.
    ('tools/llmtool/llmtool/developer_routes/gw_agent.py',
     "f'https://github.com/davidcatcat/api-agent-gateway/releases/download/v{GATEWAY_VERSION}/'"):
        RETAIN_RELEASE_REFS,
}


def _fingerprint(login):
    return len(login), hashlib.sha256(login.lower().encode('utf-8')).hexdigest()


def _login_hit(line, fingerprints):
    for length, digest in fingerprints:
        for start in range(len(line) - length + 1):
            window = line[start:start + length]
            if _fingerprint(window)[1] == digest:
                return True
    return False


def find_hits(text, fingerprints):
    """Return ``[(line_number, stripped_line)]`` for Owner-specific literals.

    A plain function on text: no file, environment or trust access.
    """
    hits = []
    for number, line in enumerate(text.split('\n'), 1):
        if (any(rule.search(line) for rule in _STATIC_RULES)
                or _login_hit(line, fingerprints)):
            hits.append((number, line.strip()))
    return hits


def find_violations(rel_path, text, fingerprints, allowlist):
    """Return ``(violations, matched_keys)`` for one file's text.

    ``violations`` is ``[(rel_path, line_number, stripped_line)]`` for hits
    not on the allowlist; ``matched_keys`` is the set of allowlist keys hit.
    """
    violations = []
    matched = set()
    for number, stripped in find_hits(text, fingerprints):
        key = (rel_path, stripped)
        if key in allowlist:
            matched.add(key)
        else:
            violations.append((rel_path, number, stripped))
    return violations, matched


def stale_entries(allowlist, matched_keys):
    """Return allowlist keys that matched no scanned line, sorted."""
    return sorted(set(allowlist) - set(matched_keys))


def format_violation(violation):
    rel_path, number, stripped = violation
    return f'{rel_path}:{number}: {stripped}'


def production_files(root=_LLMTOOL_ROOT):
    """Return ``[(repository-relative path, Path)]`` for the scanned files."""
    found = []
    for name in (*_SCAN_DIRS, _NPM_PYTHON_DIR):
        for path in (root / name).rglob('*.py'):
            relative = path.relative_to(root)
            if _SKIP_PARTS.intersection(relative.parts) or not path.is_file():
                continue
            found.append((_REPO_PREFIX + relative.as_posix(), path))
    treeguard_dir = root.parent / 'treeguard' / 'treeguard'
    if treeguard_dir.is_dir():
        for path in treeguard_dir.rglob('*.py'):
            relative = path.relative_to(treeguard_dir)
            if _SKIP_PARTS.intersection(relative.parts) or not path.is_file():
                continue
            found.append((_TREEGUARD_REPO_PREFIX + relative.as_posix(), path))
    for glob_pattern in (_PACKED_SKILL_GLOB, _PACKED_PROJECT_CARD_GLOB):
        for path in root.glob(glob_pattern):
            if path.is_file():
                relative = path.relative_to(root)
                found.append((_REPO_PREFIX + relative.as_posix(), path))
    for name in (*_SCAN_FILES, *_NPM_FILES):
        path = root / name
        if path.is_file():
            found.append((_REPO_PREFIX + name, path))
    return sorted(found)


class OwnerLiteralGuardTest(unittest.TestCase):
    def test_production_python_has_no_new_owner_literal(self):
        files = production_files()
        scanned = {rel for rel, _ in files}
        self.assertIn('tools/llmtool/llmtool.py', scanned)
        self.assertIn(_GITHUB_IDENTITY, scanned)
        self.assertIn(_D6_LIFECYCLE, scanned)
        self.assertIn(_WORKER_DISPATCH, scanned)
        self.assertIn('tools/treeguard/treeguard/__init__.py', scanned)
        self.assertIn('tools/treeguard/treeguard/__main__.py', scanned)
        self.assertIn('tools/llmtool/llmtool/project_cards/common-core.md', scanned)
        self.assertIn('tools/llmtool/llmtool/project_cards/developer.md', scanned)
        for rel in scanned:
            self.assertFalse(rel.startswith(('tools/llmtool/tests/',
                                             'tools/llmtool/eval/',
                                             'tools/llmtool/build/')), rel)
            self.assertNotIn('/__pycache__/', rel)
        violations = []
        matched = set()
        for rel, path in files:
            text = path.read_text(encoding='utf-8')
            found, hit_keys = find_violations(rel, text, _LOGIN_FINGERPRINTS, ALLOWLIST)
            violations.extend(found)
            matched |= hit_keys
        self.assertEqual(
            violations, [],
            'Owner-specific literal outside the #369 allowlist:\n' +
            '\n'.join(format_violation(item) for item in violations))
        stale = stale_entries(ALLOWLIST, matched)
        self.assertEqual(
            stale, [],
            'Allowlist entries no longer match any line; remove them:\n' +
            '\n'.join(f'{rel}: {text}' for rel, text in stale))

    def test_login_fingerprints_match_owner_anchors(self):
        try:
            logins = owner_anchors.load_owner_anchors().github_logins
        except owner_anchors.OwnerAnchorsError as exc:
            if exc.code == 'OWNER_ANCHORS_MISSING':
                self.skipTest('No owner-anchors.json for login fingerprint cross-check')
            raise
        self.assertEqual((_fingerprint(logins.owner), _fingerprint(logins.ai)),
                         _LOGIN_FINGERPRINTS)

    def test_allowlist_labels_are_known(self):
        for key, label in ALLOWLIST.items():
            self.assertIn(label, LABELS, key)
            rel, text = key
            self.assertTrue(rel.startswith(_REPO_PREFIX), key)
            self.assertEqual(text, text.strip(), key)
            self.assertTrue(text, key)

    def test_production_python_has_no_verify_legacy(self):
        for rel, path in production_files():
            text = path.read_text(encoding='utf-8')
            self.assertNotIn(
                'verify-legacy',
                text,
                f'{rel} contains a verify-legacy subcommand reference')

    def test_project_cards_exist_and_fit_within_10_kib(self):
        cards_dir = _LLMTOOL_ROOT / 'llmtool' / 'project_cards'
        common_core = cards_dir / 'common-core.md'
        developer = cards_dir / 'developer.md'
        self.assertTrue(common_core.is_file(), common_core)
        self.assertTrue(developer.is_file(), developer)
        total_bytes = len(common_core.read_bytes()) + len(developer.read_bytes())
        self.assertLessEqual(total_bytes, 10 * 1024)


class FindHitsTest(unittest.TestCase):
    FINGERPRINTS = (_fingerprint('example-ai-bot'),)

    def assertHit(self, line):
        self.assertEqual(find_hits(line, self.FINGERPRINTS), [(1, line.strip())], line)

    def assertNoHit(self, line):
        self.assertEqual(find_hits(line, self.FINGERPRINTS), [], line)

    def test_new_owner_path_is_reported(self):
        self.assertHit("ROOT = Path('/Users/someone/git/project')")
        self.assertHit("    CACHE = '/home/someone/.cache/tool'")

    def test_repo_url_and_origin_are_reported(self):
        self.assertHit("URL = 'https://github.com/acme/widget'")
        self.assertHit("ORIGIN = 'git@github.com:acme/widget.git'")
        self.assertHit(r"PATTERN = r'https://github\.com/acme/widget/pull/[0-9]+'")
        self.assertHit(r"PATTERN = 'https://github\\.com/acme/widget'")

    def test_issue_reference_is_reported(self):
        self.assertHit("REF = 'https://example.invalid/x/y/issues/42'")
        self.assertHit("REF = 'issues/7#issuecomment-1'")
        self.assertHit(r"REF = r'/issues/(?:1|2)#issuecomment-[0-9]+'")

    def test_runner_name_is_reported(self):
        self.assertHit("RUNNERS = ('box-self-runner',)")
        self.assertHit("RUNNERS = ('mac-self-action-3',)")

    def test_ai_login_is_reported(self):
        self.assertHit("LOGIN = 'example-ai-bot'")
        self.assertHit("prefixEXAMPLE-AI-BOTsuffix")
        self.assertHit("prefixexample-ai-bot")
        self.assertNoHit("example-ai-box")

    def test_generic_slug_code_is_not_reported(self):
        for line in (
                "url = f'https://github.com/{slug}/issues/{number}'",
                "url = 'https://github.com/' + slug + '/issues/' + str(issue)",
                r"pattern = r'https://github\.com/' + re.escape(slug) + r'/issues/' + str(n)",
                r"pattern = r'https://github\.com/' + slug + r'/(?:issues/' + str(n)",
                "origins = {'git@github.com:' + slug + '.git'}",
                "env['KEY'] = 'url.https://github.com/.insteadOf'",
                r"api = r'https://api\.github\.com/repos/' + re.escape(slug) + r'/'",
                "comments = get(f'issues/{pr_number}/comments?per_page=100')",
                "runner = config['runner_name']",
                "home = Path.home()",
        ):
            self.assertNoHit(line)

    def test_line_numbers_count_every_line(self):
        text = "a = 1\n\nb = '/Users/x'\nc = 2\r\nd = 'ci-self-runner'\n"
        self.assertEqual(find_hits(text, self.FINGERPRINTS),
                         [(3, "b = '/Users/x'"), (5, "d = 'ci-self-runner'")])


class FindViolationsTest(unittest.TestCase):
    FINGERPRINTS = (_fingerprint('example-ai-bot'),)
    REL = 'tools/llmtool/llmtool/example.py'

    def test_allowlisted_line_is_not_reported(self):
        line = "    LEGACY = 'https://github.com/acme/widget.git'"
        allowlist = {(self.REL, line.strip()): RETAIN_RELEASE_REFS}
        violations, matched = find_violations(self.REL, line, self.FINGERPRINTS, allowlist)
        self.assertEqual(violations, [])
        self.assertEqual(matched, {(self.REL, line.strip())})
        self.assertEqual(stale_entries(allowlist, matched), [])

    def test_allowlist_is_exact_per_path_and_text(self):
        line = "LEGACY = 'https://github.com/acme/widget.git'"
        allowlist = {('tools/llmtool/llmtool/other.py', line): RETAIN_RELEASE_REFS,
                     (self.REL, line + ' # changed'): RETAIN_RELEASE_REFS}
        violations, matched = find_violations(self.REL, line, self.FINGERPRINTS, allowlist)
        self.assertEqual(violations, [(self.REL, 1, line)])
        self.assertEqual(matched, set())

    def test_violation_names_path_and_line_number(self):
        text = "x = 1\nROOT = '/Users/someone/project'\n"
        violations, _ = find_violations(self.REL, text, self.FINGERPRINTS, {})
        self.assertEqual(len(violations), 1)
        message = format_violation(violations[0])
        self.assertIn(self.REL + ':2:', message)

    def test_unmatched_allowlist_entry_is_stale(self):
        allowlist = {(self.REL, "OLD = '/Users/someone/gone'"): RETAIN_RELEASE_REFS}
        violations, matched = find_violations(self.REL, 'x = 1\n', self.FINGERPRINTS, allowlist)
        self.assertEqual(violations, [])
        self.assertEqual(stale_entries(allowlist, matched),
                         [(self.REL, "OLD = '/Users/someone/gone'")])

    def test_npm_file_finding_is_reported_with_its_path(self):
        for rel in ('tools/llmtool/npm/bin/llmtool.js',
                    'tools/llmtool/npm/package.json',
                    'tools/llmtool/npm/bootstrap.py',
                    'tools/llmtool/llmtool/skills/example/SKILL.md'):
            text = "x = 1\nROOT = '/Users/someone/project'\n"
            violations, _ = find_violations(rel, text, self.FINGERPRINTS, {})
            self.assertEqual(violations, [(rel, 2, "ROOT = '/Users/someone/project'")])
            self.assertEqual(format_violation(violations[0]),
                             f"{rel}:2: ROOT = '/Users/someone/project'")


if __name__ == '__main__':
    unittest.main()
