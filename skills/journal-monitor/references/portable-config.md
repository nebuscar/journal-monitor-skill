# Portable profile configuration

A profile is JSON with `schema_version: 1` and these sections:

```json
{
  "schema_version": 1,
  "name": "my-submissions",
  "source": {
    "type": "workbook",
    "path": "./submissions.xlsx",
    "sheet": "投稿",
    "columns": {
      "manuscript_id": "稿件编号",
      "journal": "投稿期刊",
      "email": "邮箱",
      "password": "密码",
      "title": "标题",
      "system_number": "系统稿号",
      "status": "状态",
      "query_date": "查询日期",
      "evidence": "证据"
    }
  },
  "output": {
    "directory": "./evidence",
    "report": false,
    "writeback": false
  },
  "selection": {"skip_rejected": true, "journals": [], "manuscript_ids": []},
  "schedule": {"time": "09:00", "timezone": "Asia/Shanghai"}
}
```

`feishu_sheet` uses `source.url` and `source.sheet`; `feishu_base` uses `source.url` and `source.table`. Only a regular Feishu sheet accepts `output.writeback=true`. Relative paths are resolved relative to the profile, so each user can place profiles and evidence on any local drive or NAS share.

Never put credentials in a profile. The password column is read at runtime from the source table and is not copied to profile receipts, CSV files, reports or screenshot names.
