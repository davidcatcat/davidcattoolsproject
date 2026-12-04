"""Cumulative A13 integration guard: the target-branch modules agree.

The three merged A13 modules each apply the target-branch rule of
``llmtool.project_github_identity``:

* ``llmtool.project_target_branch_guard.require_supported_target_branch``
  (the fail-closed guard, which adds its own unaudited-caller rule on top
  of the shared plain rule);
* ``llmtool.target_branch_suggest.suggest_target_branch`` (the
  target-branch suggestion);
* ``llmtool.project_github_identity`` itself (two validators: the plain
  target-branch rule and the full registration rule).

Each module has its own unit tests, but nothing checks that the three
agree with each other on the same branch names.  This module supplies one
set of synthetic branch names -- accepted names and refused names of
several kinds -- and checks, for each name, that the four answers agree
with the relation the module docstrings state:

* a name the registration rule accepts is accepted by the plain rule, is
  returned unchanged by the suggestion and is returned unchanged by the
  guard for an audited caller;
* a name the plain rule refuses is refused by all of them.

It also checks the guard's own rule on top of the shared rule: for a
caller that is not audited only the branch ``main`` is returned, any
other valid name is refused with the guard's own error type, and a
caller flag that is not an exact bool is refused.  Finally it checks
that no refusal of the guard or the suggestion carries the refused
branch name, neither in an error message nor in the refusal code the
suggestion gives back.

Every expectation below is derived from the branch names defined in this
file and the relation above; nothing is copied from a private constant
of the modules under test.  The modules are imported purely in memory
(loading source from the read set and compiling with the standard
library) and are used as they are: no production module is changed, no
network is used, no real home directory and no filesystem access happen
beyond reading the module sources.
"""

import importlib.util
import os
import sys
import unittest

# ---------------------------------------------------------------------
# In-memory import of the production package.  The package has no
# __init__.py; a synthetic package object is created and the real module
# files are loaded into it with their real relative names so the relative
# imports inside the modules resolve.  Only stdlib and the four read
# paths are involved.
# ---------------------------------------------------------------------

_PKG_NAME = "llmtool"
_PACKAGE_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, _PKG_NAME
)
_SOURCE_NAMES = (
    "github_identity.py",
    "project_github_identity.py",
    "project_target_branch_guard.py",
    "target_branch_suggest.py",
)


def _import_a13_modules():
    """Load the A13 modules into a synthetic in-memory package."""
    if _PKG_NAME in sys.modules:
        package = sys.modules[_PKG_NAME]
    else:
        import types

        package = types.ModuleType(_PKG_NAME)
        package.__path__ = [os.path.abspath(_PACKAGE_DIR)]
        sys.modules[_PKG_NAME] = package
    loaded = {}
    for source_name in _SOURCE_NAMES:
        dotted = "{}.{}".format(_PKG_NAME, source_name[:-3])
        if dotted in sys.modules:
            loaded[source_name] = sys.modules[dotted]
            continue
        file_path = os.path.join(_PACKAGE_DIR, source_name)
        with open(file_path, "r", encoding="utf-8") as source_file:
            source_code = source_file.read()
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_file_location(dotted, file_path)
        )
        sys.modules[dotted] = module
        try:
            code = compile(source_code, file_path, "exec")
            module.__package__ = _PKG_NAME
            exec(code, module.__dict__)
        except BaseException:
            sys.modules.pop(dotted, None)
            raise
        loaded[source_name] = module
    return loaded


_MODULES = _import_a13_modules()
GitHubIdentity = _MODULES["github_identity.py"]
ProjectGitHubIdentity = _MODULES["project_github_identity.py"]
ProjectTargetBranchGuard = _MODULES["project_target_branch_guard.py"]
TargetBranchSuggest = _MODULES["target_branch_suggest.py"]

# Public names used throughout, bound exactly as the production modules
# expose them (no private constant is read from the modules).
_GitHubIdentityError = GitHubIdentity.GitHubIdentityError
_ProjectTargetBranchError = ProjectGitHubIdentity.ProjectTargetBranchError
_ProjectTargetBranchUnsupportedError = (
    ProjectTargetBranchGuard.ProjectTargetBranchUnsupportedError
)
_InvalidBranch = TargetBranchSuggest.INVALID_BRANCH
_require_supported_target_branch = (
    ProjectTargetBranchGuard.require_supported_target_branch
)
_suggest_target_branch = TargetBranchSuggest.suggest_target_branch
_valid_registration_target_branch = (
    ProjectGitHubIdentity.valid_registration_target_branch
)
_valid_target_branch = ProjectGitHubIdentity._valid_target_branch
_project_github_identity = ProjectGitHubIdentity.project_github_identity



# ---------------------------------------------------------------------
# Synthetic branch names.  They are deliberately ordinary, non-credential
# shaped strings (see the test data rule of Owner #763 A).
# ---------------------------------------------------------------------

# Names the full registration rule accepts.
ACCEPTED_NAMES = (
    "main",          # the one branch every caller may use
    "release-2",     # leading letter, digits and hyphen
    "feature/new-flow",  # slash and hyphen components
    "v1.0.0",        # dots in the middle
    "9to5",          # leading digit
    "feature_x",     # underscore
    "1.2",           # digits and a dot only
)

# Names the plain (git check-ref-format) rule refuses, in several
# refusal kinds, plus non-string values that rule also refuses.
REJECTED_PLAIN_NAMES = (
    "",                    # empty string
    "-",                   # leading hyphen
    "refs/heads/x",        # ref-namespace prefix
    "@",                   # bare at-sign
    "feature/",            # trailing slash
    "feature.",            # trailing dot
    "a//b",                # doubled slash
    "a..b",                # doubled dot
    "a@{b",                # at-brace sequence
    "a b",                 # space
    "a~b",                 # tilde
    "a^b",                 # caret
    "a:b",                 # colon
    "a?b",                 # question mark
    "a*b",                 # star
    "a[b]",                # brackets
    "a\\b",                # backslash
    "a\x01b",              # control character
    "a\x7fb",              # delete character
    ".hidden",             # dot-leading component
    "a.lock",              # .lock component
    "feature/new\n",       # trailing newline: a control character
    " feature",            # leading space
    None,                  # not a string
    123,                   # not a string
)

# Names that pass the plain rule but fail the full registration rule.
REJECTED_REGISTRATION_ONLY_NAMES = (
    "a" * 201,        # over the 200-character limit
)

# The only branch a caller that is not audited may use, fixed by the
# guard's own docstring.
_UNAUDITED_ONLY_BRANCH = "main"


def _branch_name_repository(name):
    """The parsed-repository shape the suggestion reads its value from."""
    return {"default_branch": name}


def _branch_mapping():
    """An arbitrary accepted branch mapping; the suggestion must not read
    its value from there."""
    return {"release": "feature/new-flow"}


def _project_identity_kwargs(target_branch):
    """Keyword arguments for the identity validator that differ only in
    the target branch under test."""
    return dict(
        owner_login="alpha-owner",
        ai_login="beta-builder",
        ai_gh_config_dir="/home/alpha/.config/gh",
        target_branch=target_branch,
        task_branch_prefix="task/",
        reviewer_branch_prefix="review/",
    )


def _plain_rule_refuses(name):
    """Expected refusal under the plain rule, derived from the name."""
    return not _valid_target_branch(name)


def _registration_rule_accepts(name):
    """Expected acceptance under the full registration rule, derived from
    the name."""
    return _valid_registration_target_branch(name)


class TestA13TargetBranchConsistency(unittest.TestCase):
    """The guard, the suggestion and the two identity validators agree."""

    # -- sanity of the synthetic data set, derived from the data -------

    def test_data_set_entries_are_supported_candidate_types(self):
        for name in ACCEPTED_NAMES:
            self.assertIsInstance(name, str)
        for name in REJECTED_PLAIN_NAMES + REJECTED_REGISTRATION_ONLY_NAMES:
            # Every entry of the data set is a branch-name candidate;
            # non-string entries are covered by the consistency tests.
            self.assertTrue(
                isinstance(name, (str, type(None), int))
            )

    def test_accepted_names_differ_from_refused_names(self):
        for accepted in ACCEPTED_NAMES:
            self.assertNotIn(accepted, REJECTED_PLAIN_NAMES)
            self.assertNotIn(accepted, REJECTED_REGISTRATION_ONLY_NAMES)

    # -- accepted names ---------------------------------------------------

    def test_accepted_names_follow_the_agreed_relation(self):
        for name in ACCEPTED_NAMES:
            # 1) The registration rule accepts the name (the data set is
            #    built to contain accepted names; assert it, derived from
            #    the module's own public validator).
            self.assertTrue(
                _registration_rule_accepts(name),
                "expected accepted name fails the registration rule: "
                "docstring/implementation mismatch",
            )
            # 2) Therefore the plain rule accepts it as well, by the
            #    relation "registration acceptance implies plain
            #    acceptance".
            self.assertFalse(
                _plain_rule_refuses(name),
                "plain rule refuses a name the registration rule accepts",
            )
            # 3) The suggestion returns it unchanged.
            suggestion = _suggest_target_branch(
                _branch_name_repository(name), _branch_mapping()
            )
            self.assertEqual(suggestion, name)
            # 4) The guard returns it unchanged for an audited caller.
            guarded = _require_supported_target_branch(name, True)
            self.assertEqual(guarded, name)
            # 5) The identity validator accepts it (the branch name
            #    differs from both prefixes, so the refusal can only
            #    come from the branch rule; the raised error must be the
            #    one that belongs to the branch rule).
            try:
                _project_github_identity(**_project_identity_kwargs(name))
            except Exception as exc:  # noqa: BLE001 - checked below
                self.fail(
                    "identity validator refused an accepted branch name "
                    "with {}: docstring/implementation mismatch".format(exc)
                )

    # -- names the plain rule refuses --------------------------------------

    def test_plain_refused_names_follow_the_agreed_relation(self):
        for name in REJECTED_PLAIN_NAMES:
            # 1) The plain rule refuses the name (derived from the data).
            self.assertTrue(
                _plain_rule_refuses(name),
                "expected refused name passes the plain rule: "
                "docstring/implementation mismatch",
            )
            # 2) The registration rule refuses it as well: the plain rule
            #    is the second conjunct of the registration rule, so a
            #    plain refusal implies a registration refusal.
            self.assertFalse(
                _registration_rule_accepts(name),
                "registration rule accepts a name the plain rule refuses",
            )
            # 3) The suggestion does not return the name; it gives back
            #    its fixed refusal code.
            suggestion = _suggest_target_branch(
                _branch_name_repository(name), _branch_mapping()
            )
            self.assertEqual(suggestion, _InvalidBranch)
            self.assertNotEqual(suggestion, name)
            # 4) The guard refuses the name regardless of the caller:
            #    for an audited caller the refusal must be the shared
            #    plain-rule error type.
            with self.assertRaises(_ProjectTargetBranchError):
                _require_supported_target_branch(name, True)
            # 5) The identity validator raises the branch-rule error.
            with self.assertRaises(_ProjectTargetBranchError):
                _project_github_identity(**_project_identity_kwargs(name))
            # 6) The identity validator does not raise the other
            #    identity error: only the branch part varies with the
            #    data, and the other fields are valid.
            with self.assertRaises(_ProjectTargetBranchError):
                try:
                    _project_github_identity(
                        **_project_identity_kwargs(name)
                    )
                except _GitHubIdentityError:
                    self.fail(
                        "identity validator used the identity error "
                        "for a branch-name refusal"
                    )
            # 7) No refusal carries the name (see the dedicated leak
            #    test below for the full check).
            self.assertTrue(
                not (isinstance(name, str) and name)
                or name not in suggestion,
                "suggestion refusal code carries the refused name",
            )

    # -- names only the registration rule refuses --------------------------

    def test_registration_only_refusals_agree_across_modules(self):
        for name in REJECTED_REGISTRATION_ONLY_NAMES:
            # The plain rule accepts the name.
            self.assertFalse(
                _plain_rule_refuses(name),
                "expected plain-valid name fails the plain rule",
            )
            # The registration rule refuses it.
            self.assertFalse(
                _registration_rule_accepts(name),
                "expected registration refusal passes the rule",
            )
            # The suggestion refuses it with its fixed code.
            suggestion = _suggest_target_branch(
                _branch_name_repository(name), _branch_mapping()
            )
            self.assertEqual(suggestion, _InvalidBranch)
            self.assertNotEqual(suggestion, name)
            # The identity validator refuses it with the branch-rule
            # error type.
            with self.assertRaises(_ProjectTargetBranchError):
                _project_github_identity(**_project_identity_kwargs(name))

    # -- the guard's own rule on top of the shared rule --------------------

    def test_unaudited_caller_only_gets_main(self):
        # Every accepted name except the one unaudited branch is
        # refused with the guard's own error type, and the main branch
        # is returned unchanged.
        for name in ACCEPTED_NAMES:
            if name == _UNAUDITED_ONLY_BRANCH:
                self.assertEqual(
                    _require_supported_target_branch(name, False),
                    _UNAUDITED_ONLY_BRANCH,
                )
                continue
            with self.assertRaises(
                _ProjectTargetBranchUnsupportedError
            ):
                _require_supported_target_branch(name, False)

    def test_unaudited_caller_refuses_plain_invalid_names_too(self):
        # A plain-invalid name is refused by the shared rule before the
        # unaudited rule is even reached, with the shared error type.
        for name in REJECTED_PLAIN_NAMES:
            with self.assertRaises(_ProjectTargetBranchError):
                _require_supported_target_branch(name, False)

    def test_caller_flag_must_be_an_exact_bool(self):
        for flag in (1, 0, "yes", "false", None):
            with self.assertRaises(
                _ProjectTargetBranchUnsupportedError
            ):
                _require_supported_target_branch(_UNAUDITED_ONLY_BRANCH, flag)
        # The two exact bools are the only accepted flags: True is
        # checked for every accepted name above; False is checked for
        # the unaudited-only name.
        self.assertEqual(
            _require_supported_target_branch(_UNAUDITED_ONLY_BRANCH, False),
            _UNAUDITED_ONLY_BRANCH,
        )

    # -- no refusal carries the refused name --------------------------------

    def test_refusals_never_carry_the_refused_name(self):
        # No refusal of the guard or the suggestion may carry the refused
        # branch name, neither in an error message nor in the refusal
        # code the suggestion gives back.  The guard's rule is the plain
        # (git check-ref-format) rule, not the full registration rule: an
        # audited caller may use any plain-valid branch (the guard's own
        # docstring), so a name only the registration rule refuses is
        # accepted and returned by the guard, while the suggestion and
        # the identity validator refuse it -- the documented
        # disagreement between the guard and the registration path.
        #
        # Every guard refusal path is checked for the name:
        #
        # * an unaudited caller, any name the plain rule refuses
        #   (guard refusal: the branch-rule error);
        # * an unaudited caller, an accepted name that is not the
        #   unaudited-only branch (guard refusal: the guard's own
        #   unsupported error, while a valid branch name is in hand);
        # * an audited caller, any name the plain rule refuses (guard
        #   refusal: the branch-rule error);
        # * any caller, a flag that is not an exact bool (guard refusal:
        #   the guard's own unsupported error, before the branch rule).

        # Path one: unaudited caller, plain-rule refusals.
        for name in REJECTED_PLAIN_NAMES:
            guard_exception = None
            try:
                _require_supported_target_branch(name, False)
            except Exception as exc:  # noqa: BLE001 - type asserted below
                self.assertIsInstance(
                    exc,
                    (_ProjectTargetBranchError,
                     _ProjectTargetBranchUnsupportedError),
                    "unexpected guard error type for refusal",
                )
                guard_exception = exc
            else:
                self.fail(
                    "guard accepted a name the plain rule refuses"
                )
            suggestion = _suggest_target_branch(
                _branch_name_repository(name), _branch_mapping()
            )
            self.assertEqual(suggestion, _InvalidBranch)
            if isinstance(name, str) and name:
                # The error message must not contain the name.
                self.assertNotIn(name, guard_exception.args[0])
                # Nor may the fixed refusal code.
                self.assertNotIn(name, suggestion)

        # Path two: unaudited caller, accepted names other than the
        # unaudited-only branch; the suggestion must agree and accept.
        for name in ACCEPTED_NAMES:
            if name == _UNAUDITED_ONLY_BRANCH:
                continue
            self.assertNotIn(name, _InvalidBranch)
            try:
                _require_supported_target_branch(name, False)
            except Exception as exc:  # noqa: BLE001 - type asserted
                self.assertIsInstance(
                    exc, _ProjectTargetBranchUnsupportedError,
                    "guard must refuse with its own error type",
                )
                # A valid branch name is in hand here; it must not
                # leak into the error message.
                self.assertNotIn(name, exc.args[0])
            else:
                self.fail(
                    "guard let an unaudited caller keep a non-main name"
                )
            # The suggestion's rule is the registration rule: it must
            # return the name, unchanged and not via the fixed code.
            self.assertEqual(
                _suggest_target_branch(
                    _branch_name_repository(name), _branch_mapping()
                ),
                name,
            )

        # Path three: audited caller, plain-rule refusals.  The guard's
        # audited path enforces the plain rule, so every plain-invalid
        # name is refused with the branch-rule error, even for an
        # audited caller.
        for name in REJECTED_PLAIN_NAMES:
            try:
                _require_supported_target_branch(name, True)
            except Exception as exc:  # noqa: BLE001 - type asserted
                self.assertIsInstance(
                    exc, _ProjectTargetBranchError,
                    "guard must refuse plain-invalid names with the "
                    "branch-rule error even for an audited caller",
                )
                if isinstance(name, str) and name:
                    self.assertNotIn(name, exc.args[0])
            else:
                self.fail(
                    "guard accepted an invalid name for an audited "
                    "caller"
                )

        # Path four: a registration-only refusal.  The guard accepts
        # and returns it (plain-valid) for an audited caller, while the
        # suggestion refuses it with the fixed code; that is the
        # documented disagreement between the guard's plain rule and
        # the registration rule, not a refusal.  No refusal here may
        # carry the name either: the suggestion's fixed code must not
        # contain it, and the guard's returned value is the name
        # itself, not a refusal.
        for name in REJECTED_REGISTRATION_ONLY_NAMES:
            guard_returned = _require_supported_target_branch(name, True)
            self.assertEqual(
                guard_returned, name,
                "guard's audited rule is the plain rule: a "
                "plain-valid name must be returned unchanged even "
                "though the registration rule refuses it",
            )
            suggestion = _suggest_target_branch(
                _branch_name_repository(name), _branch_mapping()
            )
            self.assertEqual(
                suggestion, _InvalidBranch,
                "suggestion refuses a registration-invalid name with "
                "the fixed code",
            )
            if isinstance(name, str) and name:
                self.assertNotIn(name, suggestion)
                self.assertNotIn(name, _InvalidBranch)
        # The flag is the input, not the branch name; a non-exact-bool
        # flag is refused before the branch rule, and its value must not
        # surface in the error message either.
        for flag in (1, 0, "yes", "false", None):
            # Derived from the flag's own type (the guard checks the
            # exact type, not just bool-ness); the assertion is
            # written without assertIsNotInstance for compatibility
            # with older test runners.
            self.assertTrue(type(flag) is not bool)
            try:
                _require_supported_target_branch(
                    _UNAUDITED_ONLY_BRANCH, flag
                )
            except Exception as exc:  # noqa: BLE001 - type asserted
                self.assertIsInstance(
                    exc, _ProjectTargetBranchUnsupportedError,
                    "a non-exact-bool flag must be refused",
                )
                self.assertNotIn(str(flag), exc.args[0])
            else:
                self.fail("guard accepted a caller flag that is not bool")

    def test_guard_return_values_only_carry_accepted_names(self):
        # The only values the guard may ever return are the accepted
        # names (audited) and the unaudited-only name; no other value,
        # especially no refused name, may be returned.
        returned = set()
        for name in ACCEPTED_NAMES:
            returned.add(_require_supported_target_branch(name, True))
        returned.add(_require_supported_target_branch(
            _UNAUDITED_ONLY_BRANCH, False))
        self.assertEqual(
            returned, set(ACCEPTED_NAMES) | {_UNAUDITED_ONLY_BRANCH}
        )


class TestA13ModulesUsedAsIs(unittest.TestCase):
    """The production modules behave exactly as their docstrings say.

    If a module differed from its own docstring, the consistency tests
    above would fail and report it; this class pins the few
    docstring-stated facts the consistency tests depend on, so a
    divergence is reported instead of silently bent to fit.
    """

    def test_suggestion_ignores_the_branch_mapping_value(self):
        # The docstring says the suggestion is read from the repository
        # object, not from the branch mapping: a mapping with a
        # different value must not change the outcome.
        name = "release-2"
        repository = _branch_name_repository(name)
        self.assertEqual(
            _suggest_target_branch(repository, {"main": name}), name
        )
        self.assertEqual(
            _suggest_target_branch(
                repository, {"other": "different"}
            ),
            name,
        )

    def test_guard_never_rewrites_or_defaults(self):
        # "the branch is never rewritten or defaulted": the guard either
        # returns the exact input or raises.
        for name in ACCEPTED_NAMES:
            self.assertIs(
                _require_supported_target_branch(name, True), name
            )

    def test_guard_error_is_an_exception_type_with_a_fixed_code(self):
        self.assertTrue(
            issubclass(
                _ProjectTargetBranchUnsupportedError, Exception
            )
        )
        self.assertTrue(
            issubclass(_ProjectTargetBranchError, Exception)
        )
        self.assertTrue(
            issubclass(_GitHubIdentityError, Exception)
        )

    def test_refusal_codes_are_fixed_strings(self):
        # The docstrings state that the refusal codes are fixed and
        # never show a value: they must be fixed strings, not values
        # derived from any input -- no data-set name may appear in the
        # suggestion's refusal code.
        self.assertIsInstance(_InvalidBranch, str)
        for name in ACCEPTED_NAMES:
            self.assertNotIn(name, _InvalidBranch)
        for name in REJECTED_PLAIN_NAMES:
            if isinstance(name, str) and name:
                self.assertNotIn(name, _InvalidBranch)
        # The guard's refusal codes never contain a branch name; derive
        # that from the codes' content rather than asserting an
        # alnum-free shape.
        for error_type in (
            _ProjectTargetBranchError,
            _ProjectTargetBranchUnsupportedError,
            _GitHubIdentityError,
        ):
            code = error_type.code
            self.assertIsInstance(code, str)
            self.assertRegex(code, r"^[A-Z_]+$")


if __name__ == "__main__":
    unittest.main()
