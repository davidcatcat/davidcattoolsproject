# A13.1 O7: ruling on changing the settings of a registered project (#2793)

Status: **Advisor ruling of 2026-12-22** on the options page
[a13-1-o7-options.md](a13-1-o7-options.md) in the same folder. It changes no
code.

This page rules on the operations update and unregister; re-validate and
rollback stay open and refused.

## Answers to the questions of section 7 of the options page

1. Which settings may change. An update may change only the checks, the
   declared kind of data (the field `data_class`) and the allowed providers;
   the roots, repository, branch, identities, permissions and the key stay as
   registered.

2. Whether the earlier settings are kept. One copy of the settings before the
   last update is kept in the project's own folder; nothing is deleted.

3. What the changed digest means for other records. Records bound to the old
   digest lapse, the consent for external writes among them.

4. The order of the writes. Option B with the kept copy: the copy is written
   first, then the settings file, and the registry last. After a cut in
   between, the project is refused, and the same update, planned and confirmed
   again, completes it; a settings file whose digest is neither the registered
   one nor explained by the kept copy is never adopted.

14. Who confirms, for update only. The user confirms the digest of the plan,
    as at registration, and a consent for external writes has to be given
    again.

15. The state after a cut, for update only. The state after such a cut is the
    one named under question 4.

## Reading on main 3ea02e77

A Task's binding covers the roots and the repository only, in `trust.py`, so
an update does not unbind Tasks or worktrees.

For update, the library step is merged by pull request 4814, merge 2fd692d9,
and the command project update by pull request 4826, merge dd812b44.

## Unregister, ruling of 2026-12-22

- Option B of section 5 of the options page is chosen, so only the
  project's entry leaves the registry.
- Nothing is deleted; the project's folder, its Task records, its worktrees
  and its repository stay.
- The key cannot be registered again while its folder is there.
- A registry without any project is kept as a valid file.
- The project that the migration marker names is refused.
- A project with an unfinished Task, or with a Task record that cannot be
  read, is refused.
- The user confirms the digest of the plan.
- The library step is merged by pull request 4819, merge 85cda46b, and the
  command project unregister by pull request 4834, merge 67a8dd41, with a
  form that only shows the plan and a form that applies the confirmed plan.
