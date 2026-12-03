"""Decide target-branch merge and bypass permission from parsed GitHub data.

The check is pure. Callers pass the parsed classic branch-protection response,
the parsed branch-rules listing, the Owner login and the AI login. When the
branch rules come from repository rulesets, callers also pass the parsed
rulesets that apply to the target branch. The function returns ``None`` when
the Owner may merge and the AI has no bypass authority, otherwise exactly one
fixed refusal code.

The branch-rules listing endpoint does not expose ruleset bypass actors. A
caller that omits ``rulesets`` while a branch rule lacks its own bypass data
therefore leaves that rule's bypass authority uninspectable and the check
refuses instead of passing. A rule that carries its own ``bypass_actors`` or
``bypass_pull_request_allowances`` is self-describing. Otherwise the rule is
matched to the supplied ruleset whose ``id`` equals the rule's ``ruleset_id``;
when only one ruleset is supplied it is used for every rule. Bypass actors are
never combined across rulesets, so a bypass on one ruleset cannot satisfy a
rule owned by another.

Fail-closed rules:

* a missing, partial or unknown-shape response is unverifiable;
* an unknown rule type, unrecognized ``pull_request`` parameter, or incomplete
  parameters for a known rule type is unverifiable;
* an enabled ``required_conversation_resolution`` makes mergeability
  unverifiable because this interface cannot establish whether conversations
  are resolved;
* a bypass or restriction actor whose membership cannot be inspected (for
  example a team, app or repository role) is unverifiable;
* a rule whose owning ruleset bypass actors cannot be identified is
  unverifiable;
* required reviews with administrator enforcement disabled and no explicit
  Owner review bypass is unverifiable: this interface cannot establish that
  the Owner is an exempt administrator or holds another review exemption;
* the AI appearing in a bypass list is excessive;
* an Owner blocked by a merge rule, including an update restriction, is
  missing permission;
* an enabled ``lock_branch`` makes the branch read-only for every login,
  including one named in a pull-request review bypass, so the Owner is
  missing permission.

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
    "update",
})

_PATTERN_RULE_TYPES = frozenset({
    "branch_name_pattern",
    "commit_author_email_pattern",
    "commit_message_pattern",
    "committer_email_pattern",
    "tag_name_pattern",
})

_PATTERN_OPERATORS = frozenset({
    "contains",
    "ends_with",
    "regex",
    "starts_with",
})

_MERGE_QUEUE_METHODS = frozenset({"MERGE", "REBASE", "SQUASH"})

_PULL_REQUEST_PARAMETER_KEYS = frozenset({
    "allowed_merge_methods",
    "dismiss_stale_reviews_on_push",
    "require_code_owner_review",
    "require_last_push_approval",
    "required_approving_review_count",
    "required_review_thread_resolution",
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
    to the target branch. Each ruleset exposes its ``id`` and
    ``bypass_actors``; a rule's ``ruleset_id`` selects the ruleset that owns
    it. User actors must expose ``login``; numeric-only, team, app and
    repository-role actors make bypass authority uninspectable.

    GitHub logins are compared case-insensitively.

    A pull-request review bypass allowance exempts the Owner only from the
    review requirement it belongs to. It does not establish authority to
    bypass an enabled ``lock_branch``, and this interface cannot establish an
    administrator or custom-role exemption from required reviews; those cases
    refuse rather than pass.
    """
    if (not _is_login(owner_login) or not _is_login(ai_login)
            or owner_login.casefold() == ai_login.casefold()):
        return GITHUB_PERMISSIONS_UNVERIFIABLE
    owner_key = owner_login.casefold()
    ai_key = ai_login.casefold()

    protection = _parse_protection(branch_protection)
    rules = _parse_rules(branch_rules)
    parsed_rulesets = _parse_rulesets(rulesets)
    if protection is None or rules is None or parsed_rulesets is None:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    bypass_users = set(protection["review_bypass_users"])
    bypass_uninspectable = protection["review_bypass_uninspectable"]
    for ruleset in parsed_rulesets:
        bypass_users.update(ruleset["bypass_users"])
        bypass_uninspectable = (
            bypass_uninspectable or ruleset["bypass_uninspectable"]
        )

    resolved_rules = []
    for rule in rules:
        resolved = _resolve_rule_bypass(rule, parsed_rulesets)
        if resolved is None:
            return GITHUB_PERMISSIONS_UNVERIFIABLE
        rule_bypass_users, rule_uninspectable = resolved
        bypass_users.update(rule["bypass_users"])
        bypass_uninspectable = bypass_uninspectable or rule_uninspectable
        resolved_rules.append((rule, rule_bypass_users))

    if bypass_uninspectable:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    owner_review_bypass = owner_key in protection["review_bypass_users"]
    if (protection["review_count"] > 0
            and not owner_review_bypass
            and not protection["enforce_admins"]):
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    if protection["required_conversation_resolution"]:
        return GITHUB_PERMISSIONS_UNVERIFIABLE

    if ai_key in bypass_users:
        return AI_PERMISSION_EXCESSIVE

    if protection["restriction_users"] is not None:
        if owner_key not in protection["restriction_users"]:
            if protection["restriction_teams"]:
                return GITHUB_PERMISSIONS_UNVERIFIABLE
            return OWNER_PERMISSION_MISSING

    if protection["lock_branch"]:
        return OWNER_PERMISSION_MISSING

    if (protection["review_count"] > 0
            and protection["enforce_admins"]
            and not owner_review_bypass):
        return OWNER_PERMISSION_MISSING

    for rule, rule_bypass_users in resolved_rules:
        if (rule["required_reviews"] > 0
                and owner_key not in rule_bypass_users):
            return OWNER_PERMISSION_MISSING
        if (rule["rule_type"] == "update"
                and owner_key not in rule_bypass_users):
            return OWNER_PERMISSION_MISSING

    return None


def _resolve_rule_bypass(rule, rulesets):
    """Return the owning rule's bypass users, or ``None`` when unknown."""
    if rule["bypass_known"]:
        return rule["bypass_users"], rule["bypass_uninspectable"]

    ruleset_id = rule["ruleset_id"]
    if ruleset_id is not None:
        matches = [
            ruleset for ruleset in rulesets
            if ruleset["id"] == ruleset_id
        ]
        if len(matches) != 1:
            return None
        ruleset = matches[0]
    elif len(rulesets) == 1:
        ruleset = rulesets[0]
    else:
        return None
    return ruleset["bypass_users"], ruleset["bypass_uninspectable"]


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
        contexts = status_checks.get("contexts")
        checks = status_checks.get("checks")
        if not isinstance(contexts, (list, tuple)):
            return None
        if not isinstance(checks, (list, tuple)):
            return None
        for context in contexts:
            if not _is_name(context):
                return None
        for check in checks:
            if not isinstance(check, Mapping):
                return None
            if not _is_name(check.get("context")):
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
        "required_conversation_resolution": flags[
            "required_conversation_resolution"
        ],
        "review_count": review_count,
        "review_bypass_users": review_bypass_users,
        "review_bypass_uninspectable": review_bypass_uninspectable,
        "restriction_users": restriction_users,
        "restriction_teams": restriction_teams,
    }


def _parse_rulesets(rulesets):
    if rulesets is None:
        return []
    if not isinstance(rulesets, (list, tuple)):
        return None
    parsed_rulesets = []
    for ruleset in rulesets:
        if not isinstance(ruleset, Mapping):
            return None
        if "bypass_actors" not in ruleset:
            return None
        ruleset_id = ruleset.get("id")
        if ruleset_id is not None and not _is_id(ruleset_id):
            return None
        parsed = _parse_bypass_actors(ruleset["bypass_actors"])
        if parsed is None:
            return None
        actor_users, actor_uninspectable = parsed
        parsed_rulesets.append({
            "id": ruleset_id,
            "bypass_users": actor_users,
            "bypass_uninspectable": actor_uninspectable,
        })
    return parsed_rulesets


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

        ruleset_id = rule.get("ruleset_id")
        if ruleset_id is not None and not _is_id(ruleset_id):
            return None

        parsed_bypass = _parse_rule_bypass(rule)
        if parsed_bypass is None:
            return None
        bypass_users, bypass_uninspectable, bypass_known = parsed_bypass

        required_reviews = _parse_rule_parameters(
            rule_type, rule.get("parameters"))
        if required_reviews is _INVALID:
            return None

        parsed_rules.append({
            "rule_type": rule_type,
            "required_reviews": required_reviews,
            "ruleset_id": ruleset_id,
            "bypass_users": bypass_users,
            "bypass_uninspectable": bypass_uninspectable,
            "bypass_known": bypass_known,
        })
    return parsed_rules


def _parse_rule_parameters(rule_type, parameters):
    if parameters is not None and not isinstance(parameters, Mapping):
        return _INVALID
    if rule_type in _PARAMETERLESS_RULE_TYPES:
        return 0
    if not isinstance(parameters, Mapping):
        return _INVALID

    if rule_type == "pull_request":
        if not _PULL_REQUEST_PARAMETER_KEYS.issuperset(parameters):
            return _INVALID
        count = parameters.get("required_approving_review_count")
        if not _is_count(count):
            return _INVALID
        optional_flags = (
            "dismiss_stale_reviews_on_push",
            "require_code_owner_review",
            "require_last_push_approval",
            "required_review_thread_resolution",
        )
        for name in optional_flags:
            value = parameters.get(name)
            if value is not None and not isinstance(value, bool):
                return _INVALID
        methods = parameters.get("allowed_merge_methods")
        if methods is not None:
            if not isinstance(methods, (list, tuple)):
                return _INVALID
            if not all(method in ("merge", "rebase", "squash")
                       for method in methods):
                return _INVALID
        return count

    if rule_type == "required_status_checks":
        checks = parameters.get("required_status_checks")
        if not isinstance(checks, (list, tuple)):
            return _INVALID
        for check in checks:
            if not isinstance(check, Mapping):
                return _INVALID
            if not _is_name(check.get("context")):
                return _INVALID
        strict = parameters.get("strict_required_status_checks_policy")
        if strict is not None and not isinstance(strict, bool):
            return _INVALID
        return 0

    if rule_type == "required_deployments":
        environments = parameters.get("required_deployment_environments")
        if not isinstance(environments, (list, tuple)):
            return _INVALID
        if not all(_is_name(environment) for environment in environments):
            return _INVALID
        return 0

    if rule_type == "merge_queue":
        if parameters.get("merge_method") not in _MERGE_QUEUE_METHODS:
            return _INVALID
        return 0

    if rule_type == "workflows":
        workflows = parameters.get("workflows")
        if not isinstance(workflows, (list, tuple)):
            return _INVALID
        for workflow in workflows:
            if not isinstance(workflow, Mapping):
                return _INVALID
            if not _is_id(workflow.get("repository_id")):
                return _INVALID
            if not _is_name(workflow.get("path")):
                return _INVALID
            if not _is_name(workflow.get("ref")):
                return _INVALID
        return 0

    if rule_type == "code_scanning":
        tools = parameters.get("code_scanning_tools")
        if not isinstance(tools, (list, tuple)):
            return _INVALID
        for tool in tools:
            if not isinstance(tool, Mapping):
                return _INVALID
            if not _is_name(tool.get("tool")):
                return _INVALID
            if not _is_name(tool.get("security_alerts_threshold")):
                return _INVALID
            if not _is_name(tool.get("alerts_threshold")):
                return _INVALID
        return 0

    if rule_type in _PATTERN_RULE_TYPES:
        if not _is_name(parameters.get("name")):
            return _INVALID
        if not isinstance(parameters.get("negate"), bool):
            return _INVALID
        if parameters.get("operator") not in _PATTERN_OPERATORS:
            return _INVALID
        if not _is_name(parameters.get("pattern")):
            return _INVALID
        return 0

    return _INVALID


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
            users.add(login.casefold())
            continue
        if not isinstance(actor_type, str):
            return None
        kind = actor_type.replace(" ", "_").lower()
        if kind == "user":
            if _is_login(login):
                users.add(login.casefold())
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
        users.add(login.casefold())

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


def _is_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_name(value):
    return isinstance(value, str) and bool(value)


def _is_login(value):
    return isinstance(value, str) and bool(value)
