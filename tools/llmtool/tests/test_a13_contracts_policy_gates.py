"""#2793 package H4: the A13 policy gates are independent upper bounds.

Each gate module is a pure decision.  This module builds one synthetic project
document, checks every gate against the rule its own docstring states, and
shows that an allow from one gate never stands in for another.  Every
expected value comes from this module's data and from those documented rules;
no private name of a module under test is read for an expectation.  The
module performs no file, home-directory, process or network access.
"""

import unittest

from llmtool import trust
from llmtool.project_bootstrap_gate import ProjectBootstrapGateError
from llmtool.project_bootstrap_gate import project_bootstrap_allowed
from llmtool.project_context import ProjectContext
from llmtool.project_policy_gate import require_operation_permission
from llmtool.project_policy_gate import require_target_branch
from llmtool.project_policy_unconfigured import check_project_policy_configured


ROOT = "/srv/canonical"
WORKSPACE = "/srv/workspaces"
TASKS = "/srv/workspaces/tasks"
SLUG = "owner/repo"
SSH_ORIGIN = "git@github.com:owner/repo.git"
HTTPS_ORIGIN = "https://github.com/owner/repo.git"

#: Values for the identity and format fields a project document carries.
PROJECT_ID = "a13-policy-gates"
SCHEMA_VERSION = 1
GITHUB_HOST = "github.com"
GITHUB_REPOSITORY_ID = 123456789
GITHUB_LOGIN = "a13-policy-tester"
GITHUB_USER_ID = 424242
CANONICAL_DEVICE = 2049
CANONICAL_INODE = 1001
GIT_DIR_INODE = 1002
GITHUB_ACTIONS_APP_ID = 15368
CODE_CHECK = "code checks"
DOCS_CHECK = "docs checks"

#: Top-level keys the A13 project format (design section 4.2) defines.
PROJECT_DOCUMENT_KEYS = frozenset({
    "schema_version",
    "project_id",
    "repository_identity",
    "root_identity",
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "target_branch",
    "github_identity",
    "permissions",
    "ci_trust",
    "checks",
    "tools",
})

#: The five operation names the permission gate's docstring documents.
OPERATION_NAMES = (
    "worktree_write",
    "branch_push",
    "pull_request_write",
    "issue_write",
    "merge",
)

#: Refusal codes exactly as the modules' docstrings state them.
PERMISSION_DENIED = "PROJECT_PERMISSION_DENIED"
TARGET_BRANCH_MISMATCH = "PROJECT_TARGET_BRANCH_MISMATCH"
POLICY_UNCONFIGURED = "PROJECT_POLICY_UNCONFIGURED"
BOOTSTRAP_EXTERNAL_UNSUPPORTED = "ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED"
BOOTSTRAP_CONTEXT_INVALID = "D6_PROJECT_CONTEXT_INVALID"


def _project_document(*, ci_configured=False, approval_configured=False):
    """Build one synthetic, shape-valid project document for the gates.

    The document carries every top-level key the A13 project format defines
    (design section 4.2): schema version, project id, repository and root
    identities, the three roots, repository, target branch, GitHub identity,
    permissions, CI trust, checks and tools.  Every identity value is
    synthetic and derived from the same test data, so the document is
    internally consistent.
    """
    allowed_origins = [SSH_ORIGIN, HTTPS_ORIGIN]
    repository = {
        "slug": SLUG,
        "allowed_origins": list(allowed_origins),
    }
    if approval_configured:
        repository["approval_refs"] = {
            "reviewer_host_policy_issue": 1,
            "worker_dispatch_issue": 2,
            "worker_dispatch_evidence_pr": 3,
            "retain_release_issues": [4],
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "project_id": PROJECT_ID,
        "repository_identity": {
            "host": GITHUB_HOST,
            "repository_id": GITHUB_REPOSITORY_ID,
        },
        "root_identity": {
            "canonical_root": {
                "device": CANONICAL_DEVICE,
                "inode": CANONICAL_INODE,
            },
            "git_dir": {
                "device": CANONICAL_DEVICE,
                "inode": GIT_DIR_INODE,
            },
        },
        "canonical_root": ROOT,
        "workspace_root": WORKSPACE,
        "tasks_root": TASKS,
        "repository": repository,
        "target_branch": "main",
        "github_identity": {
            "login": GITHUB_LOGIN,
            "user_id": GITHUB_USER_ID,
        },
        "permissions": {name: True for name in OPERATION_NAMES},
        "ci_trust": {
            "mode": "github-hosted",
            "github_actions_app_id": GITHUB_ACTIONS_APP_ID,
            "workflows": [
                {
                    "path": ".github/workflows/ci.yml",
                    "name": "ci",
                    "runner_names": None,
                    "runner_labels": ["ubuntu-latest"],
                    "code_check": CODE_CHECK,
                    "docs_check": DOCS_CHECK,
                },
            ],
            "not_run_checks": [],
        } if ci_configured else None,
        "checks": [],
        "tools": {
            "git": None,
            "gh_path": None,
            "lsof": None,
        },
    }


def _context():
    return ProjectContext.from_trust("a13-policy-gates", {
        "canonical_root": ROOT,
        "workspace_root": WORKSPACE,
        "tasks_root": TASKS,
        "repository": {
            "slug": SLUG,
            "allowed_origins": [SSH_ORIGIN, HTTPS_ORIGIN],
        },
    })


def _permission_call(permissions, operation):
    return lambda: require_operation_permission(permissions, operation)


def _policy_call(project, needs_ci, needs_approval):
    return lambda: check_project_policy_configured(
        project,
        needs_ci_evidence=needs_ci,
        needs_approval_ref=needs_approval,
    )


def _assert_code_only(test_case, exc, code, inputs):
    test_case.assertEqual(exc.code, code)
    test_case.assertEqual(exc.args, (code,))
    test_case.assertEqual(str(exc), code)
    for value in inputs:
        test_case.assertNotIn(value, str(exc))
        test_case.assertNotIn(value, repr(exc))


def _assert_trust_refusal(test_case, code, call, *inputs):
    with test_case.assertRaises(trust.TrustError) as caught:
        call()
    _assert_code_only(test_case, caught.exception, code, inputs)


def _assert_bootstrap_refusal(test_case, code, call, *inputs):
    with test_case.assertRaises(ProjectBootstrapGateError) as caught:
        call()
    _assert_code_only(test_case, caught.exception, code, inputs)


def _gate_calls(project):
    """Derive one allowing and one refusing call for each gate."""
    permissions = project["permissions"]
    target = project["target_branch"]
    return {
        "permission": {
            "allow": _permission_call(permissions, "merge"),
            "refuse": _permission_call(permissions, "merge_all"),
        },
        "target_branch": {
            "allow": lambda: require_target_branch(target, target),
            "refuse": lambda: require_target_branch(
                target, "refs/heads/" + target),
        },
        "configured_policy": {
            "allow": _policy_call(project, False, False),
            "refuse": _policy_call(project, True, False),
        },
        "bootstrap": {
            "allow": lambda: project_bootstrap_allowed(
                legacy_entry=True, project_context=None),
            "refuse": lambda: project_bootstrap_allowed(
                legacy_entry=False, project_context=None),
        },
    }


def _outcome(call):
    try:
        value = call()
    except (trust.TrustError, ProjectBootstrapGateError) as exc:
        return "refused", exc.code
    return "allowed", value


class A13PolicyGateContractTests(unittest.TestCase):
    def setUp(self):
        # Unconfigured for the policy gate, but with every permission True and
        # an exact target branch, so one document can supply every gate.
        self.project = _project_document()
        self.assertEqual(set(self.project), PROJECT_DOCUMENT_KEYS)
        self.context = _context()

    def test_permission_gate_allows_only_exact_true_for_documented_names(self):
        self.assertEqual(len(OPERATION_NAMES), 5)
        permissions = self.project["permissions"]
        self.assertEqual(set(permissions), set(OPERATION_NAMES))
        for operation in OPERATION_NAMES:
            with self.subTest(operation=operation):
                self.assertIs(permissions[operation], True)
                require_operation_permission(permissions, operation)
                # Unrelated permissions are absent, and that does not matter.
                require_operation_permission({operation: True}, operation)

                missing = dict(permissions)
                del missing[operation]
                _assert_trust_refusal(
                    self, PERMISSION_DENIED,
                    _permission_call(missing, operation))

                for value in (False, None, 1, 0, "yes", "", [True],
                              {"allowed": True}):
                    other = dict(permissions)
                    other[operation] = value
                    with self.subTest(operation=operation, value=value):
                        _assert_trust_refusal(
                            self, PERMISSION_DENIED,
                            _permission_call(other, operation))

        outside = "merge_all"
        self.assertNotIn(outside, OPERATION_NAMES)
        with_unknown = dict(permissions)
        with_unknown[outside] = True
        for supplied in (permissions, with_unknown):
            with self.subTest(unknown_operation=outside):
                _assert_trust_refusal(
                    self, PERMISSION_DENIED,
                    _permission_call(supplied, outside))

    def test_target_branch_gate_accepts_only_the_exact_recorded_value(self):
        recorded = self.project["target_branch"]
        require_target_branch(recorded, recorded)
        for requested in (
                "develop",
                "Main",
                "MAIN",
                " main",
                "main ",
                "\tmain",
                "main\n",
                "refs/heads/main",
                "refs/heads/" + recorded,
                None,
                123,
                b"main",
                ["main"],
        ):
            with self.subTest(requested=requested):
                _assert_trust_refusal(
                    self, TARGET_BRANCH_MISMATCH,
                    lambda requested=requested: require_target_branch(
                        recorded, requested))
        _assert_trust_refusal(
            self, TARGET_BRANCH_MISMATCH,
            lambda: require_target_branch(None, None))

    def test_configured_policy_gate_matches_its_documented_rule(self):
        for needs_ci in (False, True):
            for needs_approval in (False, True):
                for ci_configured in (False, True):
                    for approval_configured in (False, True):
                        project = _project_document(
                            ci_configured=ci_configured,
                            approval_configured=approval_configured)
                        self.assertEqual(
                            set(project), PROJECT_DOCUMENT_KEYS)
                        expected_refusal = (
                            (needs_ci and not ci_configured) or
                            (needs_approval and not approval_configured))
                        with self.subTest(
                                needs_ci=needs_ci,
                                needs_approval=needs_approval,
                                ci_configured=ci_configured,
                                approval_configured=approval_configured):
                            call = _policy_call(
                                project, needs_ci, needs_approval)
                            if expected_refusal:
                                _assert_trust_refusal(
                                    self, POLICY_UNCONFIGURED, call)
                            else:
                                call()

    def test_bootstrap_gate_is_fail_closed(self):
        selections = (
            ("none", None),
            ("project_context", self.context),
            ("foreign", "selected-project"),
            ("mapping", {"slug": SLUG}),
            ("zero", 0),
        )
        legacy_values = (True, False, None, 1, 0, "true", [], object())
        for legacy in legacy_values:
            for label, selection in selections:
                with self.subTest(legacy_entry=legacy, selection=label):
                    call = lambda legacy=legacy, selection=selection: (
                        project_bootstrap_allowed(
                            legacy_entry=legacy,
                            project_context=selection))
                    if selection is None and legacy is True:
                        self.assertIs(call(), True)
                    elif isinstance(selection, ProjectContext):
                        _assert_bootstrap_refusal(
                            self, BOOTSTRAP_EXTERNAL_UNSUPPORTED, call)
                    else:
                        _assert_bootstrap_refusal(
                            self, BOOTSTRAP_CONTEXT_INVALID, call)

    def test_an_allow_from_one_gate_does_not_change_another(self):
        calls = _gate_calls(self.project)
        names = sorted(calls)
        self.assertEqual(len(names), 4)
        for index, left in enumerate(names):
            for right in names[index + 1:]:
                with self.subTest(allows=left, refuses=right):
                    before = _outcome(calls[right]["refuse"])
                    self.assertEqual(
                        _outcome(calls[left]["allow"])[0], "allowed")
                    after = _outcome(calls[right]["refuse"])
                    self.assertEqual(after, before)
                    self.assertEqual(after[0], "refused")
                with self.subTest(allows=right, refuses=left):
                    before = _outcome(calls[left]["refuse"])
                    self.assertEqual(
                        _outcome(calls[right]["allow"])[0], "allowed")
                    after = _outcome(calls[left]["refuse"])
                    self.assertEqual(after, before)
                    self.assertEqual(after[0], "refused")

    def test_refusals_expose_only_their_code(self):
        sentinel_operation = "merge_all_with_caller_value"
        with_unknown = dict(self.project["permissions"])
        with_unknown[sentinel_operation] = True
        _assert_trust_refusal(
            self, PERMISSION_DENIED,
            _permission_call(with_unknown, sentinel_operation),
            sentinel_operation)

        recorded = self.project["target_branch"]
        requested = "refs/heads/release-only"
        _assert_trust_refusal(
            self, TARGET_BRANCH_MISMATCH,
            lambda: require_target_branch(recorded, requested),
            recorded, requested)

        sentinel_document_value = "document-only-marker"
        project = _project_document()
        # A permitted string field carries the sentinel without breaking the
        # document's shape.
        project["project_id"] = sentinel_document_value
        _assert_trust_refusal(
            self, POLICY_UNCONFIGURED,
            _policy_call(project, False, True),
            sentinel_document_value)

        _assert_bootstrap_refusal(
            self, BOOTSTRAP_EXTERNAL_UNSUPPORTED,
            lambda: project_bootstrap_allowed(
                legacy_entry=True, project_context=self.context),
            self.context.project_id,
            self.context.slug,
            self.context.canonical_root)

        sentinel_selection = "selection-only-marker"
        _assert_bootstrap_refusal(
            self, BOOTSTRAP_CONTEXT_INVALID,
            lambda: project_bootstrap_allowed(
                legacy_entry=True, project_context=sentinel_selection),
            sentinel_selection)


if __name__ == "__main__":
    unittest.main()
