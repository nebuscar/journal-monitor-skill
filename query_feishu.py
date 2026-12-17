"""Read a user-supplied Feishu Base and query supported journal portals.

Feishu credentials stay in process memory and are passed directly to normal
portal login forms. This command is read-only with respect to Feishu.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import sys

from feishu_base import FeishuReadError, FeishuSource, read_feishu_submissions
from frontiers_portal import query_frontiers_records
from ieee_access_portal import QueryResult, query_access_records
from status_report import write_html_report
from submission_workbook import RowIssue, SubmissionRecord
from submission_rules import is_rejected_status


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_EVIDENCE_ROOT = PROJECT_DIR / "evidence"
DEFAULT_REPORT_DIR = DEFAULT_EVIDENCE_ROOT / "reports"
PENDING_PHASES = ("待投稿", "准备中", "未投稿", "草稿", "in preparation", "not submitted")
SR_URL = "https://my-profile.springernature.com/"


def _normalize(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


def _journal_kind(journal: str) -> str | None:
    normalized = _normalize(journal)
    if normalized in {"access", "ieeeaccess"}:
        return "access"
    if normalized.startswith("frontiers"):
        return "frontiers"
    if normalized in {"sr", "scientificreports"}:
        return "sr"
    if normalized in {"bmcpsychology", "bmcpsychiatry", "bmcpublichealth"}:
        return "springer"
    if normalized in {"plosone", "peerj"}:
        return normalized
    return None


def _is_pending(record: SubmissionRecord) -> bool:
    phase = re.sub(r"\s+", " ", record.phase).strip().casefold()
    return any(
        phase == marker.casefold() or phase.startswith(marker.casefold())
        for marker in PENDING_PHASES
    )


def _local_result(
    record: SubmissionRecord,
    code: str,
    detail: str,
) -> QueryResult:
    return QueryResult(
        manuscript_id=record.manuscript_id,
        title=record.title,
        journal=record.journal,
        status="",
        portal_update_date="",
        match_basis="",
        result_code=code,
        screenshot_path="",
        detail=detail,
    )


def _prepare_records(
    records: list[SubmissionRecord],
    issues: list[RowIssue],
    requested_ids: set[str] | None,
    include_rejected: bool = False,
) -> tuple[dict[str, list[SubmissionRecord]], list[QueryResult]]:
    selected: dict[str, list[SubmissionRecord]] = {
        "sr": [],
        "springer": [],
        "access": [],
        "frontiers": [],
        "plosone": [],
        "peerj": [],
    }
    results: list[QueryResult] = []
    requested = {item.casefold() for item in requested_ids or set()}
    id_counts = Counter(
        (record.manuscript_id.casefold(), (_journal_kind(record.journal) or ""))
        for record in records
    )

    candidates = [
        record for record in records
        if _journal_kind(record.journal)
        and (requested_ids is None or record.manuscript_id.casefold() in requested)
    ]
    if requested_ids is not None:
        for manuscript_id in sorted(requested_ids):
            if not any(r.manuscript_id.casefold() == manuscript_id.casefold() for r in records):
                results.append(QueryResult(
                    manuscript_id=manuscript_id,
                    title="",
                    journal="未知",
                    status="",
                    portal_update_date="",
                    match_basis="",
                    result_code="not_found_in_workbook",
                    screenshot_path="",
                    detail="本次飞书表中未找到该稿件编号。",
                ))

    for record in candidates:
        if not include_rejected and is_rejected_status(record.phase):
            results.append(_local_result(
                record, "skipped_rejected",
                f"表中状态为 {record.phase}，已跳过；未登录投稿系统。",
            ))
            continue
        kind = _journal_kind(record.journal)
        if not include_rejected and is_rejected_status(record.phase):
            results.append(_local_result(
                record, "skipped_rejected",
                f"表中状态为 {record.phase}，已跳过；未登录投稿系统。",
            ))
            continue
        if id_counts[(record.manuscript_id.casefold(), kind or "")] > 1:
            results.append(_local_result(
                record,
                "ambiguous_duplicate_id",
                "同一期刊中存在重复稿件编号，已跳过该编号。",
            ))
            continue
        matching_issues = [issue for issue in issues if issue.row_number == record.row_number]
        issue_codes = {issue.code for issue in matching_issues}
        if "invalid_query_flag" in issue_codes:
            results.append(_local_result(
                record, "invalid_query_flag", "查询标记无法识别，已跳过该记录。"
            ))
            continue
        if record.query_enabled is False:
            results.append(_local_result(
                record, "skipped_by_query_flag", "飞书表标记为不需要状态查询。"
            ))
            continue
        if _is_pending(record):
            results.append(_local_result(
                record, "skipped_not_submitted", "当前阶段标记为待投稿或准备中，未登录系统查询。"
            ))
            continue
        if not record.email or not record.password:
            results.append(_local_result(
                record, "missing_credentials", "缺少登录账号或密码。"
            ))
            continue
        if not record.title and not record.system_number and not record.manuscript_id:
            results.append(_local_result(
                record, "missing_match_fields", "缺少标题和系统稿号，无法可靠匹配稿件。"
            ))
            continue
        selected[kind or ""].append(record)

    return selected, results


async def _query_sr_record(
    record: SubmissionRecord,
    evidence_root: Path,
) -> QueryResult:
    from springer_nature_profile import fetch

    evidence_dir = evidence_root / re.sub(
        r"[^A-Za-z0-9._-]+", "_", record.manuscript_id
    ).strip("._")[:80]
    tokens = list(dict.fromkeys(
        value for value in (record.system_number, record.manuscript_id) if value
    ))
    config = {
        "journals": [],
        "username": "",
        "password": "",
    }
    journal_cfg = {
        "name": record.journal,
        "full": record.journal,
        "url": SR_URL,
        "username": record.email,
        "password": record.password,
        "journal_filter": record.journal,
        "manuscript_match_tokens": tokens,
        "evidence_dir": str(evidence_dir),
        "evidence_tag": record.manuscript_id,
    }
    try:
        articles, error = await fetch(journal_cfg, config)
    except Exception:
        return _local_result(
            record, "adapter_failed", "SR Playwright 查询适配器启动失败。"
        )
    if error or not articles:
        error_text = str(error or "").casefold()
        if re.search(r"incorrect credentials|invalid credentials|登录未完成|账号、密码", error_text):
            return _local_result(
                record,
                "login_failed",
                "Springer Nature Profile 未接受本次登录凭据；已停止该稿件查询。",
            )
        if re.search(r"captcha|verification code|身份验证|验证码|multi.factor", error_text):
            return _local_result(
                record,
                "authentication_challenge",
                "Springer Nature Profile 要求额外身份验证；已停止查询。",
            )
        if "页面标题无法定位" in error_text:
            reason = "稿件卡片标题无法定位。"
        elif "页面内容未变化" in error_text:
            reason = "点击标题后页面未切换到详情内容。"
        elif "未能在页面确认稿件标题" in error_text:
            reason = "打开后的页面无法核对稿件标题。"
        else:
            reason = "详情页操作未完成；请查看本机错误截图。"
        return _local_result(
            record, "query_failed", f"SR 状态未能确认：{reason}"
        )

    article = articles[0]
    return QueryResult(
        manuscript_id=record.manuscript_id,
        title=record.title or str(article.get("title") or ""),
        journal=record.journal,
        status=str(article.get("status") or ""),
        portal_update_date=str(article.get("status_date") or ""),
        match_basis="system_number_or_manuscript_id",
        result_code="success" if article.get("status") else "status_not_found",
        screenshot_path=str(article.get("evidence_path") or ""),
        detail="已从 Springer Nature Profile 的 Submitted 页面读取。",
    )


def _print_summary(results: list[QueryResult], issues: list[RowIssue]) -> None:
    if issues:
        print(f"飞书表校验提示：{len(issues)} 项（不含账号密码）")
        for issue in issues:
            row = f"第 {issue.row_number} 行" if issue.row_number is not None else "飞书表"
            identity = f" {issue.manuscript_id}" if issue.manuscript_id else ""
            print(f"- {row}{identity}：{issue.message}")
    print(f"\n查询结果：{len(results)} 条")
    for result in results:
        status = f"｜状态：{result.status}" if result.status else ""
        update = f"｜系统更新：{result.portal_update_date}" if result.portal_update_date else ""
        print(f"- {result.journal}｜{result.manuscript_id}｜{result.result_code}{status}{update}")
        if result.screenshot_path:
            print(f"  截图：{result.screenshot_path}")
        if result.detail:
            print(f"  说明：{result.detail}")


async def run_feishu_query(
    source_url: str,
    *,
    table_name: str = "投稿表格",
    manuscript_ids: set[str] | None = None,
    evidence_root: Path = DEFAULT_EVIDENCE_ROOT,
    report_dir: Path = DEFAULT_REPORT_DIR,
    report: bool = False,
    include_rejected: bool = False,
    column_mapping: dict[str, str] | None = None,
    included_journals: set[str] | None = None,
) -> tuple[list[QueryResult], Path | None]:
    source = read_feishu_submissions(
        source_url, table_name=table_name, column_mapping=column_mapping
    )
    if included_journals:
        wanted = {_normalize(value) for value in included_journals}
        source = FeishuSource(
            base_token=source.base_token, table_id=source.table_id,
            table_name=source.table_name,
            records=[r for r in source.records if _normalize(r.journal) in wanted or (_journal_kind(r.journal) or "") in wanted],
            issues=source.issues,
        )
    selected, results = _prepare_records(
        source.records, source.issues, manuscript_ids, include_rejected
    )

    if selected["sr"]:
        for record in selected["sr"]:
            results.append(await _query_sr_record(record, Path(evidence_root)))
    if selected["springer"]:
        for record in selected["springer"]:
            results.append(await _query_sr_record(record, Path(evidence_root)))
    if selected["access"]:
        results.extend(await query_access_records(selected["access"], Path(evidence_root)))
    if selected["frontiers"]:
        results.extend(await query_frontiers_records(selected["frontiers"], Path(evidence_root)))
    if selected["plosone"] or selected["peerj"]:
        from additional_journals_portal import query_additional_records
        results.extend(await query_additional_records(
            selected["plosone"] + selected["peerj"], Path(evidence_root)
        ))

    _print_summary(results, source.issues)
    report_path = None
    if report:
        report_path = write_html_report(
            results,
            Path(report_dir),
            asset_roots=(Path(evidence_root),),
        )
        print(f"\n合并 HTML 简报：{report_path.resolve()}")
    return results, report_path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="从本次提供的飞书多维表格读取投稿记录并查询 SR、IEEE Access、Frontiers。"
    )
    parser.add_argument("--source-url", required=True, help="本次查询的飞书 Wiki/Base 链接")
    parser.add_argument("--table", default="投稿表格", help="Base 中的数据表名称")
    parser.add_argument("--column-map", help="canonical-to-header JSON 字符串或 JSON 文件路径")
    parser.add_argument("--journal", action="append", dest="included_journals", help="只查询指定期刊")
    parser.add_argument("--id", action="append", dest="manuscript_ids", help="指定稿件编号，可重复")
    parser.add_argument("--evidence-root", type=Path, default=DEFAULT_EVIDENCE_ROOT)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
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
    try:
        column_mapping = None
        if args.column_map:
            source = Path(args.column_map)
            column_mapping = json.loads(source.read_text(encoding="utf-8") if source.is_file() else args.column_map)
        asyncio.run(run_feishu_query(
            args.source_url,
            table_name=args.table,
            manuscript_ids=set(args.manuscript_ids) if args.manuscript_ids else None,
            evidence_root=args.evidence_root,
            report_dir=args.report_dir,
            report=args.report,
            include_rejected=args.include_rejected,
            column_mapping=column_mapping,
            included_journals=set(args.included_journals) if args.included_journals else None,
        ))
    except FeishuReadError as exc:
        print(f"飞书读取失败：{exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"查询启动失败：{exc}", file=sys.stderr)
        return 2
    except Exception:
        print("查询流程未能启动；未输出可能包含敏感信息的异常细节。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
