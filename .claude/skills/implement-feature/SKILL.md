---
name: implement-feature
description: Implement a feature or bug fix from an agreed requirement through tests and review. Use when the user asks to build, add, change, or fix code and expects a working result rather than only a plan.
---

# Implement Feature

For the requirements-owner/AI-team responsibility split, start with
[ai-team-delivery](../ai-team-delivery/SKILL.md). The Developer implements the
approved product goal and writes its tests. The Claude PM dispatches the work, hands it off
for independent review, and merges eligible changes. The owner may be the
command operator but is not the technical PM or agent prompt courier.

Deliver a working change, not just code generation.

## Process

1. Use `inspect-repo` to understand the relevant area.
2. Restate the requested behavior and the smallest acceptance criteria.
3. Identify the public seam where behavior should be verified.
4. Implement in small vertical slices.
5. Add or update tests through public interfaces. For runtime/execution features, derive
   failure-path acceptance cases from the provider/runtime checklist in
   [review-change](../review-change/SKILL.md); keep the safety review rules there.
6. Follow the [Developer role card](../role-cards/developer.md#tests). A run has the
   command tool only if its prompt says llmtool gave it one. On this deployment, never
   run tests on the machine that runs llmtool.
   - With the tool, you may run commands and the Task's tests only in your run directory.
     Fix failures within `write_paths` and re-run. Report results in the hand-back.
     These runs provide feedback and never replace exact-head checks. Name every
     repository file you needed to read outside `read_paths` in the hand-back.
   - Without the tool, read only `read_paths`. If another file is needed, return BLOCKED
     naming it. Run no tests and report that in the hand-back. Leave testing to the
     workflow. The PM runs the Task's tests before review (`llmtool task remote-test`).
   - Every run must stop if a write outside `write_paths` is needed. Stay out of other
     Developers' workspaces. No force operations or bypassing branch protection.
     Never seek secrets you were not given or read or send secrets. The home LLM
     has no shell unless the Owner's setting on that machine turns commands on for it
     at the local place (only the Owner's Mac) and accepts network use there, and the
     run itself proves before launch that writes, reads and Git are confined
     (otherwise the run is refused before launch; with no such setting nothing is on);
     it still runs only through the API Agent Gateway, has no credential or approval
     authority, never receives secrets, private or customer data or restricted logs,
     and receives formal cross-family review for every result (relayed records: Owner
     decision allowing commands and stating 「另外home llm 只會在我的mac電腦使用」
     [relayed record](https://github.com/davidcatcat/davidcattoolsproject/issues/4202#issuecomment-7746470801),
     and Owner decision answering 「同意」 to
     「你同意 home LLM 在你的 Mac 上執行的指令可以上網，和其他 AI 一樣嗎？」
     [relayed record](https://github.com/davidcatcat/davidcattoolsproject/issues/4202#issuecomment-7753031343)).
     llmtool records command starts and exits in `developer.commands`
     from the event stream, excluding output. Only llmtool publishes Developer changes.
7. Name the required checks for the changed artifacts: documentation-only work needs
   `check (docs)`; production behavior or package-resource changes need the Task's test modules
   and exact-head CI.
8. Name any user-facing flow to exercise by hand; the PM runs it outside the D6.
9. Use `review-change` on the final diff.
10. Run any additional gate explicitly required by the Task Contract/milestone: `bug-hunt`, `security-review`, `qa-validation`, or `validate-runtime`. Do not assume ordinary review satisfies those gates.
11. For llmtool Developer runs, leave all Git operations to the workflow. Otherwise use
    `safe-git` only when the user asks to commit, synchronize, or push.

## Rules

- Match existing architecture and naming unless the requirement demands a change.
- Prefer the smallest correct implementation.
- Do not add speculative features.
- Do not weaken tests to obtain a green build.
- Follow the [test data rule](../ai-team-delivery/SKILL.md#test-data-rule-owner-763-a-2026-11-08) (Owner #763 A) in every test you write.
- Preserve unrelated work.
- Provider or agent integration must not treat technical capability as permission to execute actions.
- Do not add execution before the affected workflow has a diagnosable failure path. New mutations should emit enough structured diagnostics/audit evidence to identify what ran, what failed, and why without exposing secrets.
- Reuse first and extend the owning module; use the canonical classifier and never re-derive kind, version, purpose or verdict-token rules in a caller.

## Verification across environments

For llmtool work, follow [the development workflow](../../../tools/llmtool/WORKFLOW.md).
Where company VPN delegation is authorized, use
[company-llm-delegation](../company-llm-delegation/SKILL.md) when bounded
development-time triage would help. Keep routing and data rules in that skill.
Classify required checks before implementation. Complete the checks permitted in
your environment and hand off any that require another environment with the exact
revision. Treat implementation complete, required verification complete and merge
ready as separate claims.

## Completion criteria

- Requested behavior works.
- Relevant tests cover the behavior.
- Required quality gates pass.
- Final diff contains no unrelated changes.
- Known limitations and manual verification steps are reported.
- Required specialist gates are either complete or explicitly pending/blocked; implementation complete is not the same claim as security-reviewed, QA-passed, or merge-ready.
