import os
from pathlib import Path
import tempfile
import unittest

from llmtool.ai_github_exec import AiIdentityError
from llmtool.github_ai_env import project_ai_env


AI_LOGIN = "synthetic-ai"
OWNER_LOGIN = "synthetic-owner"


class FakeProbe:
    """Record each environment and return, or raise, a configured result."""

    def __init__(self, result=AI_LOGIN, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def __call__(self, env):
        self.calls.append(env)
        if self.error is not None:
            raise self.error
        return self.result


class ProjectAiEnvTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.config_path = self.root / "synthetic-ai-config"
        self.config_path.mkdir()
        self.config_dir = str(self.config_path)
        self.base_env = {"HOME": str(self.root / "synthetic-home"),
                         "KEEP": "value"}

    def tearDown(self):
        self.temp_dir.cleanup()

    def build(self, probe, config_dir=None, expected=AI_LOGIN):
        if config_dir is None:
            config_dir = self.config_dir
        return project_ai_env(self.base_env, config_dir, expected, probe)

    def assert_refusal(self, caught, code):
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(error.args, (code,))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_success_builds_env_from_given_directory(self):
        self.base_env.update({
            "GH_CONFIG_DIR": "/synthetic/inherited-config",
            "GH_HOST": "inherited.invalid",
            "GITHUB_API_URL": "https://inherited.invalid",
            "GIT_CONFIG_GLOBAL": "/synthetic/inherited-global",
            "SSH_SYNTHETIC": "inherited",
        })
        original = dict(self.base_env)
        probe = FakeProbe()

        env = self.build(probe)

        self.assertEqual(self.base_env, original)
        self.assertEqual(env["GH_CONFIG_DIR"], self.config_dir)
        self.assertEqual(env["KEEP"], "value")
        for name in ("GH_HOST", "GITHUB_API_URL", "GIT_CONFIG_GLOBAL",
                     "SSH_SYNTHETIC"):
            with self.subTest(name=name):
                self.assertNotIn(name, env)
        self.assertEqual(env["GIT_CONFIG_COUNT"], "3")
        self.assertEqual(env["GIT_CONFIG_VALUE_1"], "!gh auth git-credential")
        self.assertEqual(probe.calls, [env])

    def test_probe_cannot_change_the_returned_env(self):
        def probe(env):
            env["GH_CONFIG_DIR"] = "/synthetic/changed-by-probe"
            return AI_LOGIN

        env = self.build(probe)

        self.assertEqual(env["GH_CONFIG_DIR"], self.config_dir)

    def test_each_call_probes_again(self):
        probe = FakeProbe()
        first = self.build(probe)
        second = self.build(probe)
        self.assertEqual(len(probe.calls), 2)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)

        probe.result = OWNER_LOGIN
        with self.assertRaises(AiIdentityError) as caught:
            self.build(probe)
        self.assert_refusal(caught, "AI_GH_LOGIN_MISMATCH")
        self.assertEqual(len(probe.calls), 3)

    def test_another_directory_is_never_served_an_earlier_env(self):
        other_path = self.root / "synthetic-other-config"
        other_path.mkdir()
        probe = FakeProbe()

        self.build(probe)
        env = self.build(probe, config_dir=str(other_path))

        self.assertEqual(env["GH_CONFIG_DIR"], str(other_path))
        self.assertEqual(probe.calls[-1]["GH_CONFIG_DIR"], str(other_path))

    def test_directory_removed_after_success_is_refused(self):
        probe = FakeProbe()
        self.build(probe)
        self.config_path.rmdir()

        with self.assertRaises(AiIdentityError) as caught:
            self.build(probe)

        self.assert_refusal(caught, "AI_GH_CONFIG_MISSING")
        self.assertEqual(len(probe.calls), 1)

    def test_missing_or_non_directory_path_is_refused_without_probe(self):
        file_path = self.root / "synthetic-file"
        file_path.write_text("synthetic", encoding="utf-8")
        cases = (
            str(self.root / "synthetic-absent"),
            str(file_path),
            "",
            ".",
            os.path.relpath(self.config_dir),
            self.config_path,
            os.fsencode(self.config_dir),
        )
        for config_dir in cases:
            with self.subTest(config_dir=config_dir):
                probe = FakeProbe()
                with self.assertRaises(AiIdentityError) as caught:
                    self.build(probe, config_dir=config_dir)
                self.assert_refusal(caught, "AI_GH_CONFIG_MISSING")
                self.assertEqual(probe.calls, [])

    def test_absent_path_value_is_refused_without_home_fallback(self):
        (self.root / ".config" / "gh-ai").mkdir(parents=True)
        self.base_env["HOME"] = str(self.root)
        probe = FakeProbe()

        with self.assertRaises(AiIdentityError) as caught:
            project_ai_env(self.base_env, None, AI_LOGIN, probe)

        self.assert_refusal(caught, "AI_GH_CONFIG_MISSING")
        self.assertEqual(probe.calls, [])

    def test_different_probe_login_is_refused(self):
        class AlwaysEqual:
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

        cases = (
            OWNER_LOGIN,
            "synthetic-third",
            AI_LOGIN.upper(),
            AI_LOGIN + "\n",
            " " + AI_LOGIN,
            "",
            None,
            AI_LOGIN.encode("utf-8"),
            AlwaysEqual(),
        )
        for result in cases:
            with self.subTest(result=result):
                probe = FakeProbe(result=result)
                with self.assertRaises(AiIdentityError) as caught:
                    self.build(probe)
                self.assert_refusal(caught, "AI_GH_LOGIN_MISMATCH")
                self.assertEqual(len(probe.calls), 1)

    def test_probe_failure_is_refused_without_detail(self):
        errors = (
            OSError("synthetic probe detail"),
            TimeoutError("synthetic probe detail"),
            RuntimeError("synthetic probe detail"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                probe = FakeProbe(error=error)
                with self.assertRaises(AiIdentityError) as caught:
                    self.build(probe)
                self.assert_refusal(caught, "AI_GH_LOGIN_MISMATCH")
                self.assertEqual(len(probe.calls), 1)

    def test_invalid_expected_login_is_refused_without_probe(self):
        for expected in (None, "", " ", "synthetic ai", AI_LOGIN + "\n"):
            with self.subTest(expected=expected):
                probe = FakeProbe(result=expected)
                with self.assertRaises(AiIdentityError) as caught:
                    self.build(probe, expected=expected)
                self.assert_refusal(caught, "AI_GH_LOGIN_MISMATCH")
                self.assertEqual(probe.calls, [])

    def test_module_source_has_no_process_network_or_ambient_env_access(self):
        source_path = Path(__file__).parents[1] / "llmtool" / "github_ai_env.py"
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "socket", "urllib", "os.environ",
                          "open("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
