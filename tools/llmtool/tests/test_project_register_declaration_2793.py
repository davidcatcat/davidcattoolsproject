"""#2793: project registration may declare a data category and providers.

The registration config may carry ``data_class`` and ``allowed_providers``,
both or neither.  Both: the planned and committed trust document holds them,
the plan text shows them and the plan digest binds them.  Neither: the
document is the undeclared one of main.  Only one, or a value the project
trust schema refuses: refused before anything is written.

Fixtures, fakes and seams are those of the plan and commit tests; no test
needs Git, ``gh``, the network or a prompt.  All values are synthetic.
"""

import json
import unittest

from llmtool.project_register_commit import RegisterCommitError
from llmtool.project_trust_schema import validate_project_trust
from llmtool.trust import TrustError

from test_project_register_commit import CommitBase
from test_project_register_plan import _OMIT, _snapshot

BASE_KEYS = frozenset({
    "schema_version", "project_id", "repository_identity", "root_identity",
    "canonical_root", "workspace_root", "tasks_root", "repository",
    "target_branch", "github_identity", "permissions", "ci_trust", "checks",
    "tools",
})
DECLARATION = {"data_class": "INTERNAL", "allowed_providers": ["claude", "agy"]}


class DeclarationBase(CommitBase):
    def declared_config(self, **declaration):
        """The base config with ``DECLARATION`` updated by ``declaration``.

        A value of ``_OMIT`` leaves that item out of the config.
        """
        values = dict(DECLARATION)
        for name, value in declaration.items():
            if value is _OMIT:
                values.pop(name, None)
            else:
                values[name] = value
        return self.config(**values)

    def assert_refused_before_writing(self, config, code):
        """The plan refuses ``config`` with ``code``; nothing is written."""
        self.write_config(config)
        before = _snapshot(self.home)
        with self.assertRaises(TrustError) as caught:
            self.build()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        self.assertIsNone(getattr(caught.exception, "probe", None))
        # Nothing was observed or written.
        self.assertEqual(self.calls, [])
        self.assertEqual(_snapshot(self.home), before)


class DeclaredRegistrationTests(DeclarationBase):
    def test_both_items_are_planned_shown_and_committed(self):
        self.write_config(self.declared_config())
        plan = self.build()

        self.assertEqual(set(plan.document), BASE_KEYS | set(DECLARATION))
        self.assertEqual(plan.document["data_class"], "INTERNAL")
        self.assertEqual(plan.document["allowed_providers"], ["claude", "agy"])
        # The schema's own check accepts the planned document.
        validate_project_trust(json.loads(json.dumps(plan.document)),
                               home=str(self.home))
        # The plan shows the declaration with the rest of the record.
        shown = json.loads(self.trust_line(plan))
        self.assertEqual(shown, plan.document)

        result = self.commit(plan)

        raw = (self.key_directory / "trust.json").read_bytes()
        self.assertEqual(raw.decode("ascii"), self.trust_line(plan))
        written = json.loads(raw)
        self.assertEqual(written["data_class"], "INTERNAL")
        self.assertEqual(written["allowed_providers"], ["claude", "agy"])
        registry = json.loads(self.registry_bytes())
        self.assertEqual(registry["projects"]["demo"],
                         {"trust_sha256": result.trust_sha256})

    def test_the_plan_digest_binds_the_declaration(self):
        digests = set()
        for declaration in (DECLARATION,
                            {"data_class": "PUBLIC"},
                            {"allowed_providers": ["claude"]}):
            with self.subTest(declaration=declaration):
                self.write_config(self.declared_config(**declaration))
                digests.add(self.build().plan_digest)
        self.assertEqual(len(digests), 3)

    def test_applying_with_a_digest_made_for_other_values_is_refused(self):
        self.write_config(self.declared_config())
        plan = self.build()
        # The config now carries another declaration; the plan built again
        # under the lock does not match the confirmed digest.
        self.write_config(self.declared_config(data_class="PUBLIC"))
        before = _snapshot(self.home)
        self.assert_refused("TRUST_CHANGED_DURING_RUN", plan)
        self.assertEqual(_snapshot(self.home), before)
        self.assertFalse(self.key_directory.exists())

        # A plan built for the other declaration is not this plan.
        other = self.build()
        self.assertNotEqual(other.plan_digest, plan.plan_digest)
        before = _snapshot(self.home)
        with self.assertRaises(RegisterCommitError) as caught:
            self.commit(other, digest=plan.plan_digest)
        self.assertEqual(caught.exception.args, ("PROJECT_INPUT_REQUIRED",))
        self.assertEqual(_snapshot(self.home), before)


class UndeclaredRegistrationTests(DeclarationBase):
    def test_a_config_with_neither_item_registers_undeclared(self):
        plan = self.build()

        self.assertEqual(set(plan.document), BASE_KEYS)
        self.assertEqual(set(json.loads(self.trust_line(plan))), BASE_KEYS)
        self.commit(plan)
        written = json.loads(
            (self.key_directory / "trust.json").read_bytes())
        self.assertEqual(written, plan.document)
        self.assertNotIn("data_class", written)
        self.assertNotIn("allowed_providers", written)


class RefusedDeclarationTests(DeclarationBase):
    def test_only_one_item_is_refused_as_an_invalid_config(self):
        for omitted in ("data_class", "allowed_providers"):
            with self.subTest(omitted=omitted):
                self.calls.clear()
                self.assert_refused_before_writing(
                    self.declared_config(**{omitted: _OMIT}),
                    "PLAN_CONFIG_INVALID")

    def test_a_value_the_schema_refuses_is_an_invalid_trust_record(self):
        for name, value in (
                ("data_class", "UNLISTED"),
                ("data_class", "internal"),
                ("data_class", None),
                ("data_class", 1),
                ("allowed_providers", []),
                ("allowed_providers", ["unlisted-route"]),
                ("allowed_providers", ["claude", "claude"]),
                ("allowed_providers", "claude"),
                ("allowed_providers", None)):
            with self.subTest(name=name, value=value):
                self.calls.clear()
                self.assert_refused_before_writing(
                    self.declared_config(**{name: value}),
                    "TRUST_SCHEMA_INVALID")

    def test_the_commit_refuses_a_declaration_made_invalid_after_the_plan(self):
        self.write_config(self.declared_config())
        plan = self.build()
        self.write_config(self.declared_config(data_class=_OMIT))
        before = _snapshot(self.home)
        self.assert_refused("PLAN_CONFIG_INVALID", plan)
        self.assertEqual(_snapshot(self.home), before)
        self.assertIsNone(self.registry_bytes())


if __name__ == "__main__":
    unittest.main()
