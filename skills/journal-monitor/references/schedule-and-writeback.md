# Recurring checks and Feishu writeback

Use this reference when the user asks to set the recurring query interval, enable/disable a schedule, or write query results back to Feishu.

## Schedule configuration

The current Windows regular-spreadsheet workflow has a native scheduler in `schedule_queries.py`. It uses the existing authorized source and writeback columns, not a separate Codex reminder. When the user asks to schedule the established workflow, configure and enable it, then verify `status`; do not ask again for authorization that is already present.

```powershell
.\.venv\Scripts\python.exe schedule_queries.py configure --source-url "<authorized regular-sheet URL>" --sheet "投稿" --time "09:00"
.\.venv\Scripts\python.exe schedule_queries.py enable
.\.venv\Scripts\python.exe schedule_queries.py status
```

The timezone is `Asia/Shanghai`. Registration starts at the next future occurrence, uses the current Windows user without storing a password, and does not start an immediate query. The machine must be on and the user logged in. Missed runs are not caught up, overlapping scheduled runs are ignored, and execution is limited to two hours. `disable` pauses the task; `configure` followed by `enable` updates the time. Report the actual `enabled` and `next_run_time` fields, not the saved config alone.

The runner reads current sheet credentials only through `query_feishu_sheet.py`, overwrites only eligible rows' query date/status/evidence, and does not generate HTML or start a Codex turn. Config lives in ignored `.journal-monitor/schedule.json`; scheduler execution receipts in `.journal-monitor/schedule_runs/`; query metrics in `evidence/runs/`.

Already rejected rows are skipped by default before portal login and retain all prior output cells. Count them separately in metrics. Matching is on explicit final rejection labels, not substrings; accepted, withdrawn, uncertain or negated statuses are not rejected by this rule. It applies to local workbook, Base and regular-sheet query entry points. `--include-rejected` is an explicit manual override; a source status change also restores eligibility.

Before activation, establish:

- Exact Feishu Base URL and target table.
- Supported journals and record-selection rules.
- Recurrence and timezone (use the user's current local timezone; the observed Base reports `Asia/Shanghai`).
- Start time/date and whether a manual first run is requested.
- Execution host and required availability (local Windows machine, GitHub Actions, or another user-approved host).
- Whether the job should only create the shared daily HTML, or also write status and evidence to Feishu.
- Stop behavior for CAPTCHA, MFA, access denial, missing credentials, duplicate IDs, and unknown statuses.

Keep a manual invocation path available. Make the schedule easy to pause and inspect. Do not activate a schedule that depends on an interactive desktop being open unless the user selected that host and understands that it must be online. Do not move credentials from Feishu into a public repository or unencrypted configuration.

## Feishu writeback

The user must explicitly authorize writes to the target Base before changing a record or uploading evidence. Before the first write:

1. Read the current schema and records; retain the exact table ID, record IDs, field IDs, and current values.
2. Prepare a field mapping and a concrete sample payload for user review:
   - `当前阶段`: only recognized portal status mapped to an existing select option.
   - `最新更新日期`: portal-provided status date, not the local query time.
   - `状态历史记录`: append a timestamped line with old value, new value, and evidence reference; do not erase prior text.
   - `查询证据`: upload the journal status screenshot to this attachment field.
3. Keep query time distinct from portal update time. If the Base lacks a query-time field, propose a dedicated field rather than overloading `最新更新日期`.
4. Never write login credentials or full review comments into status/history fields.
5. Treat screenshot upload and record updates as independent operations. Record the upload receipt and returned file token before updating the attachment cell. Verify the final row and attachment presence after writing.
6. If a screenshot was not captured, do not claim evidence was attached. If the portal status cannot be mapped safely to an existing select option, leave the status unchanged and report for human review.
7. Do not create fields, formulas, views, automations, or workflow rules without the user's approval of the proposed schema changes.

## Other runtime constraints

The `query_feishu.py` Base entry point is read-only and creates the shared HTML report only with `--report`. The native scheduler currently calls `query_feishu_sheet.py` for regular spreadsheets. Do not describe Base writeback or scheduled workbook/Base queries as supported by this scheduler.

The supplied repository's GitHub Actions schedule is for the older private-repository monitor and environment-secret configuration. It is not a Feishu-connected scheduler for the current `query_workbook.py` flow.
