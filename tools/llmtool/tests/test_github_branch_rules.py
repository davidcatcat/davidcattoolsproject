import unittest

from llmtool.github_branch_rules import (
    AI_PERMISSION_EXCESSIVE,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_PERMISSION_MISSING,
    check_branch_permissions,
)


OWNER = "owner-sample"
AI = "ai-sample"


def _protection(enforce_admins=True, review_count=None, bypass_users=(),
                bypass_teams=(), restriction_users=None,
                restriction_teams=()):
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
        "required_pull_request_reviews": reviews,
        "restrictions": restrictions,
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

    def test_passes_when_admins_are_not_enforced(self):
        self.assertIsNone(check_branch_permissions(
            _protection(enforce_admins=False, review_count=1), [], OWNER, AI))

    def test_passes_when_owner_is_in_push_restrictions(self):
        self.assertIsNone(check_branch_permissions(
            _protection(restriction_users=(OWNER,)), [], OWNER, AI))

    def test_passes_when_owner_bypasses_a_pull_request_rule(self):
        rules = [_review_rule(bypass_actors=[_user_actor(OWNER)])]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI))

    def test_passes_with_a_non_review_rule(self):
        rules = [{"type": "non_fast_forward"}]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI))

    def test_passes_with_a_parameterised_non_review_rule(self):
        rules = [{
            "type": "required_status_checks",
            "parameters": {"required_status_checks": []},
        }]
        self.assertIsNone(check_branch_permissions(
            _protection(), rules, OWNER, AI))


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
                _protection(), [_review_rule()], OWNER, AI),
            OWNER_PERMISSION_MISSING,
        )

    def test_owner_blocked_by_rule_even_when_admins_are_not_enforced(self):
        self.assertEqual(
            check_branch_permissions(
                _protection(enforce_admins=False),
                [_review_rule()],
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


class BranchPermissionUnverifiableTests(unittest.TestCase):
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
        cases = (
            {"enforce_admins": {"enabled": True}},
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

    def test_pull_request_rule_without_parameters_is_unverifiable(self):
        cases = (
            {"type": "pull_request"},
            {"type": "pull_request", "parameters": {}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": -1}},
            {"type": "pull_request",
             "parameters": {"required_approving_review_count": True}},
        )
        for rule in cases:
            with self.subTest(rule=rule):
                self.assertEqual(
                    check_branch_permissions(
                        _protection(), [rule], OWNER, AI),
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


if __name__ == "__main__":
    unittest.main()
