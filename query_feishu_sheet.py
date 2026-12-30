"""Query a regular Feishu spreadsheet and overwrite its status/evidence cells.

The spreadsheet URL is supplied for each run. Credentials are read from the
sheet into process memory and are never included in command output or reports.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict

from frontiers_portal import query_frontiers_records
from ieee_access_portal import QueryResult, query_access_records
from submission_workbook import SubmissionRecord, resolve_header_columns, validate_column_mapping
from submission_rules import is_rejected_status, is_withdrawn_status


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_EVIDENCE_ROOT = PROJECT_DIR / "evidence"
BEIJING = timezone(timedelta(hours=8))
JOURNAL_ALIASES = {
    "manuscript_id": {"稿件编号", "内部稿件编号", "manuscriptnumber", "internalmanuscriptid"},
    "journal": {"投稿期刊", "目标期刊", "期刊", "journal", "journalname"},
    "email": {"账号", "邮箱", "投稿邮箱", "登录邮箱", "email", "username", "login"},
    "password": {"密码", "登录密码", "password"},
    "title": {"标题", "稿件标题", "论文标题", "title", "manuscripttitle"},
    "system_number": {"系统稿号", "投稿系统稿号", "投稿系统编号", "submissionid", "manuscriptid"},
    "phase": {"当前阶段", "当前状态", "阶段", "phase", "currentphase"},
    "status": {"状态", "status", "当前状态"},
    "evidence": {"证据", "截图", "evidence", "screenshot"},
    "query_date": {"查询日期", "查询时间", "querydate", "querytime", "checkedat"},
}


class FeishuSheetError(RuntimeError):
    """Safe, user-facing spreadsheet adapter error."""


def _normalize(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


def _cli_json(*args: str, cwd: Path | None = None) -> dict:
    command = ["lark-cli", *args, "--format", "json"]
    if sys.platform == "win32":
        shim = shutil.which("lark-cli.cmd")
        node = shutil.which("node")
        if shim and node:
            cli_script = (
                Path(shim).resolve().parent
                / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
            )
            if cli_script.is_file():
                command = [node, str(cli_script), *args, "--format", "json"]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            cwd=cwd or PROJECT_DIR,
        )
    except OSError as exc:
        raise FeishuSheetError("找不到 lark-cli；请先安装并登录飞书 CLI。") from exc
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise FeishuSheetError("飞书 CLI 返回内容无法解析；未输出原始内容。") from exc
    if completed.returncode or payload.get("ok") is not True:
        raise FeishuSheetError("飞书表格读取或写入失败；请检查权限、链接与 CLI 提示。")
    return payload.get("data", {})


def _column_name(index: int) -> str:
    name = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _find_column(headers: list[str], field: str) -> int | None:
    aliases = {_normalize(alias) for alias in JOURNAL_ALIASES[field]}
    for index, header in enumerate(headers):
        if _normalize(header) in aliases:
            return index
    return None


def _read_sheet(
    source_url: str,
    sheet_name: str,
    column_mapping: dict[str, str] | None = None,
    require_outputs: bool = True,
) -> tuple[str, str, list[dict], dict[str, int]]:
    mapping = validate_column_mapping(column_mapping, JOURNAL_ALIASES)
    inspected = _cli_json("drive", "+inspect", "--url", source_url)
    if inspected.get("type") != "sheet" or not inspected.get("token"):
        raise FeishuSheetError("输入链接不是可读取的普通电子表格。")
    token = inspected["token"]
    workbook = _cli_json("sheets", "+workbook-info", "--spreadsheet-token", token)
    sheets = workbook.get("sheets", [])
    matches = [
        item for item in sheets
        if (item.get("title") or item.get("sheet_name")) == sheet_name
        and item.get("resource_type") == "sheet"
    ]
    if len(matches) != 1:
        raise FeishuSheetError(f"找不到唯一的普通工作表“{sheet_name}”。")
    sheet = matches[0]
    col_count = int(sheet.get("column_count") or 1)
    row_count = int(sheet.get("row_count") or 1)
    last_col = _column_name(col_count)
    read = _cli_json(
        "sheets", "+csv-get",
        "--spreadsheet-token", token,
        "--sheet-id", str(sheet["sheet_id"]),
        "--range", f"A1:{last_col}{row_count}",
    )
    if read.get("has_more") or read.get("truncated"):
        raise FeishuSheetError("投稿工作表读取不完整；未启动查询或写回。")
    text = read.get("annotated_csv")
    if not isinstance(text, str) or not text.strip():
        raise FeishuSheetError("投稿工作表没有可读取的表格数据。")
    parsed = list(csv.reader(io.StringIO(text)))
    header_row_idx = None
    field_indices: dict[str, int] = {}
    for row_idx, row in enumerate(parsed[:15]):
        headers = list(row)
        if headers:
            headers[0] = re.sub(r"^\s*\[row=\d+\]\s*", "", headers[0])
        found = resolve_header_columns(headers, JOURNAL_ALIASES, mapping)
        required = {"manuscript_id", "journal", "email", "password"}
        if require_outputs:
            required.update({"status", "evidence", "query_date"})
        if required <= found.keys() and set(mapping) <= found.keys():
            header_row_idx = row_idx
            field_indices = found
            break
    if header_row_idx is None:
        raise FeishuSheetError(
            "未找到所需表头或显式映射列；回写模式还需查询日期、状态和证据列。"
        )

    records = []
    for row in parsed[header_row_idx + 1:]:
        if not row:
            continue
        first = re.match(r"^\s*\[row=(\d+)\]\s*(.*)$", row[0] or "")
        if not first:
            continue
        actual_row = int(first.group(1))
        row[0] = first.group(2)
        values = lambda key: (row[field_indices[key]].strip()
                              if field_indices[key] < len(row) and row[field_indices[key]]
                              else "")
        manuscript_id = values("manuscript_id")
        if not manuscript_id:
            continue
        records.append({
            "row_number": actual_row,
            "manuscript_id": manuscript_id,
            "journal": values("journal"),
            "email": values("email"),
            "password": row[field_indices["password"]]
                if field_indices["password"] < len(row) else "",
            "title": values("title") if "title" in field_indices else "",
            "system_number": values("system_number") if "system_number" in field_indices else "",
            "phase": values("phase") if "phase" in field_indices else "",
            "status": values("status") if "status" in field_indices else "",
        })
    if not records:
        raise FeishuSheetError("【投稿】sheet 中没有带稿件编号的记录。")
    return token, str(sheet["sheet_id"]), records, field_indices


def _record(item: dict) -> SubmissionRecord:
    return SubmissionRecord(
        row_number=item["row_number"],
        manuscript_id=item["manuscript_id"],
        title=item["title"],
        journal=item["journal"],
        phase=item.get("status") or item["phase"],
        email=item["email"],
        password=item["password"],
        system_number=item["system_number"],
    )


def _journal_kind(journal: str) -> str | None:
    value = _normalize(journal)
    if value in {"sr", "scientificreports"}:
        return "sr"
    if value in {"bmcpsychology", "bmcpsychiatry", "bmcpublichealth"}:
        return "springer"
    if value in {"access", "ieeeaccess"}:
        return "access"
    if value == "plosone":
        return "plosone"
    if value == "peerj":
        return "peerj"
    if value.startswith("frontiers"):
        return "frontiers"
    return None


async def _query_sr(record: SubmissionRecord, evidence_root: Path, unique_email: bool) -> QueryResult:
    from query_feishu import _query_sr_record

    if not record.title and not record.system_number and not unique_email:
        return QueryResult(
            record.manuscript_id, "", record.journal, "", "", "",
            "ambiguous_account", "", "登录邮箱对应多条表格记录，已跳过以免错配稿件。",
        )
    # Springer Nature Profile does not always display the internal ID.
    # For a unique email row with no title/system ID, accept exactly one
    # submission from that account; zero or multiple results fail closed.
    if record.title or record.system_number:
        return await _query_sr_record(record, evidence_root)
    from springer_nature_profile import fetch

    dest = evidence_root / re.sub(r"[^A-Za-z0-9._-]+", "_", record.manuscript_id)[:80]
    journal_name = (
        "Scientific Reports" if _journal_kind(record.journal) == "sr"
        else record.journal
    )
    cfg = {
        "name": journal_name,
        "url": "https://my-profile.springernature.com/",
        "username": record.email,
        "password": record.password,
        "journal_filter": journal_name,
        "manuscript_match_tokens": [],
        "evidence_dir": str(dest),
        "evidence_tag": f"{record.manuscript_id}_{journal_name}",
    }
    articles, error = await fetch(cfg, {"journals": [], "username": "", "password": ""})
    screenshots = sorted(dest.glob("*.png"), key=lambda p: p.stat().st_mtime)
    shot = str(screenshots[-1].resolve()) if screenshots else ""
    if error:
        folded = str(error).casefold()
        code = "authentication_challenge" if re.search(
            r"captcha|verification code|身份验证|验证码|multi.factor", folded
        ) else "login_failed" if re.search(
            r"incorrect credentials|invalid credentials|登录未完成", folded
        ) else "query_failed"
        return QueryResult(
            record.manuscript_id, "", record.journal, "", "", code, code, shot,
            "Springer Nature Profile 未能确认投稿状态。"
            + (
                "系统要求额外身份验证。"
                if code == "authentication_challenge"
                else "登录尚未完成。"
                if code == "login_failed"
                else "请查看本次错误截图。"
            ),
        )
    if len(articles) != 1:
        return QueryResult(
            record.manuscript_id, "", record.journal, "", "", "",
            "ambiguous_submission" if articles else "status_not_found", shot,
            "该邮箱下投稿数量不是恰好一篇，无法与此表格行可靠对应。",
        )
    article = articles[0]
    return QueryResult(
        record.manuscript_id,
        str(article.get("title") or ""),
        record.journal,
        str(article.get("status") or ""),
        str(article.get("status_date") or ""),
        "unique_account_submission",
        "success" if article.get("status") else "status_not_found",
        str(article.get("evidence_path") or shot),
        "该邮箱在目标期刊下仅显示一篇投稿；按账号与期刊对应关系读取。",
    )


def _status_text(result: QueryResult) -> str:
    if result.result_code == "dashboard_only":
        # The user accepts the IEEE Publishing Portal My Manuscripts card as
        # the evidence surface for Access. Keep the sheet value equal to the
        # portal's visible workflow status instead of adding an implementation
        # note that is useful only in local diagnostics.
        return result.status or "未确认：看板未显示可识别状态"
    if result.status:
        return result.status
    mapping = {
        "unsupported_journal": "未查询：当前自动化暂不支持该期刊",
        "missing_credentials": "未查询：缺少邮箱或密码",
        "missing_match_fields": "未查询：缺少可匹配的稿件信息",
        "ambiguous_account": "未查询：邮箱对应多条表格记录",
        "ambiguous_submission": "未查询：账号下有多篇稿件，无法匹配",
        "status_not_found": "未确认：系统页面未显示可识别状态",
        "authentication_challenge": "未查询：系统要求额外身份验证",
        "login_failed": "未查询：登录未完成",
        "query_failed": "未确认：查询失败",
        "not_found_in_workbook": "未查询：表中未找到稿件",
        "ambiguous_duplicate_id": "未查询：同一期刊的稿件编号重复",
        "ambiguous_match": "未确认：账号下有多篇稿件，无法唯一匹配",
        "manuscript_not_found": "未确认：账号下未找到对应稿件",
        "not_found": "未确认：账号下未找到对应稿件",
        "invalid_credentials": "未查询：系统未接受登录凭据",
        "browser_unavailable": "未查询：浏览器未能启动",
        "portal_unavailable": "未查询：投稿系统暂不可访问",
    }
    return mapping.get(
        result.result_code, f"未确认：{result.detail or result.result_code}"
    )


def _write_statuses(token: str, sheet_id: str, records: list[dict],
                    results: list[QueryResult], fields: dict[str, int],
                    checked_date: str | None = None) -> None:
    result_map = {
        (result.manuscript_id.casefold(), _normalize(result.journal)): result
        for result in results
    }
    first = min(item["row_number"] for item in records)
    last = max(item["row_number"] for item in records)
    status_col = _column_name(fields["status"] + 1)
    evidence_col = _column_name(fields["evidence"] + 1)
    query_date_col = _column_name(fields["query_date"] + 1)
    queried_at = checked_date or datetime.now(BEIJING).strftime("%Y%m%d")
    # Record rows may contain gaps; write each cell precisely rather than
    # assuming the physical range between first and last is fully populated.
    writes = []
    for item in records:
        result = result_map[
            (item["manuscript_id"].casefold(), _normalize(item["journal"]))
        ]
        writes.append({
            "sheet_id": sheet_id,
            "range": f"{status_col}{item['row_number']}",
            "cells": [[{"value": _status_text(result)}]],
        })
        writes.append({
            "sheet_id": sheet_id,
            "range": f"{query_date_col}{item['row_number']}",
            "cells": [[{"value": queried_at}]],
        })
        # Always clear the previous evidence cell before writing this run's
        # screenshot, so the table keeps only the latest final evidence.
        writes.append({
            "sheet_id": sheet_id,
            "range": f"{evidence_col}{item['row_number']}",
            "cells": [[{"rich_text": [{"type": "text", "text": ""}]}]],
        })
    _cli_json(
        "sheets", "+cells-set", "--spreadsheet-token", token,
        "--writes", json.dumps(writes, ensure_ascii=False),
    )

    for item in records:
        result = result_map[(item["manuscript_id"].casefold(), _normalize(item["journal"]))]
        cell = f"{evidence_col}{item['row_number']}"
        if result.screenshot_path and Path(result.screenshot_path).is_file():
            image_path = Path(result.screenshot_path).resolve()
            _cli_json(
                "sheets", "+cells-set-image",
                "--spreadsheet-token", token,
                "--sheet-id", sheet_id,
                "--range", cell,
                "--image", image_path.name,
                "--name", image_path.name,
                cwd=image_path.parent,
            )
        else:
            # The rich-text replacement above explicitly replaces old embeds.
            continue

    # Read only the output columns, in memory. A rectangular span from the
    # first to last output column could include account/password source cells.
    output_indices = sorted({fields[key] + 1 for key in ("query_date", "status", "evidence")})
    spans = []
    for index in output_indices:
        if spans and index == spans[-1][1] + 1:
            spans[-1][1] = index
        else:
            spans.append([index, index])
    values: dict[int, dict[str, object]] = {}
    for start, end in spans:
        payload = _cli_json(
            "sheets", "+cells-get",
            "--spreadsheet-token", token,
            "--sheet-id", sheet_id,
            "--range", f"{_column_name(start)}{first}:{_column_name(end)}{last}",
            "--include", "value",
        )
        if payload.get("has_more") or payload.get("truncated"):
            raise FeishuSheetError("写回结果回读不完整；未自动重复写入。")
        for section in payload.get("ranges", []):
            row_nums = section.get("row_indices", [])
            cols = section.get("col_indices", [])
            for i, row in enumerate(section.get("cells", [])):
                if i >= len(row_nums):
                    continue
                value = values.setdefault(row_nums[i], {})
                for j, cell in enumerate(row):
                    if j < len(cols) and cols[j] == status_col:
                        value["status"] = str(cell.get("value") or "")
                    elif j < len(cols) and cols[j] == query_date_col:
                        value["query_date"] = str(cell.get("value") or "")
                    elif j < len(cols) and cols[j] == evidence_col:
                        value["image"] = any(
                            item.get("type") == "embed-image"
                            for item in cell.get("rich_text", [])
                        )
    for item in records:
        result = result_map[
            (item["manuscript_id"].casefold(), _normalize(item["journal"]))
        ]
        expected = _status_text(result)
        actual = values.get(item["row_number"], {})
        expected_image = bool(
            result.screenshot_path and Path(result.screenshot_path).is_file()
        )
        if (
            actual.get("status") != expected
            or actual.get("query_date") != queried_at
            or actual.get("image") != expected_image
        ):
            raise FeishuSheetError(
                "查询日期、状态或证据回写后核对不一致；请查看飞书表格，不要自动重试。"
            )


async def run(source_url: str, sheet_name: str = "投稿",
              evidence_root: Path = DEFAULT_EVIDENCE_ROOT,
              report: bool = False,
              manuscript_ids: set[str] | None = None,
              skipped_journals: set[str] | None = None,
              included_journals: set[str] | None = None,
              include_rejected: bool = False,
              column_mapping: dict[str, str] | None = None,
              writeback: bool = True,
              report_dir: Path | None = None) -> list[QueryResult]:
    run_started_at = datetime.now(BEIJING)
    run_wall_start = time.perf_counter()
    run_cpu_start = time.process_time()
    evidence_root = Path(evidence_root).expanduser().resolve()
    token, sheet_id, items, fields = _read_sheet(
        source_url, sheet_name, column_mapping, require_outputs=writeback
    )
    records = [_record(item) for item in items]
    if manuscript_ids:
        wanted = {value.casefold() for value in manuscript_ids}
        matched = [
            (item, record) for item, record in zip(items, records)
            if record.manuscript_id.casefold() in wanted
        ]
        found = {record.manuscript_id.casefold() for _, record in matched}
        missing = wanted - found
        if missing:
            raise FeishuSheetError(
                "未在投稿工作表中找到所有指定稿件编号；未启动查询或写回。"
            )
        process_items = [item for item, _ in matched]
        process_records = [record for _, record in matched]
    else:
        process_items = items
        process_records = records
    if included_journals:
        included = {_normalize(value) for value in included_journals}
        # These adapter names are journal aliases. Springer and Frontiers
        # adapters serve several distinct journals, so keep their names exact.
        included_kinds = {
            kind for value in included_journals
            if (kind := _journal_kind(value)) in {"sr", "access", "plosone", "peerj"}
        }
        kept = [
            (item, record) for item, record in zip(process_items, process_records)
            if (
                _normalize(record.journal) in included
                or _journal_kind(record.journal) in included_kinds
            )
        ]
        process_items = [item for item, _ in kept]
        process_records = [record for _, record in kept]
    skipped = {_normalize(value) for value in (skipped_journals or set())}
    skipped_kinds = {
        kind for value in (skipped_journals or set())
        if (kind := _journal_kind(value)) is not None
    }
    if skipped:
        kept = [
            (item, record) for item, record in zip(process_items, process_records)
            if (
                _normalize(record.journal) not in skipped
                and _journal_kind(record.journal) not in skipped_kinds
            )
        ]
        skipped_count = len(process_records) - len(kept)
        process_items = [item for item, _ in kept]
        process_records = [record for _, record in kept]
    else:
        skipped_count = 0
    selected_record_count = len(process_records)
    rejected_skips = []
    if not include_rejected:
        kept = []
        for item, record in zip(process_items, process_records):
            if is_rejected_status(item.get("status", "")):
                rejected_skips.append({
                    "row_number": item["row_number"],
                    "manuscript_id": item["manuscript_id"],
                    "journal": item["journal"],
                    "status": item.get("status", ""),
                    "reason": "already_rejected",
                })
            else:
                kept.append((item, record))
        process_items = [item for item, _ in kept]
        process_records = [record for _, record in kept]
        skipped_count += len(rejected_skips)

    withdrawn_skips = []
    kept = []
    for item, record in zip(process_items, process_records):
        if is_withdrawn_status(item.get("status", "")):
            withdrawn_skips.append({
                "row_number": item["row_number"],
                "manuscript_id": item["manuscript_id"],
                "journal": item["journal"],
                "status": item.get("status", ""),
                "reason": "already_withdrawn",
            })
        else:
            kept.append((item, record))
    process_items = [item for item, _ in kept]
    process_records = [record for _, record in kept]
    skipped_count += len(withdrawn_skips)
    email_counts = Counter(
        (record.email.casefold(), _normalize(record.journal))
        for record in records if record.email
    )
    access_email_counts = Counter(
        record.email.casefold() for record in records
        if record.email and _journal_kind(record.journal) == "access"
    )
    results: list[QueryResult] = []
    checked_date = datetime.now(BEIJING).strftime("%Y%m%d")
    run_dir = evidence_root / "runs" / datetime.now(BEIJING).strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = run_dir / "query_results.json"
    metrics_path = run_dir / "run_metrics.json"
    record_costs_path = run_dir / "record_costs.csv"
    record_timings: dict[tuple[str, str], dict[str, str]] = {}
    writeback_keys: set[tuple[str, str]] = set()
    metrics: dict[str, object] = {
        "schema_version": 2,
        "run_started_at": run_started_at.isoformat(),
        "query_started_at": run_started_at.isoformat(),
        "query_finished_at": None,
        "query_elapsed_seconds": None,
        "source_url": source_url,
        "sheet": sheet_name,
        "checked_date": checked_date,
        "source_record_count": len(items),
        "selected_record_count": selected_record_count,
        "record_count": len(process_records),
        "skipped_count": skipped_count,
        "rejected_skipped_count": len(rejected_skips),
        "withdrawn_skipped_count": len(withdrawn_skips),
        "skipped_records": rejected_skips + withdrawn_skips,
        "include_rejected": include_rejected,
        "writeback_enabled": writeback,
        "result_count": 0,
        "result_counts": {},
        "job_timings": [],
        "writeback": {
            "status": "not_started",
            "row_count": 0,
            "started_at": None,
            "finished_at": None,
            "elapsed_seconds": None,
        },
        "token_usage": "unavailable",
        "notes": [
            "脚本结束时尝试读取本机 Codex 的本次请求 token 快照；无日志时标记 unavailable。该快照覆盖对话及子代理，不能按稿件分摊或跨重试相加。",
            "elapsed_seconds 为墙钟时间；总 cpu_seconds 与 main_process_cpu_seconds 均仅含 Python 主进程，不含浏览器、驱动及飞书 CLI 子进程。",
            "并发任务的 main_process_cpu_seconds 为其运行区间内同一主进程的 CPU 增量，彼此可能重叠，不能相加或归属于某个期刊。",
            "任务 elapsed_seconds 不含信号量排队时间，queued_seconds 单独记录。",
            "query_elapsed_seconds 包含初始源表读取和查询；writeback 包含状态/图片写入及回读核验。",
            "record_costs.csv 的 evidence_captured_at 来自截图文件修改时间；登记时间为所属登记批次的起止时间，不代表单行写入瞬间。",
        ],
    }

    def result_key(result: QueryResult) -> tuple[str, str]:
        return result.manuscript_id.casefold(), _normalize(result.journal)

    def write_record_costs() -> None:
        columns = [
            "manuscript_id", "journal", "status", "result_code",
            "query_batch_started_at", "query_batch_finished_at",
            "evidence_captured_at", "evidence_timestamp_source",
            "registration_batch_started_at", "registration_batch_finished_at",
            "registration_status", "screenshot_path", "token_usage",
        ]
        writeback = metrics["writeback"]
        with record_costs_path.open("w", encoding="utf-8-sig", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=columns)
            writer.writeheader()
            for result in results:
                key = result_key(result)
                timing = record_timings.get(key, {})
                screenshot = Path(result.screenshot_path) if result.screenshot_path else None
                captured_at = ""
                if screenshot and screenshot.is_file():
                    captured_at = datetime.fromtimestamp(
                        screenshot.stat().st_mtime, BEIJING
                    ).isoformat()
                selected_for_write = key in writeback_keys
                writer.writerow({
                    "manuscript_id": result.manuscript_id,
                    "journal": result.journal,
                    "status": result.status,
                    "result_code": result.result_code,
                    "query_batch_started_at": timing.get("started_at", ""),
                    "query_batch_finished_at": timing.get("finished_at", ""),
                    "evidence_captured_at": captured_at,
                    "evidence_timestamp_source": "file_mtime" if captured_at else "",
                    "registration_batch_started_at": writeback.get("started_at") or ""
                        if selected_for_write else "",
                    "registration_batch_finished_at": writeback.get("finished_at") or ""
                        if selected_for_write else "",
                    "registration_status": writeback.get("status", "")
                        if selected_for_write else "not_selected",
                    "screenshot_path": result.screenshot_path,
                    "token_usage": "not_attributable_per_manuscript",
                })
            for item in rejected_skips:
                writer.writerow({
                    "manuscript_id": item["manuscript_id"],
                    "journal": item["journal"],
                    "status": item["status"],
                    "result_code": "skipped_rejected",
                    "registration_status": "not_selected",
                    "token_usage": "not_attributable_per_manuscript",
                })
            for item in withdrawn_skips:
                writer.writerow({
                    "manuscript_id": item["manuscript_id"],
                    "journal": item["journal"],
                    "status": item["status"],
                    "result_code": "skipped_withdrawn",
                    "registration_status": "not_selected",
                    "token_usage": "not_attributable_per_manuscript",
                })

    def write_metrics() -> None:
        metrics["record_count"] = len(process_records)
        metrics["result_count"] = len(results)
        metrics["result_counts"] = dict(
            Counter(result.result_code for result in results)
        )
        metrics_path.write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_record_costs()

    write_metrics()
    print(
        f"本轮查询 {len(process_records)} 条记录，跳过 {skipped_count} 条，"
        f"查询日期 {checked_date}",
        flush=True,
    )
    if rejected_skips:
        print(
            f"已拒稿跳过 {len(rejected_skips)} 条，保留原查询日期、状态和证据。",
            flush=True,
        )
    if withdrawn_skips:
        print(
            f"已撤稿跳过 {len(withdrawn_skips)} 条，保留原查询日期、状态和证据。",
            flush=True,
        )

    def checkpoint() -> None:
        checkpoint_path.write_text(
            json.dumps({
                "checked_date": checked_date,
                "source_url": source_url,
                "sheet": sheet_name,
                "record_count": len(process_records),
                "result_count": len(results),
                "rejected_skipped_count": len(rejected_skips),
                "withdrawn_skipped_count": len(withdrawn_skips),
                "skipped_records": rejected_skips + withdrawn_skips,
                "results": [result.as_public_dict() for result in results],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_metrics()

    if not process_records:
        metrics["query_finished_at"] = datetime.now(BEIJING).isoformat()
        metrics["query_elapsed_seconds"] = round(
            time.perf_counter() - run_wall_start, 3
        )
        metrics["writeback"]["status"] = "not_needed"
        metrics["run_finished_at"] = datetime.now(BEIJING).isoformat()
        metrics["elapsed_seconds"] = round(time.perf_counter() - run_wall_start, 3)
        metrics["main_process_cpu_seconds"] = round(
            time.process_time() - run_cpu_start, 3
        )
        metrics["cpu_seconds"] = metrics["main_process_cpu_seconds"]
        from cost_telemetry import read_codex_token_usage
        metrics["token_usage"] = read_codex_token_usage()
        checkpoint()
        print("筛选后没有需要查询的稿件；已记录跳过结果，未启动浏览器或写回。", flush=True)
        return []

    manuscript_counts = Counter(
        (record.manuscript_id.casefold(), _normalize(record.journal))
        for record in records
    )
    query_order = {
        "sr": 0, "springer": 1, "access": 2,
        "frontiers": 3, "plosone": 4, "peerj": 5,
    }
    profile_groups: dict[str, list[SubmissionRecord]] = defaultdict(list)
    portal_groups: dict[str, list[SubmissionRecord]] = defaultdict(list)
    for record in sorted(
        process_records, key=lambda item: query_order.get(_journal_kind(item.journal), 6)
    ):
        kind = _journal_kind(record.journal)
        if manuscript_counts[
            (record.manuscript_id.casefold(), _normalize(record.journal))
        ] > 1:
            results.append(QueryResult(
                record.manuscript_id, record.title, record.journal, "", "", "",
                "ambiguous_duplicate_id", "", "同一期刊下稿件编号重复，无法唯一对应。",
            ))
        elif not kind:
            results.append(QueryResult(
                record.manuscript_id, record.title, record.journal, "", "", "",
                "unsupported_journal", "", "当前自动化暂不支持该期刊。",
            ))
        elif not record.email or not record.password:
            results.append(QueryResult(
                record.manuscript_id, record.title, record.journal, "", "", "",
                "missing_credentials", "", "缺少登录邮箱或密码。",
            ))
        elif (
            kind == "access"
            and not record.title and not record.system_number
            and access_email_counts[record.email.casefold()] != 1
        ):
            results.append(QueryResult(
                record.manuscript_id, record.title, record.journal, "", "", "",
                "ambiguous_account", "",
                "该 Access 邮箱在完整源表对应多篇稿件，需提供标题或系统稿号。",
            ))
        elif kind in {"sr", "springer"}:
            job_started_at = datetime.now(BEIJING)
            job_wall_start = time.perf_counter()
            job_cpu_start = time.process_time()
            job_error = None
            job_result = None
            try:
                job_result = await _query_sr(
                    record, evidence_root,
                    email_counts[
                        (record.email.casefold(), _normalize(record.journal))
                    ] == 1,
                )
                results.append(job_result)
            except Exception as exc:
                job_error = type(exc).__name__
                raise
            finally:
                job_finished_at = datetime.now(BEIJING)
                metrics["job_timings"].append({
                    "label": record.journal,
                    "manuscript_id": record.manuscript_id,
                    "queued_seconds": 0.0,
                    "started_at": job_started_at.isoformat(),
                    "finished_at": job_finished_at.isoformat(),
                    "elapsed_seconds": round(time.perf_counter() - job_wall_start, 3),
                    "main_process_cpu_seconds": round(
                        time.process_time() - job_cpu_start, 3
                    ),
                    "result_count": int(job_result is not None),
                    "result_counts": {job_result.result_code: 1} if job_result else {},
                    "error_type": job_error,
                })
                if job_result:
                    record_timings[result_key(job_result)] = {
                        "started_at": job_started_at.isoformat(),
                        "finished_at": job_finished_at.isoformat(),
                    }
                checkpoint()
        elif not record.title and not record.system_number and not record.manuscript_id:
            results.append(QueryResult(
                record.manuscript_id, "", record.journal, "", "", "",
                "missing_match_fields", "", "缺少可匹配的稿件信息。",
            ))
        elif kind in {"access", "frontiers", "plosone", "peerj"}:
            portal_groups[kind].append(record)
        elif kind in {"sr", "springer"}:
            profile_groups[record.email.casefold()].append(record)

    checkpoint()
    semaphore = asyncio.Semaphore(3)
    checkpoint_lock = asyncio.Lock()

    async def run_profile_group(group: list[SubmissionRecord]) -> list[QueryResult]:
        group_results = []
        for record in group:
            print(f"查询 {record.manuscript_id}｜{record.journal}", flush=True)
            unique_email = email_counts[
                (record.email.casefold(), _normalize(record.journal))
            ] == 1
            if not record.title and not record.system_number and not unique_email:
                group_results.append(QueryResult(
                    record.manuscript_id, "", record.journal, "", "", "",
                    "ambiguous_account", "",
                    "登录邮箱对应多条表格记录，已跳过以免错配稿件。",
                ))
                continue
            try:
                group_results.append(
                    await _query_sr(record, evidence_root, unique_email)
                )
            except Exception:
                group_results.append(QueryResult(
                    record.manuscript_id, record.title, record.journal, "", "", "",
                    "adapter_failed", "", "期刊查询适配器启动失败。",
                ))
        return group_results

    async def run_portal_group(
        kind: str, group: list[SubmissionRecord]
    ) -> list[QueryResult]:
        for record in group:
            print(f"查询 {record.manuscript_id}｜{record.journal}", flush=True)
        try:
            if kind == "frontiers":
                return await query_frontiers_records(group, evidence_root)
            if kind == "access":
                return await query_access_records(group, evidence_root)
            from additional_journals_portal import query_additional_records
            return await query_additional_records(group, evidence_root)
        except Exception:
            code = "query_failed"
            detail = "投稿门户查询失败；未保存异常细节。"
            return [
                QueryResult(
                    record.manuscript_id, record.title, record.journal,
                    "", "", "", code, "", detail,
                )
                for record in group
            ]

    job_specs = []
    # Put Frontiers first so its short, account-grouped query starts promptly.
    if portal_groups.get("frontiers"):
        job_specs.append((
            "Frontiers",
            lambda group=portal_groups["frontiers"]: run_portal_group(
                "frontiers", group
            ),
        ))
    if portal_groups.get("access"):
        job_specs.append((
            "IEEE Access",
            lambda group=portal_groups["access"]: run_portal_group(
                "access", group
            ),
        ))
    for email, group in profile_groups.items():
        group.sort(key=lambda item: query_order.get(_journal_kind(item.journal), 6))
        job_specs.append((
            "Springer Nature",
            lambda group=group: run_profile_group(group),
        ))
    for kind in ("plosone", "peerj"):
        if portal_groups.get(kind):
            job_specs.append((
                kind,
                lambda kind=kind, group=portal_groups[kind]: run_portal_group(
                    kind, group
                ),
            ))

    async def execute_job(label: str, operation) -> None:
        queued_at = datetime.now(BEIJING)
        queued_wall_start = time.perf_counter()
        job_error = None
        async with semaphore:
            job_started_at = datetime.now(BEIJING)
            job_wall_start = time.perf_counter()
            queued_seconds = job_wall_start - queued_wall_start
            job_cpu_start = time.process_time()
            try:
                group_results = await operation()
            except Exception as exc:
                job_error = type(exc).__name__
                raise
            finally:
                job_finished_at = datetime.now(BEIJING)
                job_elapsed_seconds = time.perf_counter() - job_wall_start
                job_main_process_cpu_seconds = time.process_time() - job_cpu_start
        async with checkpoint_lock:
            results.extend(group_results)
            for result in group_results:
                record_timings[result_key(result)] = {
                    "started_at": job_started_at.isoformat(),
                    "finished_at": job_finished_at.isoformat(),
                }
            metrics["job_timings"].append({
                "label": label,
                "queued_at": queued_at.isoformat(),
                "queued_seconds": round(queued_seconds, 3),
                "started_at": job_started_at.isoformat(),
                "finished_at": job_finished_at.isoformat(),
                "elapsed_seconds": round(job_elapsed_seconds, 3),
                "main_process_cpu_seconds": round(job_main_process_cpu_seconds, 3),
                "result_count": len(group_results),
                "result_counts": dict(
                    Counter(result.result_code for result in group_results)
                ),
                "error_type": job_error,
            })
            checkpoint()
        successes = sum(result.result_code == "success" for result in group_results)
        dashboard_only = sum(
            result.result_code == "dashboard_only" for result in group_results
        )
        print(
            f"{label} 完成：{successes}/{len(group_results)} 条成功"
            + (f"，{dashboard_only} 条仅取得看板证据" if dashboard_only else ""),
            flush=True,
        )

    await asyncio.gather(*(
        execute_job(label, operation) for label, operation in job_specs
    ))
    query_finished_at = datetime.now(BEIJING)
    metrics["query_finished_at"] = query_finished_at.isoformat()
    metrics["query_elapsed_seconds"] = round(
        time.perf_counter() - run_wall_start, 3
    )
    write_metrics()

    # Query work completes before old values or embedded images are cleared.
    _, current_sheet_id, current_items, current_fields = _read_sheet(
        source_url, sheet_name, column_mapping, require_outputs=writeback
    )
    source_identity = lambda rows: [
        (
            item["row_number"], item["manuscript_id"], item["journal"],
            item["email"], item["password"], item["title"], item["system_number"],
            item.get("status", ""),
        ) for item in rows
    ]
    if (
        current_sheet_id != sheet_id or current_fields != fields
        or source_identity(current_items) != source_identity(items)
    ):
        raise FeishuSheetError(
            f"查询期间投稿源数据发生变化，已保留本地结果 {checkpoint_path}，未写回。"
        )
    if manuscript_ids or included_journals:
        result_by_id = {
            (result.manuscript_id.casefold(), _normalize(result.journal)): result
            for result in results
        }
        write_items = [
            item for item in process_items
            if (
                (result := result_by_id.get((
                    item["manuscript_id"].casefold(), _normalize(item["journal"])
                )))
                and result.result_code in {"success", "dashboard_only"}
                and result.screenshot_path
                and (
                    Path(result.screenshot_path).name.endswith("_detail.png")
                    or (
                        result.result_code == "dashboard_only"
                        and Path(result.screenshot_path).name.endswith("_dashboard.png")
                    )
                )
                and Path(result.screenshot_path).is_file()
            )
        ]
        write_results = [
            result_by_id[
                (item["manuscript_id"].casefold(), _normalize(item["journal"]))
            ] for item in write_items
        ]
    else:
        write_items = process_items
        write_results = results
    if not writeback:
        write_items = []
        write_results = []
        metrics["writeback"]["status"] = "disabled"
        write_metrics()
    if write_items:
        print(f"正在回填 {len(write_items)} 行的查询日期、状态、证据", flush=True)
        writeback_started_at = datetime.now(BEIJING)
        writeback_wall_start = time.perf_counter()
        writeback_cpu_start = time.process_time()
        writeback = metrics["writeback"]
        writeback_keys.update(
            (item["manuscript_id"].casefold(), _normalize(item["journal"]))
            for item in write_items
        )
        writeback["row_count"] = len(write_items)
        writeback["status"] = "running"
        writeback["started_at"] = writeback_started_at.isoformat()
        write_metrics()
        try:
            _write_statuses(
                token, sheet_id, write_items, write_results, fields, checked_date
            )
        except Exception:
            writeback["status"] = "failed"
            raise
        finally:
            writeback["finished_at"] = datetime.now(BEIJING).isoformat()
            writeback["elapsed_seconds"] = round(
                time.perf_counter() - writeback_wall_start, 3
            )
            writeback["main_process_cpu_seconds"] = round(
                time.process_time() - writeback_cpu_start, 3
            )
            writeback["cpu_seconds"] = writeback["main_process_cpu_seconds"]
            if writeback["status"] == "running":
                writeback["status"] = "completed"
            write_metrics()
        print("全部目标单元格已写入并读回核对", flush=True)
    for result in results:
        print(
            f"{result.manuscript_id}｜{result.journal}｜{result.result_code}"
            + (f"｜{result.status}" if result.status else "")
            + (f"｜{result.screenshot_path}" if result.screenshot_path else "")
            + (f"｜{result.detail}" if result.result_code != "success" and result.detail else "")
        )

    if report:
        from status_report import write_html_report
        output = write_html_report(
            results,
            Path(report_dir) if report_dir else evidence_root / "reports",
            asset_roots=(evidence_root,),
        )
        print(f"HTML 简报：{output.resolve()}")
    metrics["run_finished_at"] = datetime.now(BEIJING).isoformat()
    metrics["elapsed_seconds"] = round(time.perf_counter() - run_wall_start, 3)
    metrics["main_process_cpu_seconds"] = round(time.process_time() - run_cpu_start, 3)
    metrics["cpu_seconds"] = metrics["main_process_cpu_seconds"]
    from cost_telemetry import read_codex_token_usage
    metrics["token_usage"] = read_codex_token_usage()
    metrics["result_count"] = len(results)
    metrics["result_counts"] = dict(
        Counter(result.result_code for result in results)
    )
    write_metrics()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从本次指定的飞书普通电子表格【投稿】sheet查询并覆盖状态/证据列。"
    )
    parser.add_argument("--source-url", required=True, help="飞书普通电子表格或 Wiki 链接")
    parser.add_argument("--sheet", default="投稿", help="输入 sheet 名称")
    parser.add_argument("--column-map", help="canonical-to-header JSON 字符串或 JSON 文件路径")
    parser.add_argument(
        "--id", action="append", dest="manuscript_ids",
        help="只处理指定稿件编号；可重复传入，其他行不会改动",
    )
    parser.add_argument(
        "--journal", action="append", dest="included_journals",
        help="只查询指定期刊，可重复传入；Access 与 IEEE Access 等别名等效",
    )
    parser.add_argument(
        "--skip-journal", action="append", dest="skipped_journals",
        help="跳过指定期刊并保持其行不变；可重复传入",
    )
    parser.add_argument("--evidence-root", type=Path, default=DEFAULT_EVIDENCE_ROOT)
    parser.add_argument(
        "--include-rejected", action="store_true",
        help="显式重新查询已拒稿记录；默认跳过并保留原日期、状态和证据",
    )
    parser.add_argument(
        "--no-writeback", action="store_true",
        help="只查询并保存本地证据，不修改飞书表格",
    )
    parser.add_argument("--report", action="store_true", help="可选生成合并 HTML 简报")
    args = parser.parse_args(argv)
    try:
        column_mapping = None
        if args.column_map:
            source = Path(args.column_map)
            column_mapping = json.loads(
                source.read_text(encoding="utf-8") if source.is_file() else args.column_map
            )
        asyncio.run(run(
            args.source_url,
            args.sheet,
            args.evidence_root,
            args.report,
            set(args.manuscript_ids) if args.manuscript_ids else None,
            set(args.skipped_journals) if args.skipped_journals else None,
            set(args.included_journals) if args.included_journals else None,
            args.include_rejected,
            column_mapping,
            not args.no_writeback,
        ))
    except FeishuSheetError as exc:
        print(f"飞书普通表格查询未完成：{exc}", file=sys.stderr)
        return 2
    except Exception:
        print("飞书普通表格查询未完成；未输出敏感数据或原始异常。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

