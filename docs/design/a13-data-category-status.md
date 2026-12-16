# Status of the Data Category Part of A13

The options are described in the design note [a13-project-tests-and-data-class.md](a13-project-tests-and-data-class.md) in this folder.

## Merged in PR 4328

- A project's trust record may carry a data category and a list of allowed providers. The two come together or not at all, and a record with neither stays valid as before.
- The category is one of four fixed values: public, internal, restricted and local only, with the last one written in capitals with an underscore, `LOCAL_ONLY`. The list is non-empty, has no repeats, and names only the five Developer providers: `claude`, `codex`, `opencode`, `agy` and `gw-agent`. Anything else refuses the record with the schema's existing invalid code.
- One decision function, in the module that the PR added beside the trust schema module, answers whether a provider may receive the project's code. A project that declared nothing gets a no, with the code `PROJECT_PROVIDER_UNDECLARED`. A provider not on the list gets a no, with the code `PROJECT_PROVIDER_NOT_ALLOWED`. A Reviewer route is judged by its model family (the state of main; the correction is planned, see Not yet on main).

## Merged in PR 4335

- The project listing rows now carry each project's declaration.

## Merged in PR 4351

- A new project can be registered with its data category and its allowed providers.

## Merged in PR 4352

- The project list and the doctor check show each project's declared data category and providers, or that it declared none.

## Not yet on main

- Nothing refuses a dispatch by the declaration yet: nothing calls the decision function, so Developer dispatch, review dispatch and AI Debug do not check it. The planned order of the enforcement pieces is: first, the loaded project setting keeps the declaration so the decision can be asked from it; then review dispatch and the arbiter refuse before any claim, worktree or prompt; then AI Debug the same; last, the Developer delegates.
- The home LLM route does not take its data category from the project.
- The Owner's rule (answer 5.a, relayed on #2793): a project that declared nothing is not sent to any provider once enforcement is in.
- As planned work not on main, a route will be judged by the service that receives the code, so a review through the AGY service will need `agy` on the project's list even when the model is of the Claude family (Advisor ruling of 2026-12-16 on #2793). The statement above that a Reviewer route is judged by its model family is the state of main, and this correction is planned.
- Open point: registration only creates; changing the declaration of an already registered project has no command yet.
