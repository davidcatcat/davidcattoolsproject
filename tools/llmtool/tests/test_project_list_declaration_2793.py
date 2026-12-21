"""#2793: project list and doctor show each OK project's declaration.

All fixture values are synthetic and carry no credential-shaped strings.
Every test uses a temporary HOME only.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import doctor, project_cli


def _trust(project_id, slug, declaration=None):
    document = {
        "schema_version": 1,
        "project_id": project_id,
        "repository_identity": {"host": "github.com", "repository_id": 1},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 1},
            "git_dir": {"device": 1, "inode": 2},
        },
        "canonical_root": "/synthetic/%s/canonical-marker" % project_id,
        "workspace_root": "/synthetic/%s/workspace-marker" % project_id,
        "tasks_root": "/synthetic/%s/tasks-marker" % project_id,
        "repository": {
            "slug": slug,
            "allowed_origins": ["https://github.com/%s.git" % slug],
        },
        "target_branch": "main",
        "github_identity": {"login": "synthetic-user-marker", "user_id": 1},
        "permissions": {
            "worktree_write": False,
            "branch_push": False,
            "pull_request_write": False,
            "issue_write": False,
            "merge": False,
        },
        "ci_trust": None,
        "checks": [],
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }
    if declaration is not None:
        document["data_class"], document["allowed_providers"] = declaration
    return document


def _raw(document):
    return json.dumps(document, sort_keys=True).encode("utf-8")


class ProjectListDeclarationTests(unittest.TestCase):
    """alpha is declared, beta is undeclared, gamma is declared but refused."""

    def setUp(self):
        temp = tempfile.mkdtemp(prefix="llmtool-2793-")
        self.addCleanup(shutil.rmtree, temp, True)
        self.home = Path(temp).resolve()
        root = self.home / ".config" / "llmtool"
        root.mkdir(parents=True)
        root.parent.chmod(0o755)
        root.chmod(0o700)
        projects = root / "projects"
        projects.mkdir()
        projects.chmod(0o700)

        alpha = _raw(_trust("alpha", "example/alpha-slug",
                            ("INTERNAL", ["codex", "claude"])))
        beta = _raw(_trust("beta", "example/beta-slug"))
        gamma = _raw(_trust("gamma", "example/gamma-slug",
                            ("PUBLIC", ["opencode"])))
        registry = {
            "schema_version": 1,
            "projects": {
                "alpha": {"trust_sha256": hashlib.sha256(alpha).hexdigest()},
                "beta": {"trust_sha256": hashlib.sha256(beta).hexdigest()},
                # Registered digest differs: the row is refused.
                "gamma": {"trust_sha256":
                          hashlib.sha256(b"other bytes").hexdigest()},
            },
            "legacy_migration": None,
        }
        path = root / "registry.json"
        path.write_bytes(_raw(registry))
        path.chmod(0o600)
        for key, raw in (("alpha", alpha), ("beta", beta), ("gamma", gamma)):
            directory = projects / key
            directory.mkdir()
            directory.chmod(0o700)
            trust_path = directory / "trust.json"
            trust_path.write_bytes(raw)
            trust_path.chmod(0o600)

    def _list(self, as_json):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            os.environ.pop("XDG_CONFIG_HOME", None)
            os.environ.pop("XDG_STATE_HOME", None)
            status = project_cli.run_project_list(
                argparse.Namespace(json=as_json))
        self.assertEqual((status, err.getvalue()), (0, ""))
        return out.getvalue()

    def test_text_shows_declaration_or_undeclared_and_refused_as_before(self):
        self.assertEqual(self._list(False).splitlines(), [
            "alpha OK data_class=INTERNAL providers=codex,claude",
            "beta OK undeclared",
            "gamma PROJECT_TRUST_DIGEST_MISMATCH",
        ])

    def test_json_adds_two_values_to_ok_rows_only(self):
        output = json.loads(self._list(True))
        self.assertEqual(output["schema_version"], 1)
        self.assertEqual(output["projects"], [
            {
                "project_id": "alpha",
                "repository": "example/alpha-slug",
                "target_branch": "main",
                "status": "OK",
                "legacy_migrated": False,
                "data_class": "INTERNAL",
                "allowed_providers": ["codex", "claude"],
            },
            {
                "project_id": "beta",
                "repository": "example/beta-slug",
                "target_branch": "main",
                "status": "OK",
                "legacy_migrated": False,
                "data_class": None,
                "allowed_providers": [],
            },
            # A refused row has exactly the keys and values it has on main.
            {
                "project_id": "gamma",
                "repository": None,
                "target_branch": None,
                "status": "PROJECT_TRUST_DIGEST_MISMATCH",
                "legacy_migrated": False,
            },
        ])

    def test_doctor_reports_declarations_beside_unchanged_projects(self):
        with mock.patch("llmtool.doctor.Path.home", return_value=self.home):
            component = doctor._check_project_registry()
        self.assertEqual(component["status"], "FAIL")
        self.assertEqual(component["code"], "PROJECT_REGISTRY_PROJECTS_INVALID")
        self.assertEqual(component["details"], {
            "projects": {
                "alpha": "OK",
                "beta": "OK",
                "gamma": "PROJECT_TRUST_DIGEST_MISMATCH",
            },
            "declarations": {
                "alpha": {"data_class": "INTERNAL",
                          "allowed_providers": ["codex", "claude"]},
                "beta": {"data_class": None, "allowed_providers": []},
            },
        })
        # Nothing else from the trust records leaks into the output; the
        # refused row's declared values are not shown either.
        serialized = json.dumps(component)
        for forbidden in (str(self.home), "slug", "canonical-marker",
                          "workspace-marker", "tasks-marker",
                          "synthetic-user-marker", "PUBLIC", "opencode"):
            self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
