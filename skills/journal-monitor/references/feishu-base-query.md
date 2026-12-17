# Feishu Base query workflow

Use this reference when the user supplies a Feishu Wiki, Base, or table link as the source of submission records.

## Resolve and read the supplied source

1. Use `lark-cli` as the signed-in user (`--as user`) and follow the installed Lark CLI skill instructions. Do not switch to bot identity to work around a permission failure.
2. Resolve the exact link supplied in this turn:

   ```powershell
   lark-cli base +url-resolve --url "<user-provided-link>" --as user --format json
   ```

   A Wiki shortcut may resolve to a `bitable` Base token. Inspect its tables and identify the intended submissions table by its title and fields; do not infer table IDs.
3. Read the table schema with `base +field-list`. Read records with `base +record-list`, projecting only fields needed for selection and query. Follow `has_more`/`next_offset` when present.
4. Keep credentials in process memory only. Avoid terminal output, NDJSON artifacts, debug dumps, and reports containing account values. If a CLI command materializes an NDJSON file containing credentials, restrict its lifetime, read it locally without displaying credential values, and remove both data and manifest as soon as extraction finishes.
5. Map Feishu fields to the runtime record model:

   | Feishu field | Runtime use |
   | --- | --- |
   | 稿件编号 | Manuscript ID |
   | 标题 | Match title |
   | 投稿期刊 | Adapter routing |
   | 当前阶段 | Skip draft / not-yet-submitted records |
   | 账号 | Login email or username |
   | 密码 | Login password |
   | 系统稿号（if present） | Preferred portal-side match key |
   | 是否需要状态查询 (if present and populated) | Explicit opt-out / opt-in |

6. Some Bases store email account fields as hyperlinks or rich-text values. Normalize the actual cell value to the address without printing it. Preserve the password exactly.
7. A blank query formula or missing query flag means “unspecified”; do not interpret it as false. When no explicit opt-in/out field is populated, use the user's request scope plus the established skip rules.
8. Skip unsupported journals and incomplete or ambiguous records with a non-secret reason. Never guess a system ID or infer a portal status.

## Run and optional report

Pass mapped records in memory to the existing portal adapters; do not round-trip the Feishu credentials through a workbook, command-line argument, environment file, HTML report, screenshot filename, or persistent browser profile. Keep the existing browser split: SR uses Playwright; IEEE Access and Frontiers use Selenium.

Do not generate a report unless requested. When requested, merge results into the one shared daily HTML at `evidence/reports/journal_status_report_YYYY-MM-DD.html` using `status_report.write_html_report`; embed and caption screenshots by journal and manuscript ID. Preserve raw evidence screenshots in the per-manuscript evidence folder.

Stop the affected account's run if a portal requests CAPTCHA, MFA, identity verification, or denies access. Do not evade the challenge, reuse another author's session, or continue blind retries.

## Table values observed in the provided Journal Exploration Base

The observed Base's `投稿表格` table includes `稿件编号`, `标题`, `投稿期刊`, `当前阶段`, `账号`, `密码`, `最新更新日期`, `状态历史记录`, and `查询证据`. Its `是否需要状态查询` formula previously returned empty for all rows during inspection; treat that as unset until the formula is corrected or populated. This is a source-specific observation, not a universal schema assumption.

The `查询证据` field is an attachment field. Attaching screenshots and updating `当前阶段`, `最新更新日期`, or `状态历史记录` are separate write operations; do not perform either as part of a read-only query request.

## Current source inspection (2026-12-16)

The earlier supplied Wiki link resolved to the `期刊探索中心` Base and its `投稿表格` table. A direct read on 2026-12-16 returned 28 nonblank records; this is a historical observation and does not describe other links. The table contained:

- 2 `Scientific Reports` rows, both with title and login fields populated.
- 15 `Access` rows; 5 were marked `待投稿` and 2 lacked a title.
- No `Frontiers` rows.
- The `是否需要状态查询` formula returned blank for all rows.

The table also contains 11 records for other journals (PLOS One, BMC, PeerJ). This manual entry point reads Feishu directly and routes only SR, Access, and Frontiers. Under current skip rules, up to 10 records appear eligible by journal and phase (2 SR and 8 Access); two Access rows lacking both title and a usable system number are skipped. These are source-selection counts, not completed portal queries.

Use `python query_feishu.py --source-url "<current link>"` for a manual Base query, or pass repeated `--id` options to limit it. Credentials remain in process memory. A report is optional via `--report`. This Base command does not write query results back; regular Feishu spreadsheets use `query_feishu_sheet.py` when status/evidence writeback is explicitly requested.
