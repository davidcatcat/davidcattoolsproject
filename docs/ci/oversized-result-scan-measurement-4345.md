# Oversized User Result Scanner Measurement (#4345)

Measured on 2026-12-18 on the remote run host of the OpenCode Developer place, using the host's Python 3.9.25.

## What was measured and how

`OversizedUserResultScanner` from `tools/llmtool/llmtool/oversized_result_scan.py` was timed on synthetic user stream-json lines. Each line was one compact JSON object with `type` `user`, a `message.content` array holding a single `tool_result` block with the synthetic id `toolu_cmd_1`, a plain ASCII `content` padding string, `is_error` false, and a trailing newline. Each line was sized to an exact byte length: 1 MiB (1,048,576 bytes), 2 MiB (2,097,152 bytes), 4 MiB (4,194,304 bytes), 5 MiB (5,242,880 bytes), 6 MiB (6,291,456 bytes), and 8 MiB (8,388,608 bytes).

The stream bound used by the remote Claude stream filters is 5 MiB: `MAX_STDOUT_BYTES = 5 * 1024 * 1024` (5,242,880 bytes) in `tools/llmtool/llmtool/developer_routes/base.py`. `tools/llmtool/llmtool/remote_developer_run.py` sets `_DEFAULT_MAX_STDOUT_BYTES` to that value and passes it as the default `max_stdout_bytes` of `run_remote_developer`. `tools/llmtool/llmtool/remote_run_process.py` uses the same default for `max_stdout_bytes` and constructs `_ClaudeStreamFilter` with it; `_ClaudeStreamFilter.feed` bounds `_line_buf` by `max_bytes` and hands an oversized user line to `OversizedUserResultScanner`.

The remote host runner in `tools/llmtool/llmtool/remote_run_process.py` reads CLI stdout with `os.read(..., 8192)` and calls `_ClaudeStreamFilter.feed` with each 8 KiB chunk. The benchmark therefore fed each line to `OversizedUserResultScanner.feed` in 8,192-byte chunks, then called `OversizedUserResultScanner.finish`, with `max_kept_bytes` set to 5,242,880 (matching `_ClaudeStreamFilter` passing `self.max_bytes - self._kept_count` with no earlier kept output). Each size was run 3 times with a fresh scanner, and every run returned the one expected `tool_result` entry. The measuring code ran only in the run directory and is not committed.

## Measured times

Times are wall-clock seconds around the `feed` loop and `finish` call, measured with `time.perf_counter()`.

| Line size | Bytes | Run 1 (s) | Run 2 (s) | Run 3 (s) | Median (s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 MiB | 1,048,576 | 0.717886 | 0.724520 | 0.724465 | 0.724465 |
| 2 MiB | 2,097,152 | 1.439804 | 1.437169 | 1.426782 | 1.437169 |
| 4 MiB | 4,194,304 | 2.829374 | 2.808842 | 2.814945 | 2.814945 |
| 5 MiB (bound) | 5,242,880 | 3.610926 | 3.563954 | 3.516440 | 3.563954 |
| 6 MiB | 6,291,456 | 4.190711 | 4.211372 | 4.279048 | 4.211372 |
| 8 MiB | 8,388,608 | 5.599616 | 5.644936 | 5.627019 | 5.627019 |

The median 3.56 s for a bound-sized line is small next to a Developer run, whose default timeout is 600 seconds (`DEFAULT_TIMEOUT_SECONDS` in `tools/llmtool/llmtool/developer_routes/base.py`).
