# Test layout: status (2793)

This page records the state of the work planned in the design note [test-path-profile-2793.md](test-path-profile-2793.md) in this folder.

## The problem

Product code still writes this repository's test folders as literals in several modules. The test profile cannot serve those places, because it only says which runner kind owns a path; it cannot say which folders hold tests or where the file of a named test module lies.

## The Advisor's rulings, of 2026-12-18

The note's option B is accepted: a small layout value beside the test profile, and the profile itself is not changed. The layout lives in a module of its own. A layout is checked against a profile when the two are put together, so a project's layout cannot drift from its profile. The pattern kept in the advance module for old importers stays. Rules about this repository alone stay literals: the rule for which chat window tests need the Owner's acceptance, the helper files of a carried change and the Mac paths. No policy file for each repository is built, so piece 6 of the note is dropped.

## Order of the pieces

Each piece changes no behaviour for this repository.

1. The layout module with a default equal to this repository's layout. Merged, pull request 4463.
2. The spec template and the spec preflight script read the layout. Merged, pull request 4467. The read scope advice was left out, because it holds no test folder literal.
3. The main incident store reads the layout for the folder and keeps its own narrower rule for a module name. Merged, pull request 4466.
4. The advance module reads the layout in the four places that turn a test module name into paths; each place keeps its own name rule. Merged, pull request 4469.
5. The submission module reads the layout where it builds a Task's default test commands. Merged, pull request 4468.

## What stays a literal on purpose

The rule for which chat window tests need the Owner's acceptance, the helper files and file pattern of a carried change, the Mac paths, the pattern kept for old importers, the folders of the two repository checks that the failure overlap rule names, the table that maps this repository's source files to their tests, and the default profile itself. These are rules or data about this repository alone.

## What this does not do

All five pieces are merged and nothing is left of this work. It adds no setting and no way for a project to give its own layout; that is decided with the work on tests of a registered project.
