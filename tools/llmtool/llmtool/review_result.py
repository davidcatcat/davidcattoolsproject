"""Collect a dispatched review verdict and durably notify its original PM."""

import hashlib
import json
import os
import re
import shutil

from . import review_classify, review_inline, review_session_stop, sensitive_paths, task_completion
from .errors import LLMToolError


_HEX40 = re.compile(r'[0-9a-f]{40}\Z')
_HEX32 = re.compile(r'[0-9a-f]{32}\Z')
_VERDICT_VERSION_HEAD = re.compile(
    r'Verdict: (PASS|FIX|FAIL|BLOCKED) \| Version: v([1-9][0-9]{0,3}) \| HEAD: ([0-9a-f]{40})\Z')
_CODEX_BINDING = re.compile(
    r'LLMTOOL-REVIEW-BINDING v1 task=([0-9a-f]{32}) run=([0-9a-f]{32}) '
    r'contract=([0-9a-f]{64}) head=([0-9a-f]{40})\Z')
_SECURITY_VERDICT_MARKER = re.compile(
    r'<!-- activity: type=security_review_verdict actor=(?P<actor>Codex|Claude|AGY) target=PM '
    r'status=(?P<status>PASS|FIX|FAIL) -->\Z')
# The model family of each security Reviewer; it may not be a writer's family.
_SECURITY_ACTOR_FAMILIES = {'Codex': 'codex', 'Claude': 'claude', 'AGY': 'claude'}
_SECURITY_BINDING = re.compile(
    r'LLMTOOL-SECURITY-REVIEW-BINDING v1 task=([0-9a-f]{32}) run=([0-9a-f]{32}) '
    r'contract=([0-9a-f]{64}) head=([0-9a-f]{40})\Z')
_PRIORITY_FINDING = re.compile(r'^(?:\*\*)?\[P[0-3]\]')


def comment_status_matches(comment, head=None, version=None):
    """True if comment's verdict status line names head and version."""
    body = comment.get('body') if type(comment) is dict else comment if type(comment) is str else None
    if type(body) is not str or head is None or version is None:
        return False
    try:
        ver_int = int(version)
    except (ValueError, TypeError):
        return False
    for line in body.splitlines():
        match = _VERDICT_VERSION_HEAD.fullmatch(line.strip())
        if match is not None and match.group(3) == head and int(match.group(2)) == ver_int:
            return True
    return False


def is_verdict_too_long(comment, head=None, version=None):
    """True if comment exceeds size limits and its status line names head and version."""
    body = comment.get('body') if type(comment) is dict else comment if type(comment) is str else None
    if type(body) is not str or (len(body) <= 65536 and len(body.encode('utf-8', 'replace')) <= 65536):
        return False
    return comment_status_matches(body, head=head, version=version)


def _refuse(code):
    error = LLMToolError('Review result is unavailable; details omitted')
    error.review_dispatch_code = code
    raise error from None


def _codex_formal_pass(lines, *, head, version, task_id, run_id, contract_digest,
                       actor='Codex'):
    """Match a structured Reviewer PASS header and its exact accept and binding lines."""
    if len(lines) < 4:
        return False
    return (
        lines[0] == (f'<!-- activity: type=review_verdict actor={actor} '
                     'target=PM status=PASS -->') and
        lines[1] == f'Verdict: PASS | Version: v{version} | HEAD: {head}' and
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT' in lines[2:] and
        (f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} '
         f'contract={contract_digest} head={head}') in lines[2:]
    )


def _codex_security_pass(lines, *, head, version, task_id, run_id, contract_digest,
                         actor='Codex'):
    """Match a structured security PASS header and its exact accept and binding lines."""
    if len(lines) < 4:
        return False
    return (
        lines[0] == (f'<!-- activity: type=security_review_verdict actor={actor} '
                     'target=PM status=PASS -->') and
        lines[1] == f'Verdict: PASS | Version: v{version} | HEAD: {head}' and
        'SECURITY ACCEPT' in lines[2:] and
        (f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={task_id} run={run_id} '
         f'contract={contract_digest} head={head}') in lines[2:]
    )


def _security_verdict(text, *, head, version, task, updated_at='2000-01-01T00:00:00Z',
                      store=None):
    """Classify a bound security review text using the security marker and binding line.

    ``store`` is the caller's Task store; a lineage Task's writer families are
    read from it (default: the user's store, as before).
    """
    if type(text) is not str or len(text.encode('utf-8', 'replace')) > 65536:
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return None
    marker = _SECURITY_VERDICT_MARKER.fullmatch(lines[0])
    if marker is None:
        return None
    writer_families = task_completion._head_writer_families(task, store)
    actor = marker.group('actor')
    if writer_families is None or _SECURITY_ACTOR_FAMILIES[actor] in writer_families:
        return None
    binding = next((match for line in lines[1:]
                    if (match := _SECURITY_BINDING.fullmatch(line)) is not None), None)
    task_binding = task.get('task_binding')
    if (binding is None or type(task_binding) is not dict or
            binding.group(1) != task.get('task_id') or
            binding.group(2) != task.get('run_id') or
            binding.group(3) != task_binding.get('contract_digest') or
            binding.group(4) != head):
        return None
    status_line = _VERDICT_VERSION_HEAD.fullmatch(lines[1])
    if status_line is None:
        return None
    status, raw_version, raw_head = status_line.groups()
    if raw_head != head or int(raw_version) != version:
        return None
    marker_word = review_classify.classify_verdict_word(
        marker.group('status'), review_classify.PLACE_MARKER_STATUS)
    status_word = review_classify.classify_verdict_word(
        status, review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
    if status_word == review_classify.UNKNOWN:
        return None
    marker_matches = (marker_word != review_classify.UNKNOWN and
                      marker_word == status_word)
    if marker_matches and review_classify.eligible_to_pass(status_word):
        security_pass = _codex_security_pass(
            lines, actor=actor, head=head, version=version,
            task_id=task['task_id'], run_id=task['run_id'],
            contract_digest=task_binding['contract_digest'])
        if not security_pass:
            return None
    else:
        security_pass = False
    outcome = 'REVIEW_PASS' if security_pass else 'REVIEW_FAIL'
    findings = sum(1 for line in lines[2:]
                   if line.lstrip().startswith(('-', '*')) or
                   re.match(r'(?i)^finding\b', line.strip()) or
                   _PRIORITY_FINDING.match(line.strip()) or
                   _FINDING_ID.search(line))
    return (updated_at, 0, outcome, findings)


def _is_security_rule_file(path):
    """Return True if path is a security rule file, False if not, or None if unknown."""
    if type(path) is not str or not path:
        return None
    if path in ('AGENTS.md', 'CLAUDE.md') or path.startswith('.claude/skills/'):
        return True
    try:
        ans = sensitive_paths.is_sensitive(path)
    except Exception:
        return None
    if ans is True:
        return True
    if ans is False:
        return False
    return None


_LOST_ATTEMPT_FAILURE_FIELDS = ('failure_reason', 'bind_failure_reason',
                                'binding_mismatch_keys', 'review_result',
                                'comment_result')


def is_lost_security_attempt(claims, claim):
    """True when a security claim is a lost duplicate after a bound PASS (#3820 follow-up).

    The claim is a security claim in state UNKNOWN that never bound a
    Reviewer session (``native_session_id`` None) and holds no failure or
    result field, and another security claim at the same PR and head (of any
    version) is COMPLETED with a stored PASS. Such an attempt recorded nothing:
    a dispatch that lost its process before the reviewer returned. It is not a
    verdict, so it neither refuses nor passes. A CLAIMED claim may still be
    running and is never lost; the same-version review dispatch turns a
    CLAIMED claim with no process into UNKNOWN. A verdict comment a lost run
    did post is still read by the exact-head comment check.
    """
    try:
        if (type(claim) is not dict or
                review_classify.classify_item_kind(claim) != review_classify.KIND_SECURITY or
                claim.get('state') != 'UNKNOWN' or
                claim.get('native_session_id') is not None or
                any(field in claim for field in _LOST_ATTEMPT_FAILURE_FIELDS)):
            return False
        version = review_classify.classify_item_version(claim)
        if version == review_classify.UNKNOWN or type(claims) is not list:
            return False
        for item in claims:
            if (type(item) is dict and item is not claim and
                    item.get('pr') == claim.get('pr') and
                    item.get('head_sha') == claim.get('head_sha') and
                    review_classify.classify_item_kind(item) == review_classify.KIND_SECURITY and
                    item.get('state') == 'COMPLETED'):
                item_version = review_classify.classify_item_version(item)
                if (item_version != review_classify.UNKNOWN and item_version != version and
                        review_classify.eligible_to_pass(
                            review_classify.classify_stored_verdict(item))):
                    return True
        return False
    except Exception:
        return False


def security_required(record, number, head, github_get=None):
    """Return True if (number, head) requires security review, False if not, or None if unknown."""
    if type(record) is not dict or type(number) is not int or type(head) is not str:
        return None
    raw_claims = record.get('review_dispatch_claim')
    if raw_claims is None:
        claims = []
    elif isinstance(raw_claims, dict):
        claims = [raw_claims]
    elif type(raw_claims) is list:
        claims = raw_claims
    else:
        return None
    sticky = False
    has_unknown_claim = False
    for item in claims:
        item_kind = review_classify.classify_item_kind(item)
        if item_kind == review_classify.UNKNOWN:
            has_unknown_claim = True
            continue
        if item.get('pr') != number:
            continue
        if item_kind == review_classify.KIND_FORMAL and item.get('head_sha') == head:
            break
        if item_kind == review_classify.KIND_SECURITY:
            sticky = True
            break
    if sticky:
        return True
    if has_unknown_claim:
        return None
    get = task_completion._github_get if github_get is None else github_get
    try:
        pr1 = get(f'pulls/{number}')
    except Exception:
        return None
    if (type(pr1) is not dict or pr1.get('number') != number or
            type(pr1.get('head')) is not dict or pr1['head'].get('sha') != head):
        return None
    from . import task_advance
    files, code = task_advance._pr_files(number, get)
    if code is not None or type(files) is not list:
        return None
    try:
        pr2 = get(f'pulls/{number}')
    except Exception:
        return None
    if (type(pr2) is not dict or pr2.get('number') != number or
            type(pr2.get('head')) is not dict or pr2['head'].get('sha') != head):
        return None
    any_rule = False
    any_unknown = False
    for entry in files:
        if type(entry) is not dict:
            return None
        filename = entry.get('filename')
        if type(filename) is not str or not filename:
            return None
        paths = [filename]
        if 'previous_filename' in entry:
            prev = entry.get('previous_filename')
            if type(prev) is not str or not prev:
                return None
            paths.append(prev)
        for path in paths:
            matched = _is_security_rule_file(path)
            if matched is True:
                any_rule = True
            elif matched is None:
                any_unknown = True
    if any_rule:
        return True
    if any_unknown:
        return None
    return False


_ACTOR_REVIEWERS = {'Claude': 'claude-reviewer', 'Codex': 'codex-reviewer',
                    'AGY': 'agy-reviewer'}


def _same_family_label(body, lines, *, actor, families):
    """#3830 T2: the same-family field of a formal verdict that may count, else None.

    The label place follows the status-line word (PASS or any other word);
    the label is read from the raw ``body``. ``task_completion``'s one
    same-family check decides, with the mode read now. Security verdicts
    never come here (``_security_verdict`` is unchanged).
    """
    status = _VERDICT_VERSION_HEAD.fullmatch(lines[1]) if len(lines) > 1 else None
    if status is None or actor not in _ACTOR_REVIEWERS:
        return None
    word = review_classify.classify_verdict_word(
        status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
    if word == review_classify.UNKNOWN:
        return None
    return task_completion.same_family_verdict_label(
        families, _ACTOR_REVIEWERS[actor], body,
        is_pass=review_classify.eligible_to_pass(word))


def same_family_review(comment, *, task):
    """#3830 T2: the same-family field of a verdict comment ``_comment_verdict`` counts.

    None for a cross-family verdict, an unreadable one, or one that does not
    count. Called only for a verdict ``_comment_verdict`` already accepted.
    """
    body = comment.get('body') if type(comment) is dict else None
    if type(body) is not str:
        return None
    lines = [line for line in body.splitlines() if line.strip()]
    marker = task_completion._VERDICT_MARKER.fullmatch(lines[0]) if lines else None
    if marker is None:
        return None
    families = task_completion._head_writer_families(task)
    actor_family = {'Claude': 'claude', 'Codex': 'codex', 'AGY': 'claude'}.get(marker.group(1))
    if families is None or actor_family not in families:
        return None
    return _same_family_label(body, lines, actor=marker.group(1), families=families)


def _comment_verdict(comment, *, head, version, task):
    body = comment.get('body')
    if type(body) is not str or len(body.encode('utf-8', 'replace')) > 65536:
        return None
    lines = [line for line in body.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    marker = task_completion._VERDICT_MARKER.fullmatch(lines[0])
    # #3678 HF-1b: every family that wrote the reviewed head (the root author
    # plus each verified handoff successor, HF-1a), or None when not known.
    # For a Task with no handoff this is exactly the root author's family.
    writer_families = (task_completion._head_writer_families(task)
                       if marker is not None else None)
    # #3830 T2: a same-family verdict is read on, as any other, only with the
    # mode on and a valid label; else it is dropped exactly as on main.
    same_family = None
    if (marker is not None and marker.group(1) == 'Claude' and
            writer_families is not None and 'claude' in writer_families):
        same_family = _same_family_label(body, lines, actor='Claude',
                                         families=writer_families)
        if same_family is None:
            return None
    # A structured CLI Reviewer (Codex or the AGY route, #1019) always binds the
    # exact Task, run, contract and HEAD line; its family must differ from
    # every writer's. A Claude-family Task therefore never accepts an AGY verdict.
    structured_actor = (marker.group(1) if marker is not None and
                        marker.group(1) in ('Codex', 'AGY') else None)
    structured_formal_pass = False
    if structured_actor is not None:
        actor_family = 'codex' if structured_actor == 'Codex' else 'claude'
        if writer_families is None:
            return None
        if actor_family in writer_families:
            same_family = _same_family_label(body, lines, actor=structured_actor,
                                             families=writer_families)
            if same_family is None:
                return None
        binding = next((match for line in lines[1:]
                        if (match := _CODEX_BINDING.fullmatch(line)) is not None), None)
        task_binding = task.get('task_binding')
        structured_bound = (
            binding is not None and type(task_binding) is dict and
            binding.group(1) == task.get('task_id') and
            binding.group(2) == task.get('run_id') and
            binding.group(3) == task_binding.get('contract_digest') and
            binding.group(4) == head)
        if not structured_bound:
            return None
    if marker is not None and marker.group(1) == 'Claude':
        # #1898: a Claude verdict bound to another Task or run is not this Task's
        # verdict, so it is ignored as the structured branch does, never a REVIEW_FAIL.
        binding = next((match for line in lines[1:]
                        if (match := _CODEX_BINDING.fullmatch(line.strip())) is not None), None)
        if binding is not None and (binding.group(1) != task.get('task_id') or
                                    binding.group(2) != task.get('run_id')):
            return None
    status_line = _VERDICT_VERSION_HEAD.fullmatch(lines[1])
    if status_line is None:
        return None
    status, raw_version, raw_head = status_line.groups()
    if raw_head != head or int(raw_version) != version:
        return None
    marker_word = (
        review_classify.classify_verdict_word(
            marker.group(2), review_classify.PLACE_MARKER_STATUS)
        if marker is not None else review_classify.UNKNOWN)
    status_word = review_classify.classify_verdict_word(
        status, review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
    if status_word == review_classify.UNKNOWN:
        return None
    marker_matches = (marker_word != review_classify.UNKNOWN and
                      marker_word == status_word)
    # A structured PASS is formal only for a cross-family Task and the exact
    # accept and binding lines required by its Reviewer prompt.
    if (marker_matches and structured_actor is not None and
            review_classify.eligible_to_pass(status_word)):
        structured_formal_pass = _codex_formal_pass(
            lines, actor=structured_actor, head=head, version=version,
            task_id=task['task_id'], run_id=task['run_id'],
            contract_digest=task['task_binding']['contract_digest'])
        if not structured_formal_pass:
            return None
    comment_id = comment.get('id')
    if type(comment_id) is not int or comment_id < 0:
        _refuse('REVIEW_RESULT_INVALID')

    formal_pass = (structured_formal_pass or
                   (marker_matches and marker.group(1) == 'Claude' and
                    review_classify.eligible_to_pass(status_word) and
                    (same_family is not None or
                     task_completion._review_task_family_compatible(
                         task, 'claude-reviewer')) and
                    task_completion.is_formal_claude_pass(
                        body, task_id=task['task_id'], run_id=task['run_id'],
                        contract_digest=task['task_binding']['contract_digest'],
                        result_sha=head)))
    # Match the strict formal PASS shape used by task_completion. All other
    # bound verdicts are non-passing dispositions, including malformed PASSes.
    outcome = 'REVIEW_PASS' if formal_pass else 'REVIEW_FAIL'
    created_at = comment.get('created_at')
    updated_at = comment.get('updated_at', created_at)
    if (type(created_at) is not str or type(updated_at) is not str or
            not created_at or not updated_at):
        _refuse('REVIEW_RESULT_INVALID')
    if updated_at != created_at:
        outcome = 'REVIEW_FAIL'
    # #3121: a structured "Finding: F<n> [<severity>]" written mid-line (after a
    # lead-in sentence) is still a finding; counting it 0 made repair refuse.
    findings = sum(1 for line in lines[2:]
                   if line.lstrip().startswith(('-', '*')) or
                   re.match(r'(?i)^finding\b', line.strip()) or
                   _PRIORITY_FINDING.match(line.strip()) or
                   _FINDING_ID.search(line))
    return (updated_at, comment_id, outcome, findings)


# #1502 WP-D (spec section 4.12): stable finding IDs with a severity.
_FINDING_ID = re.compile(
    r'Finding: (F[1-9][0-9]{0,2}) \[(Blocker|High|Medium|Low|Advisory)\] \S')
NON_BLOCKING_SEVERITIES = ('Low', 'Advisory')


def finding_ids(body):
    """Map each stable finding ID to its severity, or None for a legacy verdict.

    A finding line reads "Finding: F<n> [<severity>] <file:line> <text>". A body
    with no such line, a "Finding" line without an ID, or a repeated ID is
    legacy: None, and every finding in it counts as blocking.
    """
    if type(body) is not str:
        return None
    found = {}
    for line in body.splitlines():
        text = line.strip()
        if not text.startswith('Finding'):
            continue
        match = _FINDING_ID.match(text)
        if match is None or match.group(1) in found:
            return None
        found[match.group(1)] = match.group(2)
    return found or None


def blocking_findings(body):
    """Sorted blocking finding IDs (every severity but Low and Advisory), or None if legacy."""
    found = finding_ids(body)
    if found is None:
        return None
    return sorted((fid for fid, severity in found.items()
                   if severity not in NON_BLOCKING_SEVERITIES),
                  key=lambda fid: int(fid[1:]))


def verdict_event_id(task_id, run_id, head, version, outcome, comment_id, *,
                     kind='formal'):
    """Hash the identity of one REVIEWER completion event."""
    identity = {'task': task_id, 'run': run_id, 'head': head,
                'version': version, 'outcome': outcome, 'comment_id': comment_id}
    if kind == review_classify.KIND_SECURITY:
        identity['kind'] = 'security'
    return hashlib.sha256(json.dumps(
        identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:32]


def review_text_digest(text):
    """The digest a REVIEWER completion event keeps for one exact verdict text."""
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def comment_text_recorded(task, head, event_id, text):
    """#2970: whether the REVIEWER event ``event_id`` holds the digest of exactly ``text``."""
    if type(text) is not str:
        return False
    digest = review_text_digest(text)
    # An acknowledged event may be compacted to a tombstone, which keeps no
    # source_sha; the event ID itself binds the head.
    return any(
        type(event) is dict and event.get('event_id') == event_id and
        event.get('source') == 'REVIEWER' and
        event.get('source_sha') == head and
        event.get('review_text_sha256') == digest
        for event in task.get('completion_events') or ()) or any(
        type(event) is dict and event.get('event_id') == event_id and
        event.get('source') == 'REVIEWER' and
        event.get('review_text_sha256') == digest
        for event in task.get('completion_event_tombstones') or ())


def _comment_result_text(task, claim):
    """#2970: the stored Claude FAIL text of a DISPATCHED claim, or None.

    The text counts only while it matches this Task, run, contract, head and
    claim version, and the REVIEWER completion event recorded for it holds the
    digest of exactly this text.

    #2680: the claim kind, version and held word come from review_classify. A
    claim it answers unknown for (kind or version) holds no text here; a ruling
    claim holds none either.
    """
    result = claim.get('comment_result')
    binding = task.get('task_binding')
    kind = review_classify.classify_item_kind(claim)
    claim_version = review_classify.classify_item_version(claim)
    word = review_classify.classify_held_verdict(
        claim, 'comment_result', review_classify.PLACE_COMMENT_RESULT)
    if (claim.get('state') != 'DISPATCHED' or
            kind not in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY) or
            claim_version == review_classify.UNKNOWN or
            type(result) is not dict or type(binding) is not dict or
            word not in (review_classify.WORD_FAIL, review_classify.WORD_FIX) or
            result.get('head') != claim.get('head_sha') or
            result.get('task_id') != task.get('task_id') or
            result.get('run_id') != task.get('run_id') or
            result.get('contract_digest') != binding.get('contract_digest')):
        return None
    event_id = verdict_event_id(
        task.get('task_id'), task.get('run_id'), claim.get('head_sha'),
        claim_version, 'REVIEW_FAIL', result.get('comment_id'))
    if result.get('event_id') != event_id:
        return None
    text = result.get('review_text')
    if not comment_text_recorded(task, claim.get('head_sha'), event_id, text):
        return None
    return text


def diagnosis_review_body(task, head, executor, *, before=None, pr=None, version=None,
                          excerpt=None):
    """Return the formal FAIL's bound text, if it matches the target.

    The text comes from a COMPLETED claim's stored verdict, or (#2970) from the
    comment that review-result bound to a DISPATCHED Claude claim.

    #2680: every claim kind, version and stored word comes from review_classify.
    A candidate is a formal claim with a version review_classify returns; a
    claim it answers unknown for is skipped by itself and never changes the
    choice among the others.

    #3812: a dispute ruling claim is never a candidate, whatever its version
    space. A ruling answers one finding of a formal FAIL and holds no blocking
    findings of its own, so reading it as the newest candidate hid the FAIL it
    ruled on (Task 71488b36, PR 3722). A head with only a ruling claim reads
    as a head with no claim; an explicit version selects that version among
    the formal (or, below, security) claims only.

    #3783: when no such candidate binds the head, a bound security claim at
    the head is the candidate instead. A head that needs security review gets
    no formal review until security passes, so a security FAIL is the only FAIL
    a Debug or an RCA can explain there; formal candidates always win.
    """
    return _diagnosis_choice(task, head, executor, before=before, pr=pr,
                             version=version, excerpt=excerpt)[1]


def _diagnosis_choice(task, head, executor, *, before, pr, version, excerpt):
    """(chosen claim, its bound FAIL text) for diagnosis_review_body, or (None, None).

    The claim is returned with the text so diagnosis_findings can read the
    dispute rulings on that one verdict (#3812). Every kind and version is
    read through review_classify, as in diagnosis_review_body.
    """
    claims = task.get('review_dispatch_claim', [])
    if type(claims) is dict:
        claims = [claims]
    if type(claims) is not list:
        return None, None
    matching, security = [], []
    for claim in claims:
        if type(claim) is not dict:
            continue
        kind = review_classify.classify_item_kind(claim)
        claim_version = review_classify.classify_item_version(claim)
        # #3812: a ruling claim (any version space) is skipped here.
        candidate = kind == review_classify.KIND_FORMAL
        if ((not candidate and kind != review_classify.KIND_SECURITY) or
                claim_version == review_classify.UNKNOWN or
                claim.get('head_sha') != head or claim.get('executor_task') != executor or
                (pr is not None and claim.get('pr') != pr) or
                (version is not None and claim_version != version)):
            continue
        at = claim.get('updated_at')
        if type(at) is not str:
            return None, None
        if before is None or at <= before:
            (matching if candidate else security).append(claim)
    if not matching:
        matching = security
    if not matching:
        return None, None
    latest = max(matching, key=lambda item: (
        item['updated_at'], review_classify.classify_item_version(item)))
    if 'comment_result' in latest:
        # #2970: the claim keeps its dispatch time, so ``before`` also bounds
        # the time the text was bound to it.
        held = latest['comment_result']
        bound_at = held.get('recorded_at') if type(held) is dict else None
        if before is not None and (type(bound_at) is not str or bound_at > before):
            return None, None
        text = _comment_result_text(task, latest)
    else:
        # A Codex Reviewer stores its JSON verdict word: FIX is posted as "Verdict: FAIL"
        # and classified REVIEW_FAIL (review_dispatch), so it is a formal FAIL here too.
        # The word is read at the stored formal place whatever the claim's kind.
        word = review_classify.classify_held_verdict(
            latest, 'review_result', review_classify.PLACE_STORED_FORMAL_RESULT)
        if (latest.get('state') != 'COMPLETED' or
                word not in (review_classify.WORD_FAIL, review_classify.WORD_FIX)):
            return None, None
        result = latest['review_result']
        if result.get('head') != head or result.get('task_id') != task.get('task_id'):
            return None, None
        text = result.get('review_text')
    if excerpt is not None:
        from .review_repair import MAX_EXCERPT_CHARS
        if type(text) is not str or text[:MAX_EXCERPT_CHARS] != excerpt:
            return None, None
    return (latest, text) if type(text) is str else (None, None)


def _every_blocking_finding_withdrawn(task, claim, head, text):
    """#3812: True when dispute rulings WITHDREW every blocking finding of this verdict.

    The same rule as the repair gate's REPAIR_NO_BLOCKING_FINDING (#1502 WP-D
    D13): the RULED WITHDRAWN entries on this PR head and this claim's review
    version, read by review_repair.withdrawn_findings, cover every finding that
    is not deferrable. A verdict with no withdrawn finding, or whose finding
    IDs are unclear, keeps all its findings (fail closed to the FAIL).
    """
    from . import review_repair
    from .task_store import REVIEW_DISPUTE_DEFERRABLE
    withdrawn = review_repair.withdrawn_findings(
        task, claim.get('pr'), head, review_classify.classify_item_version(claim))
    if not withdrawn:
        return False
    findings = review_repair.verdict_findings(text)
    if not findings:
        return False
    blocking = {finding_id for finding_id, severity in findings.items()
                if severity not in REVIEW_DISPUTE_DEFERRABLE}
    return blocking <= withdrawn


def diagnosis_findings(task, head, executor, *, before=None, pr=None, version=None,
                       excerpt=None):
    """Return the exact blocking finding descriptions in a bound formal FAIL.

    #3812: a FAIL whose every blocking finding a dispute ruling withdrew is no
    FAIL to explain, as the repair gate refuses it REPAIR_NO_BLOCKING_FINDING:
    None. A FAIL with a standing blocking finding keeps all its findings.

    The withdrawal rule applies to a current read only (``before`` is None).
    A historical read (``before`` set) gives the findings that stood at that
    time, as before #3812: review_repair, start_failure.inherited_rca and
    task_submission_cli compare an RCA's recorded findings through it, and a
    later withdrawal must not change what that RCA explained.
    """
    claim, text = _diagnosis_choice(task, head, executor, before=before, pr=pr,
                                    version=version, excerpt=excerpt)
    blocking = blocking_findings(text)
    if not blocking:
        return None
    if before is None and _every_blocking_finding_withdrawn(task, claim, head, text):
        return None
    descriptions = []
    for line in text.splitlines():
        line = line.strip()
        match = _FINDING_ID.match(line)
        if match and match.group(1) in blocking:
            descriptions.append(match.group(2) + ' ' + line.split('] ', 1)[1])
    return tuple(sorted(descriptions)) if len(descriptions) == len(blocking) else None


def review_kind(item):
    """Return 'formal', 'security', or None (a ruling, malformed or ambiguous).

    #2680: the kind comes from review_classify. Only a REVIEWER event stored
    without a kind, a purpose and a version is read as formal beyond that.
    """
    kind = review_classify.classify_review_kind(item)
    if kind in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY):
        return kind
    return None


def _claim_for(task, *, executor_task, pr_number, version, kind='formal'):
    """Find the one claim for this executor, PR, version and kind.

    #2680: the claim kind and version come from review_classify. A ruling claim
    in the formal version space keeps its old lookup as formal, so the caller's
    purpose refusal is still reached; a ruling claim in the security space and
    a claim review_classify answers unknown for are skipped. The old
    ``type(claim) is dict`` shape check is gone, so a dict subclass is read as
    the shared classifier reads the same content.
    """
    claims = task.get('review_dispatch_claim')
    if isinstance(claims, dict):
        claims = [claims]
    if type(claims) is not list:
        _refuse('REVIEW_RESULT_CLAIM_MISSING')
    matching = []
    for claim in claims:
        claim_kind = review_classify.classify_item_kind(claim)
        claim_version = review_classify.classify_item_version(claim)
        kind_matches = (
            claim_kind == kind or
            (claim_kind == review_classify.KIND_RULING and
             kind == review_classify.KIND_FORMAL and
             review_classify.classify_version_space(claim) ==
             review_classify.KIND_FORMAL))
        if (claim_version != review_classify.UNKNOWN and
                claim_version == version and kind_matches and
                claim.get('executor_task') == executor_task and
                claim.get('pr') == pr_number):
            matching.append(claim)
    if len(matching) != 1:
        _refuse('REVIEW_RESULT_CLAIM_MISSING')
    claim = matching[0]
    head = claim.get('head_sha')
    if type(head) is not str or _HEX40.fullmatch(head) is None:
        _refuse('REVIEW_RESULT_CLAIM_INVALID')
    return claim, head


_UTC_SECONDS = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z')


def _settle_candidate(task, claim, comments, *, head, version):
    """#1636: whether an UNKNOWN Claude review claim may settle from its one bound PASS.

    Only a claim with no failure reason and a started Reviewer session may
    settle. The PR must hold exactly one verdict bound to this claim's head
    and version, and it must be a formal Claude PASS posted after the claim.
    Anything else leaves the claim UNKNOWN. The dispatch is never replayed.

    #2680: the claim kind and version, and the comment outcome, come from
    review_classify. A ruling claim, and a claim it answers unknown for (kind or
    version), is skipped by itself and never settles.
    """
    kind = review_classify.classify_item_kind(claim)
    if (kind in (review_classify.UNKNOWN, review_classify.KIND_RULING) or
            review_classify.classify_item_version(claim) == review_classify.UNKNOWN):
        return False
    claimed_at = claim.get('claimed_at')
    # #1909 item 1 (security v92): a failed Reviewer bind never settles.
    if (claim.get('state') != 'UNKNOWN' or 'failure_reason' in claim or
            'bind_failure_reason' in claim or
            'binding_mismatch_keys' in claim or
            type(claim.get('reviewer_task')) is not str or
            type(claim.get('native_session_id')) is not str or
            type(claimed_at) is not str or _UTC_SECONDS.fullmatch(claimed_at) is None):
        return False
    bound = []
    for comment in comments:
        verdict = _comment_verdict(comment, head=head, version=version, task=task)
        if verdict is not None:
            bound.append((verdict, comment))
    if len(bound) != 1:
        return False
    verdict, comment = bound[0]
    posted_at = verdict[0]
    outcome = review_classify.classify_verdict_word(
        verdict[2], review_classify.PLACE_EVENT_OUTCOME)
    if (outcome != review_classify.WORD_PASS or type(posted_at) is not str or
            _UTC_SECONDS.fullmatch(posted_at) is None or posted_at <= claimed_at or
            not task_completion.is_formal_claude_pass(
                comment.get('body'), task_id=task['task_id'], run_id=task['run_id'],
                contract_digest=task['task_binding']['contract_digest'], result_sha=head)):
        return False
    return True


def _default_common_dir():
    """#1909: the trusted canonical root's Git common dir, resolved by Git.

    The same ``rev-parse --git-common-dir`` the D6 registry uses; never the
    caller's cwd and never a joined path.
    """
    root = os.path.realpath(task_completion._trust_config().canonical_root)
    common = task_completion._git(
        root, ('rev-parse', '--path-format=absolute', '--git-common-dir'),
        limit=4096).decode('utf-8', 'strict').strip()
    if not os.path.isabs(common) or os.path.realpath(common) != common:
        _refuse('REVIEW_REVIEWER_SESSION_UNBOUND')
    return common


def _reviewer_session_bound(claim, common_dir):
    """#1909 item 2: the claim's Reviewer D6 record binds the claim's own native session.

    A missing, invalid or unreadable record, or an unbound or different
    session, is not bound. Without ``common_dir`` _default_common_dir()
    is used.
    """
    try:
        if common_dir is None:
            common_dir = _default_common_dir()
        registration = task_completion.read_d6_registration(
            claim['reviewer_task'], common_dir,
            allowed_states=task_completion._D6_EVIDENCE_STATES)
    except Exception:
        return False
    return (type(registration.native_session_id) is str and
            registration.native_session_id == claim.get('native_session_id'))


def _settle_unknown_claim(store, task, claim, comments, *, head, version):
    """#1636: settle a claim that _settle_candidate accepts; never replay the dispatch."""
    if not _settle_candidate(task, claim, comments, head=head, version=version):
        return False
    from .review_dispatch import _now
    stored = task.get('review_dispatch_claim')
    claims = [stored] if isinstance(stored, dict) else stored
    settled = dict(claim, state='DISPATCHED', updated_at=_now())
    settled.pop('unknown_reason', None)
    updated = [settled if item is claim else item for item in claims]
    try:
        store.compare_and_update(task['task_id'], expected={'review_dispatch_claim': stored},
                                 review_dispatch_claim=updated)
    except Exception:
        _refuse('REVIEW_RESULT_CLAIM_RECONCILE_FAILED')
    return True


def _completed_claim_result(task, claim, *, version, store=None):
    """Classify a completed claim's stored verdict and return its event identity.

    #2680: the claim kind, its version and the stored verdict word come from
    review_classify. A claim it answers unknown for (kind or version), or a
    stored word it answers unknown for, refuses REVIEW_RESULT_INVALID as an
    unrecognised word did on main. A stored result held in a dict subclass is
    read as the shared classifier reads the same content.
    """
    task_id = task.get('task_id')
    run_id = task.get('run_id')
    binding = task.get('task_binding')
    result = claim.get('review_result')
    head = claim.get('head_sha')
    word = review_classify.classify_held_verdict(
        claim, 'review_result', review_classify.PLACE_STORED_FORMAL_RESULT)
    if (word == review_classify.UNKNOWN or
            review_classify.classify_item_version(claim) == review_classify.UNKNOWN or
            not isinstance(result, dict) or result.get('task_id') != task_id or
            result.get('run_id') != run_id or type(binding) is not dict or
            result.get('contract_digest') != binding.get('contract_digest') or
            result.get('head') != head or
            type(result.get('review_text')) is not str):
        _refuse('REVIEW_RESULT_INVALID')
    claim_stamp = claim.get('updated_at')
    claim_kind = review_classify.classify_item_kind(claim)
    # #3899: a Claude Reviewer result keeps the id of the posted comment it was
    # recorded from, so its event identity is the one recorded for that comment.
    comment_id = 0
    if is_claude_transcript_result(claim):
        comment_id = result.get('comment_id')
        if type(comment_id) is not int or comment_id < 1:
            _refuse('REVIEW_RESULT_INVALID')
    if claim_kind == review_classify.KIND_SECURITY:
        if type(claim_stamp) is not str or not claim_stamp:
            _refuse('REVIEW_RESULT_INVALID')
        latest = _security_verdict(
            result['review_text'], head=head, version=version, task=task,
            updated_at=claim_stamp, store=store)
    else:
        latest = _comment_verdict(
            {'id': comment_id, 'body': result['review_text'],
             'created_at': claim_stamp, 'updated_at': claim_stamp},
            head=head, version=version, task=task)
    if latest is None:
        _refuse('REVIEW_RESULT_INVALID')
    outcome = review_classify.classify_verdict_word(
        latest[2], review_classify.PLACE_EVENT_OUTCOME)
    if (outcome == review_classify.UNKNOWN or
            (word == review_classify.WORD_PASS) !=
            (outcome == review_classify.WORD_PASS)):
        _refuse('REVIEW_RESULT_INVALID')
    identity = {'task': task_id, 'run': run_id, 'head': head,
                'version': version, 'outcome': latest[2], 'comment_id': latest[1]}
    if claim_kind == review_classify.KIND_SECURITY:
        identity['kind'] = 'security'
    event_id = hashlib.sha256(json.dumps(
        identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:32]
    return latest, event_id


_INLINE_IO_KEYS = ('file_lister', 'comment_lister', 'poster')


def _production_inline_io():
    """Build the gh api I/O for advisory inline copies; raise on any setup failure."""
    from . import review_dispatch, review_inline_io
    gh = shutil.which('gh', path=task_completion._GH_PATH)
    root = task_completion._trust_config().canonical_root
    return dict(zip(_INLINE_IO_KEYS,
                    review_inline_io.github_io(root, gh, review_dispatch._gh_env())))


def _inline_copies(pr_number, head, body, *, inline_io, github_get):
    """#1235 C6a 2b: post advisory inline copies of a new verdict's findings.

    Returns fixed counts, or None when nothing was tried. It never raises and
    never changes the verdict, the event or the claim. Without injected I/O,
    gh is called only with the production GitHub reader and a finding line.
    """
    if type(body) is not str:
        return None
    if inline_io is None:
        if github_get is not None and github_get is not task_completion._github_get:
            return None
        if not any(review_inline._LINE.fullmatch(line.strip()) for line in body.splitlines()):
            return None
    try:
        io = _production_inline_io() if inline_io is None else inline_io
        return review_inline.post_inline_copies(pr_number, head, body, **io)
    except Exception:
        return {'posted': 0, 'skipped': 0, 'failed': 1}


def _record_claude_claim_usage(store, task_id, *, executor_task, pr_number, version, kind,
                               config_dir=None, reviewer_session_done=False):
    """Attach transcript token usage or usage_unknown once to a DISPATCHED Claude claim.

    #2680: the one claim's kind and version come from review_classify. A ruling
    claim is skipped as before; a claim it answers unknown for (kind or version)
    is skipped and gets no usage written; formal and security claims are handled
    as before. The reader adds no shape check of its own.
    """
    from . import review_transcript
    from .task_store import TaskStoreConflict
    for _ in range(3):
        task = store.get(task_id)
        claim, _ = _claim_for(task, executor_task=executor_task,
                              pr_number=pr_number, version=version, kind=kind)
        claim_kind = review_classify.classify_item_kind(claim)
        claim_version = review_classify.classify_item_version(claim)
        if (claim_kind not in (review_classify.KIND_FORMAL,
                               review_classify.KIND_SECURITY) or
                claim_version == review_classify.UNKNOWN or
                claim.get('state') != 'DISPATCHED' or
                'usage' in claim or 'usage_unknown' in claim or
                claim.get('account_mode') == 'CODEX_CLI' or
                claim.get('reviewer') == 'codex-reviewer'):
            return
        try:
            patch = review_transcript.claim_usage(claim, config_dir=config_dir)
        except Exception:
            if not reviewer_session_done:
                raise
            patch = {'usage_unknown': {'reason': 'CAUSE_NOT_ESTABLISHED'}}
        if patch is None:
            if not reviewer_session_done:
                return
            reason = 'CAUSE_NOT_ESTABLISHED'
            session_id = claim.get('native_session_id')
            reviewer_task = claim.get('reviewer_task')
            if type(session_id) is str and type(reviewer_task) is str:
                try:
                    usage, transcript_reason = review_transcript.transcript_usage(
                        session_id, config_dir, reviewer_task)
                    if type(usage) is dict:
                        patch = {'usage': usage}
                    elif transcript_reason in ('TRANSCRIPT_UNAVAILABLE', 'USAGE_ABSENT'):
                        reason = transcript_reason
                except Exception:
                    pass
            if patch is None:
                patch = {'usage_unknown': {'reason': reason}}
        stored = task.get('review_dispatch_claim')
        claims = [stored] if isinstance(stored, dict) else stored
        updated = [dict(claim, **patch) if item is claim else item for item in claims]
        try:
            store.compare_and_update(task_id, expected={'review_dispatch_claim': stored},
                                     review_dispatch_claim=updated)
            return
        except TaskStoreConflict:
            continue


def _claude_fail_result(task, claim, comment, *, head, version, event_id):
    """#2970: the claim copy of one classified formal Claude FAIL comment, or None.

    Only an unedited Claude comment with the formal non-PASS header (marker
    status=FIX with "Verdict: FAIL") whose binding lines all name this Task,
    run, contract and head qualifies, and only for a cross-family Developer. A
    qualifying comment that the text screen refuses is never stored and raises
    REVIEW_RESULT_TEXT_REFUSED.

    #2680: the claim kind and version, and the comment outcome, marker and
    status-line words, come from review_classify. A ruling claim, or a claim
    review_classify answers unknown for (kind or version), returns None.
    """
    kind = review_classify.classify_item_kind(claim)
    claim_version = review_classify.classify_item_version(claim)
    if (kind not in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY) or
            claim_version == review_classify.UNKNOWN or
            claim.get('account_mode') == 'CODEX_CLI' or type(comment) is not dict or
            # #3830 T2: a same-family FAIL is held only when it counts (mode on, label).
            not (task_completion._review_task_family_compatible(task, 'claude-reviewer') or
                 same_family_review(comment, task=task) is not None)):
        return None
    verdict = _comment_verdict(comment, head=head, version=version, task=task)
    if verdict is None:
        return None
    outcome = review_classify.classify_verdict_word(
        verdict[2], review_classify.PLACE_EVENT_OUTCOME)
    if outcome != review_classify.WORD_FAIL:
        return None
    created_at = comment.get('created_at')
    if comment.get('updated_at', created_at) != created_at:
        return None
    body = comment['body']
    lines = [line for line in body.splitlines() if line.strip()]
    marker = task_completion._VERDICT_MARKER.fullmatch(lines[0])
    status = _VERDICT_VERSION_HEAD.fullmatch(lines[1])
    marker_word = (
        review_classify.classify_verdict_word(
            marker.group(2), review_classify.PLACE_MARKER_STATUS)
        if marker is not None else review_classify.UNKNOWN)
    status_word = (
        review_classify.classify_verdict_word(
            status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
        if status is not None else review_classify.UNKNOWN)
    if (marker is None or marker.group(1) != 'Claude' or
            marker_word != review_classify.WORD_FIX or
            status_word != review_classify.WORD_FAIL):
        return None
    expected = (task['task_id'], task['run_id'],
                task['task_binding']['contract_digest'], head)
    bindings = [match.groups() for line in lines[1:]
                if (match := _CODEX_BINDING.fullmatch(line.strip())) is not None]
    if not bindings or any(item != expected for item in bindings):
        return None
    from .task_submission_cli import _screen_text
    try:
        text = _screen_text(body, 65536)
    except LLMToolError:
        _refuse('REVIEW_RESULT_TEXT_REFUSED')
    return {'task_id': expected[0], 'run_id': expected[1],
            'contract_digest': expected[2], 'head': head,
            'verdict': status_word, 'review_text': text,
            'comment_id': verdict[1], 'event_id': event_id}


def _hold_claude_fail(store, task_id, *, executor_task, pr_number, version, kind,
                      comment, event_id):
    """#2970: keep a DISPATCHED claim's stored FAIL equal to the latest classification.

    The claim gains the text of a qualifying FAIL comment and loses any earlier
    text when the latest classified result is something else (``comment=None``
    only drops). A needed change that cannot be written, including after
    repeated update conflicts, refuses; any recorded event stays and a rerun
    retries.

    #2680: the claim kind and version come from review_classify; ruling and
    unknown claims are skipped without writing.
    """
    from .task_store import TaskStoreConflict
    for _ in range(3):
        task = store.get(task_id)
        claim, head = _claim_for(task, executor_task=executor_task,
                                 pr_number=pr_number, version=version, kind=kind)
        claim_kind = review_classify.classify_item_kind(claim)
        claim_version = review_classify.classify_item_version(claim)
        if (claim_kind not in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY) or
                claim_version == review_classify.UNKNOWN or
                claim.get('state') != 'DISPATCHED'):
            return
        held = claim.get('comment_result')
        wanted = _claude_fail_result(task, claim, comment, head=head,
                                     version=version, event_id=event_id)
        if wanted is None:
            if held is None:
                return
        else:
            if held is not None and dict(wanted, recorded_at=held.get('recorded_at')) == held:
                return
            from .review_dispatch import _now
            wanted = dict(wanted, recorded_at=_now())
        # The store builds the claim from its own record: this write can only
        # set or drop comment_result, never rewrite another claim field.
        change = {'executor_task': executor_task, 'pr': pr_number, 'version': version,
                  'head_sha': head, 'result': wanted}
        try:
            store.compare_and_update(
                task_id, expected={'record_sha256': task.get('record_sha256')},
                review_comment_result=change)
            return
        except TaskStoreConflict:
            continue
        except Exception:
            _refuse('REVIEW_RESULT_CLAIM_RECONCILE_FAILED')
    # Every attempt needed a write and lost it, whether setting or dropping.
    _refuse('REVIEW_RESULT_CLAIM_RECONCILE_FAILED')


# #3899: the source kind of a formal result read from a Claude Reviewer's own
# session transcript (the dispute-ruling step uses the same kind).
CLAUDE_TRANSCRIPT_SOURCE = 'CLAUDE_TRANSCRIPT'


def is_claude_transcript_result(claim):
    """#3899: True for a formal claim whose stored result names a Claude transcript source.

    The claim kind comes from review_classify; a ruling, security or unknown
    claim is never one.
    """
    if review_classify.classify_item_kind(claim) != review_classify.KIND_FORMAL:
        return False
    result = claim.get('review_result')
    source = result.get('source') if isinstance(result, dict) else None
    return isinstance(source, dict) and source.get('kind') == CLAUDE_TRANSCRIPT_SOURCE


def _claude_completion_candidate(claim):
    """#3899: True when a claim names a Claude Reviewer session and Reviewer D6.

    Only such a claim has a transcript of its own to bind a verdict to. A Codex
    or AGY claim, a claim not recorded as dispatched to claude-reviewer (the
    store's own route check, security v91 F1), and a claim without a session or
    Reviewer task of the Claude shape, is never one.
    """
    from . import review_transcript
    from .task_store import claude_reviewer_claim
    session, reviewer = claim.get('native_session_id'), claim.get('reviewer_task')
    return (claude_reviewer_claim(claim) and
            type(session) is str and review_transcript._UUID.fullmatch(session) is not None and
            type(reviewer) is str and
            review_transcript._REVIEWER.fullmatch(reviewer) is not None)


def _claude_transcript_block(claim, task, *, head, version, config_dir):
    """#3899: the one verdict block the claim's own transcript binds, or None.

    The block is read from the claim's session transcript in its Reviewer
    account (the same reader and selection the #1568 relay uses). Anything
    unreadable, missing, ambiguous or not exact gives None.

    Security v92 F1: a posted comment, or the caller's reviewer_session_done
    flag, never proves the Reviewer finished. The block is given only when the
    same transcript proves the Reviewer's turn finished (``turn_complete``: the
    last assistant message ended with end_turn and every tool_use has its
    tool_result), checked both before and after the blocks are read, so an
    unfinished or still-growing turn never completes the claim.
    """
    from . import review_transcript
    if config_dir is None:
        try:
            config_dir = review_transcript._claim_config_dir(claim)
        except Exception:
            return None
    if type(config_dir) is not str or not config_dir:
        return None
    session, reviewer = claim['native_session_id'], claim['reviewer_task']
    try:
        if review_transcript.turn_complete(session, config_dir, reviewer) is not True:
            return None
        blocks = review_transcript.verdict_blocks(session, config_dir, reviewer)
        if blocks is None:
            return None
        code, block = review_transcript.select_verdict(
            blocks, task=task, head=head, version=version)
        if review_transcript.turn_complete(session, config_dir, reviewer) is not True:
            return None
    except Exception:
        return None
    return block if code is None and type(block) is str else None


def _complete_claude_claim(store, task_id, *, executor_task, pr_number, version, kind,
                           comment, event_id, common_dir=None, config_dir=None):
    """#3899: end one DISPATCHED formal Claude Reviewer claim COMPLETED with its verdict.

    The claim gains only ``state='COMPLETED'`` and a ``review_result`` that
    holds the posted verdict, the posted comment id and a Claude transcript
    source; every other field, its usage included, stays as it is. It
    completes only when all of these hold, else it is left unchanged and
    False is returned:

    * the claim is an ordinary formal claim of this version, DISPATCHED, holds
      no stored result and no FAIL comment other than one held for this same
      event and comment, already carries its usage (or
      usage_unknown), and names a Claude Reviewer session;
    * the comment is an unedited Claude verdict posted after the claim, bound
      to this Task, run, head and version, and its REVIEWER event is
      ``event_id``;
    * the status word and the classified outcome agree (a malformed PASS
      never completes);
    * the claim's own session transcript proves the Reviewer's turn finished
      (security v92 F1: usage, a posted comment or reviewer_session_done never
      stands in for that proof) and holds exactly this verdict, and the
      claim's Reviewer D6 binds that session;
    * the screen keeps the text unchanged (a withheld verdict keeps the
      claim as it is);
    * reading the stored result back gives the same event, comment and
      findings count, so a later recording of the COMPLETED claim records
      nothing new.

    PR 3941 v94 F1: a claim that holds the #2970 FAIL of this same event
    (held on an earlier run, before its transcript or Reviewer D6 could be
    bound, by this code or by main) also completes once every check above
    holds. The held FAIL is first dropped through the existing #2970 step
    (the store's completion step accepts only a claim holding no FAIL
    comment), then the claim is read again and completed. If the completion
    then does not happen, the caller's hold step holds the FAIL again.

    Kind, version and verdict words come from review_classify (#2680).
    """
    from .task_store import TaskStoreConflict
    if kind != review_classify.KIND_FORMAL or type(comment) is not dict:
        return False
    for _ in range(4):
        try:
            task = store.get(task_id)
            claim, head = _claim_for(task, executor_task=executor_task,
                                     pr_number=pr_number, version=version, kind=kind)
        except LLMToolError:
            return False
        held = claim.get('comment_result')
        if (review_classify.classify_item_kind(claim) != review_classify.KIND_FORMAL or
                review_classify.classify_item_version(claim) != version or
                claim.get('state') != 'DISPATCHED' or
                # Only a FAIL held for this very event may be replaced.
                (held is not None and
                 (type(held) is not dict or held.get('event_id') != event_id)) or
                'review_result' in claim or
                # Its usage (or usage_unknown) is recorded; this alone does
                # not prove the turn ended (see _claude_transcript_block).
                ('usage' in claim) == ('usage_unknown' in claim) or
                not _claude_completion_candidate(claim)):
            return False
        body = comment.get('body')
        created_at = comment.get('created_at')
        claimed_at = claim.get('claimed_at')
        if (type(body) is not str or type(created_at) is not str or
                _UTC_SECONDS.fullmatch(created_at) is None or
                comment.get('updated_at', created_at) != created_at or
                type(claimed_at) is not str or _UTC_SECONDS.fullmatch(claimed_at) is None or
                created_at <= claimed_at):
            return False
        lines = [line for line in body.splitlines() if line.strip()]
        marker = task_completion._VERDICT_MARKER.fullmatch(lines[0]) if lines else None
        status = _VERDICT_VERSION_HEAD.fullmatch(lines[1]) if len(lines) > 1 else None
        if marker is None or marker.group(1) != 'Claude' or status is None:
            return False
        try:
            posted = _comment_verdict(comment, head=head, version=version, task=task)
        except LLMToolError:
            return False
        if (posted is None or posted[1] < 1 or
                verdict_event_id(task_id, task.get('run_id'), head, version,
                                 posted[2], posted[1]) != event_id):
            return False
        word = review_classify.classify_verdict_word(
            status.group(1), review_classify.PLACE_STATUS_LINE_VERSION_HEAD)
        outcome = review_classify.classify_verdict_word(
            posted[2], review_classify.PLACE_EVENT_OUTCOME)
        if (word not in (review_classify.WORD_PASS, review_classify.WORD_FIX,
                         review_classify.WORD_FAIL) or
                outcome == review_classify.UNKNOWN or
                review_classify.eligible_to_pass(word) !=
                review_classify.eligible_to_pass(outcome)):
            return False
        block = _claude_transcript_block(claim, task, head=head, version=version,
                                         config_dir=config_dir)
        if block is None or task_completion._canonical_verdict_body(body) != block:
            return False
        if not _reviewer_session_bound(claim, common_dir):
            return False
        from .task_submission_cli import _screen_text
        try:
            text = _screen_text(block, 65536)
        except LLMToolError:
            return False
        if text != block:
            return False
        binding = task.get('task_binding')
        completed = dict(claim, state='COMPLETED', review_result={
            'task_id': task_id, 'run_id': task.get('run_id'),
            'contract_digest': binding.get('contract_digest') if type(binding) is dict else None,
            'head': head, 'verdict': word, 'review_text': text,
            'comment_id': posted[1],
            'source': {'kind': CLAUDE_TRANSCRIPT_SOURCE,
                       'output_sha256': review_text_digest(block)},
        })
        try:
            check, check_id = _completed_claim_result(task, completed, version=version,
                                                      store=store)
        except LLMToolError:
            return False
        if check_id != event_id or check[1:] != posted[1:]:
            return False
        if held is not None:
            # PR 3941 v94 F1: the held FAIL names this event; it must also name
            # this comment. Drop it with the #2970 step (which can only set or
            # drop comment_result), then read the claim again and complete it.
            if held.get('comment_id') != posted[1]:
                return False
            change = {'executor_task': executor_task, 'pr': pr_number,
                      'version': version, 'head_sha': head, 'result': None}
            try:
                store.compare_and_update(
                    task_id, expected={'record_sha256': task.get('record_sha256')},
                    review_comment_result=change)
            except TaskStoreConflict:
                pass
            except LLMToolError:
                return False
            continue
        stored = task.get('review_dispatch_claim')
        claims = [stored] if isinstance(stored, dict) else stored
        updated = [completed if item is claim else item for item in claims]
        try:
            store.compare_and_update(task_id, expected={'review_dispatch_claim': stored},
                                     review_dispatch_claim=updated)
        except TaskStoreConflict:
            continue
        except LLMToolError:
            return False
        return True
    return False


def record_review_result(*, store, task_id, executor_task, pr_number, version=1,
                         reviewer_session_done=False, github_get=None, inline_io=None,
                         common_dir=None, kind=None, config_dir=None):
    """Classify the latest claim-bound verdict and persist one idempotent event.

    #2962: once the event is recorded for a DISPATCHED (or just settled) claim,
    the claim's claude-reviewer background session is stopped. The returned
    ``reviewer_session_stop`` metadata never changes the verdict or the result.

    #1909 item 2: an UNKNOWN claim that would settle needs its Reviewer D6
    to bind the claim's native session (registry under ``common_dir``).

    #3899: once the event is recorded for a claim that was DISPATCHED when
    this call began, a formal Claude Reviewer claim ends COMPLETED with that
    verdict (``_complete_claude_claim``). A later call reads the COMPLETED
    claim's stored result and records the same event again, so nothing
    changes. A claim that cannot be bound stays as it is.

    #2199 PR 1 (security v91 F1, CWE-841): only ``kind='formal'`` is accepted.
    PR 1 adds no security writer, so any other kind is refused
    ``REVIEW_KIND_UNSUPPORTED`` before the store or GitHub is read and before
    any event is written.
    """
    if kind is None:
        space = review_classify.classify_version_space(
            {'review_kind': review_classify.KIND_FORMAL, 'version': version})
        kind = (space if space != review_classify.UNKNOWN
                else review_classify.KIND_FORMAL)
    if (type(kind) is not str or
            kind not in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY)):
        _refuse('REVIEW_KIND_UNSUPPORTED')
    if (type(version) is not int or not 1 <= version <= 9999 or
            type(pr_number) is not int or not 1 <= pr_number <= 9999999 or
            type(reviewer_session_done) is not bool or
            (config_dir is not None and type(config_dir) is not str)):
        _refuse('REVIEW_RESULT_ARGUMENT_INVALID')
    task = store.get(task_id)
    if type(task) is not dict or task.get('task_id') != task_id:
        _refuse('REVIEW_RESULT_TASK_INVALID')
    try:
        claim, head = _claim_for(task, executor_task=executor_task,
                                 pr_number=pr_number, version=version, kind=kind)
    except LLMToolError as error:
        # #2087: a stored ruling claim at this executor, PR and version is still
        # refused as an invalid claim rather than reported missing. #2680: the
        # ruling kind and the version come from review_classify, so a claim it
        # answers unknown for is not read as a purpose claim and stays missing.
        if getattr(error, 'review_dispatch_code', None) != 'REVIEW_RESULT_CLAIM_MISSING':
            raise
        stored = task.get('review_dispatch_claim')
        claims = [stored] if isinstance(stored, dict) else stored
        ruling_claims = [
            item for item in claims
            if review_classify.classify_item_kind(item) == review_classify.KIND_RULING and
            review_classify.classify_item_version(item) == version and
            item.get('executor_task') == executor_task and
            item.get('pr') == pr_number
        ] if type(claims) is list else []
        if len(ruling_claims) == 1:
            _refuse('REVIEW_RESULT_CLAIM_INVALID')
        raise
    if review_classify.classify_item_kind(claim) != kind:
        _refuse('REVIEW_RESULT_CLAIM_INVALID')
    if (task.get('schema_version') != 2 or
            type(task.get('run_id')) is not str or _HEX32.fullmatch(task['run_id']) is None or
            type(task.get('pm_session_id')) is not str or
            type(task.get('task_binding')) is not dict or
            type(task['task_binding'].get('contract_digest')) is not str):
        _refuse('REVIEW_RESULT_TASK_INVALID')

    latest = None
    latest_body = None
    latest_comment = None
    event_id = None
    comments = ()
    if claim.get('state') == 'COMPLETED':
        latest, event_id = _completed_claim_result(task, claim, version=version, store=store)
        latest_body = claim['review_result']['review_text']
    elif kind == review_classify.KIND_FORMAL:
        get = task_completion._github_get if github_get is None else github_get
        comments = get(f'issues/{pr_number}/comments?per_page=100')
        if type(comments) is not list or len(comments) >= 100:
            _refuse('REVIEW_RESULT_COMMENTS_INVALID')
        for comment in comments:
            if type(comment) is not dict:
                _refuse('REVIEW_RESULT_COMMENTS_INVALID')
            current = _comment_verdict(comment, head=head, version=version, task=task)
            if current is not None and (latest is None or current[:2] > latest[:2]):
                latest = current
                latest_body = comment.get('body')
                latest_comment = comment

    if latest is None:
        if not reviewer_session_done:
            return {'state': 'NOT_READY', 'event': None}
        outcome, comment_id, findings_count = 'REVIEW_BLOCKED', None, 0
    else:
        _, comment_id, outcome, findings_count = latest

    payload = {'outcome': outcome, 'head': head, 'version': version,
               'comment_id': comment_id, 'findings_count': findings_count}
    if kind == review_classify.KIND_SECURITY:
        payload['kind'] = 'security'
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    if len(payload_bytes) > 512:
        _refuse('REVIEW_RESULT_INVALID')
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    if event_id is None:
        event_id = verdict_event_id(task_id, task['run_id'], head, version,
                                    outcome, comment_id, kind=kind)
    settle = (kind == review_classify.KIND_FORMAL and
              claim.get('state') == 'UNKNOWN' and
              _settle_candidate(task, claim, comments, head=head, version=version))
    if settle and not _reviewer_session_bound(claim, common_dir):
        # #1909 item 2: completion could never verify an unbound Reviewer
        # session, so the claim stays UNKNOWN and no event is recorded.
        _refuse('REVIEW_REVIEWER_SESSION_UNBOUND')
    text_binding = {}
    if kind == review_classify.KIND_FORMAL and claim.get('state') == 'DISPATCHED':
        # #2970: a held FAIL that this classification supersedes is dropped
        # before the screen runs: a screen refusal stops with no later write.
        held = claim.get('comment_result')
        if held is not None and held.get('event_id') != event_id:
            _hold_claude_fail(
                store, task_id, executor_task=executor_task, pr_number=pr_number,
                version=version, kind=kind, comment=None, event_id=event_id)
        # Screen before the event, so a refused text records no result.
        qualified = _claude_fail_result(task, claim, latest_comment, head=head,
                                        version=version, event_id=event_id)
        if qualified is not None:
            # The event keeps the digest of the classified text, so the claim
            # can later hold that text and no other.
            text_binding['review_text_sha256'] = review_text_digest(
                qualified['review_text'])
    session_prefix = ('secreview-' if kind == review_classify.KIND_SECURITY
                      else 'review-')
    result = store.record_completion_event(
        task_id, event_id=event_id, run_id=task['run_id'],
        session_id=session_prefix + event_id, source='REVIEWER', source_sha=head,
        sequence=0, payload_sha256=payload_sha256,
        review_kind=kind, **text_binding)
    if settle:
        _settle_unknown_claim(store, task, claim, comments, head=head, version=version)
    if (kind == review_classify.KIND_FORMAL and claim.get('state') == 'DISPATCHED' and
            latest_comment is not None and _claude_completion_candidate(claim)):
        # #3899: a Claude Reviewer claim ends COMPLETED with the verdict just
        # recorded. Its usage is attached first, while it is still DISPATCHED,
        # because the completing step changes nothing but the state and the
        # result. A usage error here is left to the unchanged call below.
        try:
            _record_claude_claim_usage(
                store, task_id, executor_task=executor_task, pr_number=pr_number,
                version=version, kind=kind, config_dir=config_dir,
                reviewer_session_done=reviewer_session_done)
        except Exception:
            pass
        else:
            _complete_claude_claim(
                store, task_id, executor_task=executor_task, pr_number=pr_number,
                version=version, kind=kind, comment=latest_comment, event_id=event_id,
                common_dir=common_dir, config_dir=config_dir)
    # Before the usage write, so a usage error never leaves a superseded FAIL.
    # #3899: both steps below leave a claim that just completed unchanged.
    if kind == review_classify.KIND_FORMAL:
        if claim.get('state') == 'DISPATCHED':
            _hold_claude_fail(
                store, task_id, executor_task=executor_task, pr_number=pr_number,
                version=version, kind=kind, comment=latest_comment, event_id=event_id)
        _record_claude_claim_usage(
            store, task_id, executor_task=executor_task, pr_number=pr_number,
            version=version, kind=kind, config_dir=config_dir,
            reviewer_session_done=reviewer_session_done)
    output = {'state': outcome, 'event_id': event_id,
              'created': result['created'], 'comment_id': comment_id,
              'head': head, 'version': version}
    if kind == review_classify.KIND_FORMAL and latest is not None:
        # #3830 T2: a same-family verdict that counted says so in its own
        # field, only when it applies; the event and its id are unchanged.
        same_family = same_family_review({'body': latest_body}, task=task)
        if same_family is not None:
            output['same_family_review'] = same_family
    if (kind == review_classify.KIND_FORMAL and
            result['created'] is True and latest is not None):
        counts = _inline_copies(pr_number, head, latest_body,
                                inline_io=inline_io, github_get=github_get)
        if counts is not None:
            output['inline_copies'] = counts
    # #2962: last, after every recording step. A pending claim stops nothing;
    # a rerun tries the stop again.
    if claim.get('state') == 'DISPATCHED' or settle:
        stopped = review_session_stop.stop_reviewer_session(
            claim, config_dir=config_dir,
            resolve_common_dir=lambda: (_default_common_dir() if common_dir is None
                                        else common_dir))
        if stopped is not None:
            output['reviewer_session_stop'] = stopped
    return output
