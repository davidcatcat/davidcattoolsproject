---
name: review-change
description: Review a code change for correctness, regressions, security-relevant boundaries, maintainability, test coverage, and validation provenance. Use before committing important changes or when the user asks to review a diff, patch, branch, or implementation. Use bug-hunt, security-review, or qa-validation for those specialist gates.
---

# Review Change

Review the actual diff against the requested behavior and repository rules.

## Boundary with specialist gates

This skill is the ordinary diff review. It may notice issues in other areas, but it
satisfies none of the specialist gates: `bug-hunt` (active defect search),
`security-review` (threat model or security assessment) and `qa-validation`
(user-facing acceptance testing).

## Process

1. Establish the review base and inspect the complete diff.
2. Read applicable repository guidance and the originating requirement/spec.
3. Check correctness in the cases normal use reaches first; grade a rare case by its real impact.
4. Check regression risk and backwards compatibility.
5. Check security and privilege boundaries where relevant.
6. Check failure handling. For executable workflows: stable error codes, a run identity, useful errors, and a path from a user-visible failure to its evidence.
7. Check that tests pin the stated outcome and safety boundary, not implementation details. Ask for no test of a case the requirement does not name.
8. Look for accidental scope expansion, dead code, duplicated logic, and stale docs; verify the diff uses the canonical function the spec names.
9. Run or verify the canonical checks when possible.
10. Report findings ordered by severity, with concrete file/line references when available. Grade each on the [Reviewer card scale](../role-cards/reviewer.md#severity); not every finding blocks.

If no material issue is found, say so directly and identify any testing or environment gaps that remain.

When this is the formal Reviewer gate on a PR, publish the verdict under the
[Transition record](../ai-team-delivery/pm-continuation.md#transition-record) rule; for an
llmtool Task closed by `task complete --reviewer-task`, use the
[formal verdict comment](../ai-team-delivery/formal-verdict.md).

## Provider and runtime reviews

- Distinguish implementation capability from upstream API capability, authorization, permission,
  policy, and approval. Upstream support does not count as an implementation capability unless
  this implementation enables and safely supports it; upstream tool support alone cannot justify
  `shell=true`, `git=true`, or `code_edit=true`.
- Transport credentials and Authorization headers must never leak into any output or final reply.
- Check that diagnostics, traces, exceptions and debug/verbose modes do not leak credentials,
  Authorization headers, raw HTTP bodies, prompts or internal reasoning (including
  `reasoning_content`). Distinguish explicitly requested result/evidence content from accidental
  diagnostic echo; preserve the documented stdout/JSON contract and persistence defaults.
- For execution engines, verify policy/required approval precedes each side effect, including tests, repair and Git;
  changed actions/state invalidate old approvals. A cwd restriction alone is not a sandbox.
- State validation evidence precisely: source review, unit test, mock integration, network
  reachability, authentication, real inference, backend session, repository access, and live
  provider test are separate results. Reachability is not inference; mock success is not live
  success; one backend session says nothing about another backend.
- Check retry, fallback and repair against the error policy. No blind retry of auth, config or safety failures; model-reported success never bypasses deterministic validation; debug mode never disables redaction, approval or safety boundaries.
- Report wording matches the tested revision and validation state.

## Cloud verification review

For llmtool Cloud/Mac changes, check
[the development workflow](../../../tools/llmtool/WORKFLOW.md).
Verify the handoff names the tested SHA, keeps Cloud/CI/mock apart from Mac/live
evidence, and leaves required pending checks merge-blocking. Old results do not cover
later changes. Documentation-only work needs documentation checks, not a live run.

## Completion criteria

- Entire intended diff was reviewed.
- Requirement and repo rules were checked.
- Material risks are called out concretely.
- Validation status is known.
