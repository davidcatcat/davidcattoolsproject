"""Decide target-branch merge and bypass permission from parsed GitHub data.

The check is pure. Callers pass the parsed branch-protection response, the
parsed branch-rules response, the Owner login and the AI login. The function
returns ``None`` when the Owner may merge and the AI has no bypass authority,
otherwise exactly one fixed refusal code.

Fail-closed rules:

* a missing, partial or unknown-shape response is unverifiable;
* an unknown rule type is unverifiable;
* a bypass or restriction actor whose membership cannot be inspected (for
  example a team) is unverifiable;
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

_INVALID = object()


def check_branch_permissions(branch_protection, branch_rules,
                             owner_login, ai_login):
    """Return ``None`` on pass, else one fixed refusal code.

    ``branch_protection`` is the parsed classic branch-protection response.
    ``branch_rules`` is the parsed list of branch rules. A rule may carry
    ``bypass_actors`` (ruleset bypass actors) or
    ``bypass_pull_request_allowances``. User actors must expose ``login``;
    numeric-only or team actors make bypass authority uninspectable.
    """
    if (not _is_login(owner_login) or not _is_login(ai_login)
            or owner_login == ai_login):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    protection = _parse_protection(branch_protection)
    rules = _parse_rules(branch_rules)
    if protection is None or rules is None:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    bypass_users = set(protection["review_bypass_users"])
    uninspectable = protection["review_bypass_uninspectable"]
    for rule in rules:
        bypass_users.update(rule["bypass_users"])
        uninspectable = uninspectable or rule["bypass_uninspectable"]
    if uninspectable:
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    if ai_login in bypass_users:
        return AI_PERMISSION_EXCESSIVE

    if protection["restriction_users"] is not None:
        if owner_login not in protection["restriction_users"]:
            if protection["restriction_teams"]:
                return GITHUB_PERMISSIONS_UNVERIFIABLE
            return OWNER_PERMISSION_MISSING

    if (protection["review_count"] > 0
            and protection["enforce_admins"]
            and owner_login not in protection["review_bypass_users"]):
        return OWNER_PERMISSION_MISSING

    for rule in rules:
        if (rule["required_reviews"] > 0
                and owner_login not in rule["bypass_users"]):
            return OWNER_PERMISSION_MISSING

    return None


def _parse_protection(protection):
    if not isinstance(protection, Mapping):
        return None
    if not all(name in protection for name in (
            "enforce_admins",
            "required_pull_request_reviews",
            "restrictions")):
        return None

    enforce_admins = _enabled(protection["enforce_admins"])
    if enforce_admins is _INVALID:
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
        "enforce_admins": enforce_admins,
        "review_count": review_count,
        "review_bypass_users": review_bypass_users,
        "review_bypass_uninspectable": review_bypass_uninspectable,
        "restriction_users": restriction_users,
        "restriction_teams": restriction_teams,
    }


def _parse_rules(rules):
    if not isinstance(rules, (list, tuple)):
        return None
    parsed_rules = []
    for rule in rules:
        if not isinstance(rule, Mapping):
            return None
        rule_type = rule.get("type")
        if not isinstance(rule_type, str) or rule_type not in _KNOWN_RULE_TYPES:
            return None

        parsed_bypass = _parse_rule_bypass(rule)
        if parsed_bypass is None:
            return None
        bypass_users, bypass_uninspectable = parsed_bypass

        parameters = rule.get("parameters")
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
        })
    return parsed_rules


def _parse_rule_bypass(rule):
    users = frozenset()
    uninspectable = False
    if "bypass_actors" in rule:
        parsed = _parse_bypass_actors(rule["bypass_actors"])
        if parsed is None:
            return None
        actor_users, actor_uninspectable = parsed
        users = users | actor_users
        uninspectable = uninspectable or actor_uninspectable
    if "bypass_pull_request_allowances" in rule:
        parsed = _parse_actor_list(rule["bypass_pull_request_allowances"])
        if parsed is None:
            return None
        actor_users, teams, apps = parsed
        users = users | actor_users
        uninspectable = uninspectable or teams or apps
    return users, uninspectable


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
        if not _is_login(login):
            actor_id = actor.get("actor_id")
            if isinstance(actor_id, str) and actor_id:
                login = actor_id
        if actor_type is None:
            if not _is_login(login):
                return None
            users.add(login)
            continue
        if not isinstance(actor_type, str):
            return None
        kind = actor_type.lower()
        if kind == "user":
            if _is_login(login):
                users.add(login)
            else:
                uninspectable = True
        elif kind in ("app", "integration", "team"):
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
