"""One portable entry point for installed journal-monitor skills."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import time

from generic_profiles import (
    VERSION, ProfileError, default_profile, load_profile,
    parse_column_arguments, resolve_path, save_profile, state_root,
)


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def configure(args) -> dict:
    profile_path = args.profile.expanduser().resolve()
    source = {"type": args.source_type, "columns": parse_column_arguments(args.column_map)}
    if args.source_type == "workbook":
        if not args.workbook:
            raise ProfileError("本地输入请提供 --workbook。")
        source["path"] = str(resolve_path(args.workbook, Path.cwd()))
        if args.sheet:
            source["sheet"] = args.sheet
    else:
        if not args.source_url:
            raise ProfileError("飞书输入请提供 --source-url。")
        source["url"] = args.source_url
        field = "sheet" if args.source_type == "feishu_sheet" else "table"
        source[field] = args.sheet if field == "sheet" else args.table
    output_dir = (
        resolve_path(args.output_dir, Path.cwd()) if args.output_dir
        else state_root() / "evidence" / profile_path.stem
    )
    profile = {
        "schema_version": 1,
        "name": profile_path.stem,
        "source": source,
        "output": {
            "directory": str(output_dir),
            "report": args.report,
            "writeback": args.writeback,
        },
        "selection": {
            "skip_rejected": True,
            "journals": args.journal or [],
            "manuscript_ids": [],
        },
        "schedule": {"time": args.time, "timezone": args.timezone},
    }
    saved = save_profile(profile_path, profile, overwrite=args.overwrite)
    return {
        "configured": True, "profile_path": str(saved),
        "source_type": source["type"], "output_directory": str(output_dir),
        "writeback": args.writeback, "skip_rejected": True,
        "schedule_activated": False,
    }


def doctor(profile_path: Path | None = None) -> dict:
    packages = {}
    for name in ("playwright", "selenium", "requests", "openpyxl"):
        try:
            packages[name] = importlib.util.find_spec(name) is not None
        except (ValueError, ImportError):
            packages[name] = False
    edge_candidates = [
        Path(os.environ.get(key, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
        if os.environ.get(key)
    ]
    edge = next((str(path) for path in edge_candidates if path.is_file()), None)
    edge = edge or shutil.which("msedge") or shutil.which("microsoft-edge")
    cli = shutil.which("lark-cli.cmd") or shutil.which("lark-cli")
    browser_roots = []
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        browser_roots.append(Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]))
    if os.environ.get("LOCALAPPDATA"):
        browser_roots.append(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright")
    browser_roots.append(Path.home() / ".cache" / "ms-playwright")
    browser_cache_present = any(
        directory.is_dir() and any(directory.glob("chromium*"))
        for directory in browser_roots
    )
    output = {
        "version": VERSION, "python": sys.executable,
        "python_version": platform.python_version(),
        "python_supported": sys.version_info >= (3, 10),
        "operating_system": platform.system(),
        "full_workflow_platform": "Windows 10/11 with Microsoft Edge",
        "packages": packages, "edge_path": edge,
        "playwright_browser_cache_present": browser_cache_present,
        "lark_cli_available": bool(cli),
        "feishu_authentication": "not_checked; each user must authorize their own account",
        "state_directory": str(state_root()),
        "schedule_activated": False,
    }
    if profile_path:
        profile = load_profile(profile_path)
        source = profile["source"]
        output["profile"] = {
            "path": str(profile_path.resolve()),
            "source_type": source["type"],
            "input_file_exists": Path(source["path"]).is_file() if source["type"] == "workbook" else None,
            "output_directory": profile["output"]["directory"],
            "writeback": profile["output"].get("writeback", False),
        }
    return output


def _normal(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def _journal_matches(journal: str, included: set[str] | None) -> bool:
    if not included:
        return True
    actual = _normal(journal)
    aliases = {"scientificreports": "sr", "ieeeaccess": "access"}
    return aliases.get(actual, actual) in {
        aliases.get(_normal(item), _normal(item)) for item in included
    }


def _selection(profile: dict, args) -> tuple[set[str] | None, set[str] | None, bool]:
    selection = profile.get("selection", {})
    requested = getattr(args, "manuscript_ids", None) or selection.get("manuscript_ids")
    journals = getattr(args, "journal", None) or selection.get("journals")
    return (
        set(requested) if requested else None,
        set(journals) if journals else None,
        bool(getattr(args, "include_rejected", False) or not selection.get("skip_rejected", True)),
    )


def preview(profile_path: Path, args) -> dict:
    """Read source identities only; never open a journal portal or write back."""
    from submission_rules import is_rejected_status, is_withdrawn_status
    profile = load_profile(profile_path)
    source = profile["source"]
    columns = source.get("columns") or None
    if source["type"] == "feishu_sheet":
        from query_feishu_sheet import _read_sheet
        _, _, rows, _ = _read_sheet(
            source["url"], source["sheet"], column_mapping=columns,
            require_outputs=profile["output"].get("writeback", False),
        )
        records = [
            {
                "row_number": row["row_number"],
                "manuscript_id": row["manuscript_id"], "journal": row["journal"],
                "status": row.get("status", "") or row.get("phase", ""),
                "has_credentials": bool(row.get("email") and row.get("password")),
            } for row in rows
        ]
    else:
        if source["type"] == "workbook":
            from submission_workbook import read_submission_workbook
            rows, _ = read_submission_workbook(
                Path(source["path"]), sheet_name=source.get("sheet"), column_mapping=columns
            )
        else:
            from feishu_base import read_feishu_submissions
            data = read_feishu_submissions(
                source["url"], table_name=source["table"], column_mapping=columns
            )
            rows = data.records
        records = [
            {
                "row_number": row.row_number,
                "manuscript_id": row.manuscript_id, "journal": row.journal,
                "status": row.phase, "has_credentials": bool(row.email and row.password),
            } for row in rows
        ]
    requested, journals, include_rejected = _selection(profile, args)
    selected = [
        item for item in records
        if (not requested or item["manuscript_id"].casefold() in {key.casefold() for key in requested})
        and _journal_matches(item["journal"], journals)
    ]
    for item in selected:
        if not include_rejected and is_rejected_status(item["status"]):
            item["selection"] = "skipped_rejected"
        elif is_withdrawn_status(item["status"]):
            item["selection"] = "skipped_withdrawn"
        elif not item["has_credentials"]:
            item["selection"] = "missing_credentials"
        else:
            item["selection"] = "candidate; portal matching still required"
        del item["has_credentials"]
    return {
        "source_type": source["type"], "source_record_count": len(records),
        "selected_record_count": len(selected),
        "rejected_skipped_count": sum(row["selection"] == "skipped_rejected" for row in selected),
        "withdrawn_skipped_count": sum(row["selection"] == "skipped_withdrawn" for row in selected),
        "output_directory": profile["output"]["directory"],
        "writeback_enabled": profile["output"].get("writeback", False),
        "portal_queries_performed": False, "source_written": False, "records": selected,
    }


async def run_profile(profile_path: Path, args) -> dict:
    profile = load_profile(profile_path)
    source = profile["source"]
    output = profile["output"]
    evidence_root = Path(output["directory"])
    report_dir = Path(output.get("report_directory") or evidence_root / "reports")
    requested, journals, include_rejected = _selection(profile, args)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    receipt_path = evidence_root / "profile_runs" / stamp / "profile_metrics.json"
    started = datetime.now().astimezone()
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    receipt = {
        "profile_name": profile.get("name", profile_path.stem),
        "source_type": source["type"], "started_at": started.isoformat(),
        "finished_at": None, "status": "running",
        "writeback_requested": output.get("writeback", False),
        "output_directory": str(evidence_root),
        "token_usage": "not_measured_by_portal_scripts",
    }
    _write_json(receipt_path, receipt)
    results = []
    try:
        common = {
            "manuscript_ids": requested, "evidence_root": evidence_root,
            "report": output.get("report", False),
            "include_rejected": include_rejected,
            "column_mapping": source.get("columns") or None,
            "report_dir": report_dir,
        }
        if source["type"] == "feishu_sheet":
            from query_feishu_sheet import run
            results = await run(
                source["url"], sheet_name=source["sheet"],
                included_journals=journals,
                writeback=output.get("writeback", False), **common,
            )
        elif source["type"] == "workbook":
            from query_workbook import run_workbook_query
            results = await run_workbook_query(
                Path(source["path"]), sheet_name=source.get("sheet"),
                included_journals=journals, **common,
            )
        else:
            from query_feishu import run_feishu_query
            results, _ = await run_feishu_query(
                source["url"], table_name=source["table"],
                included_journals=journals, **common,
            )
        receipt["status"] = "completed"
        receipt["result_count"] = len(results)
        receipt["result_counts"] = dict(Counter(item.result_code for item in results))
        _write_json(receipt_path.parent / "query_results.json", {
            "results": [item.as_public_dict() for item in results],
        })
    except Exception as exc:
        receipt["status"] = "failed"
        receipt["error_type"] = type(exc).__name__
        raise
    finally:
        receipt["finished_at"] = datetime.now().astimezone().isoformat()
        receipt["elapsed_seconds"] = round(time.perf_counter() - wall_start, 3)
        receipt["python_main_process_cpu_seconds"] = round(time.process_time() - cpu_start, 3)
        _write_json(receipt_path, receipt)
    return {"completed": True, "metrics_path": str(receipt_path), **receipt}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="通用期刊投稿状态查询，支持每人独立配置。")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("configure", help="保存自己的输入、列名和输出路径；不自动查询或启用定时")
    config.add_argument("--profile", type=Path, default=default_profile())
    config.add_argument("--source-type", choices=("workbook", "feishu_sheet", "feishu_base"), required=True)
    config.add_argument("--workbook")
    config.add_argument("--source-url")
    config.add_argument("--sheet")
    config.add_argument("--table")
    config.add_argument("--output-dir")
    config.add_argument("--column-map", action="append", help="例如 manuscript_id=稿件编号，可重复")
    config.add_argument("--writeback", action="store_true", help="明确允许回填飞书普通表格")
    config.add_argument("--report", action="store_true")
    config.add_argument("--journal", action="append")
    config.add_argument("--time", default="09:00")
    config.add_argument("--timezone", default="Asia/Shanghai")
    config.add_argument("--overwrite", action="store_true")
    for name, description in (
        ("run", "按配置查询并保存证据"),
        ("preview", "只读核对列名和筛选结果，不登录投稿系统、不回写"),
    ):
        item = commands.add_parser(name, help=description)
        item.add_argument("--profile", type=Path, default=default_profile())
        item.add_argument("--id", action="append", dest="manuscript_ids")
        item.add_argument("--journal", action="append")
        item.add_argument("--include-rejected", action="store_true")
    check = commands.add_parser("doctor", help="检查本机依赖及路径，不登录外部系统")
    check.add_argument("--profile", type=Path)
    schedule = commands.add_parser("schedule", help="管理所选配置的 Windows 每日任务")
    schedule.add_argument("action", choices=("configure", "enable", "disable", "status"))
    schedule.add_argument("--profile", type=Path, default=default_profile())
    schedule.add_argument("--time")
    schedule.add_argument("--timezone")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "configure":
            result = configure(args)
        elif args.command == "doctor":
            result = doctor(args.profile)
        elif args.command == "preview":
            result = preview(args.profile, args)
        elif args.command == "run":
            result = asyncio.run(run_profile(args.profile, args))
        else:
            import schedule_queries as scheduler
            profile = load_profile(args.profile)
            schedule = profile.get("schedule", {})
            if args.action == "configure":
                result = scheduler.configure_profile(
                    args.profile,
                    clock=args.time or schedule.get("time", "09:00"),
                    timezone_name=args.timezone or schedule.get("timezone", "Asia/Shanghai"),
                    python_executable=sys.executable,
                )
            else:
                config_path = scheduler.profile_config_path(args.profile)
                result = getattr(scheduler, args.action)(config_path)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ProfileError, FileNotFoundError, ImportError) as exc:
        print(f"未完成：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Portal or CLI exceptions may contain source secrets; report only type.
        print(f"未完成（{type(exc).__name__}）；请查看本地运行记录。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
