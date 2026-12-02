from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def test_ai_config_dir_aliases_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            home_dir = Path(tmp_dir) / "home"
            default_ai_dir = home_dir / ".config" / "gh-ai"
            default_ai_dir.mkdir(parents=True)

            symlink_alias = Path(tmp_dir) / "gh-ai-symlink"
            symlink_alias.symlink_to(default_ai_dir)
            with self.assertRaises(OwnerIdentityError) as caught_symlink:
                owner_github_env(str(symlink_alias), base_env={"HOME": str(home_dir)})
            self.assertEqual(caught_symlink.exception.code, "OWNER_GH_CONFIG_MISSING")

            case_alias = default_ai_dir.parent / "GH-AI"
            if case_alias.exists():
                with self.assertRaises(OwnerIdentityError) as caught_case:
                    owner_github_env(str(case_alias), base_env={"HOME": str(home_dir)})
                self.assertEqual(caught_case.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_permission_error_checking_owner_config_dir_reports_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()

            with patch(
                "llmtool.github_owner_env.Path.is_dir",
                side_effect=PermissionError("permission denied"),
            ):
                with self.assertRaises(OwnerIdentityError) as caught:
                    owner_github_env(str(owner_dir), base_env={"HOME": tmp_dir})
            self.assertEqual(caught.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_symlink_alias_to_ai_config_dir_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            home_dir = Path(tmp_dir) / "home"
            ai_dir = home_dir / ".config" / "gh-ai"
            ai_dir.mkdir(parents=True)

            alias_dir = Path(tmp_dir) / "gh-ai-alias"
            alias_dir.symlink_to(ai_dir)

            with self.assertRaises(OwnerIdentityError) as caught:
                owner_github_env(str(alias_dir), base_env={"HOME": str(home_dir)})
            self.assertEqual(caught.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_symlink_alias_to_owner_config_dir_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            home_dir = Path(tmp_dir) / "home"
            home_dir.mkdir()
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()

            alias_dir = Path(tmp_dir) / "gh-owner-alias"
            alias_dir.symlink_to(owner_dir)

            result = owner_github_env(str(alias_dir), base_env={"HOME": str(home_dir)})
            self.assertEqual(result["GH_CONFIG_DIR"], str(alias_dir))

    def test_relative_home_reports_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()

            with self.assertRaises(OwnerIdentityError) as caught:
                owner_github_env(str(owner_dir), base_env={"HOME": "relative/home"})
            self.assertEqual(caught.exception.code, "OWNER_GH_CONFIG_MISSING")

    def test_invalid_home_or_ai_config_dir_or_base_env_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()

            with self.assertRaises(OwnerIdentityError) as caught_rel_home:
                owner_github_env(str(owner_dir), base_env={"HOME": "relative/home"})
            self.assertEqual(caught_rel_home.exception.code, "OWNER_GH_CONFIG_MISSING")

            for bad_ai_dir in ("", "relative/ai", 123):
                with self.subTest(bad_ai_dir=bad_ai_dir):
                    with self.assertRaises(OwnerIdentityError) as caught_bad_ai:
                        owner_github_env(
                            str(owner_dir),
                            base_env={"HOME": tmp_dir},
                            ai_config_dir=bad_ai_dir,
                        )
                    self.assertEqual(caught_bad_ai.exception.code, "OWNER_GH_CONFIG_MISSING")

            with self.assertRaises(OwnerIdentityError) as caught_bad_env:
                owner_github_env(str(owner_dir), base_env="not-a-mapping")
            self.assertEqual(caught_bad_env.exception.code, "OWNER_GH_CONFIG_MISSING")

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
                lambda _env: b"\xff",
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

    def test_bytes_probe_and_default_expected_logins(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()
            base_env = {"HOME": tmp_dir}

            with (
                patch("llmtool.github_owner_env.owner_login", return_value="owner-example"),
                patch("llmtool.github_owner_env.ai_login", return_value="ai-example"),
            ):
                result = verified_owner_env(
                    str(owner_dir),
                    lambda _env: b"owner-example\r\n",
                    base_env=base_env,
                )
            self.assertEqual(result["GH_CONFIG_DIR"], str(owner_dir))

    def test_invalid_or_colliding_expected_logins_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            owner_dir = Path(tmp_dir) / "gh-owner"
            owner_dir.mkdir()
            base_env = {"HOME": tmp_dir}

            for owner_val, ai_val in (("", "ai-example"), ("owner-example", ""), ("same", "same")):
                with self.subTest(owner_val=owner_val, ai_val=ai_val):
                    with self.assertRaises(OwnerIdentityError) as caught:
                        verified_owner_env(
                            str(owner_dir),
                            lambda _env: "owner-example",
                            expected_owner_login=owner_val,
                            expected_ai_login=ai_val,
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
