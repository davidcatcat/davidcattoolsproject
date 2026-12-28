import hashlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docs_check.py"
SPEC = importlib.util.spec_from_file_location("docs_check", SCRIPT)
docs_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(docs_check)


class DocsCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        self.original = docs_check.REPO
        docs_check.REPO = self.repo
        (self.repo / "AGENTS.md").write_text("guidance\n", encoding="utf-8")
        (self.repo / "CLAUDE.md").write_text("guidance\n", encoding="utf-8")
        hashes = {
            name: hashlib.sha256((self.repo / name).read_bytes()).hexdigest()
            for name in ("AGENTS.md", "CLAUDE.md")
        }
        config = self.repo / "tools" / "llmtool" / "guidance-drift.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"schema_version": 1, "hashes": hashes, "codex_only": []}), encoding="utf-8")
        # Minimal valid model allowlist (#1502 WP-G); the guidance check reads it
        # from the checked repository root. The model name is fictional. The
        # rule-file schema requires the route timeout pair (#1815).
        (config.parent / "developer-routes.json").write_text(json.dumps({
            "schema_version": 1,
            "routes": {"fixture": {
                "default_model": "gpt-6-luna",
                "allowed_models": ["gpt-6-luna"],
                "default_effort": "medium",
                "default_timeout": 600,
                "max_timeout": 1800,
            }},
        }), encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.repo, check=True)
        (self.repo / "index.md").write_text("# Base\n\nunchanged pass" + "word: old-value\n", encoding="utf-8")
        self.commit()
        self.base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()

    def tearDown(self):
        docs_check.REPO = self.original
        self.temp.cleanup()

    def commit(self):
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=self.repo, check=True)

    def findings(self, body):
        (self.repo / "index.md").write_text(body, encoding="utf-8")
        self.commit()
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        return docs_check.check(self.base, head)

    def test_broken_relative_link(self):
        self.assertTrue(any("broken relative link" in item for item in self.findings("[bad](missing.md)\n")))

    def test_missing_anchor(self):
        (self.repo / "other.md").write_text("# Present\n", encoding="utf-8")
        self.assertTrue(any("missing anchor" in item for item in self.findings("[bad](other.md#absent)\n")))

    def test_heading_and_explicit_anchor(self):
        (self.repo / "other.md").write_text("# Good Heading\n<a id=\"explicit\"></a>\n", encoding="utf-8")
        self.assertFalse(self.findings("[heading](other.md#good-heading)\n[html](other.md#explicit)\n"))

    def test_sensitive_added_line_only(self):
        self.assertFalse(self.findings("unchanged pass" + "word: old-value\n"))
        self.assertTrue(any("sensitive-content" in item for item in self.findings("pass" + "word: newly-added\n")))

    def test_bad_skill_frontmatter(self):
        skill = self.repo / ".claude" / "skills" / "sample" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: sample\ndescription: ''\n---\n", encoding="utf-8")
        self.commit()
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        self.assertTrue(any("description must be non-empty" in item for item in docs_check.check(self.base, head)))

    def test_clean_docs_pass(self):
        (self.repo / "other.md").write_text("# Good\n", encoding="utf-8")
        self.assertFalse(self.findings("[good](other.md#good)\n"))

    def test_guidance_drift_fails_docs_check(self):
        original = docs_check.guidance_drift_check.check
        docs_check.guidance_drift_check.check = lambda _repo: ["AGENTS.md: HASH_STALE stale"]
        try:
            self.assertTrue(any("HASH_STALE" in item for item in self.findings("# Good\n")))
        finally:
            docs_check.guidance_drift_check.check = original

    def test_checked_root_without_model_allowlist_fails_closed(self):
        (self.repo / "tools" / "llmtool" / "developer-routes.json").unlink()
        self.assertIn(
            "tools/llmtool/developer-routes.json: MODEL_ALLOWLIST_UNAVAILABLE FileNotFoundError",
            self.findings("# Good\n"),
        )

    def test_model_check_uses_checked_root_allowlist(self):
        # The fixture configures only the gpt family; another family fails.
        skill = self.repo / ".claude" / "skills" / "sample" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: sample\ndescription: d\n---\nUse `llama-9-wrong`.\n", encoding="utf-8")
        self.assertIn(".claude/skills/sample/SKILL.md: MODEL_NOT_ALLOWED llama-9-wrong", self.findings("# Good\n"))

    def test_same_family_model_switch_passes_docs_check(self):
        # #2302: a same-family model other than the route default passes, with
        # no allowed_models on the route and a role that has only a default_model.
        routes = self.repo / "tools" / "llmtool" / "developer-routes.json"
        data = json.loads(routes.read_text(encoding="utf-8"))
        del data["routes"]["fixture"]["allowed_models"]
        data["roles"] = {"fixture-reviewer": {"default_model": "gpt-7-x"}}
        routes.write_text(json.dumps(data), encoding="utf-8")
        skill = self.repo / ".claude" / "skills" / "sample" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: sample\ndescription: d\n---\nUse `gpt-9-next`.\n", encoding="utf-8")
        findings = self.findings("# Good\n")
        self.assertEqual([item for item in findings if "MODEL_" in item or "RULE_" in item], [], findings)
        self.assertEqual(docs_check.guidance_drift_check.check(self.repo), [])

    def test_link_inside_fenced_code_is_ignored(self):
        self.assertFalse(self.findings("```md\n[example](missing.md)\n```\n"))

    def test_gated_cards_exist_in_repository(self):
        for name in docs_check.GATED_CARDS:
            with self.subTest(card=name):
                self.assertTrue((self.original / name).is_file(), name)

    def _card(self, name, size):
        card = self.repo / name
        card.parent.mkdir(parents=True, exist_ok=True)
        header = "# Role card\n"
        card.write_text(header + "x" * (size - len(header)), encoding="utf-8")
        return card

    def test_card_over_prefix_limit_fails_docs_check(self):
        # The common-core and Developer cards are prepended to every Developer
        # prompt; the route tests hold each to 6144 bytes. A documentation-only
        # PR runs only docs_check, so an over-limit card at the PR head must
        # fail here with the file, size and limit named.
        self._card(".claude/skills/role-cards/common-core.md", 6903)
        self._card(".claude/skills/role-cards/developer.md", 7385)
        findings = self.findings("# Good\n")
        self.assertIn(
            ".claude/skills/role-cards/common-core.md: 6903 bytes exceeds the 6144 byte prompt-prefix limit",
            findings,
        )
        self.assertIn(
            ".claude/skills/role-cards/developer.md: 7385 bytes exceeds the 6144 byte prompt-prefix limit",
            findings,
        )

    def test_card_at_prefix_limit_passes(self):
        self._card(".claude/skills/role-cards/common-core.md", 6144)
        self._card(".claude/skills/role-cards/developer.md", 6144)
        self.assertFalse(self.findings("# Good\n"))

    def test_card_one_byte_over_prefix_limit_fails(self):
        self._card(".claude/skills/role-cards/developer.md", 6145)
        self.assertEqual(
            self.findings("# Good\n"),
            [".claude/skills/role-cards/developer.md: 6145 bytes exceeds the 6144 byte prompt-prefix limit"],
        )

    def test_pr_touching_no_card_is_checked_as_on_main(self):
        # The cards are untouched by this PR, so docs-check behaves exactly as
        # on main: a clean change passes and the ordinary link check still fires.
        self.assertEqual(self.findings("# Good\n"), [])
        self.assertEqual(
            self.findings("[bad](missing.md)\n"),
            ["index.md: broken relative link missing.md"],
        )

    def test_other_role_cards_are_not_gated_by_prefix_limit(self):
        # PM, Reviewer and Debug cards are not held to the 6144 byte prefix
        # limit by the documentation check.
        for name in ("pm.md", "reviewer.md", "debug.md"):
            self._card(f".claude/skills/role-cards/{name}", 8192)
        self.assertFalse(self.findings("# Good\n"))


if __name__ == "__main__":
    unittest.main()
