import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import github_identity as github_identity_module
from llmtool.github_identity import (
    GitHubIdentity,
    GitHubIdentityError,
    ai_gh_config_dir,
    ai_github_env,
    ai_login,
    github_identity,
    owner_login,
)


class GitHubIdentityTests(unittest.TestCase):
    def setUp(self):
        github_identity_module.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity_module.clear_test_login_seam)

    def test_configured_values(self):
        identity = github_identity("/Users/example")
        self.assertEqual(owner_login(), "fixture-owner")
        self.assertEqual(ai_login(), "fixture-ai")
        self.assertEqual(identity.owner_login, "fixture-owner")
        self.assertEqual(identity.ai_login, "fixture-ai")
        self.assertEqual(
            ai_gh_config_dir("/Users/example"),
            "/Users/example/.config/gh-ai",
        )
        self.assertEqual(
            identity.ai_gh_config_dir,
            "/Users/example/.config/gh-ai",
        )

    def test_relative_home_is_refused(self):
        with self.assertRaises(ValueError):
            ai_gh_config_dir("relative/home")

    def test_logins_are_distinct(self):
        identity = github_identity("/Users/example")
        self.assertNotEqual(identity.owner_login, identity.ai_login)

    def test_invalid_or_duplicate_logins_raise_coded_error(self):
        for logins in (("bad login", "fixture-ai"), ("same", "same")):
            with self.subTest(logins=logins):
                github_identity_module.set_test_login_seam(*logins)
                with self.assertRaises(GitHubIdentityError) as caught:
                    github_identity("/Users/example")
                self.assertEqual(caught.exception.code, "GITHUB_IDENTITY_INVALID")

    def test_identity_is_frozen(self):
        identity = github_identity("/Users/example")
        self.assertIsInstance(identity, GitHubIdentity)
        with self.assertRaises(FrozenInstanceError):
            identity.owner_login = "changed"

    def test_module_source_has_no_process_or_file_access(self):
        source_path = Path(__file__).parents[1] / "llmtool" / "github_identity.py"
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "os.environ", "open("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_test_login_seam_sets_and_clears_logins(self):
        github_identity_module.set_test_login_seam("example-owner", "example-ai")
        self.assertEqual(owner_login(), "example-owner")
        self.assertEqual(ai_login(), "example-ai")
        identity = github_identity("/Users/example")
        self.assertEqual(identity.owner_login, "example-owner")
        self.assertEqual(identity.ai_login, "example-ai")
        with patch.object(github_identity_module, "load_owner_anchors") as read:
            logins = read.return_value.github_logins
            logins.owner, logins.ai = "reader-owner", "reader-ai"
            github_identity_module.clear_test_login_seam()
            self.assertEqual(owner_login(), "reader-owner")
            self.assertEqual(ai_login(), "reader-ai")

    def test_reader_refusal_preserves_code(self):
        github_identity_module.clear_test_login_seam()
        for code in ("OWNER_ANCHORS_MISSING", "OWNER_ANCHORS_FILE_NOT_PRIVATE"):
            error = github_identity_module.OwnerAnchorsError(code)
            with patch.object(github_identity_module, "load_owner_anchors", side_effect=error):
                for accessor in (owner_login, ai_login):
                    with self.subTest(code=code, accessor=accessor):
                        with self.assertRaises(GitHubIdentityError) as caught:
                            accessor()
                        self.assertEqual(caught.exception.code, code)

    def test_test_login_seam_is_named_only_by_github_identity(self):
        package = Path(__file__).parents[1] / "llmtool"
        naming = sorted(
            path.relative_to(package).as_posix()
            for path in package.rglob("*.py")
            if "__pycache__" not in path.parts
            and "test_login_seam" in path.read_text(encoding="utf-8").lower())
        self.assertEqual(naming, ["github_identity.py"])

    def test_test_login_seam_reads_no_environment_option_or_file(self):
        source_path = Path(__file__).parents[1] / "llmtool" / "github_identity.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertEqual(imported, {"dataclasses", "pathlib", "re", "owner_anchors"})
        forbidden = {"os", "sys", "environ", "getenv", "argv", "argparse",
                     "open", "input", "read_text", "read_bytes", "__import__"}
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        used |= {node.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Attribute)}
        self.assertEqual(used & forbidden, set())

    def test_ai_github_env_removes_inherited_github_and_git_overrides(self):
        base_env = {
            "PATH": "/bin",
            "GH_TOKEN": "secret-gh",
            "GH_CONFIG_DIR": "/owner/gh",
            "GITHUB_TOKEN": "secret-github",
            "GIT_CONFIG_PARAMETERS": "secret-parameters",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "unsafe.key",
            "GIT_CONFIG_VALUE_0": "unsafe-value",
            "GIT_ASKPASS": "/askpass",
            "SSH_ASKPASS": "/ssh-askpass",
            "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
            "GIT_SSH_COMMAND": "ssh unsafe",
            "GIT_SSH": "/usr/bin/ssh",
            "GIT_SSH_VARIANT": "ssh",
            "GIT_CONFIG_GLOBAL": "/unsafe/global",
            "GIT_CONFIG_SYSTEM": "/unsafe/system",
            "GIT_CURL_VERBOSE": "1",
            "GIT_TRACE": "/tmp/git-trace",
            "GIT_TRACE_SETUP": "1",
            "KEEP": "value",
        }
        original = dict(base_env)

        result = ai_github_env(base_env, "/Users/example")

        self.assertEqual(base_env, original)
        self.assertEqual(result["PATH"], "/bin")
        self.assertEqual(result["KEEP"], "value")
        self.assertEqual(result["GH_CONFIG_DIR"], "/Users/example/.config/gh-ai")
        self.assertEqual(result["GIT_CONFIG_COUNT"], "3")
        self.assertEqual(result["GIT_CONFIG_KEY_0"], "credential.helper")
        self.assertEqual(result["GIT_CONFIG_VALUE_0"], "")
        self.assertEqual(result["GIT_CONFIG_KEY_1"], "credential.helper")
        self.assertEqual(result["GIT_CONFIG_VALUE_1"], "!gh auth git-credential")
        self.assertEqual(
            result["GIT_CONFIG_KEY_2"],
            "url.https://github.com/.insteadOf",
        )
        self.assertEqual(result["GIT_CONFIG_VALUE_2"], "git@github.com:")
        self.assertFalse(any(name.startswith(("GH_", "GITHUB_"))
                             for name in result if name != "GH_CONFIG_DIR"))
        self.assertNotIn("GIT_CONFIG_PARAMETERS", result)
        self.assertNotIn("GIT_ASKPASS", result)
        self.assertNotIn("SSH_ASKPASS", result)
        self.assertNotIn("SSH_AUTH_SOCK", result)
        self.assertNotIn("GIT_SSH_COMMAND", result)
        for name in ("GIT_SSH", "GIT_SSH_VARIANT", "GIT_CONFIG_GLOBAL",
                     "GIT_CONFIG_SYSTEM", "GIT_CURL_VERBOSE", "GIT_TRACE",
                     "GIT_TRACE_SETUP"):
            self.assertNotIn(name, result)


if __name__ == "__main__":
    unittest.main()
