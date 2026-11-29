"""Policy gate for operations that require CI evidence or an approval reference.

Source rows: docs/design/a13-1-registration-trust-design.md section 4.2 rows
ci_trust and repository, section 4.3, case N19.  The gate inspects an
already-parsed, shape-valid project document that is passed in as an
argument; it performs no file I/O and makes no git or network calls.
"""

from __future__ import annotations

from llmtool import trust


def check_project_policy_configured(project, *, needs_ci_evidence, needs_approval_ref):
    """Refuse when the trust policy an operation depends on is not configured.

    ``project`` is an already-parsed, shape-valid project document.  When
    ``needs_ci_evidence`` is true and ``project["ci_trust"]`` is null, or
    when ``needs_approval_ref`` is true and ``project["repository"]`` has no
    ``approval_refs``, the gate refuses by raising TrustError with code
    PROJECT_POLICY_UNCONFIGURED.  Otherwise it passes.

    A pass is not a passed check: passing only means the referenced settings
    are configured on the document; it is not evidence that any check ran or
    passed, and no operation may treat the absence of these settings as a
    passed check.
    """
    if needs_ci_evidence and project["ci_trust"] is None:
        trust._fail("PROJECT_POLICY_UNCONFIGURED")
    if needs_approval_ref and "approval_refs" not in project["repository"]:
        trust._fail("PROJECT_POLICY_UNCONFIGURED")
