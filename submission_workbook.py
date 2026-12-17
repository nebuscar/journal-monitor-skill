"""Read submission records from a user-supplied workbook.

Credentials are kept on the returned in-memory records only. This module never
logs, serializes, or writes workbook contents.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from openpyxl import load_workbook


@dataclass(frozen=True)
class SubmissionRecord:
    row_number: int
    manuscript_id: str
    title: str
    journal: str
    phase: str
    email: str = field(repr=False)
    password: str = field(repr=False)
    system_number: str = ""
    query_enabled: bool | None = None


@dataclass(frozen=True)
class RowIssue:
    row_number: int | None
    code: str
    message: str
    manuscript_id: str = ""


HEADER_ALIASES = {
    "manuscript_id": {
        "稿件编号", "内部稿件编号", "manuscriptnumber", "internalmanuscriptid",
        "manuscriptcode",
    },
    "title": {"标题", "稿件标题", "论文标题", "title", "manuscripttitle"},
    "journal": {"投稿期刊", "目标期刊", "期刊", "journal", "journalname"},
    "phase": {"当前阶段", "阶段", "currentphase", "phase"},
    "status": {"当前状态", "状态", "currentstatus", "status"},
    "email": {"账号", "邮箱", "投稿邮箱", "登录邮箱", "email", "username", "login"},
    "email_temp": {
        "账号-临时", "临时账号", "邮箱-临时", "临时邮箱", "投稿邮箱-临时",
    },
    "password": {"密码", "登录密码", "password"},
    "password_temp": {"密码-临时", "临时密码", "登录密码-临时"},
    "system_number": {
        "系统稿号", "投稿系统稿号", "投稿系统编号", "系统稿件编号",
        "submissionid", "manuscriptid", "journalmanuscriptid",
    },
    "query_enabled": {"是否需要状态查询", "需要查询", "querystatus", "queryenabled"},
}

REQUIRED_HEADERS = {"manuscript_id", "journal", "email", "password"}
QUERY_TRUE = {"是", "需要", "yes", "true", "1", "y"}
QUERY_FALSE = {"否", "不需要", "no", "false", "0", "n"}


def _normalize_header(value: Any) -> str:
    text = str(value or "").strip().casefold()
    return re.sub(r"[\s_\-—:：/（）()]+", "", text)


_NORMALIZED_ALIASES = {
    canonical: {_normalize_header(alias) for alias in aliases}
    for canonical, aliases in HEADER_ALIASES.items()
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _credential_text(value: Any) -> str:
    """Preserve password whitespace exactly as stored in the workbook."""
    return "" if value is None else str(value)


def _parse_query_enabled(value: Any) -> bool | None:
    text = _text(value).casefold()
    if not text:
        return None
    if text in QUERY_TRUE:
        return True
    if text in QUERY_FALSE:
        return False
    return None


def validate_column_mapping(
    column_mapping: dict[str, str] | None,
    allowed_fields,
) -> dict[str, str]:
    """Validate canonical-to-exact-header mappings before reading source data."""
    if column_mapping is None:
        return {}
    if not isinstance(column_mapping, dict):
        raise ValueError("列映射须为字段名到实际列名的 JSON 对象")
    unknown = set(column_mapping) - set(allowed_fields)
    if unknown:
        raise ValueError("列映射含未知字段：" + "、".join(sorted(unknown)))
    if any(not isinstance(v, str) or not v.strip() for v in column_mapping.values()):
        raise ValueError("列映射的实际列名须为非空文本")
    targets = [v.strip().casefold() for v in column_mapping.values()]
    if len(targets) != len(set(targets)):
        raise ValueError("多个字段不能映射到同一实际列")
    return {key: value.strip() for key, value in column_mapping.items()}


def resolve_header_columns(
    headers: list[Any],
    aliases: dict,
    column_mapping: dict[str, str] | None = None,
) -> dict[str, int]:
    """Resolve explicit names exactly; use aliases only for unmapped fields."""
    mapping = validate_column_mapping(column_mapping, aliases)
    columns: dict[str, int] = {}
    texts = [_text(value) for value in headers]
    for canonical, names in aliases.items():
        if canonical in mapping:
            matches = [i for i, value in enumerate(texts) if value == mapping[canonical]]
        else:
            normalized = {_normalize_header(name) for name in names}
            matches = [i for i, value in enumerate(texts) if _normalize_header(value) in normalized]
        if len(matches) == 1:
            columns[canonical] = matches[0]
        elif len(matches) > 1:
            raise ValueError(f"字段 {canonical} 对应多个列，无法唯一识别")
    return columns


def _find_header_row(workbook, sheet_name: str | None = None,
                     column_mapping: dict[str, str] | None = None) -> tuple[Any, int, dict[str, int]] | None:
    mapping = validate_column_mapping(column_mapping, HEADER_ALIASES)
    sheets = workbook.worksheets
    if sheet_name:
        sheets = [sheet for sheet in sheets if sheet.title == sheet_name]
        if len(sheets) != 1:
            raise ValueError("找不到唯一的指定工作表")
    for sheet in sheets:
        for row_number, values in enumerate(
            sheet.iter_rows(min_row=1, max_row=min(sheet.max_row or 1, 10), values_only=True),
            start=1,
        ):
            columns = resolve_header_columns(list(values), HEADER_ALIASES, mapping)
            if REQUIRED_HEADERS.issubset(columns) and set(mapping).issubset(columns):
                return sheet, row_number, columns
    return None


def read_submission_workbook(
    path: Path,
    sheet_name: str | None = None,
    column_mapping: dict[str, str] | None = None,
) -> tuple[list[SubmissionRecord], list[RowIssue]]:
    """Load records and non-secret row issues from an XLSX workbook."""
    workbook_path = Path(path).expanduser()
    if not workbook_path.is_file():
        raise FileNotFoundError("工作簿路径不存在或不是文件")
    if workbook_path.suffix.casefold() != ".xlsx":
        raise ValueError("仅支持 .xlsx 工作簿")

    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        # Some exported workbooks have a stale worksheet <dimension> such as
        # A1 even though sheetData contains many cells. ReadOnlyWorksheet trusts
        # that hint and would otherwise silently truncate the table.
        for sheet in workbook.worksheets:
            sheet.reset_dimensions()

        located = _find_header_row(workbook, sheet_name, column_mapping)
        if located is None:
            raise ValueError("未找到所需表头或显式映射列；需稿件编号、期刊、账号和密码")
        sheet, header_row, columns = located
        records: list[SubmissionRecord] = []
        issues: list[RowIssue] = []

        for row_number, values in enumerate(
            sheet.iter_rows(min_row=header_row + 1, values_only=True),
            start=header_row + 1,
        ):
            if not any(value is not None and str(value).strip() for value in values):
                continue

            def get(field: str) -> str:
                index = columns.get(field)
                return _text(values[index]) if index is not None and index < len(values) else ""

            manuscript_id = get("manuscript_id")
            if not manuscript_id:
                issues.append(RowIssue(row_number, "missing_manuscript_id", "缺少稿件编号"))
                continue

            email = get("email") or get("email_temp")
            password_index = columns["password"]
            password_value = (
                values[password_index] if password_index < len(values) else None
            )
            if not _text(password_value) and "password_temp" in columns:
                temp_password_index = columns["password_temp"]
                password_value = (
                    values[temp_password_index]
                    if temp_password_index < len(values)
                    else None
                )
            password = _credential_text(password_value)
            title = get("title")
            journal = get("journal")
            phase = get("status") or get("phase")
            system_number = get("system_number")
            query_value = values[columns["query_enabled"]] if "query_enabled" in columns and columns["query_enabled"] < len(values) else None
            query_enabled = _parse_query_enabled(query_value)

            if not title:
                issues.append(RowIssue(row_number, "missing_title", "缺少稿件标题", manuscript_id))
            if not journal:
                issues.append(RowIssue(row_number, "missing_journal", "缺少投稿期刊", manuscript_id))
            if not email or not password:
                issues.append(RowIssue(row_number, "missing_credentials", "缺少登录账号或密码", manuscript_id))
            if query_value is not None and _text(query_value) and query_enabled is None:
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

        id_counts = Counter((record.manuscript_id.casefold(), _normalize_header(record.journal)) for record in records)
        for record in records:
            if id_counts[(record.manuscript_id.casefold(), _normalize_header(record.journal))] > 1:
                issues.append(RowIssue(
                    record.row_number,
                    "duplicate_manuscript_id",
                    "工作簿中存在重复稿件编号，该编号不会自动查询",
                    record.manuscript_id,
                ))
        return records, issues
    finally:
        workbook.close()
