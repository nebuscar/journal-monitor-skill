# Regular Feishu spreadsheet query

Use this workflow when the user provides a regular Feishu spreadsheet (not a Base / multidimensional table) as the source and explicitly asks to write the latest query result back.

## Source handling

1. Use the exact spreadsheet or Wiki link from the current request. Run `drive +inspect` to resolve Wiki links; confirm the result is a regular `sheet`.
2. Run `sheets +workbook-info` and select the sheet named by the user. Do not assume the sheet ID or number of tabs.
3. Read only the requested sheet. Detect columns by their header names; do not assume fixed column positions. For credentials, capture CLI output inside the runtime process and never print, persist, or pass credential values as command-line arguments.
4. Support local `.xlsx`, Feishu Base, and regular Feishu spreadsheet as separate source choices. The current entry points are:

   ```powershell
   python query_workbook.py --workbook "<current local .xlsx path>"
   python query_feishu.py --source-url "<current Base/Wiki link>"
   python query_feishu_sheet.py --source-url "<current regular spreadsheet/Wiki link>" --sheet "投稿"
   ```

5. Route supported journals only. Scientific Reports and BMC Psychology, BMC Psychiatry, and BMC Public Health use Springer Nature Profile through Playwright. IEEE Access and Frontiers use Selenium with Microsoft Edge. PLOS ONE and PeerJ adapter work is in progress; verify an actual status and matching evidence before calling a run successful. Unknown journals are marked as not queried. An account verification challenge, access denial, or unresolved manuscript match stops that row; never bypass it.
6. Match table rows by manuscript ID and journal together. A duplicate pair is ambiguous. The same manuscript ID appearing under different journals remains eligible for separate queries.

Use repeatable `--journal` filters to limit the selected IDs to their intended journals, for example `python query_feishu_sheet.py --source-url "<current regular spreadsheet/Wiki link>" --sheet "投稿" --id F1674-2 --journal "IEEE Access"`; `Access` and `IEEE Access` are equivalent aliases, and `--skip-journal` is applied afterward.

Before portal login, exclude rows whose existing status is an explicit final rejection label or a withdrawn label. This applies to ID/journal-filtered queries too. Preserve their date, status and evidence, log them separately as `skipped_rejected` or `skipped_withdrawn`, and do not assign fresh query timestamps. `--include-rejected` can recheck rejected records when explicitly requested; withdrawn rows remain skipped. Shared predicates in `submission_rules.py` apply to workbook, Base and regular-sheet queries.

## Status and screenshot writeback

Writeback is limited to the `查询日期`, `状态`, and `证据` columns on the selected sheet. Never modify source fields or another sheet.

Each run saves `run_metrics.json` and `record_costs.csv` under `evidence/runs/<run timestamp>/`. Use these for query and registration batch timestamps, wall-clock durations, queue times, and Python main-process CPU time. Screenshot timestamps come from filesystem modification times. CPU excludes browser/driver/CLI child processes. When local Codex counters exist, token usage is a snapshot for the current conversation request and its newly created direct subagents; overlapping snapshots from retries must not be summed. If counters are unavailable, retain that limitation and never fabricate tokens or currency costs. Do not add cost columns to the source sheet without a request to change its schema.

1. Finish the queries and confirm the source row identities still match before writing results.
2. Write the current Beijing execution date to `查询日期` in `YYYYMMDD` format, for example `20261216`. This field records when the check ran.
3. Directly overwrite `状态` with the latest result or a clear non-query or failure reason. Date and status cells do not need to be cleared first.
4. Replace the corresponding `证据` cell with the new per-manuscript screenshot. Successful evidence must show the opened manuscript detail page in a viewport screenshot. Identify failure screenshots as diagnostic evidence and pair them with the failure reason. If no new screenshot exists, write an empty evidence value so an old image is not presented as evidence for the current check. Keep the local evidence copy and its manuscript ID and timestamp.
5. Read back the written range and confirm every query date, status value, and screenshot embed. If verification fails, stop and report it; do not blindly repeat the whole write.

For SR or BMC rows lacking both a title and a portal-side manuscript number, a status can be assigned from Springer Nature Profile only if the login email occurs once for that journal in the selected sheet and that account shows exactly one submission for the target journal. Otherwise mark the row unresolved.

Frontiers uses the current unified `Assignments` UI, which includes author submissions. Query both current and completed assignments; completed submissions are in `Past Assignments`. The adapter reads the same authenticated `/v2/projects` endpoint as the UI, admits only `authoring` records, then opens the real detail panel and confirms its ID, title, journal and stage. Prefer the normal Review Forum screenshot when that page independently confirms the same manuscript and stage. A zero count after a failed API request is not an empty author account.

When a Frontiers row lacks a title and system number, require one table row for that account/journal and one authoring manuscript for the target journal. If several manuscripts remain, an earlier successful title match with an existing detail screenshot may identify the target on this computer; always obtain its status again from the live portal. Moving to another computer requires preserving those identity artifacts or supplying the title/system number in the input table. Never reuse the old status.

Independent Frontiers accounts use at most three isolated Edge sessions concurrently. Browser drivers and cookies are never shared between those sessions.

For PeerJ, read the explicit `Status` header without appending its neighboring `Type` and `Journal` values. PLOS ONE must wait for the actual Editorial Manager list table after navigation. Completed PLOS ONE submissions may offer `View Decision Letter` rather than a status-detail link: treat its screenshot as decision-letter evidence, verify manuscript ID, title, explicit decision and the date against the latest disposition in the list, and state that evidence type in the result. A PDF `View Submission` action is not a manuscript status detail page.

Pass all eligible Access records to the Access adapter together so it can group them by login account. When a row has no title or portal-side manuscript number, an account-based match requires one record for that email in the full source sheet, plus one identifiable manuscript confirmed by the dashboard's four counters and its distinct card link. Open and confirm the detail page when the portal allows it. If the external detail handoff is rejected, the exact card's `dashboard_only` result and `_dashboard.png` viewport are valid Access evidence for this workflow. Runs with `--id` or `--journal` write both successful detail results and dashboard-only results when the corresponding evidence file exists; failed or unevidenced results preserve their prior cells.

For Access cards with a `draft-UUID` and a `Complete Submission` action, preserve the exact visible workflow text. `Awaiting Corrected Submission` means a corrected submission is awaited and does not establish that the manuscript was never submitted. A card screenshot without opened details is `dashboard_only`; do not click `Complete Submission` or report detail-query success.

HTML reports are optional. Add `--report` only when requested; the single combined report embeds screenshots and covers all journals included in that run.
