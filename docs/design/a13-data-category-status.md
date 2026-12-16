# Status of the Data Category Part of A13

The options are described in the design note [a13-project-tests-and-data-class.md](a13-project-tests-and-data-class.md) in this folder.

## Merged in PR 4328

- A project's trust record may carry a data category and a list of allowed providers. The two come together or not at all, and a record with neither stays valid as before.
- The category is one of four fixed values: public, internal, restricted and local only, with the last one written in capitals with an underscore, `LOCAL_ONLY`. The list is non-empty, has no repeats, and names only the five Developer providers: `claude`, `codex`, `opencode`, `agy` and `gw-agent`. Anything else refuses the record with the schema's existing invalid code.
- One decision function, in the module that the PR added beside the trust schema module, answers whether a provider may receive the project's code. A project that declared nothing gets a no, with the code `PROJECT_PROVIDER_UNDECLARED`. A provider not on the list gets a no, with the code `PROJECT_PROVIDER_NOT_ALLOWED`. A Reviewer route is judged by its model family.

## Not yet on main

- Nothing calls the decision function, so Developer dispatch, review dispatch and AI Debug do not check it. The project list does not accept a record that carries the declaration. Registration has no input that sets it. The home LLM route does not take its data category from the project.
- The Owner's rule for the later pieces is that a project that declared nothing is not dispatched to any provider.
