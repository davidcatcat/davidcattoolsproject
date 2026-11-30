# A13 Design Notes Index

Status: index note (docs only). This index has one row per `docs/design/a13-*.md`
file in this Task's read set. Milestone, purpose, and status are taken only from
each note's own text; a value the note does not state is `UNKNOWN`. Purpose is
the note's own one-line description, not an interpretation. Rows are sorted by
milestone (`A13.0` to `A13.7`, then `UNKNOWN`), then by file name.

Tracking: [#2793](https://github.com/davidcatcat/davidcattoolsproject/issues/2793).

| File | Milestone | Purpose | Status |
| --- | --- | --- | --- |
| [a13-exit-evidence.md](a13-exit-evidence.md) | A13.0 | Maps the approved A13.0 exit checklist to existing evidence and the remaining PM checks. | UNKNOWN |
| [a13-inventory-count-reconciliation.md](a13-inventory-count-reconciliation.md) | A13.0 | Records which verified counts exist, their counting units, and why the aggregate sources do not establish the missing item-level mapping. | UNKNOWN |
| [a13-osr-personal-defaults-crosswalk.md](a13-osr-personal-defaults-crosswalk.md) | A13.0 | Records verified source behaviour and the remaining first-run portability evidence for OSR-22. | UNKNOWN |
| [a13-osr-policy-ownership-crosswalk.md](a13-osr-policy-ownership-crosswalk.md) | A13.0 | Crosswalks the remaining A13.0 OSR finding on policy ownership across the installed layout and project registration. | UNKNOWN |
| [a13-profile-wiring-revision-rollback.md](a13-profile-wiring-revision-rollback.md) | A13.0 | Provides the rollout and rollback checklist for A13.0 profile wiring. | UNKNOWN |
| [a13-profile-wiring-verification.md](a13-profile-wiring-verification.md) | A13.0 | Provides the A13.0 profile-wiring verification checklist. | UNKNOWN |
| [a13-project-context-consumer-handoff.md](a13-project-context-consumer-handoff.md) | A13.0 | Records the explicit deferral of unwired ProjectContext consumers required by the A13.0 exit checklist. | UNKNOWN |
| [a13-test-execution-modes.md](a13-test-execution-modes.md) | A13.0 | Defines the A13.0 test-mode interface and its phase boundaries. | decided |
| [a13-1-github-target-identity-design.md](a13-1-github-target-identity-design.md) | A13.1 | Designs the target branch, GitHub identity, and permissions boundary. | proposed |
| [a13-1-registration-trust-design.md](a13-1-registration-trust-design.md) | A13.1 | Designs the project registry, stable repository identity, project-scoped trust file and policy, and legacy self-development migration. | proposed |
| [a13-1-worktree-environment-design.md](a13-1-worktree-environment-design.md) | A13.1 | Designs the canonical root, worktree boundary, D6 environment, and repository/origin verification. | proposed |
| [a13-3-state-inventory.md](a13-3-state-inventory.md) | A13.3 | Inventories every place llmtool keeps or reads per-user state outside a repository. | inventory |
| [a13-4-packaging-resources-design.md](a13-4-packaging-resources-design.md) | A13.4 | Inventories source-tree data and script resources and proposes portable rules for installed wheel or npm artifacts. | proposed |
| [a13-5-provider-inventory.md](a13-5-provider-inventory.md) | A13.5 | Inventories user-owned providers and their shared configuration and dispatch mechanisms. | inventory |
| [a13-claude-config-boundary.md](a13-claude-config-boundary.md) | UNKNOWN | Records two existing Claude configuration boundaries and the user-owned account verification still needed. | UNKNOWN |
| [a13-config-read-boundary.md](a13-config-read-boundary.md) | UNKNOWN | Inventories verified config-read paths so A13 does not assume every reader performs the same filesystem checks. | UNKNOWN |
| [a13-d6-cli-refusal-boundary.md](a13-d6-cli-refusal-boundary.md) | UNKNOWN | Compares the historical D6 missing-root traceback with the current CLI refusal. | UNKNOWN |
| [a13-doctor-readiness-boundary.md](a13-doctor-readiness-boundary.md) | UNKNOWN | Records what the current offline doctor covers, its historical OSR-10 correspondence, and separate product acceptance. | UNKNOWN |
| [a13-dry-run-acceptance-crosswalk.md](a13-dry-run-acceptance-crosswalk.md) | UNKNOWN | Crosswalks the dry-run blocker to the first positive check, with both rows pending. | UNKNOWN |
| [a13-external-repo-dry-run-baseline.md](a13-external-repo-dry-run-baseline.md) | UNKNOWN | Records the historical #1230 D2(B) dry run as a verified fact base for A13.1 and A13.2. | UNKNOWN |
| [a13-git-layout-boundary.md](a13-git-layout-boundary.md) | UNKNOWN | Records where current code refuses a Git layout with a differently named common directory and hands broader support to project registration. | UNKNOWN |
| [a13-index.md](a13-index.md) | UNKNOWN | Indexes the A13 design notes with their milestone, purpose, and stated status. | UNKNOWN |
| [a13-npm-launcher-design.md](a13-npm-launcher-design.md) | UNKNOWN | Designs the npm distribution launcher, Python discovery, install-time artifact identity, pack layout, and package-data resolution. | proposed |
| [a13-opencode-route-boundary.md](a13-opencode-route-boundary.md) | UNKNOWN | Separates accepted OpenCode model syntax, dispatch authorization, and direct versus Host runtime dependencies. | UNKNOWN |
| [a13-osr-agy-isolation-crosswalk.md](a13-osr-agy-isolation-crosswalk.md) | UNKNOWN | Records which host can run the AGY Developer write-boundary check and the related isolation boundary. | UNKNOWN |
| [a13-osr-ci-remote-crosswalk.md](a13-osr-ci-remote-crosswalk.md) | UNKNOWN | Crosswalks OSR-07 and OSR-27 to their current consumers and remaining A13 validation. | UNKNOWN |
| [a13-osr-config-crosswalk.md](a13-osr-config-crosswalk.md) | UNKNOWN | Crosswalks the OSR rows that have merged configuration and identity boundary notes. | UNKNOWN |
| [a13-osr-crosswalk.md](a13-osr-crosswalk.md) | UNKNOWN | Crosswalks four OSR findings to their evidence at pinned main. | UNKNOWN |
| [a13-osr-index-part2.md](a13-osr-index-part2.md) | UNKNOWN | Indexes every OSR identifier in seven crosswalk notes with its relative link and stated target milestone. | UNKNOWN |
| [a13-osr-index.md](a13-osr-index.md) | UNKNOWN | Indexes every OSR identifier in five crosswalk notes with its relative link and stated target milestone. | UNKNOWN |
| [a13-osr-platform-crosswalk.md](a13-osr-platform-crosswalk.md) | UNKNOWN | Crosswalks the platform slice of OSR-16, OSR-23, and OSR-25. | UNKNOWN |
| [a13-osr-privacy-packaging-crosswalk.md](a13-osr-privacy-packaging-crosswalk.md) | UNKNOWN | Crosswalks the historical OSR-03 privacy and distribution scope finding as an evidence boundary only. | UNKNOWN |
| [a13-osr-registration-packaging-crosswalk.md](a13-osr-registration-packaging-crosswalk.md) | UNKNOWN | Crosswalks three historical OSR findings affecting registration and clean installation to their next acceptance milestones. | UNKNOWN |
| [a13-osr-release-metadata-crosswalk.md](a13-osr-release-metadata-crosswalk.md) | UNKNOWN | Crosswalks the OSR-02 license and notices finding to its owning milestone. | UNKNOWN |
| [a13-osr-runtime-crosswalk.md](a13-osr-runtime-crosswalk.md) | UNKNOWN | Crosswalks the OSR runtime subset of OSR-13, OSR-14, OSR-15, and OSR-21. | UNKNOWN |
| [a13-osr-trust-roots-crosswalk.md](a13-osr-trust-roots-crosswalk.md) | UNKNOWN | Inventories traceable rows for trusted D6 roots (OSR-04) and protected evidence locations (OSR-05). | UNKNOWN |
| [a13-platform-assumptions.md](a13-platform-assumptions.md) | UNKNOWN | Inventories current-main platform assumptions as a verified subset of the historical 43-point mapping. | UNKNOWN |
| [a13-platform-coverage.md](a13-platform-coverage.md) | UNKNOWN | Provides the evidence matrix for the A13 platform coverage slice of OSR-16, OSR-23, and OSR-25. | UNKNOWN |
| [a13-pm-runtime-binding-boundary.md](a13-pm-runtime-binding-boundary.md) | UNKNOWN | Compares historical and current PM runtime selection and the installed-runtime evidence still needed. | UNKNOWN |
| [a13-profile-wiring-evidence.md](a13-profile-wiring-evidence.md) | UNKNOWN | Indexes the A13 profile-wiring evidence subset by merged PR. | UNKNOWN |
| [a13-remote-test-profile-boundary.md](a13-remote-test-profile-boundary.md) | UNKNOWN | Lists the advisor-verified remote-test profile selection paths and regression cases a behaviour-neutral change must preserve. | UNKNOWN |
| [a13-role-session-assumptions.md](a13-role-session-assumptions.md) | UNKNOWN | Records a verified subset of historical provider and session portability findings. | UNKNOWN |
| [a13-state-location-boundary.md](a13-state-location-boundary.md) | UNKNOWN | Records current state-location behaviour at a pinned commit without choosing a universal state directory. | UNKNOWN |
| [a13-tool-lookup-boundary.md](a13-tool-lookup-boundary.md) | UNKNOWN | Separates three tool lookup styles and their boundaries. | UNKNOWN |
| [a13-trust-json-design-369.md](a13-trust-json-design-369.md) | UNKNOWN | Provides an offline copy of the Owner-only trust.json design specification from #369. | UNKNOWN |
