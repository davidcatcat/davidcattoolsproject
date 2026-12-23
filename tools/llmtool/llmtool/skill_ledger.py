"""Private local ledger for observed skill-manifest delivery.

The hash chain detects edited, removed, or reordered lines. Same-user tampering
can be detected only up to rewriting the whole chain: removing entries and
rewriting the separate .head anchor is undetected, and deleting both files
reads as an empty ledger. A pending append intent plus one removed committed
line reads as not appended and goes undetected. check(), record(), and revoke()
may truncate the ledger while recovering an interrupted append; check() may
also write .head. record() can raise after its line persists,
so callers must treat that result as outcome unknown. The ledger is limited to
16 MiB and uses an untimed exclusive flock.

Role-card delivery (#1502 WP-F design 3.7): pin_dispatch() appends one
immutable DISPATCH_PIN row per Task/run/route holding the authenticated main
commit, read by the controller itself (task_completion.read_authenticated_main_sha)
before the run's cards are built. record_card_delivery() and, for the gate
below, confirm_card_delivery() are the only writers of CONTROLLER_DELIVERED.
record_card_delivery() takes no base commit or digests from its caller, reads
the pin for the entry's Task/run/route, derives the cards, their sha256 and the
prefix digest from that pinned commit and refuses unless they equal the pin and
the caller's sent-prefix digest; record() refuses
that level. check() verifies a card receipt only while its pin is in the chain.
A pin is never evidence. Rows written before this rule (no route) are not
re-validated. record_not_delivered()
appends a NOT_DELIVERED event with a fixed reason code; it is never verified
evidence, check() ignores it and task_summary() reads it as UNVERIFIED.

Delivery evidence gate (#1502 WP-F gate design 2.2-2.3, PR 1; not wired to
any caller yet): prepare_card_delivery() runs the record_card_delivery()
checks and appends a CARD_PREPARED row (level UNVERIFIED, so check() never
verifies it) whose receipt_id is the prepared_id. confirm_card_delivery()
takes every binding field from that prepared row, re-derives the cards from
the pin and appends one CONTROLLER_DELIVERED row carrying the prepared_id; a
repeat confirm refuses and appends nothing. card_receipt_status(),
card_preparation_status() and not_delivered_status() are read-only verifiers
returning SKILL_DELIVERY_* reasons: they append nothing and, like check(),
may only repair a torn append under the lock. Receipts without a prepared_id
(record_card_delivery() rows) never satisfy card_receipt_status().

Source forms (#2793): a pin or a receipt names the source of its cards either
by base_commit (commit form) or by package_version and package_digest (package
form, for an installed llmtool). _source_form() alone decides the form; a row
without exactly one good form is refused. pin_dispatch() and
record_card_delivery() ask card_source which copy runs, on every call: a
source checkout writes commit rows, a verified package writes package rows and
uses no Git, GitHub or trust file. A pin of another package refuses with
CARD_PACKAGE_CHANGED and a pin of the other kind of copy with
CARD_SOURCE_CHANGED. The prepare/confirm flow has no package form.
"""

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import skill_manifest
from .errors import LLMToolError

SCHEMA_VERSION = 1
EVIDENCE_LEVELS = frozenset((
    'CONTROLLER_DELIVERED', 'HOOK_DELIVERED', 'OBSERVED_READ', 'UNVERIFIED'))
_BINDING_FIELDS = ('task_id', 'run_id', 'session_id', 'agent_id', 'role',
                   'provider', 'model', 'repo', 'head', 'manifest_sha256')
_GENESIS = '0' * 64
_MAX_BYTES = 16 * 1024 * 1024

CONTROLLER_DELIVERED = 'CONTROLLER_DELIVERED'
NOT_DELIVERED = 'NOT_DELIVERED'
DISPATCH_PIN = 'DISPATCH_PIN'
CARD_PREPARED = 'CARD_PREPARED'
# Verifier statuses and SKILL_DELIVERY_* reasons (#1502 WP-F gate design 2.3).
# PREPARED and NOT_DELIVERED are match results, never delivery evidence.
STATUS_VERIFIED = 'VERIFIED'
STATUS_UNVERIFIED = 'UNVERIFIED'
STATUS_PREPARED = 'PREPARED'
DELIVERY_RECEIPT_MISSING = 'SKILL_DELIVERY_RECEIPT_MISSING'
DELIVERY_PREPARATION_MISSING = 'SKILL_DELIVERY_PREPARATION_MISSING'
DELIVERY_WRONG_RUN = 'SKILL_DELIVERY_WRONG_RUN'
DELIVERY_WRONG_SESSION = 'SKILL_DELIVERY_WRONG_SESSION'
DELIVERY_WRONG_ROLE = 'SKILL_DELIVERY_WRONG_ROLE'
DELIVERY_DIGEST_MISMATCH = 'SKILL_DELIVERY_DIGEST_MISMATCH'
DELIVERY_PIN_MISMATCH = 'SKILL_DELIVERY_PIN_MISMATCH'
DELIVERY_REVOKED = 'SKILL_DELIVERY_REVOKED'
DELIVERY_LEDGER_UNREADABLE = 'SKILL_DELIVERY_LEDGER_UNREADABLE'
DELIVERY_ALREADY_CONFIRMED = 'SKILL_DELIVERY_ALREADY_CONFIRMED'
DELIVERY_EXEMPTION_MISSING = 'SKILL_DELIVERY_EXEMPTION_MISSING'
# Fixed reason codes for a route run that did not receive its role cards.
NOT_DELIVERED_REASONS = frozenset((
    'ROUTE_NOT_SUPPORTED',  # the route has no rule-delivery field yet (gw-agent)
    'ROUTE_UNKNOWN',        # no role-card table entry for the route
    'CARD_READ_FAILED',     # a card could not be read from the base commit
    'PREFIX_TOO_LARGE',     # the Developer prefix exceeds its size budget
))
_MAX_CARDS = 16
_MAX_CARD_PATH = 512
_ROUTE_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
_COMMIT_RE = re.compile(r'[0-9a-fA-F]{40}')
_SHA256_RE = re.compile(r'[0-9a-f]{64}')
_PACKAGE_VERSION_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,127}')
_PACKAGE_KEYS = ('package_version', 'package_digest')
_COMMIT_FORM = 'commit'
_PACKAGE_FORM = 'package'
# The pin names the other kind of copy, or another package, than the one that
# runs; and the prepare/confirm producer met a package pin.
CARD_SOURCE_CHANGED = 'CARD_SOURCE_CHANGED'
CARD_PACKAGE_CHANGED = 'CARD_PACKAGE_CHANGED'
CARD_PIN_UNSUPPORTED = 'CARD_PIN_UNSUPPORTED'
# record_card_delivery() derives these itself; a caller may never supply them.
_CALLER_DIGEST_KEYS = ('cards', 'cards_sha256', 'prefix_size')
# The card source comes only from the run's dispatch pin.
_CALLER_PIN_KEYS = ('base_commit', 'pin_id') + _PACKAGE_KEYS
_CARD_ENTRY_KEYS = frozenset(_BINDING_FIELDS + ('route', 'evidence_level'))


class SkillLedgerError(LLMToolError):
    """Failure with a stable, non-sensitive ledger code."""

    def __init__(self, code):
        super().__init__('skill evidence ledger operation failed')
        self.skill_ledger_code = code


def _fail(code):
    raise SkillLedgerError(code)


def _path():
    return Path.home() / '.local' / 'state' / 'llmtool' / 'skill-ledger.jsonl'


def _stamp(value):
    if isinstance(value, datetime):
        dt = value
    elif type(value) is str:
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        return None
    try:
        return dt.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _now_text():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _entry_hash(entry):
    value = {k: v for k, v in entry.items() if k != 'entry_sha256'}
    return hashlib.sha256(_canonical(value)).hexdigest()


def _ensure_parent(path):
    if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW'):
        _fail('LEDGER_UNREADABLE')
    parent = path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = parent.lstat()
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or
                info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
            _fail('LEDGER_UNREADABLE')
    except SkillLedgerError:
        raise
    except OSError:
        _fail('LEDGER_UNREADABLE')


def _locked(path):
    _ensure_parent(path)
    lock_path = str(path) + '.lock'
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            os.close(fd)
            _fail('LEDGER_UNREADABLE')
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Remove only stale temporary anchors, while holding the ledger lock.
        for temp in path.parent.glob(path.name + '.head.*.tmp'):
            try:
                temp.unlink()
            except OSError:
                # Stale cleanup is opportunistic: a directory, permission
                # change, or racing removal must not leak the acquired lock.
                pass
        return fd
    except SkillLedgerError:
        raise
    except OSError:
        _fail('LEDGER_UNREADABLE')


def _read(path, *, recover_torn=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError:
        _fail('LEDGER_UNREADABLE')
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                info.st_size > _MAX_BYTES):
            _fail('LEDGER_UNREADABLE')
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            _fail('LEDGER_UNREADABLE')
        if raw and not raw.endswith(b'\n'):
            if not recover_torn:
                _fail('LEDGER_UNREADABLE')
            complete_bytes = raw.rfind(b'\n') + 1
            complete = raw[:complete_bytes]
            try:
                records = [json.loads(line.decode('utf-8'))
                           for line in complete.splitlines()]
                anchor = _read_anchor(path)
                intent = anchor.get('intent') if type(anchor) is dict else None
                actual_hash = records[-1]['entry_sha256'] if records else _GENESIS
                if (not _chain(records) or type(intent) is not dict or
                        anchor.get('count') != len(records) or
                        anchor.get('last_sha256') != actual_hash or
                        set(intent) != {'count', 'last_sha256'} or
                        type(intent.get('count')) is not int or
                        type(intent.get('last_sha256')) is not str):
                    _fail('LEDGER_UNREADABLE')
                repair_fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    repair_info = os.fstat(repair_fd)
                    if (not stat.S_ISREG(repair_info.st_mode) or
                            repair_info.st_dev != info.st_dev or
                            repair_info.st_ino != info.st_ino or
                            repair_info.st_uid != os.getuid() or
                            stat.S_IMODE(repair_info.st_mode) != 0o600 or
                            repair_info.st_nlink != 1):
                        _fail('LEDGER_UNREADABLE')
                    os.ftruncate(repair_fd, complete_bytes)
                    os.fsync(repair_fd)
                finally:
                    os.close(repair_fd)
            except SkillLedgerError:
                raise
            except Exception:
                _fail('LEDGER_UNREADABLE')
            raw = complete
        if not raw:
            return []
        records = [json.loads(line.decode('utf-8')) for line in raw.splitlines()]
        return records
    except SkillLedgerError:
        raise
    except Exception:
        _fail('LEDGER_UNREADABLE')
    finally:
        if fd is not None:
            os.close(fd)


def _chain(records):
    try:
        previous = _GENESIS
        for entry in records:
            if (type(entry) is not dict or entry.get('schema_version') != SCHEMA_VERSION or
                    entry.get('prev_sha256') != previous or
                    type(entry.get('entry_sha256')) is not str or
                    entry['entry_sha256'] != _entry_hash(entry)):
                return False
            previous = entry['entry_sha256']
        return True
    except (TypeError, ValueError, UnicodeError, OverflowError):
        return False


def _anchor_path(path):
    return Path(str(path) + '.head')


def _anchor_value(records, intent=None):
    value = {'count': len(records),
             'last_sha256': records[-1]['entry_sha256'] if records else _GENESIS}
    if intent is not None:
        value['intent'] = intent
    return value


def _read_anchor(path):
    anchor = _anchor_path(path)
    try:
        fd = os.open(anchor, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None if not os.path.lexists(path) else False
        except OSError:
            return False
        return False
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
                info.st_size > 4096):
            return False
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            value = json.loads(stream.read(4097).decode('utf-8'))
        if type(value) is not dict:
            return False
        if set(value) not in ({'count', 'last_sha256'}, {'count', 'last_sha256', 'intent'}):
            return False
        if type(value.get('count')) is not int or type(value.get('last_sha256')) is not str:
            return False
        return value
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _anchor_matches(path, records):
    value = _read_anchor(path)
    return value is None and not records or value == _anchor_value(records)


def _recover_anchor(path, records):
    """Complete or clear a pending anchor intent after a ledger interruption."""
    value = _read_anchor(path)
    if value is None:
        return not records
    if value is False:
        return False
    intent = value.get('intent')
    if intent is None:
        return _anchor_matches(path, records)
    if (type(intent) is not dict or set(intent) != {'count', 'last_sha256'} or
            type(intent.get('count')) is not int or
            type(intent.get('last_sha256')) is not str):
        return False
    base_count = value['count']
    base_hash = value['last_sha256']
    actual_hash = records[-1]['entry_sha256'] if records else _GENESIS
    if base_count == len(records) and base_hash == actual_hash:
        # Intent was durable but its append was not.
        _write_anchor(path, records)
        return True
    # A complete, valid line matching the pending intent was committed.
    if (base_count + 1 == len(records) and
            intent['count'] == len(records) and
            base_hash == (records[-2]['entry_sha256'] if len(records) > 1 else _GENESIS) and
            intent['last_sha256'] == actual_hash):
        _write_anchor(path, records)
        return True
    return False


def _write_anchor(path, records, intent=None):
    anchor = _anchor_path(path)
    temp = Path(str(anchor) + '.' + secrets.token_hex(8) + '.tmp')
    payload = _canonical(_anchor_value(records, intent))
    fd = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        view = memoryview(payload)
        while view:
            count = os.write(fd, view)
            view = view[count:]
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(temp, anchor)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        _fail('LEDGER_UNREADABLE')
    finally:
        if fd is not None:
            os.close(fd)
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def verify_chain():
    """Return (valid, code).

    Same-user tampering is detectable only up to rewriting the whole chain:
    removing entries and rewriting .head is undetected, and deleting both
    files reads empty. A torn final line is refused as LEDGER_UNREADABLE and
    is never repaired by verification.
    """
    path = _path()
    try:
        lock_fd = _locked(path)
    except SkillLedgerError:
        return False, 'LEDGER_UNREADABLE'
    try:
        try:
            records = _read(path)
        except SkillLedgerError:
            return False, 'LEDGER_UNREADABLE'
        if not _chain(records):
            return False, 'CHAIN_BROKEN'
        try:
            recovered = _recover_anchor(path, records)
        except SkillLedgerError:
            return False, 'LEDGER_UNREADABLE'
        return (True, None) if recovered else (False, 'CHAIN_BROKEN')
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _append(path, records, entry):
    entry['prev_sha256'] = records[-1]['entry_sha256'] if records else _GENESIS
    entry['entry_sha256'] = _entry_hash(entry)
    payload = _canonical(entry) + b'\n'
    intent = {'count': len(records) + 1, 'last_sha256': entry['entry_sha256']}
    _write_anchor(path, records, intent)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            _fail('LEDGER_UNREADABLE')
        view = memoryview(payload)
        while view:
            count = os.write(fd, view)
            view = view[count:]
        os.fsync(fd)
    finally:
        os.close(fd)
    records = [*records, entry]
    _write_anchor(path, records)
    return entry['receipt_id']


def _append_locked(path, records, entry):
    try:
        return _append(path, records, entry)
    except SkillLedgerError:
        raise
    except (OSError, TypeError, ValueError, UnicodeError, OverflowError):
        _fail('LEDGER_UNREADABLE')


def _binding_value(entry, ttl_seconds):
    """Validate a receipt entry and return its binding fields and level."""
    if type(entry) is not dict or type(ttl_seconds) is not int or ttl_seconds <= 0:
        _fail('INVALID_ENTRY')
    evidence_level = entry.get('evidence_level')
    if type(evidence_level) is not str or evidence_level not in EVIDENCE_LEVELS:
        _fail('INVALID_EVIDENCE_LEVEL')
    if any(type(entry.get(key)) is not str or not entry[key] for key in _BINDING_FIELDS):
        _fail('INVALID_ENTRY')
    value = {key: entry[key] for key in _BINDING_FIELDS}
    value['evidence_level'] = evidence_level
    return value


def _stamped(value, ttl_seconds):
    """Add receipt metadata and prove the value encodes canonically."""
    try:
        created = datetime.now(timezone.utc)
        value.update({
            'schema_version': SCHEMA_VERSION,
            'receipt_id': secrets.token_hex(16),
            'status': 'ACTIVE',
            'created_at': created.isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'expires_at': (created + timedelta(seconds=ttl_seconds)).isoformat(
                timespec='seconds').replace('+00:00', 'Z'),
        })
        # Reject strings that cannot be encoded as canonical UTF-8 before any
        # filesystem access, rather than misclassifying them as ledger damage.
        _canonical(value)
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail('INVALID_ENTRY')
    return value


def _valid_route(route):
    return type(route) is str and _ROUTE_RE.fullmatch(route) is not None


def _card_digests(cards):
    """Return a copy of [{path, sha256}] card digests, or fail INVALID_ENTRY."""
    if type(cards) is not list or not 1 <= len(cards) <= _MAX_CARDS:
        _fail('INVALID_ENTRY')
    result = []
    seen = set()
    for card in cards:
        if type(card) is not dict or set(card) != {'path', 'sha256'}:
            _fail('INVALID_ENTRY')
        path = card['path']
        digest = card['sha256']
        if (type(path) is not str or not path or len(path) > _MAX_CARD_PATH or
                path in seen or type(digest) is not str or
                _SHA256_RE.fullmatch(digest) is None):
            _fail('INVALID_ENTRY')
        seen.add(path)
        result.append({'path': path, 'sha256': digest})
    return result


def record(entry, *, ttl_seconds=86400):
    """Append an observed delivery record; evidence level must be explicit.

    CONTROLLER_DELIVERED is refused here (CONTROLLER_DELIVERED_REFUSED): that
    level is written only by record_card_delivery() and
    confirm_card_delivery(), which derive the card digests themselves.
    """
    if type(entry) is dict and entry.get('evidence_level') == CONTROLLER_DELIVERED:
        _fail('CONTROLLER_DELIVERED_REFUSED')
    value = _stamped(_binding_value(entry, ttl_seconds), ttl_seconds)
    return _append_new(value)


def _source_form(row):
    """Return the whole source form of a pin or receipt row, or None.

    (_COMMIT_FORM, base_commit) or (_PACKAGE_FORM, version, digest). A field
    that is present counts as present whatever its value, so a row with both
    forms, half a form, no form or a bad value has none.
    """
    has_package = any(key in row for key in _PACKAGE_KEYS)
    if 'base_commit' in row:
        commit = row['base_commit']
        if (has_package or type(commit) is not str or
                _COMMIT_RE.fullmatch(commit) is None or commit != commit.lower()):
            return None
        return _COMMIT_FORM, commit
    version, digest = (row.get(key) for key in _PACKAGE_KEYS)
    if not is_package_identity(version, digest):
        return None
    return _PACKAGE_FORM, version, digest


def is_package_identity(version, digest):
    """True if version and digest are well formed for a package row."""
    return (type(version) is str and _PACKAGE_VERSION_RE.fullmatch(version) is not None and
            type(digest) is str and _SHA256_RE.fullmatch(digest) is not None)


def _running_package():
    """Return the verified package that runs, or None for a source checkout.

    A package in doubt fails with its fixed code.
    """
    # Imported here so the skill hook does not load the package modules.
    from . import card_source
    try:
        return card_source.running_source()
    except LLMToolError as exc:
        _fail(getattr(exc, 'completion_code', card_source.CARD_PACKAGE_UNVERIFIED))


def _require_pin_source(pin, package):
    """Fail unless the pin names the copy that runs (package, or None)."""
    form = _source_form(pin)
    if (form[0] == _PACKAGE_FORM) != (package is not None):
        _fail(CARD_SOURCE_CHANGED)
    if package is not None and form != (_PACKAGE_FORM, package.version, package.digest):
        _fail(CARD_PACKAGE_CHANGED)


def _refuse_package_pin(pin, code):
    """Fail with code if the pin (or None) has the package form."""
    if pin is not None and _source_form(pin)[0] == _PACKAGE_FORM:
        _fail(code)


def _same_pin(current, pin):
    """True if current (or None) is the pin with the same id and whole form."""
    return (current is not None and current['receipt_id'] == pin['receipt_id'] and
            _source_form(current) == _source_form(pin))


def _find_pin(records, task_id, run_id, route):
    """Return the first DISPATCH_PIN row for one Task/run/route, or None.

    Pins are immutable: a later row for the same key never replaces the first.
    A returned pin always has a source form; one without is PIN_INVALID.
    """
    for item in records:
        if (type(item) is dict and item.get('entry_type') == DISPATCH_PIN and
                item.get('task_id') == task_id and item.get('run_id') == run_id and
                item.get('route') == route):
            if _source_form(item) is None or type(item.get('receipt_id')) is not str:
                _fail('PIN_INVALID')
            return item
    return None


def _pin_key(task_id, run_id, route):
    if (any(type(value) is not str or not value for value in (task_id, run_id)) or
            not _valid_route(route) or route not in skill_manifest.role_card_routes()):
        _fail('INVALID_ENTRY')
    try:
        _canonical({'task_id': task_id, 'run_id': run_id})
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail('INVALID_ENTRY')


def pin_dispatch(task_id, run_id, route):
    """Pin the card source for one Task/run/route; return it.

    In a source checkout that is the authenticated main commit, returned as
    text; in an installed copy it is the verified package, returned as a
    card_source.CardPackage (see _pin_package()).
    Called by the controller before the run's role cards are built. The commit
    is read here from GitHub through task_completion.read_authenticated_main_sha;
    no caller can supply it. The first pin for a Task/run/route is immutable:
    a later call returns it without reading main again, so a run pinned to A
    stays pinned to A after main advances. A failed main read is refused as
    MAIN_REF_PIN_INVALID and appends nothing. A run already pinned to an
    installed package is refused as CARD_SOURCE_CHANGED before main is read.
    """
    _pin_key(task_id, run_id, route)
    package = _running_package()
    if package is not None:
        return _pin_package(task_id, run_id, route, package)
    existing = _locked_records(lambda _path, records: _find_pin(records, task_id, run_id, route))
    if existing is not None:
        _require_pin_source(existing, None)
        return existing['base_commit']
    # Imported here so the skill hook does not load the completion module.
    from . import own_repository_cards
    try:
        main_sha = own_repository_cards.read_card_main_sha()
    except Exception:
        _fail('MAIN_REF_PIN_INVALID')
    if type(main_sha) is not str or _COMMIT_RE.fullmatch(main_sha) is None:
        _fail('MAIN_REF_PIN_INVALID')
    value = _pin_row(task_id, run_id, route, {'base_commit': main_sha.lower()})

    def append(path, records):
        # A concurrent dispatch of the same run may have pinned first.
        current = _find_pin(records, task_id, run_id, route)
        if current is not None:
            _require_pin_source(current, None)
            return current['base_commit']
        _append_locked(path, records, value)
        return value['base_commit']
    return _locked_records(append)


def _pin_row(task_id, run_id, route, source):
    return {
        'schema_version': SCHEMA_VERSION, 'entry_type': DISPATCH_PIN,
        'receipt_id': secrets.token_hex(16), 'status': 'PINNED',
        'created_at': _now_text(), 'task_id': task_id, 'run_id': run_id,
        'route': route, **source,
    }


def _package_source(package):
    """Return the source fields of a row for the verified package."""
    return {'package_version': package.version, 'package_digest': package.digest}


def _pin_package(task_id, run_id, route, package):
    """Pin the verified package that runs, or return it if the run has that pin.

    The first pin is immutable, and the cards of a replaced package are gone:
    a pin of another package is CARD_PACKAGE_CHANGED, a commit pin is
    CARD_SOURCE_CHANGED, and neither appends anything.
    """
    value = _pin_row(task_id, run_id, route, _package_source(package))

    def append(path, records):
        current = _find_pin(records, task_id, run_id, route)
        if current is None:
            _append_locked(path, records, value)
        else:
            _require_pin_source(current, package)
        return package
    return _locked_records(append)


def record_card_delivery(entry, *, repo_root, ttl_seconds=86400):
    """Append a CONTROLLER_DELIVERED receipt bound to the run's pinned cards.

    ``entry`` holds every binding field plus ``route``. The card source is
    never taken from the caller: it is the DISPATCH_PIN that pin_dispatch()
    wrote for this ``task_id``/``run_id``/``route`` (DISPATCH_PIN_MISSING if
    none, so another run's pin cannot be replayed). The pin must name the copy
    that runs now, checked before a card is read: CARD_SOURCE_CHANGED for the
    other kind of copy, CARD_PACKAGE_CHANGED for another package, and the fixed
    code of a package in doubt. In an installed copy the cards are built by
    card_source.build_package_cards() from that package and ``repo_root`` is
    not used. In a source checkout the cards, their sha256
    and the cards digest are derived here by skill_manifest.build_role_cards()
    from Git objects in ``repo_root`` at the pinned commit, which must still be
    on origin/main; the Git reader is not injectable. The derived commit must
    equal the pin (PIN_MISMATCH), and the pin is re-read under the append lock.
    The stored ``manifest_sha256`` is sha256 of role_card_prefix() of those
    derived cards; the caller's ``manifest_sha256`` (the digest of the prefix
    it sent) must equal it (MANIFEST_DIGEST_MISMATCH, nothing appended) and is
    never stored. Caller-supplied ``cards``, ``cards_sha256`` or ``prefix_size`` are refused
    (CALLER_DIGESTS_REFUSED), as are ``base_commit``, ``pin_id``,
    ``package_version`` and ``package_digest`` (CALLER_BASE_REFUSED); any other
    unknown field is INVALID_ENTRY. A card build failure is refused with its SKILL_MANIFEST_* code. ``role`` must be
    the Developer role the cards are for (ROLE_MISMATCH). ``evidence_level``
    may be omitted; any value other than CONTROLLER_DELIVERED is refused.
    ``repo_root`` is trusted caller input: a same-user caller can still point
    it at a repository it controls.
    """
    if type(entry) is not dict:
        _fail('INVALID_ENTRY')
    if any(key in entry for key in _CALLER_DIGEST_KEYS):
        _fail('CALLER_DIGESTS_REFUSED')
    if any(key in entry for key in _CALLER_PIN_KEYS):
        _fail('CALLER_BASE_REFUSED')
    if any(key not in _CARD_ENTRY_KEYS for key in entry):
        _fail('INVALID_ENTRY')
    level = entry.get('evidence_level', CONTROLLER_DELIVERED)
    if level != CONTROLLER_DELIVERED:
        _fail('INVALID_EVIDENCE_LEVEL')
    value = _binding_value({**entry, 'evidence_level': level}, ttl_seconds)
    route = entry.get('route')
    if not _valid_route(route) or not isinstance(repo_root, (str, os.PathLike)):
        _fail('INVALID_ENTRY')
    if value['role'].lower() != 'developer':
        _fail('ROLE_MISMATCH')
    # Validate that the stamped value encodes before any Git or ledger access.
    value = _stamped(value, ttl_seconds)
    task_id, run_id = value['task_id'], value['run_id']
    package = _running_package()
    pin = _locked_records(lambda _path, records: _find_pin(records, task_id, run_id, route))
    if pin is None:
        _fail('DISPATCH_PIN_MISSING')
    _require_pin_source(pin, package)
    if package is None:
        source = {'base_commit': pin['base_commit']}
        built = _build_commit_cards(source['base_commit'], route, repo_root)
    else:
        source = _package_source(package)
        built = _build_package_cards(package, route)
    # The stored digest is always derived here from the pinned cards; the
    # caller's digest of what it sent must equal it and is never stored.
    try:
        prefix = skill_manifest.role_card_prefix(built)
    except skill_manifest.SkillManifestError as exc:
        _fail(exc.code)
    derived = hashlib.sha256(prefix.encode('utf-8')).hexdigest()
    if value['manifest_sha256'] != derived:
        _fail('MANIFEST_DIGEST_MISMATCH')
    value.update(
        manifest_sha256=derived,
        route=route, **source, pin_id=pin['receipt_id'],
        cards=_card_digests([{'path': card['path'], 'sha256': card['sha256']}
                             for card in built['cards']]),
        cards_sha256=built['cards_sha256'], prefix_size=built['prefix_size'])

    def append(path, records):
        current = _find_pin(records, task_id, run_id, route)
        if not _same_pin(current, pin):
            _fail('PIN_MISMATCH')
        return _append_locked(path, records, value)
    return _locked_records(append)


def _build_commit_cards(base_commit, route, repo_root):
    """Build the cards from Git objects at the pinned commit, on origin/main."""
    # Imported here so the skill hook does not load the completion module.
    from . import own_repository_cards
    cards_root = own_repository_cards.resolve_card_root(repo_root)
    try:
        built = skill_manifest.build_role_cards(
            cards_root, base_commit, route, main_ref=skill_manifest.DEFAULT_MAIN_REF)
    except skill_manifest.SkillManifestError as exc:
        _fail(exc.code)
    if type(built) is not dict or built.get('route') != route:
        _fail('INVALID_ENTRY')
    if built.get('commit') != base_commit:
        _fail('PIN_MISMATCH')
    return built


def _build_package_cards(package, route):
    """Build the cards from the pinned package, checked again on disk."""
    from . import card_source
    try:
        built = card_source.build_package_cards(package, route)
    except skill_manifest.SkillManifestError as exc:
        _fail(exc.code)
    except LLMToolError as exc:
        _fail(getattr(exc, 'completion_code', card_source.CARD_PACKAGE_UNVERIFIED))
    if type(built) is not dict or built.get('route') != route:
        _fail('INVALID_ENTRY')
    if any(built.get(key) != value for key, value in _package_source(package).items()):
        _fail('PIN_MISMATCH')
    return built


def record_not_delivered(entry, *, ttl_seconds=86400):
    """Append a NOT_DELIVERED event for one route run with a fixed reason.

    ``entry`` holds ``task_id``, ``run_id``, ``role``, ``route`` and
    ``reason_code`` (one of NOT_DELIVERED_REASONS). The event is stored with
    evidence level UNVERIFIED and never verifies.
    """
    if type(entry) is not dict or type(ttl_seconds) is not int or ttl_seconds <= 0:
        _fail('INVALID_ENTRY')
    if any(type(entry.get(key)) is not str or not entry[key]
           for key in ('task_id', 'run_id', 'role')):
        _fail('INVALID_ENTRY')
    if not _valid_route(entry.get('route')):
        _fail('INVALID_ENTRY')
    reason = entry.get('reason_code')
    if type(reason) is not str or reason not in NOT_DELIVERED_REASONS:
        _fail('INVALID_REASON')
    value = {
        'entry_type': NOT_DELIVERED,
        'task_id': entry['task_id'],
        'run_id': entry['run_id'],
        'role': entry['role'],
        'route': entry['route'],
        'reason_code': reason,
        'evidence_level': 'UNVERIFIED',
    }
    return _append_new(_stamped(value, ttl_seconds))


def _append_new(value):
    return _locked_records(lambda path, records: _append_locked(path, records, value))


def _locked_records(operation):
    """Run operation(path, records) on the verified chain under the ledger lock."""
    path = _path()
    lock_fd = _locked(path)
    try:
        records = _read(path, recover_torn=True)
        if not _chain(records) or not _recover_anchor(path, records):
            _fail('CHAIN_BROKEN')
        return operation(path, records)
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail('INVALID_ENTRY')
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _card_receipt_pinned(records, item):
    """A CONTROLLER_DELIVERED card receipt verifies only with its own pin.

    Rows written before role-card pinning carry no ``route`` and are not
    re-validated.
    """
    if item.get('evidence_level') != CONTROLLER_DELIVERED or 'route' not in item:
        return True
    return _pin_current(records, item)


def _revoked(records, receipt_id):
    return any(item.get('entry_type') == 'REVOCATION' and
               item.get('revokes_receipt_id') == receipt_id for item in records)


def check(task_id, run_id, session_id, agent_id, role, provider, model, repo,
          head, manifest_sha256, now=None):
    """Check exact bindings and expiry; callers must supply trusted time."""
    try:
        path = _path()
        lock_fd = _locked(path)
    except SkillLedgerError:
        return {'status': 'UNVERIFIED', 'reason': 'LEDGER_UNREADABLE'}
    try:
        try:
            records = _read(path, recover_torn=True)
        except SkillLedgerError:
            return {'status': 'UNVERIFIED', 'reason': 'LEDGER_UNREADABLE'}
        if not _chain(records):
            return {'status': 'UNVERIFIED', 'reason': 'CHAIN_BROKEN'}
        try:
            recovered = _recover_anchor(path, records)
        except SkillLedgerError:
            return {'status': 'UNVERIFIED', 'reason': 'LEDGER_UNREADABLE'}
        if not recovered:
            return {'status': 'UNVERIFIED', 'reason': 'CHAIN_BROKEN'}
        # NOT_DELIVERED events and dispatch pins are never receipts, so they
        # never verify and never steer the mismatch reason.
        by_id = [item for item in records if item.get('receipt_id') and
                 item.get('entry_type') not in ('REVOCATION', NOT_DELIVERED, DISPATCH_PIN)]
        supplied = (task_id, run_id, session_id, agent_id, role, provider,
                    model, repo, head, manifest_sha256)
        fields = _BINDING_FIELDS
        valid_supplied = all(type(value) is str and value for value in supplied)
        for item in reversed(by_id):
            if valid_supplied and all(item.get(k) == v for k, v in zip(fields, supplied)):
                if _revoked(records, item['receipt_id']):
                    return {'status': 'UNVERIFIED', 'reason': 'REVOKED'}
                current = _stamp(now) if now is not None else datetime.now(timezone.utc)
                expiry = _stamp(item.get('expires_at'))
                if current is None:
                    return {'status': 'UNVERIFIED', 'reason': 'INVALID_NOW'}
                if expiry is None:
                    return {'status': 'UNVERIFIED', 'reason': 'LEDGER_UNREADABLE'}
                if current >= expiry:
                    return {'status': 'UNVERIFIED', 'reason': 'EXPIRED'}
                if item.get('evidence_level') == 'UNVERIFIED':
                    return {'status': 'UNVERIFIED', 'reason': 'NOT_FOUND'}
                if not _card_receipt_pinned(records, item):
                    return {'status': 'UNVERIFIED', 'reason': 'PIN_MISMATCH'}
                return {'status': 'VERIFIED', 'reason': None,
                        'receipt_id': item['receipt_id'],
                        'evidence_level': item['evidence_level']}
        # Prefer a receipt with matching identity fields before considering its
        # revision bindings. This makes a wrong HEAD classify consistently even
        # when another run happens to match more of the trailing fields.
        if by_id:
            identity_fields = fields[:-2]
            identity_values = supplied[:-2]
            item = max(by_id, key=lambda row: (
                sum(type(value) is str and bool(value) and row.get(key) == value
                    for key, value in zip(identity_fields, identity_values)),
                sum(type(value) is str and bool(value) and row.get(key) == value
                    for key, value in zip(fields, supplied))))
            for reason, key, value in (
                    ('WRONG_TASK', 'task_id', task_id), ('WRONG_RUN', 'run_id', run_id),
                    ('WRONG_AGENT', 'agent_id', agent_id), ('WRONG_ROLE', 'role', role),
                    ('WRONG_PROVIDER', 'provider', provider),
                    ('WRONG_MODEL', 'model', model), ('WRONG_REPO', 'repo', repo),
                    ('WRONG_HEAD', 'head', head),
                    ('MANIFEST_CHANGED', 'manifest_sha256', manifest_sha256)):
                if item.get(key) != value:
                    return {'status': 'UNVERIFIED', 'reason': reason}
        return {'status': 'UNVERIFIED', 'reason': 'NOT_FOUND'}
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def revoke(receipt_id, reason):
    """Append a revocation event for an existing receipt."""
    if type(receipt_id) is not str or not receipt_id or type(reason) is not str or not reason:
        _fail('INVALID_ENTRY')
    try:
        _canonical({'reason': reason})
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail('INVALID_ENTRY')
    path = _path()
    lock_fd = _locked(path)
    try:
        records = _read(path, recover_torn=True)
        if not _chain(records) or not _recover_anchor(path, records):
            _fail('CHAIN_BROKEN')
        # A dispatch pin is controller state, not a receipt; it is never revoked.
        target = next((item for item in records if item.get('receipt_id') == receipt_id
                       and item.get('entry_type') not in ('REVOCATION', DISPATCH_PIN)),
                      None)
        if target is None:
            _fail('NOT_FOUND')
        if _revoked(records, receipt_id):
            _fail('REVOKED')
        event = dict(target)
        event.update(entry_type='REVOCATION', revokes_receipt_id=receipt_id,
                     revocation_reason=reason, status='REVOKED',
                     receipt_id=secrets.token_hex(16), created_at=_now_text())
        return _append_locked(path, records, event)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def task_summary(task_id, roles, now=None):
    """Return a mapping of roles to their newest active evidence level."""
    try:
        summary = {role: 'UNVERIFIED' for role in roles}
    except TypeError:
        return {}
    if type(task_id) is not str or not task_id or not summary:
        return summary
    path = _path()
    try:
        lock_fd = _locked(path)
    except SkillLedgerError:
        return summary
    try:
        try:
            records = _read(path)
        except SkillLedgerError:
            return summary
        if not _chain(records):
            return summary
        current = _stamp(now) if now is not None else datetime.now(timezone.utc)
        if current is None:
            return summary
        revoked_receipts = {
            item['revokes_receipt_id']
            for item in records
            if item.get('entry_type') == 'REVOCATION' and item.get('revokes_receipt_id')
        }
        remaining_roles = set(summary.keys())
        for item in reversed(records):
            if not remaining_roles:
                break
            if type(item) is not dict:
                continue
            if item.get('entry_type') == 'REVOCATION':
                continue
            if item.get('task_id') != task_id:
                continue
            role = item.get('role')
            if role not in remaining_roles:
                continue
            if item.get('status') != 'ACTIVE':
                continue
            receipt_id = item.get('receipt_id')
            if not receipt_id or receipt_id in revoked_receipts:
                continue
            expiry = _stamp(item.get('expires_at'))
            if expiry is None or current >= expiry:
                continue
            level = item.get('evidence_level')
            if (level == CONTROLLER_DELIVERED and 'route' in item and
                    _source_form(item) is None):
                summary[role] = 'UNVERIFIED'  # a card receipt without a source form
            elif level in EVIDENCE_LEVELS:
                summary[role] = level
            else:
                summary[role] = 'UNVERIFIED'
            remaining_roles.remove(role)
        return summary
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


# ---------------------------------------------------------------------------
# Delivery evidence gate: prepare, confirm and read-only verifiers
# (#1502 WP-F gate design 2.2-2.3, PR 1). No caller is wired yet.
# ---------------------------------------------------------------------------

# Fields a CARD_PREPARED row binds besides the derived card digests.
_PREPARED_BINDING_KEYS = _BINDING_FIELDS + ('route', 'base_commit', 'pin_id')
# Fields confirm_card_delivery() re-derives from the pin and compares.
_DERIVED_CARD_KEYS = ('manifest_sha256', 'cards', 'cards_sha256', 'prefix_size')
# Verifier argument -> stored field and refusal reason, in reporting order.
_STATUS_MISMATCH_ORDER = (
    ('run_id', DELIVERY_WRONG_RUN),
    ('role', DELIVERY_WRONG_ROLE),
    ('route', DELIVERY_PIN_MISMATCH),  # the pin is keyed by Task/run/route
    ('session_id', DELIVERY_WRONG_SESSION),
    ('manifest_sha256', DELIVERY_DIGEST_MISMATCH),
    ('base_commit', DELIVERY_PIN_MISMATCH),
)
_LEDGER_FAULT_CODES = frozenset(('LEDGER_UNREADABLE', 'CHAIN_BROKEN'))


def _derive_pinned_cards(pin, route, repo_root):
    """Derive the cards and prefix digest from a pin's commit.

    Same derivation as record_card_delivery(): the Git reader is not
    injectable and the pinned commit must still be on origin/main. An
    installed copy never reads Git, so there a commit pin is refused.
    """
    _require_pin_source(pin, _running_package())
    base_commit = pin['base_commit']
    built = _build_commit_cards(base_commit, route, repo_root)
    try:
        prefix = skill_manifest.role_card_prefix(built)
    except skill_manifest.SkillManifestError as exc:
        _fail(exc.code)
    if type(prefix) is not str:
        _fail('INVALID_ENTRY')
    try:
        cards = _card_digests([{'path': card['path'], 'sha256': card['sha256']}
                               for card in built['cards']])
        cards_sha256 = built['cards_sha256']
        prefix_size = built['prefix_size']
    except (KeyError, TypeError):
        _fail('INVALID_ENTRY')
    return {
        'manifest_sha256': hashlib.sha256(prefix.encode('utf-8')).hexdigest(),
        'route': route, 'base_commit': base_commit, 'pin_id': pin['receipt_id'],
        'cards': cards, 'cards_sha256': cards_sha256, 'prefix_size': prefix_size,
    }


def _is_prepared_row(item):
    """A well-formed CARD_PREPARED row whose prepared_id is its receipt_id."""
    return (item.get('entry_type') == CARD_PREPARED and
            item.get('evidence_level') == 'UNVERIFIED' and
            type(item.get('receipt_id')) is str and bool(item['receipt_id']) and
            item.get('prepared_id') == item['receipt_id'] and
            all(type(item.get(key)) is str and bool(item[key])
                for key in _PREPARED_BINDING_KEYS if key != 'base_commit') and
            _source_form(item) is not None and
            _valid_route(item['route']))


def _is_gate_receipt(item):
    """A CONTROLLER_DELIVERED row written by confirm_card_delivery().

    Rows without a prepared_id (record_card_delivery(), pre-gate rows) and
    REVOCATION events copied from a receipt never qualify.
    """
    return ('entry_type' not in item and
            item.get('evidence_level') == CONTROLLER_DELIVERED and
            type(item.get('prepared_id')) is str and bool(item['prepared_id']) and
            type(item.get('receipt_id')) is str and bool(item['receipt_id']))


def _find_prepared(records, prepared_id, before=None):
    """Return (index, row) of the CARD_PREPARED row for prepared_id, or (None, None)."""
    limit = len(records) if before is None else before
    for index in range(limit):
        item = records[index]
        if item.get('entry_type') == CARD_PREPARED and item.get('receipt_id') == prepared_id:
            return index, item
    return None, None


def _pin_current(records, item):
    """True only if the row's own DISPATCH_PIN is still first in the chain.

    The pin id and the whole source form must be equal.
    """
    try:
        pin = _find_pin(records, item.get('task_id'), item.get('run_id'), item.get('route'))
    except SkillLedgerError:
        return False
    return (pin is not None and pin['receipt_id'] == item.get('pin_id') and
            _source_form(pin) == _source_form(item))


def _refused(reason):
    return {'status': STATUS_UNVERIFIED, 'reason': reason}


def _status_mismatch(item, expected):
    for key, reason in _STATUS_MISMATCH_ORDER:
        if item.get(key) != expected[key]:
            return reason
    return None


def _gate_locked_records(operation):
    """_locked_records() with lock, read and chain faults as SKILL_DELIVERY_*."""
    try:
        return _locked_records(operation)
    except SkillLedgerError as exc:
        if exc.skill_ledger_code in _LEDGER_FAULT_CODES:
            _fail(DELIVERY_LEDGER_UNREADABLE)
        raise


def _read_for_status(evaluate):
    """Run evaluate(records) on the verified chain; never append.

    Like check(), this may repair a torn append or a pending anchor intent
    under the lock. Any lock, read or chain fault, or a malformed row, gives
    SKILL_DELIVERY_LEDGER_UNREADABLE.
    """
    try:
        path = _path()
        lock_fd = _locked(path)
    except SkillLedgerError:
        return _refused(DELIVERY_LEDGER_UNREADABLE)
    try:
        try:
            records = _read(path, recover_torn=True)
            if not _chain(records) or not _recover_anchor(path, records):
                return _refused(DELIVERY_LEDGER_UNREADABLE)
            return evaluate(records)
        except (SkillLedgerError, TypeError, ValueError, KeyError, AttributeError):
            return _refused(DELIVERY_LEDGER_UNREADABLE)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _status_args_valid(values):
    return all(type(value) is str and value for value in values)


def prepare_card_delivery(entry, repo_root, *, ttl_seconds=86400):
    """Append a CARD_PREPARED row for one Developer run; return its prepared_id.

    Runs the record_card_delivery() checks with the same refusal codes
    (CALLER_DIGESTS_REFUSED, CALLER_BASE_REFUSED, INVALID_ENTRY,
    DISPATCH_PIN_MISSING, ROLE_MISMATCH, PIN_MISMATCH,
    MANIFEST_DIGEST_MISMATCH, SKILL_MANIFEST_*), except that a package pin is
    refused as CARD_PIN_UNSUPPORTED. ``entry`` holds every
    binding field plus ``route``; ``session_id`` is the Task's
    developer.session_id. ``evidence_level`` may be omitted; any value other
    than UNVERIFIED is refused. The row stores the binding, the derived
    prefix digest, the cards and the pin, at level UNVERIFIED: it is a
    reservation, never delivery evidence, and check() never verifies it.
    """
    if type(entry) is not dict:
        _fail('INVALID_ENTRY')
    if any(key in entry for key in _CALLER_DIGEST_KEYS):
        _fail('CALLER_DIGESTS_REFUSED')
    if any(key in entry for key in _CALLER_PIN_KEYS):
        _fail('CALLER_BASE_REFUSED')
    if any(key not in _CARD_ENTRY_KEYS for key in entry):
        _fail('INVALID_ENTRY')
    if entry.get('evidence_level', 'UNVERIFIED') != 'UNVERIFIED':
        _fail('INVALID_EVIDENCE_LEVEL')
    value = _binding_value({**entry, 'evidence_level': 'UNVERIFIED'}, ttl_seconds)
    route = entry.get('route')
    if not _valid_route(route) or not isinstance(repo_root, (str, os.PathLike)):
        _fail('INVALID_ENTRY')
    if value['role'].lower() != 'developer':
        _fail('ROLE_MISMATCH')
    value = _stamped(value, ttl_seconds)
    task_id, run_id = value['task_id'], value['run_id']
    pin = _locked_records(lambda _path, records: _find_pin(records, task_id, run_id, route))
    if pin is None:
        _fail('DISPATCH_PIN_MISSING')
    _refuse_package_pin(pin, CARD_PIN_UNSUPPORTED)
    derived = _derive_pinned_cards(pin, route, repo_root)
    if value['manifest_sha256'] != derived['manifest_sha256']:
        _fail('MANIFEST_DIGEST_MISMATCH')
    value.update(derived)
    value.update(entry_type=CARD_PREPARED, prepared_id=value['receipt_id'])

    def append(path, records):
        current = _find_pin(records, task_id, run_id, route)
        if not _same_pin(current, pin):
            _fail('PIN_MISMATCH')
        return _append_locked(path, records, value)
    return _locked_records(append)


def _confirmable(records, prepared_id, task_id, run_id, session_id):
    """Return the prepared row a confirm may use, or raise SKILL_DELIVERY_*."""
    _, prepared = _find_prepared(records, prepared_id)
    if prepared is None or not _is_prepared_row(prepared) or prepared['task_id'] != task_id:
        _fail(DELIVERY_PREPARATION_MISSING)
    if prepared['run_id'] != run_id:
        _fail(DELIVERY_WRONG_RUN)
    if prepared['session_id'] != session_id:
        _fail(DELIVERY_WRONG_SESSION)
    if prepared['role'].lower() != 'developer':
        _fail(DELIVERY_WRONG_ROLE)
    if _revoked(records, prepared_id):
        _fail(DELIVERY_REVOKED)
    # One confirm per prepared_id, whatever happened to an earlier receipt.
    if any(_is_gate_receipt(item) and item['prepared_id'] == prepared_id
           for item in records):
        _fail(DELIVERY_ALREADY_CONFIRMED)
    try:
        pin = _find_pin(records, task_id, run_id, prepared['route'])
    except SkillLedgerError:
        pin = None  # a pin without a source form is a mismatch below
    _refuse_package_pin(pin, CARD_PIN_UNSUPPORTED)
    if not _pin_current(records, prepared):
        _fail(DELIVERY_PIN_MISMATCH)
    return dict(prepared)


def confirm_card_delivery(prepared_id, task_id, run_id, session_id, repo_root, *,
                          ttl_seconds=86400):
    """Append the CONTROLLER_DELIVERED receipt for one prepared row.

    Called once, at the route's delivery boundary. The caller supplies only
    the prepared_id and the Task, run and session it expects; every other
    binding field (agent, role, provider, model, repo, head, route, pin) comes
    from the CARD_PREPARED row. The cards are re-derived from the pin and
    must equal the prepared row (SKILL_DELIVERY_DIGEST_MISMATCH,
    SKILL_DELIVERY_PIN_MISMATCH). Refusals: SKILL_DELIVERY_PREPARATION_MISSING
    (no prepared row for this Task), _WRONG_RUN, _WRONG_SESSION, _WRONG_ROLE,
    _REVOKED, _ALREADY_CONFIRMED (a repeat confirm; nothing is appended),
    _LEDGER_UNREADABLE (lock, read or broken chain), plus INVALID_ENTRY,
    CARD_PIN_UNSUPPORTED (the run's pin names an installed package) and
    SKILL_MANIFEST_* codes. An append can raise after its line persists;
    callers must treat any raise as refused and never replay.
    """
    if (not _status_args_valid((prepared_id, task_id, run_id, session_id)) or
            not isinstance(repo_root, (str, os.PathLike)) or
            type(ttl_seconds) is not int or ttl_seconds <= 0):
        _fail('INVALID_ENTRY')
    try:
        _canonical({'prepared_id': prepared_id, 'task_id': task_id,
                    'run_id': run_id, 'session_id': session_id})
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail('INVALID_ENTRY')
    prepared = _gate_locked_records(lambda _path, records: _confirmable(
        records, prepared_id, task_id, run_id, session_id))
    pin = {'receipt_id': prepared['pin_id'], 'base_commit': prepared['base_commit']}
    try:
        derived = _derive_pinned_cards(pin, prepared['route'], repo_root)
    except SkillLedgerError as exc:
        if exc.skill_ledger_code == 'PIN_MISMATCH':
            _fail(DELIVERY_PIN_MISMATCH)
        raise
    if any(derived[key] != prepared.get(key) for key in _DERIVED_CARD_KEYS):
        _fail(DELIVERY_DIGEST_MISMATCH)
    value = {key: prepared[key] for key in _BINDING_FIELDS}
    value['evidence_level'] = CONTROLLER_DELIVERED
    value = _stamped(value, ttl_seconds)
    value.update(derived)
    value['prepared_id'] = prepared_id

    def append(path, records):
        # Re-check under the append lock: a concurrent confirm, a revocation
        # or a changed pin since the first read refuses.
        current = _confirmable(records, prepared_id, task_id, run_id, session_id)
        if current['entry_sha256'] != prepared['entry_sha256']:
            _fail(DELIVERY_PREPARATION_MISSING)
        return _append_locked(path, records, value)
    return _gate_locked_records(append)


def card_receipt_status(task_id, run_id, role, route, session_id, prefix_sha256,
                        pin_commit, prepared_id):
    """Read-only: is there a gate receipt for exactly this binding?

    Returns {'status': 'VERIFIED', 'reason': None, 'receipt_id': ...} only for
    a CONTROLLER_DELIVERED row written by confirm_card_delivery() that matches
    every argument, is not revoked, follows its matching, unrevoked
    CARD_PREPARED row and whose pin is still in the chain. Expiry is ignored
    (design Q2). Otherwise {'status': 'UNVERIFIED', 'reason': code} with a
    SKILL_DELIVERY_* code. Appends nothing.
    """
    supplied = (task_id, run_id, role, route, session_id, prefix_sha256,
                pin_commit, prepared_id)
    if not _status_args_valid(supplied):
        return _refused(DELIVERY_RECEIPT_MISSING)
    expected = {'run_id': run_id, 'role': role, 'route': route,
                'session_id': session_id, 'manifest_sha256': prefix_sha256,
                'base_commit': pin_commit}

    def evaluate(records):
        for index, item in enumerate(records):
            if not (_is_gate_receipt(item) and item['prepared_id'] == prepared_id and
                    item.get('task_id') == task_id):
                continue
            mismatch = _status_mismatch(item, expected)
            if mismatch is not None:
                return _refused(mismatch)
            if _revoked(records, item['receipt_id']) or _revoked(records, prepared_id):
                return _refused(DELIVERY_REVOKED)
            _, prepared = _find_prepared(records, prepared_id, before=index)
            if (prepared is None or not _is_prepared_row(prepared) or
                    any(prepared.get(key) != item.get(key)
                        for key in _PREPARED_BINDING_KEYS + _DERIVED_CARD_KEYS)):
                return _refused(DELIVERY_PREPARATION_MISSING)
            if not _pin_current(records, item):
                return _refused(DELIVERY_PIN_MISMATCH)
            return {'status': STATUS_VERIFIED, 'reason': None,
                    'receipt_id': item['receipt_id']}
        return _refused(DELIVERY_RECEIPT_MISSING)
    return _read_for_status(evaluate)


def card_preparation_status(task_id, run_id, role, route, session_id, prefix_sha256,
                            pin_commit, prepared_id):
    """Read-only: does the CARD_PREPARED row match this reservation?

    Returns {'status': 'PREPARED', 'reason': None, 'prepared_id': ...} when
    the prepared row matches every argument, is not revoked and its pin is
    still in the chain. PREPARED is a reservation, never delivery evidence.
    Otherwise {'status': 'UNVERIFIED', 'reason': code} with a SKILL_DELIVERY_*
    code. Appends nothing.
    """
    supplied = (task_id, run_id, role, route, session_id, prefix_sha256,
                pin_commit, prepared_id)
    if not _status_args_valid(supplied):
        return _refused(DELIVERY_PREPARATION_MISSING)
    expected = {'run_id': run_id, 'role': role, 'route': route,
                'session_id': session_id, 'manifest_sha256': prefix_sha256,
                'base_commit': pin_commit}

    def evaluate(records):
        _, prepared = _find_prepared(records, prepared_id)
        if (prepared is None or not _is_prepared_row(prepared) or
                prepared['task_id'] != task_id):
            return _refused(DELIVERY_PREPARATION_MISSING)
        mismatch = _status_mismatch(prepared, expected)
        if mismatch is not None:
            return _refused(mismatch)
        if _revoked(records, prepared_id):
            return _refused(DELIVERY_REVOKED)
        if not _pin_current(records, prepared):
            return _refused(DELIVERY_PIN_MISMATCH)
        return {'status': STATUS_PREPARED, 'reason': None, 'prepared_id': prepared_id}
    return _read_for_status(evaluate)


def not_delivered_status(task_id, run_id, role, route):
    """Read-only: is there an unrevoked NOT_DELIVERED row for this run?

    Returns {'status': 'NOT_DELIVERED', 'reason': None, 'receipt_id': ...,
    'reason_code': ...} for a matching row; an exemption is metadata, never
    evidence. Otherwise {'status': 'UNVERIFIED', 'reason':
    SKILL_DELIVERY_EXEMPTION_MISSING, _REVOKED or _LEDGER_UNREADABLE}.
    Appends nothing.
    """
    if not _status_args_valid((task_id, run_id, role, route)):
        return _refused(DELIVERY_EXEMPTION_MISSING)

    def evaluate(records):
        revoked = False
        for item in records:
            if not (item.get('entry_type') == NOT_DELIVERED and
                    item.get('task_id') == task_id and item.get('run_id') == run_id and
                    item.get('role') == role and item.get('route') == route and
                    item.get('evidence_level') == 'UNVERIFIED' and
                    item.get('reason_code') in NOT_DELIVERED_REASONS and
                    type(item.get('receipt_id')) is str and item['receipt_id']):
                continue
            if _revoked(records, item['receipt_id']):
                revoked = True
                continue
            return {'status': NOT_DELIVERED, 'reason': None,
                    'receipt_id': item['receipt_id'], 'reason_code': item['reason_code']}
        return _refused(DELIVERY_REVOKED if revoked else DELIVERY_EXEMPTION_MISSING)
    return _read_for_status(evaluate)



def run_delivery_status(task_id, run_id, route):
    """Read-only status of one Developer run's card delivery (#1502 WP-F minimal gate).

    Unlike card_receipt_status() (the prepared/confirmed producer flow, not
    shipped), this reads the evidence the routes write today: the dispatch pin
    from pin_dispatch() and the post-run CONTROLLER_DELIVERED receipt from
    record_card_delivery(), or the gw-agent NOT_DELIVERED row. Returns a dict
    {'status', 'reason'}; status is VERIFIED, NOT_DELIVERED (a recorded
    exemption row exists), NO_PIN (no dispatch pin for this run) or UNVERIFIED
    with a SKILL_DELIVERY_* reason. Appends nothing; like check() it may repair
    a torn append under the lock. Receipt expiry is ignored (design Q2).
    """
    if not _status_args_valid((task_id, run_id, route)):
        return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_LEDGER_UNREADABLE}
    try:
        # No ledger file at all: no pin can exist. Create nothing (no parent
        # directory, no lock file) for a read-only status.
        if not os.path.lexists(_path()):
            return {'status': 'NO_PIN', 'reason': None}
    except OSError:
        return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_LEDGER_UNREADABLE}

    def evaluate(_path, records):
        rows = [item for item in records if type(item) is dict and
                item.get('task_id') == task_id and item.get('run_id') == run_id and
                item.get('route') == route and
                str(item.get('role', '')).lower() == 'developer']
        if any(item.get('entry_type') == NOT_DELIVERED for item in rows):
            return {'status': NOT_DELIVERED, 'reason': None}
        pin = _find_pin(records, task_id, run_id, route)
        receipts = [item for item in rows
                    if item.get('evidence_level') == CONTROLLER_DELIVERED and
                    item.get('entry_type') not in (NOT_DELIVERED, DISPATCH_PIN, CARD_PREPARED, 'REVOCATION')]
        if not receipts:
            if pin is None:
                return {'status': 'NO_PIN', 'reason': None}
            return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_RECEIPT_MISSING}
        item = receipts[-1]
        if _revoked(records, item.get('receipt_id')):
            return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_REVOKED}
        if not _card_receipt_pinned(records, item):
            return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_PIN_MISMATCH}
        return {'status': STATUS_VERIFIED, 'reason': None,
                'receipt_id': item.get('receipt_id')}

    try:
        return _locked_records(evaluate)
    except SkillLedgerError:
        return {'status': STATUS_UNVERIFIED, 'reason': DELIVERY_LEDGER_UNREADABLE}
