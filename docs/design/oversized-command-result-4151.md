# Design note: keeping command result status on oversized stream lines (#4151)

Status: design note only. It changes no code and no test.

Source commit: `24133d2a132cbe2ecc308daff323a9ed0944e999`

## How this note separates code facts from reasoning

Statements marked **[Read]** come directly from files in `read_paths` read in this session. Statements marked **[Reasoning]** are the writer's design analysis or proposals. Anything outside `read_paths` is **UNKNOWN** and not relied upon.

Files read for this note:
- [claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py)
- [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)
- [remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py)
- [developer_routes/base.py](../../tools/llmtool/llmtool/developer_routes/base.py)
- [developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py)
- [test_claude_host_commands_4139.py](../../tools/llmtool/tests/test_claude_host_commands_4139.py)
- [test_claude_route_stream_cap_3484.py](../../tools/llmtool/tests/test_claude_route_stream_cap_3484.py)
- [test_remote_claude_stream_bound_3718.py](../../tools/llmtool/tests/test_remote_claude_stream_bound_3718.py)
- [test_stopped_run_record_4190.py](../../tools/llmtool/tests/test_stopped_run_record_4190.py)

---

## 1. Current behaviour on `main`: the three filtering places, the bound, and the command record

### 1.1 Where the stream bound comes from

- **[Read]** In [developer_routes/base.py](../../tools/llmtool/llmtool/developer_routes/base.py), `MAX_STDOUT_BYTES = 5 * 1024 * 1024` (5 MiB, `5,242,880` bytes). `run_route` accepts an optional `max_stdout_bytes` (`1 <= given <= MAX_STDOUT_BYTES`), defaulting to `MAX_STDOUT_BYTES` (`stdout_cap`).
- **[Read]** `run_route` calls `route.stdout_collector()`, and when `max_stdout_bytes` is given, clamps `stdout_collector.max_bytes = min(stdout_collector.max_bytes, stdout_cap)`. For `_default_runner` (local execution), `stdout_collector` and `stdout_cap` are passed directly to `_default_runner`. For any other runner (including remote runners), `run_route` feeds the returned `stdout` bytes into `stdout_collector.feed(stdout)` / `stdout_collector.finish()` after the runner returns, and still checks `len(stdout) > stdout_cap`.
- **[Read]** In [remote_developer_run.py](../../tools/llmtool/llmtool/remote_developer_run.py), `_DEFAULT_MAX_STDOUT_BYTES = MAX_STDOUT_BYTES`, and `developer_routes/claude.py` (`run_remote_claude`) passes `'stdout_bytes': remote_run.MAX_STDOUT_BYTES` in `place_run.RunRequest`.
- **[Read]** In [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py), `build_remote_runner(..., max_stdout_bytes: int = MAX_STDOUT_BYTES, ...)` validates `valid_max_stdout = _validate_byte_bound(max_stdout_bytes)` and places `'max_stdout_bytes': valid_max_stdout` into the host script `payload`, and passes `max_stdout_bytes=valid_max_stdout` to `_parse_framed_output`.

### 1.2 How each of the three filtering places treats a line over `max_bytes`

All three places share the same line-buffering and prefix-discard mechanism:

1. **Host filter** (`_ClaudeStreamFilter` inside `_REMOTE_SCRIPT_TEMPLATE` in [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)):
   - **[Read]** Active when `payload.get('claude_stream') is True` (`valid_config_dir is not None`), with `commands = payload.get('claude_commands') is True`. `self.max_bytes` is `payload['max_stdout_bytes']`.
   - **[Read]** Reads `proc.stdout` in chunks of up to 8192 bytes and calls `stream_filter.feed(chunk)`.
   - **[Read]** In `feed(chunk)`, when no `\n` is present in `chunk[pos:]` and `len(self._line_buf) + len(tail) > self.max_bytes`, it extends `self._line_buf` to `self.max_bytes + 1` bytes and tests `_CLAUDE_DISCARD_PREFIX.match(self._line_buf)` where `_CLAUDE_DISCARD_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')`.
   - **[Read]** If the prefix matches, it sets `self._discard_until_newline = True`, clears `self._line_buf`, and returns `bytes(out)`. Every remaining byte until the next `\n` is skipped without buffering (at `\n`, `self.activity.event()` is counted and `_discard_until_newline` resets to `False`). **The entire `user` line is dropped, including any `tool_result` `tool_use_id` and `is_error`.**
   - **[Read]** If the prefix does not match (for example, an oversized `result` or `assistant` line), it raises `_ClaudeStreamTooLarge()`, which kills the process tree and writes `L stdout 1\n` (or `L stdout 0\n`).

2. **Mac filter** (module-level `_ClaudeStreamFilter` in [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)):
   - **[Read]** Instantiated in `_parse_framed_output` with `max_stdout_bytes` and `commands=claude_commands is True` when `claude_stream` is True.
   - **[Read]** Uses the exact same `_CLAUDE_DISCARD_PREFIX` check when `len(self._line_buf) + len(tail) > self.max_bytes`: a `user` or `system` line over `max_bytes` sets `_discard_until_newline = True`, clears `_line_buf`, and drops the rest of the line until `\n`; any other oversized line raises `_ClaudeStreamTooLarge()`, mapped to `_RemoteOutputTooLarge(True)`.

3. **Local collector** (`_ClaudeStdoutCollector` in [developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py)):
   - **[Read]** Returned by `ClaudeRoute.stdout_collector()` with `MAX_STDOUT_BYTES` and `commands=(self._command_tool is True)` (then clamped by `run_route` if `max_stdout_bytes` was passed).
   - **[Read]** Uses `_DISCARDABLE_LINE_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')` with the exact same `len(self._line_buf) + len(tail) > self.max_bytes` branch: a `user` or `system` line over `max_bytes` sets `_discard_until_newline = True`, clears `_line_buf`, and drops the rest of the line until `\n`; any other oversized line raises `RouteError('ROUTE_OUTPUT_TOO_LARGE')`.

### 1.3 What the command record needs and where those facts sit in an oversized line

- **[Read]** In [claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py), `collect_commands(events)` builds `developer.commands` (at most `MAX_COMMANDS = 64` entries of `{'command', 'end'}`):
  - From `assistant` events: each `tool_use` block with `name == 'Bash'` (`COMMAND_TOOL`) and a valid `id` (`1 <= len(id) <= MAX_TOOL_USE_ID_CHARS`, where `MAX_TOOL_USE_ID_CHARS = 128`) is recorded in `started` and `seen_ids`.
  - From `user` events (`event.get('type') == 'user'`): it iterates `event['message']['content']` (must be a `list`) for `dict` blocks with `block.get('type') == 'tool_result'`.
  - From each matching `tool_result` block, it needs **exactly two facts**:
    1. **The call it answers**: `block.get('tool_use_id')` (a `str` present in `seen_ids` and not yet in `ends`; first `tool_result` for a given `tool_use_id` wins).
    2. **Whether it failed**: `block.get('is_error')` (`True` → `END_FAILED` / `'FAILED'`, `False` → `END_SUCCEEDED` / `'SUCCEEDED'`, absent or non-`bool` → `END_ENDED` / `'ENDED'`).
  - When no `tool_result` for a `tool_id` appears in `events`, `collect_commands` records `END_NO_RESULT` (`'NO_RESULT'`).
- **[Read]** For lines within `max_bytes`, `kept_result_line(item, command_ids)` in `claude_run_commands.py` (and `_claude_kept_result_line` in `remote_run_process.py`) compacts each `user` event down to:
  `{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"...","is_error":...}]}}`
  (omitting `is_error` when it is not a `bool`, and never keeping `content`).
- **[Reasoning]** Where those two facts sit in an oversized `user` line:
  - A `user` stream-json line has the shape `{"type":"user","message":{"role":"user","content":[ ... ]}, ...}`.
  - Inside `message.content`, each `tool_result` block is a JSON object whose keys have no guaranteed order: `"tool_use_id"` and `"is_error"` may appear **before** the oversized `"content"` field (within the first `max_bytes`), **after** `"content"` (beyond `max_bytes`, at the end of a multi-megabyte line), or split across `max_bytes` / `feed(chunk)` boundaries.
  - A single `user` line may also contain multiple blocks in `message.content`, nested objects/arrays inside a block's `"content"` (e.g. `[{"type":"tool_result",...}]` or tool output text containing JSON), or sibling top-level fields such as `"tool_use_result"`.

---

## 2. Design: keeping `(tool_use_id, is_error)` for oversized `user` lines with fixed memory

### 2.1 Core mechanism (streaming bounded `user`-event scanner)

**[Reasoning]** When `commands` is enabled (`self._command_ids` is non-empty) and a line exceeds `max_bytes` while matching the `user` prefix (not `system`), instead of dropping the entire line blindly until `\n`, the filter hands the buffered prefix (`self._line_buf`, length `max_bytes + 1`) and all subsequent bytes up to `\n` to a **bounded streaming JSON scanner** (`OversizedUserResultScanner`):

1. **Non-`user` lines and `commands=False` are unchanged**:
   - Oversized `system` lines, and oversized `user` lines when `commands=False` or `self._command_ids` is empty, still enter `_discard_until_newline = True` and skip bytes in O(1) without scanning.
2. **Depth- and path-aware state machine**:
   - Tracks JSON structural context (`OBJECT` vs `ARRAY` frames on a bounded stack, plus whether the current object is expecting a key, colon, value, or comma).
   - Tracks the current key name at the active depth (only buffered up to a small fixed cap; see §2.2).
   - Only recognizes:
     - **Depth 0 (root object)**: `"type"` (must be `"user"`, with no duplicate `"type"` key) and `"message"` (must be an object). All other top-level keys (e.g. `"tool_use_result"`, `"uuid"`, `"session_id"`) have their values skipped in O(1) without buffering.
     - **Depth 1 (`root.message` object)**: `"content"` (must be an array). All other keys in `message` (e.g. `"role"`) are skipped in O(1).
     - **Depth 2 (`root.message.content` array)**: each element that is a JSON object (depth 3). Non-object elements or nested arrays are skipped in O(1).
     - **Depth 3 (one block object inside `root.message.content`)**: only three keys are inspected:
       - `"type"`: string value, compared against `"tool_result"`.
       - `"tool_use_id"`: string value, buffered only up to `MAX_TOOL_USE_ID_CHARS` (128) and checked against `self._command_ids`.
       - `"is_error"`: JSON boolean literal (`true` / `false`), recorded as `True` / `False`.
       - All other keys on the block—especially `"content"`—and any nested objects/arrays at depth `>= 4` are **skipped in O(1) memory** without buffering their bytes.
3. **Per-block and end-of-line commit**:
   - At the start `{` of each depth-3 block object, per-block state (`block_type`, `tool_use_id`, `is_error`, `seen_keys`) is reset cleanly.
   - At the closing `}` of a depth-3 block object, if `block_type == 'tool_result'` and `tool_use_id in command_ids` (and no duplicate-key or invalid-constant violation occurred in that block), one compact entry `{'type': 'tool_result', 'tool_use_id': tool_use_id}` (plus `'is_error'` if `bool`) is appended to the line's `kept` list.
   - **Nothing is emitted to `out` / `_kept` mid-line.** Only when `\n` arrives and the root object closed cleanly at depth 0 (with `root_type == 'user'`, no trailing non-whitespace tokens, and no JSON syntax/duplicate-key/invalid-constant error) does the filter serialize `{'type': 'user', 'message': {'content': kept}}` and pass it to `_keep` / `_append_kept`.
   - If the line is truncated at EOF (`finish()` while still inside an oversized `user` line) or has a syntax/structure error, nothing is emitted for that line.

### 2.2 Stated fixed upper limit on memory

**[Reasoning]** Regardless of how long an oversized `user` line is (e.g. 100 MiB or 1 GiB) and regardless of how many oversized lines arrive in a run, the memory held by any filter is bounded by a fixed constant:

| Component | Fixed upper limit | Why it cannot grow with dropped input |
|---|---|---|
| `_line_buf` | `max_bytes + 1` bytes (at most `5 MiB + 1 B`) | Cleared as soon as the line exceeds `max_bytes` and enters the scanner. |
| `_kept` / `_kept_count` | `max_bytes` bytes (at most `5 MiB`) | `_keep` / `_append_kept` raises `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE` before exceeding `max_bytes`. |
| Scanner JSON nesting stack | `MAX_SCAN_DEPTH = 64` frames (64 small enum/state entries) | Nesting deeper than `MAX_SCAN_DEPTH` stops scanning and discards the rest of the line until `\n`. |
| Scanner string/token buffer | `MAX_SCAN_TOKEN_BYTES = 256` bytes | Only used for key names, `"type"`, `"tool_use_id"` (`<= 128` chars), and literal tokens (`true`/`false`); any longer string or skipped value (e.g. `"content"`) stops appending at 256 bytes and skips the remaining bytes in O(1) using only `in_string` + `escape` booleans. |
| Per-block state | O(1): 3 fields (`block_type`, `tool_use_id <= 128`, `is_error`) + small key bitmask/set (`<= 4` tracked keys) | Reset on every `{` at depth 3; untracked keys are not stored in `seen_keys` (or only a small bounded hash/count if needed; see §3). |
| Per-line `kept` list | Bounded by `max_bytes - _kept_count` | Before appending a kept `tool_result` entry, the scanner checks the running serialized byte estimate against `max_bytes - _kept_count`; if exceeded, it raises `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE` immediately. |
| `self._command_ids` | Bounded by `max_bytes` (each `tool_use` id is `<= 128` chars from kept `assistant` lines counted against `max_bytes`) | Only `Bash` `tool_use` ids from valid `assistant` lines are added. |

Total working memory per filter is therefore strictly bounded by **`2 * max_bytes + O(1)`** (at most ~10 MiB + a few KiB of fixed scanner state), independent of dropped line length or number of oversized lines.

### 2.3 How a kept fact is tied to the right call

**[Reasoning]** A kept `(tool_use_id, is_error)` pair is tied to its call by two rules:
1. **Intra-block binding**: `tool_use_id` and `is_error` are collected only from direct keys of the **same** JSON object at `root.message.content[i]` (depth 3), with per-block state reset at each `{` and finalized at `}`. A `tool_use_id` is accepted only if it is a `str` present in `self._command_ids` (the set of `Bash` `tool_use` ids already seen in `assistant` events).
2. **Downstream call-table binding**: `collect_commands(events)` in `claude_run_commands.py` matches `tool_result['tool_use_id']` against `seen_ids` (valid `Bash` `tool_use` ids) and records the first `tool_result` per id (`if tool_id not in seen_ids or tool_id in ends: continue`).

### 2.4 What the returned stream's own size bound still guarantees

**[Reasoning]** Every byte emitted for an oversized `user` line is a compact `{"type":"user","message":{"content":[...]}}\n` line containing only `tool_result`, `tool_use_id`, and (if boolean) `is_error`, and is passed through `_keep` (in `remote_run_process.py`) / `_append_kept` (in `developer_routes/claude.py`). Therefore:
- The returned stream **never exceeds `max_bytes`** (`MAX_STDOUT_BYTES` = 5 MiB, or the smaller `max_stdout_bytes` bound).
- Command output (`content`) **never crosses** into the returned stream.
- If a run produces so many kept `tool_result` blocks that even their compact metadata exceeds `max_bytes`, the filter still raises `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE`, preserving the exact stream cap guarantee.

---

## 3. How the design rules out the three security findings of PR 4181

1. **"a flag tied to the wrong result block"**
   - **How it could happen**: An ad-hoc regex or flat token scanner without JSON object-boundary tracking can pair Block A's `is_error` with Block B's `tool_use_id`, or pick up an `is_error` / `tool_use_id` from a nested object inside `content` or a sibling field.
   - **How this design rules it out**: The scanner tracks exact JSON structural depth and path (`root` → `message` → `content[]` → `block`). Per-block state (`block_type`, `tool_use_id`, `is_error`) is allocated/reset strictly at the `{` of a depth-3 element of `message.content` and committed only at its matching `}`. Nested objects at depth `>= 4` (such as inside `block.content`) and objects outside `root.message.content` (such as `tool_use_result`) never touch the depth-3 block state. Duplicate keys within the same block invalidate the block/line.

2. **"scanner state without a bound on dropped input"**
   - **How it could happen**: Buffering an arbitrarily long string value (like `"content"`), an arbitrarily long key name, an unbounded JSON nesting stack, or an unbounded list of kept blocks on a single oversized line allows a multi-gigabyte dropped line to exhaust memory.
   - **How this design rules it out**: Every buffer and structure in the scanner has a hard fixed cap (§2.2): `_line_buf <= max_bytes + 1`, token/key buffer `<= 256` bytes (oversized strings are skipped in O(1) with `in_string` + `escape` booleans), nesting stack `<= 64` frames (deeper nesting aborts scanning and pure-discards to `\n`), and per-line `kept` entries are bounded by `max_bytes - _kept_count` (raising `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE` immediately if exceeded).

3. **"events that are not results read as results"**
   - **How it could happen**: Scanning `system` lines, scanning before verifying `root.type == "user"`, emitting `tool_result` blocks eagerly mid-line before the root JSON object closes cleanly, or accepting duplicate `"type"` keys / non-JSON trailing bytes allows non-result events (or malformed/spoofed lines) to emit `user` `tool_result` events.
   - **How this design rules it out**:
     - `system` lines are never passed to the result scanner; they pure-discard until `\n`.
     - Only lines matching `^\s*\{\s*"type"\s*:\s*"user"\s*[,}]` enter the scanner, and the scanner still tracks root-level `"type"` to reject any duplicate `"type"` key.
     - Kept `tool_result` entries are buffered in the bounded per-line list and emitted **only at `\n`** after the root object closes cleanly at depth 0 with no trailing non-whitespace tokens and no JSON syntax/constant errors. Truncated or malformed lines emit nothing.

---

## 4. Options considered and recommendation

### Option A: Shared bounded streaming `user`-event scanner in `claude_run_commands.py` (Recommended)

- **[Reasoning]** Implement `OversizedUserResultScanner` in [claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py) (zero `llmtool` imports at load time), expose its source to the host script via a helper (matching `host_screen_source()`), and call it from all three filtering places:
  1. Host `_ClaudeStreamFilter` in [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)
  2. Mac `_ClaudeStreamFilter` in [remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py)
  3. Local `_ClaudeStdoutCollector` in [developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py)
- **Pros**: One implementation across host, Mac, and local collector; preserves the existing stream-json contract, `collect_commands(events)`, and `max_bytes` bound; fixed memory limit (`2 * max_bytes + O(1)`).
- **Cons**: Requires careful incremental JSON state-machine testing across chunk boundaries and escaped strings.

### Option B: Host-side side-channel frame for oversized command results

- **[Reasoning]** Have only the host script extract `(tool_use_id, is_error)` and send a separate host frame (similar to `T 1` `stop_commands`), rather than keeping compact `user` lines in the filtered `stdout` stream.
- **Pros**: Avoids touching `_ClaudeStdoutCollector` if only remote host runs mattered.
- **Cons**: Leaves the Mac `_ClaudeStreamFilter` and local `_ClaudeStdoutCollector` broken on oversized `user` lines, and splits command-end collection across two paths instead of keeping `collect_commands(events)` as the single source of truth. Not recommended.

### Option C: Raise the per-line buffer cap for `user` lines and use `json.loads`

- **[Reasoning]** Buffer `user` lines up to a larger fixed cap (e.g. 64 MiB) before running `json.loads` and discarding `content`.
- **Pros**: Minimal code change.
- **Cons**: Fails with `NO_RESULT` on any line larger than the new cap, and holds that larger cap in memory on both host and Mac, violating the fixed small memory bound regardless of line length. Not recommended.

---

## 5. Files, tests, and what is left out of a later code piece

### 5.1 Files a later code piece would write

1. [tools/llmtool/llmtool/claude_run_commands.py](../../tools/llmtool/llmtool/claude_run_commands.py): add `OversizedUserResultScanner` (bounded streaming JSON scanner for oversized `user` lines) and a source-export helper for the host script.
2. [tools/llmtool/llmtool/remote_run_process.py](../../tools/llmtool/llmtool/remote_run_process.py): inject the scanner into `_REMOTE_SCRIPT_TEMPLATE` and wire it into both the host `_ClaudeStreamFilter` and the Mac `_ClaudeStreamFilter`.
3. [tools/llmtool/llmtool/developer_routes/claude.py](../../tools/llmtool/llmtool/developer_routes/claude.py): wire `OversizedUserResultScanner` into `_ClaudeStdoutCollector`.
4. Test files (extending existing suites or adding a dedicated test module):
   - [tools/llmtool/tests/test_claude_host_commands_4139.py](../../tools/llmtool/tests/test_claude_host_commands_4139.py) (or a new `tools/llmtool/tests/test_oversized_command_result_4151.py`)
   - [tools/llmtool/tests/test_claude_route_stream_cap_3484.py](../../tools/llmtool/tests/test_claude_route_stream_cap_3484.py)
   - [tools/llmtool/tests/test_remote_claude_stream_bound_3718.py](../../tools/llmtool/tests/test_remote_claude_stream_bound_3718.py)

### 5.2 Tests needed from a recorded stream

Using synthetic, non-secret command and output payloads (Owner #763 A), tested across the host filter (via the stand-in sandbox), Mac `_ClaudeStreamFilter`, and `_ClaudeStdoutCollector` + `ClaudeRoute.parse_output`:

1. **Oversized `user` `tool_result` recovery**:
   - `is_error: false` (`SUCCEEDED`), `is_error: true` (`FAILED`), and `is_error` omitted (`ENDED`) with oversized `"content"` exceeding `max_bytes`, both when `is_error` appears **before** `"content"` and when `is_error` appears **after** `"content"`.
   - Verify `developer.commands` records the true end state (not `NO_RESULT`), `"content"` is absent from the kept stream, and `len(out) <= max_bytes`.
2. **Chunk-boundary splits**:
   - Feed the oversized line in small chunks splitting across `max_bytes`, mid-key, mid-`tool_use_id`, mid-`is_error`, and escaped quotes/backslashes inside `"content"`.
3. **PR 4181 finding 1 (flag tied to wrong block)**:
   - Multiple `tool_result` blocks in one oversized `user` line where one block has `is_error: true` and an unknown/missing `tool_use_id` and another has a known `tool_use_id` with `is_error: false` (or omitted).
   - Nested `tool_result`-shaped JSON inside `"content"` or sibling `"tool_use_result"` object: must not affect the outer `tool_result` block.
4. **PR 4181 finding 2 (bounded memory on dropped input)**:
   - Multi-megabyte oversized `user` line (and multiple consecutive oversized lines) under a small `max_bytes` (e.g. `4096`): assert `_line_buf` stays `<= max_bytes + 1`, scanner token/stack state stays within the stated fixed limits, and kept output still raises `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE` when compact kept lines themselves exceed `max_bytes`.
   - Deeply nested JSON (`depth > MAX_SCAN_DEPTH`) or overlong key/string in an oversized `user` line does not grow memory past the bound.
5. **PR 4181 finding 3 (non-result events not read as results)**:
   - Oversized `system` line containing `tool_result`-shaped JSON is dropped completely.
   - Oversized `user` line with duplicate `"type"` key, invalid JSON constant, or EOF before `\n` emits nothing.
6. **Unchanged `commands=False` behaviour**:
   - When `commands=False`, oversized `user` lines are still dropped completely as on `main`.

### 5.3 What is left out

- Oversized `assistant` lines and oversized `result` lines (still refused with `_ClaudeStreamTooLarge` / `ROUTE_OUTPUT_TOO_LARGE`).
- Other routes (`_OpenCodeStreamFilter`, AGY, Codex, `gw-agent`).
- Any change to `MAX_STDOUT_BYTES` (5 MiB), `MAX_COMMANDS` (64), `MAX_COMMAND_CHARS` (256), `MAX_TOOL_USE_ID_CHARS` (128), `task_store.py`, or `collect_commands` semantics.
