import unittest

from llmtool.github_branch_rules import (
    AI_PERMISSION_EXCESSIVE,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_PERMISSION_MISSING,
    check_branch_permissions,
)


OWNER = "owner-sample"
AI = "ai-sample"

_NO_BYPASS_RULESET = {"bypass_actors": []}


def _ruleset(ruleset_id, bypass_actors=()):
    return {"id": ruleset_id, "bypass_actors": list(bypass_actors)}


def _protection(enforce_admins=True, review_count=None, bypass_users=(),
                bypass_teams=(), restriction_users=None,
                restriction_teams=(), lock_branch=False,
                required_conversation_resolution=False):
    reviews = None
    if review_count is not None:
        reviews = {
            "required_approving_review_count": review_count,
            "bypass_pull_request_allowances": {
                "users": list(bypass_users),
                "teams": list(bypass_teams),
                "apps": [],
            },
        }
    restrictions = None
    if restriction_users is not None:
        restrictions = {
            "users": list(restriction_users),
            "teams": list(restriction_teams),
            "apps": [],
        }
    return {
        "enforce_admins": {"enabled": enforce_admins},
        "required_status_checks": {
            "strict": False,
            "contexts": [],
            "checks": [],
        },
        "required_pull_request_reviews": reviews,
        "restrictions": restrictions,
        "required_linear_history": {"enabled": False},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "block_creations": {"enabled": False},
        "required_conversation_resolution": {
            "enabled": required_conversation_resolution,
        },
        "lock_branch": {"enabled": lock_branch},
        "allow_fork_syncing": {"enabled": False},
    }


def _review_rule(count=1, bypass_actors=None):
    rule = {
        "type": "pull_request",
        "parameters": {"required_approving_review_count": count},
    }
    if bypass_actors is not None:
        rule["bypass_actors"] = bypass_actors
    return rule


def _user_actor(login):
    return {"actor_type": "User", "login": login}


class BranchPermissionPassTests(unittest.TestCase):
    def test_passes_without_protection_rules(self):
        self.assertIsNone(check_branch_permissions(
            _protection(), [], OWNER, AI))

    def test_passes_when_owner_is_explicitly_allowed_to_bypass(self):
        self.assertIsNone(check_branch_permissions(
            _protection(review_count=1, bypass_users=(OWNER,)), [], OWNER, AI))

    def test_passes_with_owner_review_bypass_without_admin_enforcement(self):
        self.assertIsNone(check_branch_permissions(
            _protection(enforce_admins=False, review_count=1,
                        bypass_users=(OWNER,)),
            [], OWNER, AI))

    def test_owner_review_bypass_passes_unlocked_for_either_admin_mode(self):
        for enforce_admins in (True, False):
            with self.subTest(enforce_admins=enforce_admins):
                self.assertIsNone(check_branch_permissions(
                    _protection(
                        enforce_admins=enforce_admins,
                        review_count=1,
                        bypass_users=(OWNER,),
                        lock_branch=False,
                    ),
                    [], OWNER, AI))

    def test_passes_when_owner_is_in_push_restrictions(self):
        self.assertIsNone(check_branch_permissions(
            _protection(restriction_users=(OWNER,)), [], OWNER, AI))

    def test_passes_when_owner_bypasses_a_pull_request_rule(self):
        rules = [_review_rule(bypass_actors=[_user_actor(OWNER)])]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI))

    def test_passes_with_a_non_review_rule_and_inspected_bypass(self):
        rules = [{"type": "non_fast_forward"}]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI,
            rulesets=[_NO_BYPASS_RULESET]))

    def test_passes_with_a_parameterised_non_review_rule(self):
        rules = [{
            "type": "required_status_checks",
            "parameters": {"required_status_checks": []},
        }]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI,
            rulesets=[_NO_BYPASS_RULESET]))

    def test_passes_with_valid_classic_status_check_entries(self):
        cases = (
            {"strict": False, "contexts": ["context-sample"], "checks": []},
            {"strict": True, "contexts": [],
             "checks": [{"context": "check-sample"}]},
            {"strict": False, "contexts": ["context-sample"],
             "checks": [{"context": "check-sample", "app_id": 7}]},
        )
        for status_checks in cases:
            protection = _protection()
            protection["required_status_checks"] = status_checks
            with self.subTest(status_checks=status_checks):
                self.assertIsNone(check_branch_permissions(
                    protection, [], OWNER, AI))

    def test_passes_when_owner_bypasses_a_rule_via_ruleset(self):
        rules = [_review_rule()]
        rulesets = [{"bypass_actors": [_user_actor(OWNER)]}]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI, rulesets=rulesets))

    def test_passes_when_owner_bypasses_an_update_rule(self):
        rules = [{"type": "update", "ruleset_id": 1}]
        rulesets = [_ruleset(1, [_user_actor(OWNER)])]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI, rulesets=rulesets))

    def test_passes_when_owner_bypasses_the_ruleset_owning_a_rule(self):
        rules = [
            _review_rule(),
            {"type": "non_fast_forward", "ruleset_id": 1},
        ]
        rules[0]["ruleset_id"] = 2
        rulesets = [
            _ruleset(1),
            _ruleset(2, [_user_actor(OWNER)]),
        ]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI, rulesets=rulesets))

    def test_passes_with_a_non_bypassing_ruleset(self):
        rulesets = [{"bypass_actors": [_user_actor(OWNER)]}]
        self.assertIsNone(check_branch_permissions(
            _protection(), [], OWNER, AI, rulesets=rulesets))

    def test_passes_when_lock_branch_is_disabled(self):
        self.assertIsNone(check_branch_permissions(
            _protection(lock_branch=False), [], OWNER, AI))

    def test_owner_bypass_matches_different_login_case(self):
        self.assertIsNone(check_branch_permissions(
            _protection(review_count=1, bypass_users=(OWNER.upper(),)),
            [], OWNER, AI))


class BranchPermissionOwnerMissingTests(unittest.TestCase):
    def test_owner_blocked_by_enforced_review_requirement(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(review_count=1), [], OWNER, AI),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_push_restrictions(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(restriction_users=(AI,)), [], OWNER, AI),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_pull_request_rule(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(),
                [_review_rule()],
                OWNER,
                AI,
                rulesets=[_NO_BYPASS_RULESET],
            ),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_rule_even_when_admins_are_not_enforced(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(enforce_admins=False),
                [_review_rule()],
                OWNER,
                AI,
                rulesets=[_NO_BYPASS_RULESET],
            ),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_update_rule_without_bypass(self):
        rules = [{"type": "update", "ruleset_id": 1}]
        rulesets = [_ruleset(1)]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_bypass_in_another_ruleset_does_not_satisfy_a_rule(self):
        rules = [_review_rule()]
        rules[0]["ruleset_id"] = 2
        rulesets = [
            _ruleset(1, [_user_actor(OWNER)]),
            _ruleset(2),
        ]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_update_bypass_in_another_ruleset_does_not_satisfy(self):
        rules = [{"type": "update", "ruleset_id": 2}]
        rulesets = [
            _ruleset(1, [_user_actor(OWNER)]),
            _ruleset(2),
        ]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_enabled_lock_branch(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(lock_branch=True), [], OWNER, AI),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_lock_branch_even_with_review_bypass(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(
                    enforce_admins=True,
                    review_count=1,
                    bypass_users=(OWNER,),
                    lock_branch=True,
                ),
                [],
                OWNER,
                AI,
            ),
            OWNER_PERMISSION_MISSING,
        )


class BranchPermissionAiExcessTests(unittest.TestCase):
    def test_ai_in_classic_bypass_allowance_is_excessive(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(
                    review_count=1,
                    bypass_users=(OWNER, AI),
                ),
                [],
                OWNER,
                AI,
            ),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_in_rule_bypass_actor_is_excessive(self):
        rules = [_review_rule(
            bypass_actors=[_user_actor(OWNER), _user_actor(AI)])]
        self.assertEqual(
            check_branch_permissions(_protection(), rules, OWNER, AI),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_in_rule_bypass_allowance_is_excessive(self):
        rule = _review_rule()
        rule["bypass_pull_request_allowances"] = {
            "users": [OWNER, AI],
            "teams": [],
            "apps": [],
        }
        self.assertEqual(
            check_branch_permissions(_protection(), [rule], OWNER, AI),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_in_ruleset_bypass_actor_is_excessive(self):
        rules = [{"type": "non_fast_forward"}]
        rulesets = [{"bypass_actors": [_user_actor(AI)]}]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_bypass_in_another_ruleset_is_excessive(self):
        rules = [_review_rule()]
        rules[0]["ruleset_id"] = 2
        rulesets = [
            _ruleset(1, [_user_actor(AI)]),
            _ruleset(2),
        ]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_excess_takes_precedence_over_owner_missing(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(review_count=1, bypass_users=(AI,)),
                [],
                OWNER,
                AI,
            ),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_bypass_matches_different_login_case(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(review_count=1, bypass_users=(OWNER, AI.upper())),
                [],
                OWNER,
                AI,
            ),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_ai_ruleset_bypass_matches_different_login_case(self):
        rules = [{"type": "non_fast_forward"}]
        rulesets = [{"bypass_actors": [_user_actor(AI.upper())]}]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            AI_PERMISSION_EXCESSIVE,
        )


class BranchPermissionUnverifiableTests(unittest.TestCase):
    def test_admins_not_enforced_without_owner_bypass_is_unverifiable(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(enforce_admins=False, review_count=1),
                [],
                OWNER,
                AI,
            ),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_owner_review_uncertainty_takes_precedence_over_ai_excess(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(
                    enforce_admins=False,
                    review_count=1,
                    bypass_users=(AI,),
                ),
                [],
                OWNER,
                AI,
            ),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_missing_and_unknown_shapes_are_unverifiable(self):
        cases = (
            (None, []),
            (_protection(), None),
            ({}, []),
            (_protection(), {}),
            ({}, [{"type": "non_fast_forward"}]),
            (_protection(), [{}]),
            (_protection(), ["rule"]),
            (_protection(), [{"parameters": {}}]),
            (_protection(), [{"type": "future_rule"}]),
            (_protection(), [{"type": 7}]),
            (_protection(), [None]),
            (_protection(), [{"type": "required_status_checks"}]),
        )
        for protection, rules in cases:
            with self.subTest(protection=protection, rules=rules):
                self.assertEqual(
                    check_branch_permissions(
                        protection, rules, OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_partial_protection_is_unverifiable(self):
        for name in (
                "allow_deletions",
                "allow_force_pushes",
                "allow_fork_syncing",
                "block_creations",
                "enforce_admins",
                "lock_branch",
                "required_conversation_resolution",
                "required_linear_history",
                "required_pull_request_reviews",
                "required_status_checks",
                "restrictions"):
            protection = _protection()
            del protection[name]
            with self.subTest(name=name):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

        cases = (
            {
                "enforce_admins": {"enabled": True},
                "required_pull_request_reviews": None,
            },
            {
                "enforce_admins": {"enabled": True},
                "required_pull_request_reviews": {
                    "required_approving_review_count": 1,
                },
                "restrictions": None,
            },
            {
                "enforce_admins": {"enabled": True},
                "required_pull_request_reviews": None,
                "restrictions": {"users": [], "teams": []},
            },
        )
        for protection in cases:
            with self.subTest(protection=protection):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_invalid_protection_values_are_unverifiable(self):
        for enforce_admins in ("yes", {"enabled": "yes"}, {}, None):
            protection = _protection()
            protection["enforce_admins"] = enforce_admins
            with self.subTest(enforce_admins=enforce_admins):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )
        for lock_branch in ("yes", {"enabled": "yes"}, {}, None):
            protection = _protection()
            protection["lock_branch"] = lock_branch
            with self.subTest(lock_branch=lock_branch):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )
        for status_checks in ("yes", {}, {"strict": "yes",
                                          "contexts": [], "checks": []},
                              {"strict": False, "contexts": [],
                               "checks": {}}):
            protection = _protection()
            protection["required_status_checks"] = status_checks
            with self.subTest(status_checks=status_checks):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )
        for count in (-1, True, "1"):
            protection = _protection(review_count=count)
            with self.subTest(count=count):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )
        protection = _protection(review_count=1)
        protection["required_pull_request_reviews"][
            "required_approving_review_count"] = None
        self.assertEqual(
            check_branch_permissions(protection, [], OWNER, AI),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_malformed_classic_status_check_entries_are_unverifiable(self):
        cases = (
            {"contexts": [None], "checks": []},
            {"contexts": [""], "checks": []},
            {"contexts": [7], "checks": []},
            {"contexts": ["context-sample", None], "checks": []},
            {"contexts": [], "checks": [{}]},
            {"contexts": [], "checks": [{"app_id": 7}]},
            {"contexts": [], "checks": [None]},
            {"contexts": [], "checks": ["check-sample"]},
            {"contexts": [], "checks": [{"context": ""}]},
            {"contexts": [], "checks": [{"context": None}]},
            {"contexts": [], "checks": [{"context": "check-sample"}, {}]},
            {"contexts": [None], "checks": [{}]},
        )
        for status_checks in cases:
            protection = _protection()
            protection["required_status_checks"] = {
                "strict": False,
                **status_checks,
            }
            with self.subTest(status_checks=status_checks):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_pull_request_rule_without_parameters_is_unverifiable(self):
        cases = (
            {"type": "pull_request"},
            {"type": "pull_request", "parameters": {}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": -1}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": True}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": 1,
                            "dismiss_stale_reviews_on_push": "yes"}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": 1,
                            "allowed_merge_methods": ["fast-forward"]}},
            {"type": "non_fast_forward", "parameters": "invalid"},
        )
        for rule in cases:
            with self.subTest(rule=rule):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), [rule], OWNER, AI,
                        rulesets=[_NO_BYPASS_RULESET]),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_required_conversation_resolution_enabled_is_unverifiable(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(required_conversation_resolution=True),
                [],
                OWNER,
                AI,
            ),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_pull_request_rule_with_unrecognized_parameter_is_unverifiable(self):
        cases = (
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "unknown_gate": True,
                },
            },
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 1,
                    "require_future_check": False,
                },
            },
        )
        for rule in cases:
            with self.subTest(rule=rule):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), [rule], OWNER, AI,
                        rulesets=[_NO_BYPASS_RULESET]),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_incomplete_parameters_for_known_rule_types_are_unverifiable(self):
        cases = (
            {"type": "required_status_checks", "parameters": {}},
            {"type": "required_status_checks",
             "parameters": {"required_status_checks": [{}]}},
            {"type": "required_deployments", "parameters": {}},
            {"type": "merge_queue", "parameters": {}},
            {"type": "workflows", "parameters": {}},
            {"type": "code_scanning", "parameters": {}},
            {"type": "branch_name_pattern", "parameters": {}},
            {"type": "commit_message_pattern",
             "parameters": {"name": "n", "negate": False,
                            "operator": "unknown", "pattern": "p"}},
        )
        for rule in cases:
            with self.subTest(rule=rule):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), [rule], OWNER, AI,
                        rulesets=[_NO_BYPASS_RULESET]),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_rule_with_unmatched_ruleset_id_is_unverifiable(self):
        rules = [{"type": "non_fast_forward", "ruleset_id": 2}]
        rulesets = [_ruleset(1)]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_ambiguous_ruleset_ownership_is_unverifiable(self):
        rules = [{"type": "non_fast_forward"}]
        rulesets = [_ruleset(1), _ruleset(2)]
        self.assertEqual(
            check_branch_permissions(
                _protection(), rules, OWNER, AI, rulesets=rulesets),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_rules_without_inspectable_ruleset_bypass_are_unverifiable(self):
        rules = [{"type": "non_fast_forward"}]
        for rulesets in (None, []):
            with self.subTest(rulesets=rulesets):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), rules, OWNER, AI, rulesets=rulesets),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_malformed_rulesets_are_unverifiable(self):
        rules = [{"type": "non_fast_forward"}]
        cases = (
            [None],
            [{}],
            [{"bypass_actors": None}],
            [{"bypass_actors": ["owner-sample"]}],
            [{"bypass_actors": [{"actor_type": "User", "actor_id": 7}]}],
            [{"bypass_actors": [{"actor_type": "Robot"}]}],
            "rulesets",
        )
        for rulesets in cases:
            with self.subTest(rulesets=rulesets):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), rules, OWNER, AI, rulesets=rulesets),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_uninspectable_bypass_authority_is_unverifiable(self):
        cases = (
            _protection(review_count=1, bypass_teams=("team-sample",)),
            _protection(
                review_count=1,
                bypass_users=(OWNER,),
                bypass_teams=("team-sample",),
            ),
        )
        for protection in cases:
            with self.subTest(protection=protection):
                self.assertEqual(
                    check_branch_permissions(protection, [], OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

        rules = [_review_rule(bypass_actors=[
            {"actor_type": "Team", "actor_id": 7},
        ])]
        self.assertEqual(
            check_branch_permissions(_protection(), rules, OWNER, AI),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_uninspectable_ruleset_actor_is_unverifiable(self):
        rules = [{"type": "non_fast_forward"}]
        for actor in (
                _user_actor(AI),
                {"actor_type": "Team", "actor_id": 7},
                {"actor_type": "RepositoryRole", "actor_id": 5},
                {"actor_type": "OrganizationAdmin"},
                {"actor_type": "Integration", "actor_id": 7}):
            rulesets = [{"bypass_actors": [actor]}]
            with self.subTest(actor=actor):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), rules, OWNER, AI, rulesets=rulesets),
                    GITHUB_PERMISSIONS_UNVERIFIABLE
                    if actor != _user_actor(AI)
                    else AI_PERMISSION_EXCESSIVE,
                )

    def test_unmappable_user_actor_and_unknown_actor_are_unverifiable(self):
        cases = (
            [{"actor_type": "User", "actor_id": 7}],
            [{"actor_type": "Robot"}],
            [{"login": ""}],
            [{}],
            ["owner-sample"],
        )
        for actors in cases:
            rules = [_review_rule(bypass_actors=actors)]
            with self.subTest(actors=actors):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), rules, OWNER, AI),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_restriction_team_membership_is_unverifiable(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(
                    restriction_users=(AI,),
                    restriction_teams=("team-sample",),
                ),
                [],
                OWNER,
                AI,
            ),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )

    def test_invalid_or_equal_logins_are_unverifiable(self):
        for owner, ai in (("", AI), (OWNER, ""), (None, AI),
                          (OWNER, None), (OWNER, OWNER), ("", "")):
            with self.subTest(owner=owner, ai=ai):
                self.assertEqual(
                    check_branch_permissions(_protection(), [], owner, ai),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_logins_equal_ignoring_case_are_unverifiable(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(), [], OWNER, OWNER.upper()),
            GITHUB_PERMISSIONS_UNVERIFIABLE,
        )


if __name__ == "__main__":
    unittest.main()
