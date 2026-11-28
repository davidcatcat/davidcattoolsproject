# PM Operator Quick Reference

An index for the Claude Integrator/PM, not a rule source (#1502 WP-H). Each item is one sentence and a link to its current source, and that source wins if this page differs. Caps, sizes and models are never copied here: read them in the linked code or config.

## Dispatch

- **Authority:** reread [worker-dispatch.json](worker-dispatch.json) through the dispatch gate before every dispatch, retry, repair, recovery and Reviewer hand-off; `PAUSED` refuses whatever the live health and `OWNER_ASSIGNMENT_ONLY` needs an explicit Owner assignment ([AGENTS.md Current authority](../../AGENTS.md#current-authority-restructured-per-owner-decision-010-step-2)).
- **Owner PM rules:** write only problem, observable acceptance, constraints, scopes and evidence; no solutions, code, edits, exact test values, or PM technical inferences ([PM role card](../../.claude/skills/role-cards/pm.md#owner-pm-working-rules)).
- **Route and model:** take each Developer route's executable, model and timeout, and each Reviewer and Debug role model, from [developer-routes.json](developer-routes.json), never from memory or chat.
- **Reviewer pairing:** the formal Reviewer comes from the other model family than the Developer ([AGENTS.md Current authority](../../AGENTS.md#current-authority-restructured-per-owner-decision-010-step-2)).
- **Spec preflight:** run [spec_preflight.py](scripts/spec_preflight.py) on every hand-made spec, and record or dispatch it only after a `SPEC_PREFLIGHT_OK` result ([dispatch hygiene](../../.claude/skills/ai-team-delivery/pm-continuation.md#dispatch-hygiene)).
- **Scope:** list every write path, and every test module to run on EC2, in the read paths ([WORKFLOW.md](WORKFLOW.md), [dispatch hygiene](../../.claude/skills/ai-team-delivery/pm-continuation.md#dispatch-hygiene)).
- **Fresh source:** fast-forward the canonical checkout to `origin/main` before dispatch, or llmtool refuses `LLMTOOL_SOURCE_STALE` ([dispatch hygiene](../../.claude/skills/ai-team-delivery/pm-continuation.md#dispatch-hygiene)).
- **Task IDs:** use one Task ID per work package, and never reuse the ID of a retired D6 (`D6_TASK_ALREADY_EXISTS`) ([dispatch hygiene](../../.claude/skills/ai-team-delivery/pm-continuation.md#dispatch-hygiene)).
- **Background runs:** never wrap `llmtool task delegate` in `timeout`; run it in the background and poll ([dispatch hygiene](../../.claude/skills/ai-team-delivery/pm-continuation.md#dispatch-hygiene)).
- **Test data:** every spec follows the four-point test data rule ([Owner #763 A](../../.claude/skills/ai-team-delivery/SKILL.md#test-data-rule-owner-763-a-2026-11-08)).
- **Delivery:** a dispatch counts as delivered only after an observed start receipt ([Transition record](../../.claude/skills/ai-team-delivery/pm-continuation.md#transition-record)).

## Normal path

- **One flow:** `llmtool task advance` runs one step at a time: push, EC2 before the PR, PR, Linux CI, formal review, PASS, `mac-ci`, Mac CI, then merge without a main sync ([WORKFLOW.md](WORKFLOW.md#normal-delivery-flow); flags: `llmtool task advance --help`).
- **Before review:** a Developer result is ready for review only after its EC2 `task remote-test` receipt ([validate before review](../../.claude/skills/ai-team-delivery/pm-continuation.md#validate-a-developer-result-before-review-owner-2026-11-02)).
- **Every result:** record the next decision for each PASS, FAIL or BLOCKED before turning to other work ([PM Continuation Contract](../../.claude/skills/ai-team-delivery/pm-continuation.md#every-result-gets-a-next-decision)).
- **Review FAIL:** the repair through `llmtool task repair TASK --executor-task D6 --pr N` lists every finding as fix, defer (Low or advisory only) or dispute ([PM Continuation Contract](../../.claude/skills/ai-team-delivery/pm-continuation.md#every-result-gets-a-next-decision)).
- **Test or CI failure:** `task advance` returns it to the original Developer on the test-failure count, and an environment conclusion waits uncounted ([WORKFLOW.md](WORKFLOW.md#normal-delivery-flow)).
- **AI Debug:** after the first failed correction in a confirmed family, run `llmtool task high-debug` before the second repair ([High Debug](../../.claude/skills/ai-team-delivery/pm-continuation-reference.md#high-debug)).
- **Merge:** a code PR merges only through `llmtool task advance --merge` or `llmtool task train`, never `gh pr merge` ([Transition record](../../.claude/skills/ai-team-delivery/pm-continuation.md#transition-record)).
- **Close-out:** after a merge train, run `llmtool task advance <task> --pr <N> --integration-pr <train>` for each original Task and confirm `step: CLOSED` before retiring D6s ([session close-out](../../.claude/skills/ai-team-delivery/pm-continuation-reference.md#session-close-out)).

## Failure recovery

Legal recovery commands (the manual flow only when `task advance` cannot run):

- **Manual flow:** commit in the D6, run `d6_worktree_lifecycle.py --record-result-task-id <d6>`, run `llmtool task remote-test`, then request review ([manual recovery flow](../../.claude/skills/ai-team-delivery/pm-continuation.md#manual-recovery-flow)).
- **UNKNOWN repair claim:** `llmtool task repair TASK --executor-task D6 --pr N --recover-claim REPAIR_TASK_ID` settles it after its evidence checks, and the TaskStore is never edited by hand ([WORKFLOW.md](WORKFLOW.md#normal-delivery-flow)).
- **Repair claim left CLAIMED after a coded pre-launch refusal (for example `DELEGATE_HIGH_DEBUG_TASK_REQUIRED`):** re-running task repair against the same verdict with the now required references replays the claim (function `repair_review` in [review_repair.py](llmtool/review_repair.py)) with no new repair count, and if a newer verdict has arrived on that head, use a `PM_SPEC_CORRECTION` continuing the newest Task in the chain, never the claimed repair Task, because the recover-claim option does not apply since it accepts only UNKNOWN claims ([Issue #2971](https://github.com/davidcatcat/davidcattoolsproject/issues/2971)).
- **UNKNOWN review repair outcome:** a review repair whose run finished with an unknown outcome (dispatch boundary `STARTING`) cannot be retried on the same claim, and a same-head re-review still refuses `REPAIR_HEAD_ALREADY_CLAIMED` on `task repair`; back up and restore only the changed files so the D6 returns to the claim head, then for an ordinary ROOT continue the ROOT or the newest correction already in that lineage (never a claimed repair Task) with a `PM_SPEC_CORRECTION` whose goal states the original findings, while a split child can only use the lineage `REPLAN` ([Issue #2781](https://github.com/davidcatcat/davidcattoolsproject/issues/2781)).
- **Worker back after quota:** relay the Owner's words, then run `llmtool worker-quota-recovered <worker> --owner-relay <URL>` ([quota continuation](../../.claude/skills/ai-team-delivery/pm-continuation-reference.md#quota-and-reviewer-continuation)).
- **High Debug screen block:** record hits with `python -m llmtool.high_debug screen-disposition`, or use `screen-recover` when hits were omitted ([sensitive-screen refusals](../../.claude/skills/ai-team-delivery/pm-continuation.md#sensitive-screen-refusals-owner-2026-11-05-981)).
- **BLOCKED:** confirm the cause with evidence, classify it, then retry (transient only), reassign or isolate ([BLOCKED](../../.claude/skills/ai-team-delivery/pm-continuation.md#blocked-diagnose-then-retry-reassign-or-isolate)).
- **`MAIN_PIN_COMMIT_MISSING`:** the main commit the step pins is missing from the local checkout, so fetch main first and then rerun the step ([PR #2567](https://github.com/davidcatcat/davidcattoolsproject/pull/2567)).
- **Dispute withdraw:** `task dispute withdraw` withdraws only the PM's own dispute, while the finding stays on the record and then goes through normal repair ([dispute background #2087](https://github.com/davidcatcat/davidcattoolsproject/issues/2087), [PR #2579](https://github.com/davidcatcat/davidcattoolsproject/pull/2579)).
- **Dispute ruling:** open a dispute with `task dispute open` (evidence on the PR) and rule it only through `task dispute arbitrate` (llmtool chooses the arbiter and records the ruling; `task dispute rule` is retired and refuses `DISPUTE_RULE_MANUAL_RETIRED`, with no PM-written ruling, PM-chosen reviewer or PM-chosen outcome) ([#2087](https://github.com/davidcatcat/davidcattoolsproject/issues/2087), [dispute arbiter design](../../docs/design/dispute-arbiter-trusted-path-2087.md)).

Refusals not to retry unchanged:

- **Sensitive screen** (for example `DEVELOPER_OUTPUT_SENSITIVE`): stop, record metadata only, and never reword, reshape or resend ([sensitive-screen refusals](../../.claude/skills/ai-team-delivery/pm-continuation.md#sensitive-screen-refusals-owner-2026-11-05-981)).
- **Confirmed safety refusal:** it is never routed around, and reassignment resets no count ([confirmed refusals](../../.claude/skills/ai-team-delivery/pm-continuation.md#confirmed-refusals-owner-o5-1943)).
- **`WORKER_QUOTA_UNAVAILABLE`:** wait for expiry or the recorded recovery, and never take a paid fallback ([quota continuation](../../.claude/skills/ai-team-delivery/pm-continuation-reference.md#quota-and-reviewer-continuation)).
- **`DEVELOPER_GW_AGENT_GATEWAY_STALE`:** the home LLM dispatch is refused before it touches the Task because the installed gateway no longer matches main, so the attempt is not counted as a home LLM failure; ask for the gateway to be synced before dispatching again ([Issue #1502](https://github.com/davidcatcat/davidcattoolsproject/issues/1502), [PR #2582](https://github.com/davidcatcat/davidcattoolsproject/pull/2582)).
- **`TASK_STORE_ARTIFACT_SENSITIVE`:** the Developer output was blocked by the sensitive-content screen, so handle it like a sensitive-screen refusal: stop, record metadata only, and never reword, reshape or resend ([PR #2567](https://github.com/davidcatcat/davidcattoolsproject/pull/2567)).
- **`TEST_FAIL_LIMIT_REACHED` or a spent repair cap:** no further repair on that chain; follow the Debug and split rule ([repair cap](../../.claude/skills/ai-team-delivery/pm-continuation-reference.md#repair-cap)).
- **`CONTINUES_*` and `CONTINUATION_LINK_REQUIRED`:** the chain shape is refused with no override ([lineage_counts.py](llmtool/lineage_counts.py)).
- **`MODULE_NOT_ADMITTED`, `RECEIPT_HEAD_UNRECORDED`, `RECEIPT_HEAD_MISMATCH`:** fix the Task read paths or the recorded result head first, since an unchanged rerun refuses again ([remote_test.py](llmtool/remote_test.py)).
- **`MERGE_ACCEPTANCE_CARRY_*`:** ask the Owner again for the current head ([escalation](../../.claude/skills/ai-team-delivery/pm-continuation.md#escalate-only-when-continuing-is-not-allowed)).
- **`REPAIR_CODEX_DEVELOPER_RETIRED`, `COMPANY_GW_DIRECT_RETIRED`:** the route is retired, so choose an `ALLOWED` Developer route ([AGENTS.md Current authority](../../AGENTS.md#current-authority-restructured-per-owner-decision-010-step-2)).

## Limits

Read each value in its source; this page copies none.

- **Dispatch switches:** [worker-dispatch.json](worker-dispatch.json).
- **Route models, effort, timeouts and diff size; Reviewer and Debug models:** [developer-routes.json](developer-routes.json).
- **Repair, Debug, child split, replan, test-fail, review-fail, Owner-notice and timeout-continuation caps:** [policy.json](policy.json).
- **Spec check large-file line count, merge train member count and files per PR, revert scope and D6 writer lease:** `spec_preflight_large_file_lines`, `merge_train_members_max`, `merge_train_files_per_pr_max`, `revert_scope_prs_max` and `d6_writer_lease_hours` in [policy.json](policy.json).
- **Optional caps not present in policy.json:** they keep their defaults in the llmtool policy loader module.
- **Continuation chain length:** `MAX_CHAIN` in [lineage_counts.py](llmtool/lineage_counts.py).
- **EC2 module admission and receipts:** `_task_path_modules` and `_validate_remote_receipt` in [remote_test.py](llmtool/remote_test.py).
- **Spec text, acceptance count, edits and ladder tiers:** `check`, `REPAIR_ROOM_MAX_ACCEPTANCE`, `check_edits` and `LADDER_SIZES` in [spec_preflight.py](scripts/spec_preflight.py).

## Known cases

One prevention line each.

- **WP-5 (test module missing from read, EC2 refused):** list every test module to run on EC2 in the Task read paths before dispatch, because remote-test admits only modules declared in the Task paths ([#1943 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/1943#issuecomment-6911682241)).
- **#2194 (spec refused custom families, 55 tests broke):** before a spec makes code refuse a kind of value, dispatch a read-only investigation to Developer or AI Debug to find existing tests and callers that use it ([#2190 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/2190#issuecomment-6909409750)).
- **#2202 (comment-only gate forgeable):** never accept a gate that a GitHub comment alone can satisfy, since every agent posts as one login ([#2202](https://github.com/davidcatcat/davidcattoolsproject/issues/2202)).
- **Dispatch after failed preflight:** a `SPEC_PREFLIGHT_FAIL` or `SPEC_PREFLIGHT_INVALID` result means fix the spec and rerun preflight, never dispatch ([#1817 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/1817#issuecomment-6911866400)).
- **Wrong High Debug arguments:** take `task high-debug` arguments from `llmtool task high-debug --help` and the recorded failed-correction family, never from memory ([#1817 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/1817#issuecomment-6911866400)).
- **Status from intent:** report a state only from observed evidence (a start receipt, a verdict comment, a check conclusion), never from a plan or a sent command ([#1817 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/1817#issuecomment-6911866400)).
- **Drop and split (#2373):** `llmtool task split --replaces` names the child Task IDs the new split child replaces, and a `llmtool task drop` without `--final` is refused with `LINEAGE_SUCCESSOR_REQUIRED` when it would end the root `FAILED` while a child slot or the `REPLAN` still remains; `--final` is the explicit final abandonment of the lineage ([Issue #2373](https://github.com/davidcatcat/davidcattoolsproject/issues/2373), [PR #2599](https://github.com/davidcatcat/davidcattoolsproject/pull/2599)).
- **Start failure or no work (#2188):** a delegate that failed before it ran is excluded from the repair cap only when llmtool classifies it as a known pre-launch refusal or a proven no-work run; any other start failure still counts; check [#2188](https://github.com/davidcatcat/davidcattoolsproject/issues/2188) and [PR #2235](https://github.com/davidcatcat/davidcattoolsproject/pull/2235) before planning repairs.
- **Route switch after a Claude quota stop (#1817):** plan a fresh D6 and a new High Debug, since the moved repair loses the original binding ([#1817 comment](https://github.com/davidcatcat/davidcattoolsproject/issues/1817#issuecomment-6932763555)).
- **Reviewer choice (#2223):** `claude-reviewer` is `ALLOWED` in [worker-dispatch.json](worker-dispatch.json), so the formal Reviewer is chosen by the cross-family pairing rule (the model family different from the Developer) instead of a hardcoded `codex-reviewer` ([PR #2223](https://github.com/davidcatcat/davidcattoolsproject/pull/2223)).
- **Read scope misses touched test modules:** dispatch a read-only Developer investigation to find every test module that patches or asserts a symbol the change touches ([PR #2232](https://github.com/davidcatcat/davidcattoolsproject/pull/2232), [PR #2240](https://github.com/davidcatcat/davidcattoolsproject/pull/2240)).

## Verified repair and High Debug rules

Checked by the Advisor on main `47cfbbd8` ([Issue #2775](https://github.com/davidcatcat/davidcattoolsproject/issues/2775), [PR #2776](https://github.com/davidcatcat/davidcattoolsproject/pull/2776)); the linked source wins if this page differs.

- **Review repair RCA:** no RCA is needed when the current D6 head has a bound formal PASS and there is no repair packet, whatever the other conditions; from the fourth review-bucket repair on, the RCA is waived only when the D6 has EC2 test evidence and at most three formally reviewed heads, and when the D6 has no EC2 evidence, the data is malformed, or four or more heads were formally reviewed, the RCA stays required in those cases, and the delegate gate in [task_submission_cli.py](llmtool/task_submission_cli.py) decides if the page differs ([PR #2776](https://github.com/davidcatcat/davidcattoolsproject/pull/2776), [task_submission_cli.py](llmtool/task_submission_cli.py)).
- **Repair write paths:** task repair and the EC2 or CI repair that `task advance` routes keep the write paths of the ROOT Task; widening write paths needs a `PM_SPEC_CORRECTION` continuation, and that run counts in the review bucket ([review_repair.py](llmtool/review_repair.py)).
- **Spec correction lineage:** a `PM_SPEC_CORRECTION` continues the ROOT, or the newest correction already in that lineage, never a claimed repair Task, because the completion artifact chain follows `continues` back to the ROOT; after a correction, advance and review the newest correction Task, because review of the ROOT uses only the ROOT contract ([PR #2799](https://github.com/davidcatcat/davidcattoolsproject/pull/2799), [PR #2808](https://github.com/davidcatcat/davidcattoolsproject/pull/2808)).
- **Review bucket counts:** `repair_max` counts every effective run in the review bucket, including a run that started and changed files but whose result was refused ([task_submission_cli.py](llmtool/task_submission_cli.py)).
- **High Debug `-ec2` families:** a High Debug whose family ends in `-ec2` needs an EC2 FAIL receipt at the head for an admitted module; a hosted CI failure does not count ([high_debug.py](llmtool/high_debug.py)).
