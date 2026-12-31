"""Read submission records from a user-authorized Feishu Base via lark-cli.

The CLI response can contain login credentials. Keep it inside this process:
never log command output, serialize records, or include credentials in errors.
This module is read-only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from submission_workbook import (
    RowIssue, SubmissionRecord, resolve_header_columns, validate_column_mapping,
)


DEFAULT_TABLE_NAME = "投稿表格"
PAGE_SIZE = 200
FIELD_ALIASES = {
    "manuscript_id": ("稿件编号", "内部稿件编号"),
    "title": ("标题", "稿件标题"),
    "journal": ("投稿期刊", "目标期刊", "期刊"),
    "phase": ("当前阶段", "阶段", "phase", "currentphase"),
    "status": ("稿件查询状态", "当前状态", "状态", "status", "currentstatus"),
    "email": ("账号", "投稿邮箱", "邮箱", "登录邮箱"),
    "password": ("密码", "登录密码"),
    "system_number": ("系统稿号", "投稿系统稿号", "投稿系统编号"),
    "query_enabled": ("是否需要状态查询", "需要查询"),
}


class FeishuReadError(RuntimeError):
    """A safe-to-display Feishu read failure that contains no credentials."""


@dataclass(frozen=True)
class FeishuSource:
    base_token: str = field(repr=False)
    table_id: str = field(repr=False)
    table_name: str
    records: list[SubmissionRecord]
    issues: list[RowIssue]


def _cli_prefix() -> list[str]:
    """Find lark-cli without shell interpolation."""
    if os.name == "nt":
        shim = shutil.which("lark-cli.cmd")
        node = shutil.which("node")
        if shim and node:
            script = Path(shim).resolve().parent / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
            if script.is_file():
                return [node, str(script)]
    executable = shutil.which("lark-cli")
    if executable:
        return [executable]

    script = shutil.which("lark-cli.ps1")
    if not script and os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidate = Path(appdata) / "npm" / "lark-cli.ps1"
            if candidate.is_file():
                script = str(candidate)
    if script:
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            raise FeishuReadError("找到了 lark-cli.ps1，但当前环境未找到 PowerShell。")
        return [powershell, "-NoProfile", "-NonInteractive", "-File", script]

    raise FeishuReadError("当前运行环境未找到 lark-cli；请在安装并登录 CLI 的环境中运行。")


def _call_cli(arguments: list[str]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            [*_cli_prefix(), *arguments, "--as", "user", "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FeishuReadError("飞书读取超时；未输出 CLI 响应内容。") from exc
    except OSError as exc:
        raise FeishuReadError("无法启动 lark-cli；请检查本机 CLI 安装。") from exc

    if completed.returncode:
        # CLI stderr/stdout can contain user data; do not echo it.
        raise FeishuReadError(
            f"飞书只读请求失败（CLI 退出码 {completed.returncode}）；"
            "请检查用户身份、资源权限或 lark-cli 授权。"
        )
    try:
        response = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise FeishuReadError("飞书 CLI 返回格式无法识别；响应未显示或保存。") from exc
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise FeishuReadError("飞书 CLI 未确认读取成功；响应未显示或保存。")
    return response


def _data(response: dict[str, Any]) -> dict[str, Any]:
    value = response.get("data")
    return value if isinstance(value, dict) else {}


def _resolve_base(source_url: str) -> str:
    response = _call_cli(["base", "+url-resolve", "--url", source_url])
    data = _data(response)
    token = data.get("base_token")
    resource_type = data.get("resource_type")
    if not token or resource_type != "bitable":
        raise FeishuReadError("所给链接没有解析为可读的飞书多维表格。")
    return str(token)


def _resolve_table(base_token: str, table_name: str) -> tuple[str, str]:
    response = _call_cli([
        "base", "+base-block-list", "--base-token", base_token, "--type", "table",
    ])
    blocks = _data(response).get("blocks")
    if not isinstance(blocks, list):
        raise FeishuReadError("无法读取多维表格中的数据表列表。")

    exact = [
        block for block in blocks
        if isinstance(block, dict) and str(block.get("name", "")).strip() == table_name
    ]
    if len(exact) != 1:
        available = [
            str(block.get("name", ""))
            for block in blocks
            if isinstance(block, dict) and block.get("name")
        ]
        if not exact:
            raise FeishuReadError(
                f"未找到名为“{table_name}”的数据表；当前表名："
                + ("、".join(available) or "无法读取")
            )
        raise FeishuReadError(f"“{table_name}”匹配到多个数据表，无法安全选择。")
    return str(exact[0]["id"]), str(exact[0].get("name") or table_name)


def _field_names(base_token: str, table_id: str) -> list[str]:
    response = _call_cli([
        "base", "+field-list", "--base-token", base_token, "--table-id", table_id,
    ])
    fields = _data(response).get("fields")
    if not isinstance(fields, list):
        raise FeishuReadError("无法读取投稿表字段结构。")
    return [
        str(item.get("name", ""))
        for item in fields
        if isinstance(item, dict) and item.get("name")
    ]


def _query_cells(base_token: str, table_id: str, field_names: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        args = [
            "base", "+record-list", "--base-token", base_token,
            "--table-id", table_id, "--limit", str(PAGE_SIZE),
            "--offset", str(offset), "--format", "json",
        ]
        for field_name in field_names:
            args.extend(["--field-id", field_name])
        response = _call_cli(args)
        data = _data(response)
        matrix = data.get("data")
        returned_fields = data.get("fields")
        record_ids = data.get("record_id_list")
        if not isinstance(matrix, list) or not isinstance(returned_fields, list):
            raise FeishuReadError("投稿表记录格式无法识别。")
        if len(matrix) != len(record_ids or []):
            raise FeishuReadError("飞书记录 ID 与内容数量不一致；已停止读取。")

        for index, cells in enumerate(matrix):
            if not isinstance(cells, list):
                continue
            values = {
                str(name): cells[position] if position < len(cells) else None
                for position, name in enumerate(returned_fields)
            }
            rows.append({
                "record_id": str(record_ids[index]),
                "values": values,
            })

        has_more = bool(data.get("has_more"))
        if not has_more:
            break
        next_offset = data.get("next_offset")
        if next_offset is None or int(next_offset) <= offset:
            raise FeishuReadError("飞书分页游标无效；已停止读取，避免漏行。")
        offset = int(next_offset)
    return rows


def _plain_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
        # CLI may render URL text cells as Markdown links. Prefer visible text
        # while retaining ordinary non-link strings unchanged.
        if text.startswith("[") and "](" in text and text.endswith(")"):
            label, _, target = text[1:].partition("](")
            target = target[:-1]
            if label.strip():
                return label.strip()
            return target.removeprefix("mailto:")
        return text
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return " ".join(filter(None, (_plain_text(item) for item in value)))
    if isinstance(value, dict):
        for key in ("text", "name", "value", "url"):
            if key in value:
                return _plain_text(value[key])
    return ""


def _field_value(values: dict[str, Any], canonical: str) -> Any:
    for alias in FIELD_ALIASES[canonical]:
        if alias in values:
            return values[alias]
    return None


def _flag_value(value: Any) -> bool | None:
    normalized = _plain_text(value).casefold()
    if not normalized:
        return None
    if normalized in {"是", "需要", "yes", "true", "1", "y"}:
        return True
    if normalized in {"否", "不需要", "no", "false", "0", "n"}:
        return False
    return None


def read_feishu_submissions(
    source_url: str,
    table_name: str = DEFAULT_TABLE_NAME,
    column_mapping: dict[str, str] | None = None,
) -> FeishuSource:
    """Read one Base table into memory; credentials are never returned by repr."""
    mapping = validate_column_mapping(column_mapping, FIELD_ALIASES)
    base_token = _resolve_base(source_url)
    table_id, actual_table_name = _resolve_table(base_token, table_name)
    available_fields = _field_names(base_token, table_id)
    field_indices = resolve_header_columns(available_fields, FIELD_ALIASES, mapping)
    if not set(mapping).issubset(field_indices):
        raise FeishuReadError("显式映射的列不存在于所选数据表中。")
    selected_fields = list(dict.fromkeys(available_fields[i] for i in field_indices.values()))
    if not {"manuscript_id", "journal", "email", "password"} <= set(field_indices):
        raise FeishuReadError("目标表缺少稿件编号或投稿期刊字段。")

    records: list[SubmissionRecord] = []
    issues: list[RowIssue] = []
    for row_number, row in enumerate(
        _query_cells(base_token, table_id, selected_fields),
        start=1,
    ):
        values = row["values"]
        def get(field):
            index = field_indices.get(field)
            return values.get(available_fields[index]) if index is not None else None
        manuscript_id = _plain_text(get("manuscript_id"))
        title = _plain_text(get("title"))
        journal = _plain_text(get("journal"))
        phase = _plain_text(get("status")) or _plain_text(get("phase"))
        email = _plain_text(get("email"))
        password_value = get("password")
        password = "" if password_value is None else str(password_value)
        system_number = _plain_text(get("system_number"))
        query_raw = get("query_enabled")
        query_enabled = _flag_value(query_raw)

        if not manuscript_id and not journal and not title:
            continue
        if not manuscript_id:
            issues.append(RowIssue(row_number, "missing_manuscript_id", "缺少稿件编号"))
            continue
        if not journal:
            issues.append(RowIssue(row_number, "missing_journal", "缺少投稿期刊", manuscript_id))
        if not title:
            issues.append(RowIssue(row_number, "missing_title", "缺少稿件标题", manuscript_id))
        if not email or not password:
            issues.append(RowIssue(row_number, "missing_credentials", "缺少登录账号或密码", manuscript_id))
        if query_raw is not None and _plain_text(query_raw) and query_enabled is None:
            issues.append(RowIssue(row_number, "invalid_query_flag", "状态查询标记无法识别", manuscript_id))

        records.append(SubmissionRecord(
            row_number=row_number,
            manuscript_id=manuscript_id,
            title=title,
            journal=journal,
            phase=phase,
            email=email,
            password=password,
            system_number=system_number,
            query_enabled=query_enabled,
        ))

    return FeishuSource(
        base_token=base_token,
        table_id=table_id,
        table_name=actual_table_name,
        records=records,
        issues=issues,
    )


def normalize_table_text(base_token: str, table_id: str) -> dict[str, int]:
    """Remove link markup from text columns without changing other field types."""
    import re
    fields = _data(_call_cli([
        "base", "+field-list", "--base-token", base_token, "--table-id", table_id,
    ]))["fields"]
    text_fields = [item for item in fields if item.get("type") == "text"]
    rows = _query_cells(base_token, table_id, [item["name"] for item in text_fields])
    updates = {}
    changed_cells = 0
    pattern = re.compile(r"\[([^\]\n]*)\]\(([^\s]+)\)")
    for row in rows:
        patch = {}
        for item in text_fields:
            value = row["values"].get(item["name"])
            if not isinstance(value, str):
                continue
            plain = pattern.sub(lambda m: m.group(1) or m.group(2).removeprefix("mailto:"), value)
            if plain != value:
                patch[item["id"]] = plain
        if patch:
            updates[row["record_id"]] = patch
            changed_cells += len(patch)
    entries = list(updates.items())
    for start in range(0, len(entries), 200):
        _call_cli([
            "base", "+record-batch-update", "--base-token", base_token,
            "--table-id", table_id, "--json",
            json.dumps({"update_records": dict(entries[start:start + 200])}, ensure_ascii=True),
        ])
    return {"rows": len(rows), "updated_rows": len(updates), "updated_cells": changed_cells}
