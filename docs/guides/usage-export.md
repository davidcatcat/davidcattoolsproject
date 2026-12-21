# Usage export

Read-only per-Task token usage CSV export for one UTC window, implemented in [tools/llmtool/llmtool/usage_export.py](../../tools/llmtool/llmtool/usage_export.py) (`main`, `build_rows`, `record_rows`, `parse_window`, `_make_row`).

The export reads only what is stored on Task records and does not fill gaps.

## Command

```sh
python -m llmtool.usage_export --start YYYY-MM-DDTHH:MM:SSZ --end YYYY-MM-DDTHH:MM:SSZ
```

- `--start T` and `--end T` are required UTC timestamps in `YYYY-MM-DDTHH:MM:SSZ` format (`parse_window`). `--end` must be strictly after `--start`.
- Reads the Task store only through its public `scan_records()` interface (`main`, `build_rows`).
- Writes nothing to the Task store or anywhere else: CSV output goes to stdout and diagnostics go to stderr.
- Every stored usage entry whose own timestamp lies within `[--start, --end]` (both bounds inclusive) becomes one CSV row (`record_rows`). An entry with no timestamp of its own uses its Task record's `updated_at` time.
- Supported roles (`ROLES`): `pm`, `developer`, `reviewer`, `high_debug`.

## CSV row contents

### What a row holds

Each row (`COLUMNS` in `_make_row`) contains:

| Column | Description |
| --- | --- |
| `day` | UTC day (`YYYY-MM-DD`) |
| `task_id` | Task id |
| `role` | Role (`pm`, `developer`, `reviewer`, or `high_debug`) |
| `provider_or_route` | Provider profile or reviewer route |
| `model` | Stored model (`served_model` from usage, or fallback model) |
| `prompt_tokens` | Stored prompt token count |
| `completion_tokens` | Stored completion token count |
| `total_tokens` | Stored total token count |
| `cached_prompt_tokens` | Stored cached prompt token count |
| `reasoning_tokens` | Stored reasoning token count |
| `tool_calls` | Stored tool call count |
| `usage_state` | Usage state (`REPORTED` or `UNKNOWN`) |
| `usage_reason` | Usage reason code |
| `entry_state` | Entry's stored state |

### What a row never holds

A row never carries request or response text, review text, reports, diffs, artifacts, paths, D6 roots, native session ids, account names, or emails.

## Refusals and skipped records

On a whole-command refusal (`main`, `parse_window`, `build_rows`), the command exits with status `2`, writes nothing to stdout, and prints one fixed refusal code alone on stderr:

- `USAGE_EXPORT_ARGS_INVALID` — missing or invalid CLI arguments.
- `USAGE_EXPORT_WINDOW_TIME_INVALID` — `--start` or `--end` is not in `YYYY-MM-DDTHH:MM:SSZ` format.
- `USAGE_EXPORT_WINDOW_ORDER_INVALID` — `--end` is not after `--start`.
- `USAGE_EXPORT_TASK_STORE_UNREADABLE` — `TaskStore` initialization or `scan_records()` failed.

Records that the store refuses to read (or malformed scan entries) are skipped in `build_rows` and counted. When the count is non-zero, `main` prints one line on stderr:

```text
USAGE_EXPORT_SKIPPED_RECORDS=<count>
```

## Known stored-data gaps

The export reports only what is stored on Task records and does not infer or backfill missing fields.

In the first real export (PM summary on [issue #4139 comment c7889296015](https://github.com/davidcatcat/davidcattoolsproject/issues/4139#issuecomment-7889296015), window 13 to 20 Dec), 1,733 rows were exported with two stored-data gaps:

1. **No PM token counts:** Every `pm` row had `usage_state` `UNKNOWN` because no PM counts are stored on Task records.
2. **Missing route on older reviewer claims:** 215 older `reviewer` rows had no `provider_or_route` because older review claims stored none.
