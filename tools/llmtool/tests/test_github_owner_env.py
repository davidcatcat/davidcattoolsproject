from pathlib import Path
import tempfile
import unittest

from llmtool.github_owner_env import (
    OwnerIdentityError,
    owner_github_env,
    verified_owner_env,
)


class GitHubOwnerEnvTests(unittest.TestCase):
    def test_verified_owner_env_passes_and_isolates_gh_vars(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()
            home_dir = Path(tmp_dir) / "home"
            home_dir.mkdir()

            base_env = {
                "HOME": str(home_dir),
                "PATH": "/usr/bin:/bin",
                "GH_CONFIG_DIR": "/other/gh-config",
                "GH_DEBUG": "1",
                "GITHUB_USER": "other-user",
                "KEEP": "value",
            }
            original = dict(base_env)
            seen_envs = []

            def probe(env):
                seen_envs.append(dict(env))
                return "owner-example\n"

            result = verified_owner_env(
                str(owner_dir),
                probe,
                expected_owner_login="owner-example",
                expected_ai_login="ai-example",
                base_env=base_env,
            )

            self.assertEqual(base_env, original)
            self.assertEqual(len(seen_envs), 1)
            self.assertEqual(seen_envs[0]["GH_CONFIG_DIR"], str(owner_dir))
            self.assertEqual(result["GH_CONFIG_DIR"], str(owner_dir))
            self.assertEqual(result["PATH"], "/usr/bin:/bin")
            self.assertEqual(result["KEEP"], "value")
            self.assertNotIn("GH_DEBUG", result)
            self.assertNotIn("GITHUB_USER", result)

    def test_missing_or_non_directory_owner_config_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing_dir = Path(tmp_dir) / "missing"
            file_path = Path(tmp_dir) / "not-a-dir"
            file_path.write_text("placeholder", encoding="utf-8")

            for bad_dir in (None, "", "relative/gh-owner", str(missing_dir), str(file_path)):
                with self.subTest(bad_dir=bad_dir):
                    with self.assertRaises(OwnerIdentityError) as caught:
                        verified_owner_env(
                            bad_dir,
                            lambda _env: "owner-example",
                            expected_owner_login="owner-example",
                            expected_ai_login="ai-example",
                            base_env={"HOME": tmp_dir},
                        )
                    self.assertEqual(caught.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_ai_config_dir_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            home_dir = Path(tmp_dir) / "home"
            default_ai_dir = home_dir / ".config" / "gh-ai"
            default_ai_dir.mkdir(parents=True)

            explicit_ai_dir = Path(tmp_dir) / "project-gh-ai"
            explicit_ai_dir.mkdir()

            with self.assertRaises(OwnerIdentityError) as caught_default:
                owner_github_env(str(default_ai_dir), base_env={"HOME": str(home_dir)})
            self.assertEqual(caught_default.exception.code, "OWNER_GH_CONFIG_MISSING")

            with self.assertRaises(OwnerIdentityError) as caught_explicit:
                owner_github_env(
                    str(explicit_ai_dir),
                    base_env={"HOME": str(home_dir)},
                    ai_config_dir=str(explicit_ai_dir),
                )
            self.assertEqual(caught_explicit.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_login_mismatch_ai_login_or_probe_failure_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()
            base_env = {"HOME": tmp_dir}

            def failing_probe(_env):
                raise RuntimeError("probe failed")

            bad_probes = (
                lambda _env: "other-login",
                lambda _env: "ai-example",
                lambda _env: "",
                lambda _env: None,
                failing_probe,
                None,
            )
            for idx, probe in enumerate(bad_probes):
                with self.subTest(case=idx):
                    with self.assertRaises(OwnerIdentityError) as caught:
                        verified_owner_env(
                            str(owner_dir),
                            probe,
                            expected_owner_login="owner-example",
                            expected_ai_login="ai-example",
                            base_env=base_env,
                        )
                    self.assertEqual(caught.exception.code, "OWNER_GH_LOGIN_MISMATCH")

    def test_verified_owner_env_does_not_cache(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()
            base_env = {"HOME": tmp_dir}
            responses = iter(["owner-example", "ai-example"])

            def probe(_env):
                return next(responses)

            first = verified_owner_env(
                str(owner_dir),
                probe,
                expected_owner_login="owner-example",
                expected_ai_login="ai-example",
                base_env=base_env,
            )
            self.assertEqual(first["GH_CONFIG_DIR"], str(owner_dir))

            with self.assertRaises(OwnerIdentityError) as caught:
                verified_owner_env(
                    str(owner_dir),
                    probe,
                    expected_owner_login="owner-example",
                    expected_ai_login="ai-example",
                    base_env=base_env,
                )
            self.assertEqual(caught.exception.code, "OWNER_GH_LOGIN_MISMATCH")

    def test_module_source_has_no_subprocess_or_cache(self):
        source_path = Path(__file__).parents[1] / "llmtool" / "github_owner_env.py"
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "_verified_env", "lru_cache"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
