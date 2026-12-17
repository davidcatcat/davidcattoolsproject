# Test layout: status (2793)

This page records the state of the work planned in the design note [test-path-profile-2793.md](test-path-profile-2793.md) in this folder.

## The problem

Product code still writes this repository's test folders as literals in several modules. The test profile cannot serve those places, because it only says which runner kind owns a path; it cannot say which folders hold tests or where the file of a named test module lies.

## The Advisor's rulings, of 2026-12-18

The note's option B is accepted: a small layout value beside the test profile, and the profile itself is not changed. The layout lives in a module of its own. A layout is checked against a profile when the two are put together, so a project's layout cannot drift from its profile. The pattern kept in the advance module for old importers stays. Rules about this repository alone stay literals: the rule for which chat window tests need the Owner's acceptance, the helper files of a carried change and the Mac paths. No policy file for each repository is built, so piece 6 of the note is dropped.

## Order of the pieces

Each piece changes no behaviour for this repository.

1. The layout module with a default equal to this repository's layout and no caller. In work.
2. The read scope advice, the spec template and the spec preflight script read the layout. Not started.
3. The main incident store reads the layout. Not started.
4. The advance module reads the layout for its module search, candidate paths and failing test dependencies. Not started; it waits for other work on the same file.
5. The submission module reads the layout for the test paths of a remote Task and the Codex Developer prompt. Not started; it waits for other work on the same file.

## What this does not do

It adds no setting and no way for a project to give its own layout yet; that comes after the callers are wired.
