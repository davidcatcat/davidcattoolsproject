import unittest

from llmtool.github_env_cache import (
    GitHubEnvCache,
    GitHubEnvCacheError,
    make_cache_key,
)

PROJECT = "project-alpha"
REVISION = "config-revision-1"
CONFIG_DIR = "/synthetic/gh-ai-alpha"
LOGIN = "ai-alpha"

OTHER_PROJECT = "project-beta"
OTHER_REVISION = "config-revision-2"
OTHER_CONFIG_DIR = "/synthetic/gh-ai-beta"
OTHER_LOGIN = "ai-beta"

ENV = {"PATH": "/synthetic/bin", "LANG": "C"}
OTHER_ENV = {"PATH": "/synthetic/other-bin", "LANG": "C"}


class _OffendingValue:
    """A non-string value whose text must not appear in a refusal."""

    text = "synthetic-offending-value"

    def __str__(self):
        return self.text

    def __repr__(self):
        return self.text


class GitHubEnvCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = GitHubEnvCache()

    def test_key_is_value_based(self):
        self.assertEqual(
            make_cache_key(PROJECT, REVISION, CONFIG_DIR, LOGIN),
            make_cache_key(PROJECT, REVISION, CONFIG_DIR, LOGIN),
        )

    def test_hit_requires_all_four_inputs_and_returns_copies(self):
        source = dict(ENV)
        self.cache.store(PROJECT, REVISION, CONFIG_DIR, LOGIN, source)
        source["PATH"] = "/synthetic/mutated"

        first = self.cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
        self.assertEqual(first, ENV)
        first["LANG"] = "mutated"

        second = self.cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
        self.assertEqual(second, ENV)
        self.assertIsNot(first, second)

    def test_any_differing_input_is_a_miss_and_drops_the_entry(self):
        cases = (
            ("project_identity", OTHER_PROJECT),
            ("config_revision", OTHER_REVISION),
            ("ai_gh_config_dir", OTHER_CONFIG_DIR),
            ("expected_ai_login", OTHER_LOGIN),
        )
        for field, value in cases:
            with self.subTest(field=field):
                cache = GitHubEnvCache()
                cache.store(PROJECT, REVISION, CONFIG_DIR, LOGIN, dict(ENV))
                inputs = {
                    "project_identity": PROJECT,
                    "config_revision": REVISION,
                    "ai_gh_config_dir": CONFIG_DIR,
                    "expected_ai_login": LOGIN,
                }
                inputs[field] = value

                self.assertIsNone(cache.get(**inputs))
                self.assertFalse(cache.has_entry)
                self.assertIsNone(
                    cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
                )

    def test_another_project_never_receives_the_cached_environment(self):
        self.cache.store(PROJECT, REVISION, CONFIG_DIR, LOGIN, dict(ENV))
        self.assertIsNone(
            self.cache.get(OTHER_PROJECT, REVISION, CONFIG_DIR, LOGIN)
        )

        self.cache.store(
            OTHER_PROJECT,
            OTHER_REVISION,
            OTHER_CONFIG_DIR,
            OTHER_LOGIN,
            dict(OTHER_ENV),
        )
        self.assertEqual(
            self.cache.get(
                OTHER_PROJECT,
                OTHER_REVISION,
                OTHER_CONFIG_DIR,
                OTHER_LOGIN,
            ),
            OTHER_ENV,
        )
        self.assertIsNone(
            self.cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
        )

    def test_clear_drops_the_entry(self):
        self.assertFalse(self.cache.has_entry)
        self.cache.store(PROJECT, REVISION, CONFIG_DIR, LOGIN, dict(ENV))
        self.assertTrue(self.cache.has_entry)

        self.cache.clear()

        self.assertFalse(self.cache.has_entry)
        self.assertIsNone(
            self.cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
        )

    def test_invalid_inputs_refuse_with_a_code_only(self):
        offending = _OffendingValue()
        calls = (
            lambda: make_cache_key(offending, REVISION, CONFIG_DIR, LOGIN),
            lambda: make_cache_key(PROJECT, offending, CONFIG_DIR, LOGIN),
            lambda: make_cache_key(PROJECT, REVISION, offending, LOGIN),
            lambda: make_cache_key(PROJECT, REVISION, CONFIG_DIR, offending),
            lambda: self.cache.get(offending, REVISION, CONFIG_DIR, LOGIN),
            lambda: self.cache.store(
                PROJECT, REVISION, CONFIG_DIR, LOGIN, offending
            ),
        )
        for call in calls:
            with self.subTest(call=call):
                with self.assertRaises(GitHubEnvCacheError) as caught:
                    call()
                self.assertEqual(
                    caught.exception.code, "GITHUB_ENV_CACHE_INPUT_INVALID"
                )
                self.assertEqual(
                    str(caught.exception), "GITHUB_ENV_CACHE_INPUT_INVALID"
                )
                self.assertNotIn(_OffendingValue.text, str(caught.exception))
                self.assertNotIn(_OffendingValue.text, repr(caught.exception))

    def test_invalid_lookup_after_store_drops_the_entry(self):
        self.cache.store(PROJECT, REVISION, CONFIG_DIR, LOGIN, dict(ENV))
        self.assertTrue(self.cache.has_entry)

        with self.assertRaises(GitHubEnvCacheError) as caught:
            self.cache.get(PROJECT, _OffendingValue(), CONFIG_DIR, LOGIN)
        self.assertEqual(
            caught.exception.code, "GITHUB_ENV_CACHE_INPUT_INVALID"
        )
        self.assertEqual(
            str(caught.exception), "GITHUB_ENV_CACHE_INPUT_INVALID"
        )
        self.assertNotIn(_OffendingValue.text, str(caught.exception))
        self.assertNotIn(_OffendingValue.text, repr(caught.exception))

        self.assertFalse(self.cache.has_entry)
        self.assertIsNone(
            self.cache.get(PROJECT, REVISION, CONFIG_DIR, LOGIN)
        )

    def test_empty_inputs_refuse(self):
        cases = (
            ("", REVISION, CONFIG_DIR, LOGIN),
            (PROJECT, "", CONFIG_DIR, LOGIN),
            (PROJECT, REVISION, "", LOGIN),
            (PROJECT, REVISION, CONFIG_DIR, ""),
        )
        for inputs in cases:
            with self.subTest(inputs=inputs):
                with self.assertRaises(GitHubEnvCacheError) as caught:
                    make_cache_key(*inputs)
                self.assertEqual(
                    caught.exception.code, "GITHUB_ENV_CACHE_INPUT_INVALID"
                )


if __name__ == "__main__":
    unittest.main()
