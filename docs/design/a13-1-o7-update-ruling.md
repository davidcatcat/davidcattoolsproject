# A13.1 O7: ruling on changing the settings of a registered project (#2793)

Status: **Advisor ruling of 2026-12-22** on the options page
[a13-1-o7-options.md](a13-1-o7-options.md) in the same folder. It changes no
code.

This ruling rules on the operation update only. Re-validate, unregister and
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

The library step is in work and the command follows; neither is merged as of
this date.
