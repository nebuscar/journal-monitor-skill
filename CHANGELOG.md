# Changelog

## Unreleased

- Standardized exception registration to three fixed Chinese labels:
  `无法登录`, `无法查询`, and `其他异常`. Specific diagnostics remain separate.
- Added shared registration fields to public query results and used the same
  mapping for spreadsheet writeback and optional HTML reports.
- Added optional query remarks for spreadsheet writeback and preserved skipped
  records without replacing their status, query date or evidence.

## 2026-12-30

- Fixed PeerJ submission discovery so action links such as `Finalize & submit`
  and `/validate/` are not treated as separate manuscripts.
- A PeerJ account with one manuscript can now be matched by account when the
  dashboard also contains manuscript action links.
