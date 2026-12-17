"""Command-line entry point for natural-language workbook status queries."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import sys

from ieee_access_portal import QueryResult, query_access_records
from frontiers_portal import query_frontiers_records
from submission_workbook import RowIssue, SubmissionRecord, read_submission_workbook
from submission_rules import is_rejected_status
from status_report import write_html_report
from query_feishu_sheet import _query_sr


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_EVIDENCE_ROOT = PROJECT_DIR / "evidence"
PENDING_PHASES = {"待投稿", "准备中", "未投稿"}


def _normalize(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


def _is_access(journal: str) -> bool:
    return _normalize(journal) in {"access", "ieeeaccess"}


def _is_frontiers(journal: str) -> bool:
    return _normalize(journal).startswith("frontiers")


def _journal_kind(journal: str) -> str | None:
    value = _normalize(journal)
    if _is_access(journal):
        return "access"
    if _is_frontiers(journal):
        return "frontiers"
    if value in {"sr", "scientificreports", "bmcpsychology", "bmcpsychiatry", "bmcpublichealth"}:
        return "springer"
    if value in {"plosone", "peerj"}:
        return value
    return None


def _is_pending(record: SubmissionRecord) -> bool:
    phase = re.sub(r"\s+", "", record.phase)
    return any(phase == pending or phase.startswith(pending) for pending in PENDING_PHASES)


def _issue_result(record: SubmissionRecord, code: str, message: str) -> QueryResult:
    return QueryResult(
        manuscript_id=record.manuscript_id,
        title=record.title,
        journal=record.journal,
        status="",
        portal_update_date="",
        match_basis="",
        result_code=code,
        screenshot_path="",
        detail=message,
    )


def _select_records(
    records: list[SubmissionRecord],
    issues: list[RowIssue],
    requested_ids: set[str] | None,
    include_rejected: bool = False,
) -> tuple[list[SubmissionRecord], list[QueryResult]]:
    selected_results: list[QueryResult] = []
    counts = Counter((record.manuscript_id.casefold(), _normalize(record.journal)) for record in records)
    requested = {value.casefold() for value in requested_ids or set()}

    if requested_ids is None:
        candidates = [record for record in records if _journal_kind(record.journal)]
    else:
        candidates = [
            record for record in records
            if record.manuscript_id.casefold() in requested
        ]
        for manuscript_id in sorted(requested_ids):
            if not any(record.manuscript_id.casefold() == manuscript_id.casefold() for record in records):
                selected_results.append(QueryResult(
                    manuscript_id=manuscript_id,
                    title="",
                    journal="",
                    status="",
                    portal_update_date="",
                    match_basis="",
                    result_code="not_found_in_workbook",
                    screenshot_path="",
                    detail="本次工作簿中未找到该稿件编号。",
                ))

    queryable: list[SubmissionRecord] = []
    for record in candidates:
        if not include_rejected and is_rejected_status(record.phase):
            selected_results.append(_issue_result(
                record, "skipped_rejected",
                f"表中状态为 {record.phase}，已跳过；未登录投稿系统。",
            ))
            continue
        if not include_rejected and is_rejected_status(record.phase):
            selected_results.append(_issue_result(
                record, "skipped_rejected",
                f"表中状态为 {record.phase}，已跳过；未登录投稿系统。",
            ))
            continue
        if counts[(record.manuscript_id.casefold(), _normalize(record.journal))] > 1:
            selected_results.append(_issue_result(
                record,
                "ambiguous_duplicate_id",
                "工作簿中存在重复稿件编号，该编号不会自动查询。",
            ))
            continue

        if _journal_kind(record.journal) is None:
            selected_results.append(_issue_result(
                record,
                "unsupported_journal",
                "该期刊暂无此入口对应的投稿系统适配器，记录未发送到投稿系统。",
            ))
            continue

        matching_issues = [
            issue for issue in issues
            if issue.row_number == record.row_number
        ]
        blocking_codes = {issue.code for issue in matching_issues}
        if "invalid_query_flag" in blocking_codes and requested_ids is None:
            selected_results.append(_issue_result(
                record,
                "invalid_query_flag",
                "状态查询标记无法识别，已跳过该记录。",
            ))
            continue
        if record.query_enabled is False and requested_ids is None:
            selected_results.append(_issue_result(
                record,
                "skipped_by_query_flag",
                "工作簿标记为不需要状态查询。",
            ))
            continue
        if _is_pending(record) and requested_ids is None:
            selected_results.append(_issue_result(
                record,
                "skipped_not_submitted",
                "当前阶段为待投稿或准备中，未登录投稿系统查询。",
            ))
            continue
        if not record.title and not record.system_number and not record.manuscript_id:
            selected_results.append(_issue_result(
                record,
                "missing_match_fields",
                "缺少标题和系统稿号，无法可靠匹配稿件。",
            ))
            continue
        queryable.append(record)

    return queryable, selected_results


def _print_summary(results: list[QueryResult], issues: list[RowIssue]) -> None:
    if issues:
        print(f"工作簿校验提示：{len(issues)} 项（不含账号密码）")
        for issue in issues:
            row = f"第 {issue.row_number} 行" if issue.row_number is not None else "工作簿"
            identity = f" {issue.manuscript_id}" if issue.manuscript_id else ""
            print(f"- {row}{identity}：{issue.message}")

    counts = Counter(result.result_code for result in results)
    print(f"\n查询结果：{len(results)} 条")
    for result in results:
        status = f"｜状态：{result.status}" if result.status else ""
        date = f"｜更新：{result.portal_update_date}" if result.portal_update_date else ""
        print(f"- {result.manuscript_id}｜{result.result_code}{status}{date}")
        if result.screenshot_path:
            print(f"  截图：{result.screenshot_path}")
        if result.detail:
            print(f"  说明：{result.detail}")
    if counts:
        print("汇总：" + "，".join(f"{code} {count}" for code, count in sorted(counts.items())))


async def run_workbook_query(
    workbook_path: Path,
    manuscript_ids: set[str] | None = None,
    evidence_root: Path = DEFAULT_EVIDENCE_ROOT,
    report: bool = False,
    include_rejected: bool = False,
    sheet_name: str | None = None,
    column_mapping: dict[str, str] | None = None,
    included_journals: set[str] | None = None,
    report_dir: Path | None = None,
) -> list[QueryResult]:
    """Query default IEEE Access rows or explicitly selected Access/Frontiers records."""
    records, issues = read_submission_workbook(
        Path(workbook_path), sheet_name=sheet_name, column_mapping=column_mapping
    )
    if included_journals:
        wanted = {_normalize(value) for value in included_journals}
        records = [r for r in records if _normalize(r.journal) in wanted or _journal_kind(r.journal) in wanted]
    selected, local_results = _select_records(
        records, issues, manuscript_ids, include_rejected
    )
    access_records = [record for record in selected if _is_access(record.journal)]
    frontiers_records = [record for record in selected if _is_frontiers(record.journal)]
    springer_records = [record for record in selected if _journal_kind(record.journal) == "springer"]
    plos_peer_records = [record for record in selected if _journal_kind(record.journal) in {"plosone", "peerj"}]

    if access_records:
        try:
            local_results.extend(await query_access_records(access_records, Path(evidence_root)))
        except Exception:
            local_results.extend(
                _issue_result(record, "adapter_failed", "IEEE Access 查询适配器启动失败；未保存异常细节。")
                for record in access_records
            )
    if frontiers_records:
        try:
            local_results.extend(await query_frontiers_records(
                frontiers_records, Path(evidence_root)
            ))
        except Exception:
            local_results.extend(
                _issue_result(record, "adapter_failed", "Frontiers 查询适配器启动失败；未保存异常细节。")
                for record in frontiers_records
            )
    if springer_records:
        for record in springer_records:
            local_results.append(await _query_sr(
                record, Path(evidence_root),
                Counter((r.email.casefold(), _normalize(r.journal)) for r in records)[
                    (record.email.casefold(), _normalize(record.journal))
                ] == 1,
            ))
    if plos_peer_records:
        try:
            from additional_journals_portal import query_additional_records
            local_results.extend(await query_additional_records(plos_peer_records, Path(evidence_root)))
        except Exception:
            local_results.extend(
                _issue_result(record, "adapter_failed", "附加期刊查询适配器启动失败；未保存异常细节。")
                for record in plos_peer_records
            )
    _print_summary(local_results, issues)
    if report:
        report_path = write_html_report(
            local_results,
            Path(report_dir) if report_dir else Path(evidence_root) / "reports",
            asset_roots=(Path(evidence_root),),
        )
        print(f"\nHTML 简报：{report_path.resolve()}")
    return local_results


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "从本次提供的投稿工作簿查询 IEEE Access 稿件；"
            "指定稿件编号时可查询已实现适配器支持的期刊。"
        )
    )
    parser.add_argument("--workbook", required=True, type=Path, help="本次查询使用的 .xlsx 文件路径")
    parser.add_argument("--sheet", dest="sheet_name", help="工作表名称；省略时自动寻找包含必需列的工作表")
    parser.add_argument("--column-map", help="canonical-to-header JSON 字符串或 JSON 文件路径")
    parser.add_argument("--journal", action="append", dest="included_journals", help="只查询指定期刊")
    parser.add_argument(
        "--id",
        action="append",
        dest="manuscript_ids",
        help=(
            "指定稿件编号；可重复传入。省略时查询所有符合条件的 IEEE Access 稿件；"
            "Frontiers 可用重复 --id 批量查询；草稿或未投稿记录会跳过。"
        ),
    )
    parser.add_argument(
        "--evidence-root",
        type=Path,
        default=DEFAULT_EVIDENCE_ROOT,
        help="证据输出目录（默认：项目 evidence/）",
    )
    parser.add_argument(
        "--include-rejected", action="store_true",
        help="显式重新查询已拒稿记录；默认跳过",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="可选生成合并 HTML 简报；默认仅输出查询结果和证据截图",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    manuscript_ids = set(args.manuscript_ids) if args.manuscript_ids else None
    try:
        column_mapping = None
        if args.column_map:
            source = Path(args.column_map)
            column_mapping = json.loads(source.read_text(encoding="utf-8") if source.is_file() else args.column_map)
        asyncio.run(run_workbook_query(
            args.workbook,
            manuscript_ids=manuscript_ids,
            evidence_root=args.evidence_root,
            report=args.report,
            include_rejected=args.include_rejected,
            sheet_name=args.sheet_name,
            column_mapping=column_mapping,
            included_journals=set(args.included_journals) if args.included_journals else None,
        ))
    except FileNotFoundError as exc:
        print(f"无法读取工作簿：{exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"工作簿格式错误：{exc}", file=sys.stderr)
        return 2
    except Exception:
        print("工作簿查询未能启动；未输出异常详情。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
