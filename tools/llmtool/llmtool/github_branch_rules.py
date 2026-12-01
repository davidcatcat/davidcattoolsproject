"""Decide target-branch merge and bypass permission from parsed GitHub data.

The check is pure. Callers pass the parsed classic branch-protection response,
the parsed branch-rules listing, the Owner login and the AI login. When the
branch rules come from repository rulesets, callers also pass the parsed
rulesets that apply to the target branch. The function returns ``None`` when
the Owner may merge and the AI has no bypass authority, otherwise exactly one
fixed refusal code.

The branch-rules listing endpoint does not expose ruleset bypass actors. A
caller that omits ``rulesets`` while branch rules are present therefore leaves
bypass authority uninspectable and the check refuses instead of passing.

Fail-closed rules:

* a missing, partial or unknown-shape response is unverifiable;
* an unknown rule type is unverifiable;
* a bypass or restriction actor whose membership cannot be inspected (for
  example a team, app or repository role) is unverifiable;
* branch rules without inspectable ruleset bypass actors are unverifiable;
* the AI appearing in a bypass list is excessive;
* an Owner blocked by a merge rule is missing permission.

Precedence: unverifiable, then AI excess, then Owner missing.
"""

from collections.abc import Mapping


OWNER_PERMISSION_MISSING = "OWNER_PERMISSION_MISSING"
AI_PERMISSION_EXCESSIVE = "AI_PERMISSION_EXCESSIVE"
GITHUB_PERMISSIONS_UNVERIFIABLE = "GITHUB_PERMISSIONS_UNVERIFIABLE"

_KNOWN_RULE_TYPES = frozenset({
    "branch_name_pattern",
    "code_scanning",
    "commit_author_email_pattern",
    "commit_message_pattern",
    "committer_email_pattern",
    "creation",
    "deletion",
    "merge_queue",
    "non_fast_forward",
    "pull_request",
    "required_deployments",
    "required_linear_history",
    "required_signatures",
    "required_status_checks",
    "tag_name_pattern",
    "update",
    "workflows",
})

_PARAMETERLESS_RULE_TYPES = frozenset({
    "creation",
    "deletion",
    "non_fast_forward",
    "required_linear_history",
    "required_signatures",
})

_PROTECTION_KEYS = frozenset({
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
    "restrictions",
})

_ENABLED_PROTECTION_KEYS = frozenset({
    "allow_deletions",
    "allow_force_pushes",
    "allow_fork_syncing",
    "block_creations",
    "enforce_admins",
    "lock_branch",
    "required_conversation_resolution",
    "required_linear_history",
})

_UNINSPECTABLE_ACTOR_TYPES = frozenset({
    "app",
    "deploy_key",
    "deploykey",
    "integration",
    "organization_admin",
    "organizationadmin",
    "repository_role",
    "repositoryrole",
    "team",
})

_INVALID = object()


def check_branch_permissions(branch_protection, branch_rules,
                             owner_login, ai_login, rulesets=None):
    """Return ``None`` on pass, else one fixed refusal code.

    ``branch_protection`` is the parsed classic branch-protection response.
    ``branch_rules`` is the parsed list of branch rules. A rule may carry
    ``bypass_actors`` or ``bypass_pull_request_allowances``; the real listing
    endpoint does not, so ``rulesets`` carries the parsed rulesets that apply
    to the target branch. User actors must expose ``login``; numeric-only,
    team, app and repository-role actors make bypass authority uninspectable.
    """
    if (not _is_login(owner_login) or not _is_login(ai_login)
            or owner_login == ai_login):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    protection = _parse_protection(branch_protection)
    rules = _parse_rules(branch_rules)
    parsed_rulesets = _parse_rulesets(rulesets)
    if protection is None or rules is None or parsed_rulesets is None:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    ruleset_users, ruleset_uninspectable, rulesets_supplied = (
        parsed_rulesets
    )
    bypass_users = set(protection["review_bypass_users"])
    bypass_users.update(ruleset_users)
    rule_bypass_users = set(ruleset_users)
    bypass_uninspectable = (
        protection["review_bypass_uninspectable"] or ruleset_uninspectable
    )
    for rule in rules:
        bypass_users.update(rule["bypass_users"])
        rule_bypass_users.update(rule["bypass_users"])
        bypass_uninspectable = (
            bypass_uninspectable or rule["bypass_uninspectable"]
        )

    # The branch-rules listing omits ruleset bypass actors. Without applicable
    # rulesets (or explicit per-rule bypass data) the bypass answer is unknown.
    rules_bypass_unknown = bool(rules) and not (
        all(rule["bypass_known"] for rule in rules) or rulesets_supplied
    )

    if bypass_uninspectable or rules_bypass_unknown:
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if ai_login in bypass_users:
        return AI_PERMISSION_EXCESSIVE

    if protection["restriction_users"] is not None:
        if owner_login not in protection["restriction_users"]:
            if protection["restriction_teams"]:
                return GITHUB_PERMISSIONS_UNVERIFIABLE
            return OWNER_PERMISSION_MISSING

    owner_bypass = owner_login in bypass_users
    if protection["lock_branch"] and not owner_bypass:
        return OWNER_PERMISSION_MISSING

    if (protection["review_count"] > 0
            and protection["enforce_admins"]
            and owner_login not in protection["review_bypass_users"]):
        return OWNER_PERMISSION_MISSING

    for rule in rules:
        if (rule["required_reviews"] > 0
                and owner_login not in rule_bypass_users):
            return OWNER_PERMISSION_MISSING

    return None


def _parse_protection(protection):
    if not isinstance(protection, Mapping):
        return None
    if not _PROTECTION_KEYS.issubset(protection):
        return None

    flags = {}
    for name in _ENABLED_PROTECTION_KEYS:
        enabled = _enabled(protection[name])
        if enabled is _INVALID:
            return None
        flags[name] = enabled

    status_checks = protection["required_status_checks"]
    if status_checks is not None:
        if not isinstance(status_checks, Mapping):
            return None
        if not isinstance(status_checks.get("strict"), bool):
            return None
        if not isinstance(status_checks.get("contexts"), (list, tuple)):
            return None
        if not isinstance(status_checks.get("checks"), (list, tuple)):
            return None

    review_count = 0
    review_bypass_users = frozenset()
    review_bypass_uninspectable = False
    reviews = protection["required_pull_request_reviews"]
    if reviews is not None:
        if not isinstance(reviews, Mapping):
            return None
        if "bypass_pull_request_allowances" not in reviews:
            return None
        count = reviews.get("required_approving_review_count")
        if not _is_count(count):
            return None
        review_count = count
        parsed = _parse_actor_list(reviews["bypass_pull_request_allowances"])
        if parsed is None:
            return None
        review_bypass_users, teams, apps = parsed
        review_bypass_uninspectable = teams or apps

    top_level = protection.get("bypass_pull_request_allowances")
    if top_level is not None:
        parsed = _parse_actor_list(top_level)
        if parsed is None:
            return None
        users, teams, apps = parsed
        review_bypass_users = review_bypass_users | users
        review_bypass_uninspectable = (
            review_bypass_uninspectable or teams or apps
        )

    restriction_users = None
    restriction_teams = False
    restrictions = protection["restrictions"]
    if restrictions is not None:
        parsed = _parse_actor_list(restrictions)
        if parsed is None:
            return None
        restriction_users, restriction_teams, _ = parsed

    return {
        "enforce_admins": flags["enforce_admins"],
        "lock_branch": flags["lock_branch"],
        "review_count": review_count,
        "review_bypass_users": review_bypass_users,
        "review_bypass_uninspectable": review_bypass_uninspectable,
        "restriction_users": restriction_users,
        "restriction_teams": restriction_teams,
    }


def _parse_rulesets(rulesets):
    if rulesets is None:
        return frozenset(), False, False
    if not isinstance(rulesets, (list, tuple)):
        return None
    users = set()
    uninspectable = False
    for ruleset in rulesets:
        if not isinstance(ruleset, Mapping):
            return None
        if "bypass_actors" not in ruleset:
            return None
        parsed = _parse_bypass_actors(ruleset["bypass_actors"])
        if parsed is None:
            return None
        actor_users, actor_uninspectable = parsed
        users.update(actor_users)
        uninspectable = uninspectable or actor_uninspectable
    return frozenset(users), uninspectable, bool(rulesets)


def _parse_rules(rules):
    if not isinstance(rules, (list, tuple)):
        return None
    parsed_rules = []
    for rule in rules:
        if not isinstance(rule, Mapping):
            return None
        rule_type = rule.get("type")
        if (not isinstance(rule_type, str)
                or rule_type not in _KNOWN_RULE_TYPES):
            return None

        parsed_bypass = _parse_rule_bypass(rule)
        if parsed_bypass is None:
            return None
        bypass_users, bypass_uninspectable, bypass_known = parsed_bypass

        parameters = rule.get("parameters")
        if parameters is not None and not isinstance(parameters, Mapping):
            return None
        if rule_type not in _PARAMETERLESS_RULE_TYPES:
            if not isinstance(parameters, Mapping):
                return None

        required_reviews = 0
        if rule_type == "pull_request":
            count = parameters.get("required_approving_review_count")
            if not _is_count(count):
                return None
            required_reviews = count

        parsed_rules.append({
            "required_reviews": required_reviews,
            "bypass_users": bypass_users,
            "bypass_uninspectable": bypass_uninspectable,
            "bypass_known": bypass_known,
        })
    return parsed_rules


def _parse_rule_bypass(rule):
    users = frozenset()
    uninspectable = False
    known = False
    if "bypass_actors" in rule:
        known = True
        parsed = _parse_bypass_actors(rule["bypass_actors"])
        if parsed is None:
            return None
        actor_users, actor_uninspectable = parsed
        users = users | actor_users
        uninspectable = uninspectable or actor_uninspectable
    if "bypass_pull_request_allowances" in rule:
        known = True
        parsed = _parse_actor_list(rule["bypass_pull_request_allowances"])
        if parsed is None:
            return None
        actor_users, teams, apps = parsed
        users = users | actor_users
        uninspectable = uninspectable or teams or apps
    return users, uninspectable, known


def _parse_bypass_actors(actors):
    if not isinstance(actors, (list, tuple)):
        return None
    users = set()
    uninspectable = False
    for actor in actors:
        if not isinstance(actor, Mapping):
            return None
        actor_type = actor.get("actor_type")
        login = actor.get("login")
        if actor_type is None:
            if not _is_login(login):
                return None
            users.add(login)
            continue
        if not isinstance(actor_type, str):
            return None
        kind = actor_type.replace(" ", "_").lower()
        if kind == "user":
            if _is_login(login):
                users.add(login)
            else:
                uninspectable = True
        elif kind in _UNINSPECTABLE_ACTOR_TYPES:
            uninspectable = True
        else:
            return None
    return frozenset(users), uninspectable


def _parse_actor_list(container):
    if not isinstance(container, Mapping):
        return None
    if not all(name in container for name in ("users", "teams", "apps")):
        return None

    entries = container["users"]
    if not isinstance(entries, (list, tuple)):
        return None
    users = set()
    for entry in entries:
        login = _login_entry(entry)
        if login is None:
            return None
        users.add(login)

    teams = container["teams"]
    apps = container["apps"]
    if not isinstance(teams, (list, tuple)):
        return None
    if not isinstance(apps, (list, tuple)):
        return None
    return frozenset(users), bool(teams), bool(apps)


def _login_entry(entry):
    if isinstance(entry, str):
        return entry if entry else None
    if isinstance(entry, Mapping):
        login = entry.get("login")
        if _is_login(login):
            return login
    return None


def _enabled(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, Mapping):
        enabled = value.get("enabled")
        if isinstance(enabled, bool):
            return enabled
    return _INVALID


def _is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_login(value):
    return isinstance(value, str) and bool(value)
