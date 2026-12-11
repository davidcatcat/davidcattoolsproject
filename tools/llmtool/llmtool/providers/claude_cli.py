"""Plain-text provider backed by the user's local Claude CLI installation."""

import json
import os
import selectors
import shutil
import subprocess
import tempfile
import time
import uuid
import math
import hashlib
from pathlib import Path

from ..errors import LLMToolError, coded_error
from .base import ProviderCapabilities, Reply
from .cli_lifecycle import CLIProcessLifecycle, terminate

OUTPUT_LIMIT = 1024 * 1024
READ_SIZE = 8192


REVIEW_ENVELOPE_LIMIT = 128 * 1024
# CWE-400: hard technical ceiling for a configured envelope limit. The policy
# is untrusted input; a value above this never removes the bounded resource
# use (stdout buffer and JSON parse) and is refused as an invalid policy.
REVIEW_ENVELOPE_LIMIT_MAX = 4 * 1024 * 1024

# #3645: a structured sign-in refusal in a Reviewer run gets its own fixed code,
# so a caller can tell an account that needs sign-in from a defect. Every other
# error status, and every malformed reply, keeps REVIEW_WORKER_ENVELOPE_INVALID.
REVIEW_AUTH_REFUSED = 'REVIEW_WORKER_AUTH_REFUSED'


def review_auth_statuses():
    """The structured sign-in statuses, stated once in the Claude Developer route.

    #3645: the Reviewer provider must count the same statuses as #3840
    (AUTH_ERROR_STATUSES in developer_routes.claude). The lazy import keeps the
    provider module free of an import cycle at load time.
    """
    from ..developer_routes.claude import AUTH_ERROR_STATUSES
    return AUTH_ERROR_STATUSES


def _structured_auth_refusal(value, forbidden_sessions=()):
    """True only for the parsed CLI error result the Developer route counts (#3840).

    Only type, is_error, subtype, session_id and api_error_status are read.
    Reply text, stderr and any other field are never evidence. A missing or
    ill-typed structured field is no refusal; the envelope stays malformed. A
    session the review context forbids is not evidence either, so the normal
    envelope checks still refuse it.
    """
    if (type(value) is not dict or value.get('type') != 'result' or
            value.get('is_error') is not True or
            type(value.get('subtype')) is not str):
        return False
    session = value.get('session_id')
    try:
        canonical = type(session) is str and str(uuid.UUID(session)) == session
    except (ValueError, AttributeError):
        canonical = False
    if not canonical or session in forbidden_sessions:
        return False
    status = value.get('api_error_status')
    return type(status) is int and status in review_auth_statuses()


def _review_envelope_shape_ok(value, forbidden_sessions, verdict_limit):
    """True only when a parsed Claude review envelope passes the #3645 checks.

    Only structure and bounded values are read; reply text is read for presence
    and length, never as evidence. The decoder and the failed-exit sign-in check
    share this predicate, so a reply that fails any shape check never names the
    sign-in cause.
    """
    required = {'type', 'subtype', 'is_error', 'session_id', 'result'}
    # Only this documented subset is consumed. Unknown top-level data is
    # rejected rather than reflected into diagnostics or interpreted as pins.
    allowed = required | {'usage', 'duration_ms', 'duration_api_ms',
                          'num_turns', 'total_cost_usd', 'stop_reason', 'uuid',
                          'permission_denials', 'modelUsage',
                          'api_error_status', 'terminal_reason', 'fast_mode_state',
                          'fast_mode_disabled_reason', 'ttft_ms', 'ttft_stream_ms',
                          'time_to_request_ms', 'first_content_frame_ms',
                          'queued_turn_count', 'result_index', 'safety_stops',
                          'subagent_stats'}
    if (type(value) is not dict or not required <= set(value) <= allowed or
            value['type'] != 'result' or type(value['subtype']) is not str or
            type(value['is_error']) is not bool or
            type(value['session_id']) is not str or
            str(uuid.UUID(value['session_id'])) != value['session_id'] or
            value['session_id'] in forbidden_sessions or
            type(value['result']) is not str or
            len(value['result'].encode('utf-8')) > verdict_limit):
        return False
    for key in ('duration_ms', 'duration_api_ms', 'num_turns', 'ttft_ms', 'ttft_stream_ms',
                'time_to_request_ms', 'first_content_frame_ms', 'queued_turn_count',
                'result_index', 'safety_stops'):
        if key in value and value[key] is not None and (
                type(value[key]) is not int or not 0 <= value[key] <= 10**12):
            return False
    if 'terminal_reason' in value and value['terminal_reason'] not in (None, 'completed'):
        return False
    if 'fast_mode_state' in value and value['fast_mode_state'] not in (None, 'off', 'on', 'cooldown'):
        return False
    if 'fast_mode_disabled_reason' in value and value['fast_mode_disabled_reason'] is not None and (
            type(value['fast_mode_disabled_reason']) is not str or
            len(value['fast_mode_disabled_reason']) > 128):
        return False
    if 'subagent_stats' in value and value['subagent_stats'] is not None and (
            type(value['subagent_stats']) is not dict or len(value['subagent_stats']) > 32):
        return False
    if 'total_cost_usd' in value and (type(value['total_cost_usd']) not in (int, float) or
            not math.isfinite(value['total_cost_usd']) or value['total_cost_usd'] < 0):
        return False
    if 'stop_reason' in value and value['stop_reason'] not in (None, 'end_turn', 'stop_sequence'):
        return False
    if 'uuid' in value and (type(value['uuid']) is not str or str(uuid.UUID(value['uuid'])) != value['uuid']):
        return False
    if 'permission_denials' in value and value['permission_denials'] != []:
        return False
    if 'modelUsage' in value and (type(value['modelUsage']) is not dict or
            len(value['modelUsage']) > 16):
        return False
    return True


def _reject_review_auth_refusal_on_failed_exit(raw, envelope_limit, forbidden_sessions):
    """Raise the fixed sign-in code for a shape-valid refusal despite exit != 0.

    #3645: the CLI exits nonzero on an error result, so the process-failure
    decision must not hide a structured sign-in refusal. Any other output,
    including malformed JSON, returns and leaves that decision as on main.
    Only structured fields are read; reply text and stderr are never kept.
    """
    from ..task_review import load_json, reject, VERDICT_LIMIT
    try:
        if type(raw) is bytes:
            raw = raw.decode('utf-8')
        value = load_json(raw, envelope_limit)
        shape_ok = _review_envelope_shape_ok(value, forbidden_sessions, VERDICT_LIMIT)
    except (LLMToolError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return
    if shape_ok and _structured_auth_refusal(value, forbidden_sessions):
        reject(REVIEW_AUTH_REFUSED)


def _review_envelope_limit():
    # #2281 row 12 (basis #131, #165): the Claude review envelope size limit now
    # comes from the policy key claude_review_envelope_limit_bytes. The key is
    # optional; a policy that omits it keeps this hard-coded default
    # (REVIEW_ENVELOPE_LIMIT). An invalid policy, or a configured value that is
    # not an int in 1..REVIEW_ENVELOPE_LIMIT_MAX, refuses (POLICY_INVALID); it
    # never falls back silently to REVIEW_ENVELOPE_LIMIT.
    from .. import repair_policy
    try:
        value = repair_policy.claude_review_envelope_limit_bytes()
    except RecursionError:
        # A policy within the loader's byte bound can still nest deeper than the
        # JSON parser allows; that is an invalid policy, not a crash.
        raise LLMToolError('POLICY_INVALID') from None
    if type(value) is not int or not 0 < value <= REVIEW_ENVELOPE_LIMIT_MAX:
        raise LLMToolError('POLICY_INVALID') from None
    return value


def decode_review_envelope(raw, *, forbidden_sessions=()):
    """Pinned Claude SDKResultMessage result/success subset (upstream v2.1.301/2.1.303).

    Basis: Claude Code 2.1.301/2.1.303 CLI output-format=json and the
    official Claude Agent SDK SDKResultSuccess result envelope (see WORKFLOW). This is a
    strict fixture codec, NOT evidence of the installed CLI's live protocol.
    Usage is allowlisted CLI_REPORTED data, never measured billing or identity.
    """
    from ..task_review import load_json, screen, reject, VERDICT_LIMIT
    # An invalid policy refuses (POLICY_INVALID) before any envelope data is
    # consumed; it never falls back silently to REVIEW_ENVELOPE_LIMIT.
    try:
        limit = _review_envelope_limit()
    except LLMToolError:
        reject('POLICY_INVALID')
    try:
        if type(raw) is bytes:
            raw = raw.decode('utf-8')
        value = load_json(raw, limit)
        # #3645: the reply's shape is judged before its cause is named. These
        # structural checks accept a well-formed error result, but a reply that
        # fails any of them keeps REVIEW_WORKER_ENVELOPE_INVALID whatever status
        # it carries. No reply text or error output is read as evidence.
        if not _review_envelope_shape_ok(value, forbidden_sessions, VERDICT_LIMIT):
            reject('REVIEW_WORKER_ENVELOPE_INVALID')
        # #3645: only a shape-valid structured sign-in refusal gets the fixed
        # sign-in code; no reply text or error output is read, kept or recorded.
        if _structured_auth_refusal(value, forbidden_sessions):
            reject(REVIEW_AUTH_REFUSED)
        # Every other error result, and a success result missing its reply, is
        # malformed as before.
        if value['is_error'] or value['subtype'] != 'success' or not value['result']:
            reject('REVIEW_WORKER_ENVELOPE_INVALID')
        if 'api_error_status' in value and value['api_error_status'] is not None:
            reject('REVIEW_WORKER_ENVELOPE_INVALID')
        screen(raw)
        def screen_strings(item):
            if type(item) is str:
                screen(item)
            elif type(item) is dict:
                for key, child in item.items():
                    screen(key); screen_strings(child)
            elif type(item) is list:
                for child in item: screen_strings(child)
        screen_strings(value)
        # The result is itself JSON DATA. Decode it for privacy checks so JSON
        # escapes cannot hide secrets/paths before the strict verdict parser.
        screen_strings(load_json(value['result'], VERDICT_LIMIT))
        # modelUsage is explicitly ignored; no per-model billing is inferred.
        usage = value.get('usage')
        counts = dict(input_tokens=None, output_tokens=None)
        if type(usage) is dict:
            allowed_usage = {'input_tokens', 'output_tokens', 'cache_creation_input_tokens',
                             'cache_read_input_tokens', 'server_tool_use', 'service_tier',
                             'cache_creation', 'inference_geo', 'iterations', 'speed',
                             'fallback_credit', 'output_tokens_details'}
            # Optional unsupported usage is UNKNOWN, not a reason to fabricate 0.
            if set(usage) <= allowed_usage and all(type(usage.get(k)) is int and
                    0 <= usage[k] <= 10**12 for k in ('input_tokens', 'output_tokens')):
                counts = {k: usage[k] for k in counts}
        return dict(content=value['result'], runtime_session_id=value['session_id'],
                    identity_source='CLI_REPORTED_RUNTIME_ID', usage_source='CLI_REPORTED', **counts)
    except (LLMToolError, ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
        # #3645: the fixed sign-in code is the only refusal that survives the
        # generic malformed-envelope mapping below.
        if getattr(exc, 'review_code', None) == REVIEW_AUTH_REFUSED:
            raise
        reject('REVIEW_WORKER_ENVELOPE_INVALID')


class ClaudeCLIProvider:
    TYPE = "claude-cli"
    CAPABILITIES = ProviderCapabilities(
        chat=True, large_context=False, reasoning_control=False,
        streaming=False, code_edit=False, shell=False, git=False,
    )

    @staticmethod
    def validate_config(provider):
        for field in ("base_url", "api_key", "api_key_env"):
            if provider.get(field) is not None:
                raise LLMToolError("claude-cli does not support HTTP endpoints or API credentials")
        model = provider.get("model")
        if isinstance(model, str) and model.startswith("-"):
            raise LLMToolError("claude-cli model must not start with a dash")

    @staticmethod
    def validate_options(options):
        if not isinstance(options, dict) or options:
            raise LLMToolError("unsupported claude-cli provider_options")

    @staticmethod
    def validate_ready(provider):
        # Claude CLI chooses its default model when no explicit model is configured.
        return None

    def __init__(self, provider, generation, key=None):
        self.provider = provider

    @staticmethod
    def _prompt(messages):
        if not isinstance(messages, list) or not messages:
            raise LLMToolError("invalid conversation input")
        parts = []
        for message in messages:
            if (not isinstance(message, dict)
                    or message.get("role") not in ("system", "developer", "user", "assistant")
                    or not isinstance(message.get("content"), str)):
                raise LLMToolError("invalid conversation input")
            parts.append(message["role"].upper() + ":\n" + message["content"])
        return "\n\n".join(parts)

    @staticmethod
    def _read_pipe(stream, output, limit=None):
        # Resolve the generic limit at call time (not as a definition-time
        # default) so a patched OUTPUT_LIMIT still bounds the plain path.
        if limit is None:
            limit = OUTPUT_LIMIT
        try:
            chunk = os.read(stream.fileno(), READ_SIZE)
        except BlockingIOError:
            return False
        if not chunk:
            return True
        if len(output) + len(chunk) > limit:
            return "limit"
        output.extend(chunk)
        return False

    @staticmethod
    def _kill(process):
        terminate(process)

    @staticmethod
    def _child_environment():
        # This explicit runtime-only override separates llmtool's isolated HOME
        # from the home in which the user configured Claude CLI authentication.
        claude_home = os.environ.get("LLMTOOL_CLAUDE_CLI_HOME", os.environ.get("HOME"))
        environment = {
            name: os.environ[name] for name in (
                "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "LANGUAGE",
                "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
            ) if name in os.environ
        }
        if claude_home is not None and (not os.path.isabs(claude_home)
                                        or any(ord(char) < 32 for char in claude_home)):
            raise LLMToolError("Claude CLI home must be an absolute path")
        if claude_home is not None:
            environment["HOME"] = claude_home
        return environment

    @staticmethod
    def _temporary_directory():
        caller = Path.cwd().resolve()
        repository = next((path for path in (caller, *caller.parents)
                           if (path / ".git").exists()), caller)
        for candidate in (Path("/tmp"), Path("/var/tmp")):
            base = candidate.resolve()
            if repository == base or repository in base.parents:
                continue
            try:
                return tempfile.TemporaryDirectory(prefix="llmtool-claude-", dir=base)
            except OSError:
                continue
        raise coded_error(
            "Claude CLI isolated working directory is not available",
            'PROVIDER_RUNTIME_ERROR',
            'provider.claude-cli',
        )

    def _invoke(self, executable, prompt):
        try:
            input_bytes = prompt.encode("utf-8")
        except UnicodeError:
            raise LLMToolError("invalid conversation input") from None
        argv = [
            executable, "--print", "--output-format", "text",
            "--no-session-persistence", "--safe-mode", "--tools", "WebSearch,WebFetch",
        ]
        model = self.provider.get("model")
        if model:
            argv.extend(("--model", model))
        try:
            with CLIProcessLifecycle(self.TYPE) as lifecycle:
                with self._temporary_directory() as cwd:
                    try:
                        lifecycle.check()
                        process = subprocess.Popen(
                            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, shell=False, close_fds=True,
                            start_new_session=True, cwd=cwd, env=self._child_environment(),
                        )
                        lifecycle.own(process)
                        return self._collect(process, input_bytes, lifecycle)
                    finally:
                        lifecycle.stop()
        except FileNotFoundError:
            raise coded_error(
                "Claude CLI executable is not available",
                'ENV_PROVIDER_RUNTIME_MISSING',
                'provider.claude-cli',
                user_action_required=True,
            ) from None
        except OSError:
            raise coded_error(
                "Claude CLI could not be started",
                'PROVIDER_RUNTIME_ERROR',
                'provider.claude-cli',
            ) from None

    def _collect(self, process, input_bytes, lifecycle):
        selector = selectors.DefaultSelector()
        stdout = bytearray()
        stderr = bytearray()
        input_offset = 0
        streams = {
            process.stdout: ("stdout", stdout),
            process.stderr: ("stderr", stderr),
        }
        overflow = False
        started = time.monotonic()
        deadline = started + self.provider["timeout_seconds"]
        try:
            for stream in (process.stdin, process.stdout, process.stderr):
                os.set_blocking(stream.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ, streams[process.stdout])
            selector.register(process.stderr, selectors.EVENT_READ, streams[process.stderr])
            selector.register(process.stdin, selectors.EVENT_WRITE, ("stdin", None))

            while selector.get_map():
                lifecycle.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill(process)
                    raise coded_error(
                        "Claude CLI timed out",
                        'PROVIDER_TIMEOUT',
                        'provider.claude-cli',
                        retryable=True,
                    )
                for key, _ in selector.select(min(remaining, 0.1)):
                    stream = key.fileobj
                    kind, output = key.data
                    if kind == "stdin":
                        try:
                            if input_offset < len(input_bytes):
                                input_offset += os.write(
                                    stream.fileno(), input_bytes[input_offset:input_offset + READ_SIZE]
                                )
                            else:
                                selector.unregister(stream)
                                stream.close()
                        except (BlockingIOError, InterruptedError):
                            pass
                        except (BrokenPipeError, OSError):
                            selector.unregister(stream)
                            stream.close()
                    else:
                        result = self._read_pipe(stream, output)
                        if result == "limit":
                            overflow = True
                            self._kill(process)
                            break
                        if result:
                            selector.unregister(stream)
                            stream.close()
                if overflow:
                    raise coded_error(
                        "Claude CLI output exceeded 1 MiB",
                        'MODEL_RESPONSE_TOO_LARGE',
                        'provider.claude-cli',
                    )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill(process)
                raise coded_error(
                    "Claude CLI timed out",
                    'PROVIDER_TIMEOUT',
                    'provider.claude-cli',
                    retryable=True,
                )
            while True:
                lifecycle.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill(process)
                    raise coded_error("Claude CLI timed out", 'PROVIDER_TIMEOUT',
                                      'provider.claude-cli', retryable=True)
                try:
                    returncode = process.wait(timeout=min(remaining, 0.1))
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            selector.close()
            for stream in (process.stdin, process.stdout, process.stderr):
                if not stream.closed:
                    stream.close()
            lifecycle.stop()

        if returncode != 0:
            raise coded_error(
                "Claude CLI exited with status " + str(returncode),
                'PROVIDER_RUNTIME_ERROR',
                'provider.claude-cli',
                safe_cause={"process_status": returncode},
            )
        try:
            content = bytes(stdout).decode("utf-8").strip()
        except UnicodeError:
            raise coded_error(
                "Claude CLI returned invalid UTF-8",
                'MODEL_RESPONSE_INVALID',
                'provider.claude-cli',
            ) from None
        if not content:
            raise coded_error("Claude CLI returned no final text", 'MODEL_RESPONSE_INVALID', 'provider.claude-cli')
        return content, time.monotonic() - started

    def complete(self, messages):
        self.validate_config(self.provider)
        self.validate_options(self.provider.get("provider_options", {}))
        self.validate_ready(self.provider)
        executable = shutil.which("claude")
        if executable is None or not os.path.isabs(executable):
            raise coded_error(
                "Claude CLI executable is not available",
                'ENV_PROVIDER_RUNTIME_MISSING',
                'provider.claude-cli',
                user_action_required=True,
            )
        content, elapsed = self._invoke(executable, self._prompt(messages))
        metadata = {"elapsed_seconds": round(elapsed, 3)}
        model = self.provider.get("model")
        if isinstance(model, str) and model and all(
                char.isalnum() or char in "._:/-" for char in model):
            metadata["model"] = model
        return Reply(content, metadata)


    def _invoke_review_job(self, executable, prompt, *, deadline, auth_home,
                           launch_nonce, runtime_pin, forbidden_sessions):
        """Trusted Host-only opt-in; generic complete/_invoke stay text-compatible.

        A single immutable monotonic deadline includes a <=20s cleanup reserve.
        An uncertain lifecycle remains reachable as pending_job; no retry/fallback.
        Only a fixed, empty runtime directory is removed (no unbounded rmtree).
        """
        from ..task_review import reject
        from .. import role_config
        started = time.monotonic()
        if (type(deadline) not in (int, float) or not math.isfinite(deadline) or
                deadline <= started or deadline > started + 120 or
                not os.path.isabs(executable) or not os.path.isabs(auth_home)):
            reject('REVIEW_TIMEOUT')
        # #1502 WP-E R1: a review job runs only a model the shared registry
        # check admits for claude-reviewer; refused before any process starts.
        try:
            model = role_config.check_registry_model('claude-reviewer', self.provider.get('model'))
        except LLMToolError:
            reject('ROLE_MODEL_NOT_ALLOWED')
        work_deadline = deadline - min(20, (deadline - started) * 0.2)
        raw = prompt.encode('utf-8')
        selector = selectors.DefaultSelector()
        output, errors = bytearray(), bytearray()
        offset = 0
        drained = False
        closed = False
        self.pending_job = None
        self.pending_runtime = None
        self.job_evidence = None
        runtime = self._temporary_directory()
        # TemporaryDirectory's recursive finalizer is deliberately not used by
        # this bounded path. Unexpected contents stay private and block success.
        runtime._finalizer.detach()
        lifecycle = CLIProcessLifecycle(self.TYPE, deadline=deadline)
        try:
            with lifecycle:
                try:
                    lifecycle.check()
                    if time.monotonic() >= work_deadline:
                        reject('REVIEW_TIMEOUT')
                    # Resolve and validate the policy limit before any process
                    # starts (A3); this bound is used for the whole run.
                    try:
                        envelope_limit = _review_envelope_limit()
                    except LLMToolError:
                        reject('POLICY_INVALID')
                    environment = self._child_environment()
                    environment['HOME'] = auth_home
                    argv = [executable, '--print', '--output-format', 'json',
                            '--no-session-persistence', '--safe-mode', '--tools', 'WebSearch,WebFetch',
                            '--model', model]
                    process = subprocess.Popen(argv, stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                        shell=False, close_fds=True, start_new_session=True,
                        cwd=runtime.name, env=environment)
                    self.pending_job = lifecycle
                    lifecycle.own(process)
                    evidence = dict(launch_nonce=launch_nonce, owned_pid=process.pid,
                        owned_pgid=process.pid, host_pid=os.getpid(),
                        executable_path_digest=hashlib.sha256(executable.encode()).hexdigest(),
                        runtime_pin=runtime_pin, started=started, deadline=deadline, wrapper_launches=1)
                    for stream, event, kind in ((process.stdin, selectors.EVENT_WRITE, 'stdin'),
                            (process.stdout, selectors.EVENT_READ, 'stdout'),
                            (process.stderr, selectors.EVENT_READ, 'stderr')):
                        os.set_blocking(stream.fileno(), False)
                        selector.register(stream, event, kind)
                    while selector.get_map():
                        lifecycle.check()
                        remaining = work_deadline - time.monotonic()
                        if remaining <= 0:
                            reject('REVIEW_TIMEOUT')
                        for key, _ in selector.select(min(remaining, 0.05)):
                            stream, kind = key.fileobj, key.data
                            if kind == 'stdin':
                                try:
                                    if offset < len(raw):
                                        offset += os.write(stream.fileno(), raw[offset:offset+READ_SIZE])
                                    else:
                                        selector.unregister(stream); stream.close()
                                except (BlockingIOError, InterruptedError):
                                    continue
                                except BrokenPipeError:
                                    reject('REVIEW_WORKER_INPUT_INCOMPLETE')
                            else:
                                target = output if kind == 'stdout' else errors
                                # #2281 row 12: cap the review stdout (the
                                # envelope) by the policy limit so a configured
                                # value above the generic 1 MiB OUTPUT_LIMIT can
                                # take effect; stderr keeps the generic limit.
                                result = self._read_pipe(stream, target,
                                    envelope_limit if kind == 'stdout' else OUTPUT_LIMIT)
                                if result == 'limit' or len(output) > envelope_limit:
                                    reject('REVIEW_WORKER_OUTPUT_LIMIT')
                                if result:
                                    selector.unregister(stream); stream.close()
                    drained = True
                    while process.returncode is None:
                        lifecycle.check()
                        remaining = work_deadline - time.monotonic()
                        if remaining <= 0:
                            reject('REVIEW_TIMEOUT')
                        try:
                            process.wait(timeout=min(remaining, 0.05))
                        except subprocess.TimeoutExpired:
                            pass
                    if process.returncode != 0:
                        # #3645: the CLI reports a structured sign-in refusal as
                        # an error result with a nonzero exit; name that cause
                        # before the process-failure decision. Every other
                        # nonzero exit keeps REVIEW_WORKER_PROCESS_FAILED.
                        _reject_review_auth_refusal_on_failed_exit(
                            bytes(output), envelope_limit, forbidden_sessions)
                        reject('REVIEW_WORKER_PROCESS_FAILED')
                    parsed = decode_review_envelope(bytes(output), forbidden_sessions=forbidden_sessions)
                    if time.monotonic() >= work_deadline:
                        reject('REVIEW_TIMEOUT')
                    evidence.update(runtime_session_id=parsed.pop('runtime_session_id'),
                        identity_source=parsed.pop('identity_source'), actual_exit=process.returncode,
                        reaped=True, pipes_drained=drained, pipes_closed=False)
                    self.job_evidence = evidence
                finally:
                    lifecycle.stop()  # Always bounded; __exit__ also stays bounded.
                    close_failed = False
                    try:
                        selector.close()
                    except OSError:
                        close_failed = True
                    if lifecycle.process is not None:
                        streams = (lifecycle.process.stdin, lifecycle.process.stdout, lifecycle.process.stderr)
                        for stream in streams:
                            try:
                                if stream is not None and not stream.closed:
                                    stream.close()  # unbuffered descriptors, no flush/wait
                            except OSError:
                                close_failed = True  # preserve original exception/cancellation
                        closed = not close_failed and all(s is not None and s.closed for s in streams)
                        if self.job_evidence is not None:
                            self.job_evidence['pipes_closed'] = closed
        finally:
            try:
                os.rmdir(runtime.name)
                runtime_closed = True
            except OSError:
                runtime_closed = False
                self.pending_runtime = runtime.name
            if lifecycle.cleanup_confirmed and runtime_closed and (closed or lifecycle.process is None):
                self.pending_job = None
            else:
                self.job_evidence = None
        if self.pending_job is not None or not drained or time.monotonic() >= deadline:
            reject('REVIEW_WORKER_CLEANUP_UNKNOWN')
        self.job_evidence['runtime_closed'] = True
        parsed['elapsed_seconds'] = time.monotonic() - started
        return parsed
