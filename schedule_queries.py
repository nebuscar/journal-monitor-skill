"""Configure and run local daily manuscript queries through Windows Task Scheduler.

Only source selection and scheduling metadata are saved here. Login credentials
continue to be read by query_feishu_sheet.py from the selected Feishu sheet.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PROJECT_DIR = Path(__file__).resolve().parent
STATE_DIR = PROJECT_DIR / ".journal-monitor"
DEFAULT_CONFIG = STATE_DIR / "schedule.json"
DEFAULT_TASK_NAME = "JournalMonitor-DailyQuery"
BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
ET.register_namespace("", TASK_NS)


class ScheduleError(RuntimeError):
    """A safe error that never includes account credentials."""


def _now() -> datetime:
    return datetime.now(BEIJING)


def _schedule_zone(name: str):
    """Resolve zones whose daily UTC offset is stable over the next year."""
    if name == "Asia/Shanghai":
        return BEIJING
    if name in {"UTC", "Etc/UTC"}:
        return timezone.utc
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ScheduleError(
            "无法识别定时时区；Windows 上请安装 tzdata，或使用 Asia/Shanghai/UTC。"
        ) from exc
    year = datetime.now(timezone.utc).year
    offsets = {
        datetime(candidate_year, month, 15, 12, tzinfo=zone).utcoffset()
        for candidate_year in (year, year + 1)
        for month in range(1, 13)
    }
    if len(offsets) != 1:
        raise ScheduleError(
            "当前 Windows 定时器仅支持未来一年内 UTC 偏移固定的时区；"
            "包含夏令时的地区请使用 UTC 设置每日时间。"
        )
    return zone


def profile_config_path(profile_path: Path) -> Path:
    profile = Path(profile_path).expanduser().resolve()
    digest = hashlib.sha256(str(profile).casefold().encode("utf-8")).hexdigest()[:10]
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", profile.stem).strip("-.")[:36] or "profile"
    return profile.parent / ".schedule" / f"{stem}-{digest}.json"


def _state_dir(config: dict, config_path: Path) -> Path:
    return config_path.resolve().parent if config["schema_version"] == 2 else STATE_DIR


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _read_config(path: Path) -> dict:
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ScheduleError("未找到可读取的定时配置，请先运行 configure。") from exc
    if config.get("schema_version") not in {1, 2}:
        raise ScheduleError("定时配置版本不受支持。")
    _validate_time(config.get("time", ""))
    if config["schema_version"] == 1:
        if config.get("timezone") != "Asia/Shanghai":
            raise ScheduleError("旧版定时配置仅支持 Asia/Shanghai 时区。")
        source = urlparse(str(config.get("source_url", "")))
        if source.scheme != "https" or not source.netloc or source.username or source.password:
            raise ScheduleError("源表链接须为不包含登录凭据的 HTTPS 链接。")
        if not str(config.get("sheet", "")).strip():
            raise ScheduleError("工作表名称不能为空。")
    else:
        _schedule_zone(str(config.get("timezone", "")))
        if not Path(str(config.get("profile_path", ""))).is_absolute():
            raise ScheduleError("通用定时配置缺少绝对 profile 路径。")
        if not Path(str(config.get("python_executable", ""))).is_absolute():
            raise ScheduleError("通用定时配置缺少绝对 Python 路径。")
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", str(config.get("task_name", ""))):
        raise ScheduleError("定时任务名称无效。")
    return config


def _validate_time(value: str) -> str:
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(value)):
        raise ScheduleError("时间格式须为 HH:MM，例如 09:00。")
    return value


def _python_paths(config: dict | None = None) -> tuple[Path, Path]:
    if config and config.get("schema_version") == 2:
        python = Path(config["python_executable"]).expanduser().resolve()
        pythonw = python.with_name("pythonw.exe")
    else:
        python = PROJECT_DIR / ".venv" / "Scripts" / "python.exe"
        pythonw = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if not python.is_file():
        raise ScheduleError("找不到配置的 Python，请先初始化运行环境或重新配置 --python。")
    if not pythonw.is_file():
        raise ScheduleError("找不到 pythonw.exe，无法隐藏定时任务的控制台窗口。")
    return python, pythonw


def _powershell_json(script: str, **variables: str) -> dict:
    if os.name != "nt":
        raise ScheduleError("Windows 任务计划程序仅能在 Windows 本机配置。")
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); " + script
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    environment = os.environ.copy()
    environment.update(variables)
    try:
        result = subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-WindowStyle", "Hidden", "-EncodedCommand", encoded,
            ],
            env=environment, cwd=PROJECT_DIR, capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScheduleError("无法完成 Windows 任务计划程序操作。") from exc
    if result.returncode:
        diagnostic = result.stderr.decode("utf-8", errors="ignore").casefold()
        if "0x80070005" in diagnostic or "access is denied" in diagnostic:
            raise ScheduleError("Windows 任务计划程序拒绝访问，当前用户缺少注册任务权限。")
        raise ScheduleError("Windows 任务计划程序操作失败，未输出原始异常。")
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return json.loads(result.stdout.decode(encoding))
        except (ValueError, UnicodeError):
            continue
    raise ScheduleError("Windows 任务计划程序返回内容无法解析。")


def _current_user_sid() -> str:
    result = _powershell_json(
        "$ErrorActionPreference='Stop'; "
        "@{sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value} "
        "| ConvertTo-Json -Compress"
    )
    sid = str(result.get("sid", ""))
    if not sid.startswith("S-1-"):
        raise ScheduleError("无法确定当前 Windows 用户。")
    return sid


def _next_occurrence(clock: str, timezone_name: str = "Asia/Shanghai") -> datetime:
    hour, minute = map(int, clock.split(":"))
    current = datetime.now(_schedule_zone(timezone_name))
    boundary = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if boundary <= current:
        boundary += timedelta(days=1)
    return boundary


def _task_xml(config: dict, config_path: Path) -> tuple[str, datetime]:
    _, pythonw = _python_paths(config)
    task = ET.Element(f"{{{TASK_NS}}}Task", {"version": "1.2"})

    def element(parent, name: str, text: str | None = None, **attrs):
        child = ET.SubElement(parent, f"{{{TASK_NS}}}{name}", attrs)
        if text is not None:
            child.text = text
        return child

    registration = element(task, "RegistrationInfo")
    element(registration, "Description",
            "Daily manuscript status queries from the configured source/profile; "
            "already rejected and withdrawn rows are skipped unless explicitly configured otherwise.")
    boundary = _next_occurrence(config["time"], config["timezone"])
    triggers = element(task, "Triggers")
    daily = element(triggers, "CalendarTrigger")
    element(daily, "StartBoundary", boundary.isoformat())
    element(daily, "Enabled", "true")
    by_day = element(daily, "ScheduleByDay")
    element(by_day, "DaysInterval", "1")
    principals = element(task, "Principals")
    principal = element(principals, "Principal", id="Author")
    element(principal, "UserId", _current_user_sid())
    element(principal, "LogonType", "InteractiveToken")
    element(principal, "RunLevel", "LeastPrivilege")
    settings = element(task, "Settings")
    for name, text in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("AllowHardTerminate", "true"),
        ("StartWhenAvailable", "false"),
        ("RunOnlyIfNetworkAvailable", "false"),
        ("AllowStartOnDemand", "true"),
        ("Enabled", "true"),
        ("Hidden", "true"),
        ("RunOnlyIfIdle", "false"),
        ("WakeToRun", "false"),
        ("ExecutionTimeLimit", "PT2H"),
        ("Priority", "7"),
    ):
        element(settings, name, text)
    actions = element(task, "Actions", Context="Author")
    action = element(actions, "Exec")
    element(action, "Command", str(pythonw))
    element(action, "Arguments", subprocess.list2cmdline([
        str(Path(__file__).resolve()), "run", "--config", str(config_path.resolve()),
    ]))
    element(action, "WorkingDirectory", str(PROJECT_DIR))
    return ET.tostring(task, encoding="unicode"), boundary


def configure(config_path: Path, source_url: str, sheet: str, clock: str,
              task_name: str) -> dict:
    _validate_time(clock)
    config = {
        "schema_version": 1,
        "source_url": source_url,
        "sheet": sheet,
        "time": clock,
        "timezone": "Asia/Shanghai",
        "task_name": task_name,
        "skip_rejected": True,
        "configured_at": _now().isoformat(),
        "activation": "not_applied",
    }
    # Validate source fields through the same contract used by the runner.
    parsed = urlparse(source_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ScheduleError("源表链接须为不包含登录凭据的 HTTPS 链接。")
    if not sheet.strip():
        raise ScheduleError("工作表名称不能为空。")
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", task_name):
        raise ScheduleError("任务名称仅支持英文、数字、空格、下划线、点和连字符。")
    _python_paths()
    _atomic_json(config_path, config)
    return {"configured": True, "config_path": str(config_path), **config}


def configure_profile(
    profile_path: Path,
    clock: str | None = None,
    timezone_name: str | None = None,
    python_executable: Path | None = None,
    config_path: Path | None = None,
    task_name: str | None = None,
) -> dict:
    """Configure a portable profile without changing any Windows task."""
    profile_path = Path(profile_path).expanduser().resolve()
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ScheduleError("找不到可读取的查询 profile。") from exc
    if not isinstance(profile, dict) or profile.get("schema_version") != 1:
        raise ScheduleError("查询 profile 版本不受支持。")
    source = profile.get("source") or {}
    if not isinstance(source, dict) or source.get("type") not in {
        "workbook", "feishu_sheet", "feishu_base"
    }:
        raise ScheduleError("查询 profile 的 source.type 不受支持。")
    schedule = profile.get("schedule") or {}
    if not isinstance(schedule, dict):
        raise ScheduleError("查询 profile 的 schedule 须为对象。")
    clock = _validate_time(clock or schedule.get("time") or "09:00")
    timezone_name = timezone_name or schedule.get("timezone") or "Asia/Shanghai"
    _schedule_zone(timezone_name)
    python = Path(python_executable or sys.executable).expanduser().resolve()
    if python.name.casefold() == "pythonw.exe":
        python = python.with_name("python.exe")
    digest = hashlib.sha256(
        str(profile_path).casefold().encode("utf-8")
    ).hexdigest()[:10]
    stem = re.sub(
        r"[^A-Za-z0-9_.-]+", "-", profile_path.stem
    ).strip("-.")[:36] or "profile"
    task_name = task_name or f"JournalMonitor-{stem}-{digest}"
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", task_name):
        raise ScheduleError("任务名称仅支持英文、数字、空格、下划线、点和连字符。")
    config_path = Path(config_path or profile_config_path(profile_path)).resolve()
    config = {
        "schema_version": 2,
        "profile_path": str(profile_path),
        "python_executable": str(python),
        "time": clock,
        "timezone": timezone_name,
        "task_name": task_name,
        "configured_at": _now().isoformat(),
        "activation": "not_applied",
    }
    _python_paths(config)
    _atomic_json(config_path, config)
    return {"configured": True, "config_path": str(config_path), **config}


def enable(config_path: Path) -> dict:
    config = _read_config(config_path)
    xml, boundary = _task_xml(config, config_path)
    xml_path = _state_dir(config, config_path) / f"{config_path.stem}_task.xml"
    if config["schema_version"] == 1:
        xml_path = STATE_DIR / "schedule_task.xml"
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_text(xml, encoding="utf-8")
    _powershell_json(
        "$ErrorActionPreference='Stop'; "
        "$xml=[IO.File]::ReadAllText($env:JM_SCHEDULE_XML); "
        "Register-ScheduledTask -TaskName $env:JM_SCHEDULE_TASK "
        "-Xml $xml -Force | Out-Null; "
        "@{registered=$true} | ConvertTo-Json -Compress",
        JM_SCHEDULE_XML=str(xml_path), JM_SCHEDULE_TASK=config["task_name"],
    )
    config["activation"] = "enabled"
    config["enabled_at"] = _now().isoformat()
    config["next_start_boundary"] = boundary.isoformat()
    _atomic_json(config_path, config)
    return status(config_path)


def disable(config_path: Path) -> dict:
    config = _read_config(config_path)
    _powershell_json(
        "$ErrorActionPreference='Stop'; "
        "Disable-ScheduledTask -TaskName $env:JM_SCHEDULE_TASK | Out-Null; "
        "@{disabled=$true} | ConvertTo-Json -Compress",
        JM_SCHEDULE_TASK=config["task_name"],
    )
    config["activation"] = "disabled"
    config["disabled_at"] = _now().isoformat()
    _atomic_json(config_path, config)
    return status(config_path)


def status(config_path: Path) -> dict:
    config = _read_config(config_path)
    observed = _powershell_json(
        "$ErrorActionPreference='Stop'; "
        "$task=Get-ScheduledTask -TaskName $env:JM_SCHEDULE_TASK "
        "-ErrorAction SilentlyContinue; "
        "if($null -eq $task){@{exists=$false} | ConvertTo-Json -Compress; exit 0}; "
        "$info=Get-ScheduledTaskInfo -TaskName $env:JM_SCHEDULE_TASK; "
        "@{exists=$true;state=[string]$task.State;"
        "enabled=[bool]$task.Settings.Enabled;"
        "next_run_time=$info.NextRunTime.ToString('o');"
        "last_run_time=$info.LastRunTime.ToString('o');"
        "last_task_result=$info.LastTaskResult;"
        "start_boundary=$task.Triggers[0].StartBoundary;"
        "logon_type=[string]$task.Principal.LogonType;"
        "run_level=[string]$task.Principal.RunLevel;"
        "multiple_instances=[string]$task.Settings.MultipleInstances;"
        "start_when_available=[bool]$task.Settings.StartWhenAvailable;"
        "command=$task.Actions[0].Execute;"
        "arguments=$task.Actions[0].Arguments;"
        "working_directory=$task.Actions[0].WorkingDirectory} "
        "| ConvertTo-Json -Compress",
        JM_SCHEDULE_TASK=config["task_name"],
    )
    output = {
        "config_path": str(config_path), "task_name": config["task_name"],
        "configured_time": config["time"], "timezone": config["timezone"],
        "windows_task": observed,
    }
    if config["schema_version"] == 1:
        output.update({
            "source_url": config["source_url"], "sheet": config["sheet"],
            "skip_rejected": True,
        })
    else:
        output.update({
            "profile_path": config["profile_path"],
            "python_executable": config["python_executable"],
            "selection_rules": "from_current_profile",
        })
    return output


@contextmanager
def _run_lock(path: Path):
    """Use an OS file lock so a crashed runner does not leave a stale lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    try:
        stream.seek(0)
        if not stream.read(1):
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ScheduleError("已有一次定时查询仍在运行，本次不重叠启动。") from exc
        else:
            raise ScheduleError("此定时运行器仅支持 Windows。")
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        stream.close()


def run_once(config_path: Path) -> int:
    config = _read_config(config_path)
    python, _ = _python_paths(config)
    state_dir = _state_dir(config, config_path)
    run_id = _now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = state_dir / "schedule_runs" / f"{run_id}.json"
    started = _now()
    wall_start = time.perf_counter()
    record = {
        "run_id": run_id, "task_name": config["task_name"],
        "started_at": started.isoformat(), "finished_at": None,
        "status": "starting", "return_code": None,
        "notes": [
            "Task Scheduler runs the local query script directly, without starting a Codex turn.",
            "No login credentials or raw subprocess output are copied into this scheduler log.",
            "Detailed query/registration metrics and evidence are saved by query_feishu_sheet.py.",
        ],
    }
    if config["schema_version"] == 1:
        record.update({
            "source_url": config["source_url"], "sheet": config["sheet"],
            "skip_rejected": True,
        })
        command = [
            str(python), str(PROJECT_DIR / "query_feishu_sheet.py"),
            "--source-url", config["source_url"], "--sheet", config["sheet"],
        ]
    else:
        profile = Path(config["profile_path"])
        if not profile.is_file():
            raise ScheduleError("定时查询 profile 已移动或不存在，请重新配置。")
        record["profile_path"] = str(profile)
        record["selection_rules"] = "from_current_profile"
        command = [
            str(python), str(PROJECT_DIR / "journal_monitor.py"),
            "run", "--profile", str(profile),
        ]
    _atomic_json(log_path, record)
    try:
        with _run_lock(state_dir / f"{config_path.stem}_query.lock"):
            record["status"] = "running"
            _atomic_json(log_path, record)
            environment = os.environ.copy()
            environment["PYTHONUTF8"] = "1"
            environment["PYTHONIOENCODING"] = "utf-8"
            environment["JOURNAL_DISABLE_NOTIFICATIONS"] = "1"
            # A future OS run must not inherit an unrelated Codex request's
            # token context from the environment that registered the schedule.
            environment.pop("CODEX_THREAD_ID", None)
            result = subprocess.run(
                command,
                cwd=PROJECT_DIR, env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=6900,
            )
            record["return_code"] = result.returncode
            record["status"] = "completed" if result.returncode == 0 else "failed"
    except subprocess.TimeoutExpired:
        record["status"] = "timed_out"
        record["return_code"] = 124
    except (OSError, ScheduleError) as exc:
        record["status"] = "not_started"
        record["error_type"] = type(exc).__name__
        record["return_code"] = 2
    finally:
        record["finished_at"] = _now().isoformat()
        record["elapsed_seconds"] = round(time.perf_counter() - wall_start, 3)
        _atomic_json(log_path, record)
    return int(record["return_code"] or 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地稿件状态每日定时查询。")
    commands = parser.add_subparsers(dest="command", required=True)
    configure_parser = commands.add_parser("configure", help="保存配置，尚不启动定时任务")
    configure_parser.add_argument("--config", type=Path)
    source_group = configure_parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--source-url", help="旧版飞书普通表格链接")
    source_group.add_argument("--profile", type=Path, help="通用查询配置 JSON")
    configure_parser.add_argument("--sheet", default="投稿")
    configure_parser.add_argument("--time", help="每日时间 HH:MM；默认使用 profile 或 09:00")
    configure_parser.add_argument("--timezone", help="默认使用 profile 或 Asia/Shanghai")
    configure_parser.add_argument("--python", type=Path, help="profile 模式使用的 python.exe")
    configure_parser.add_argument("--task-name", help="省略时自动生成稳定且独立的任务名")
    for name, help_text in (
        ("enable", "安装/更新并启用每日任务"),
        ("disable", "停用每日任务"),
        ("status", "查看配置与 Windows 任务的实际状态"),
        ("run", "立即运行一次配置的查询"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path)
        command.add_argument("--profile", type=Path, help="使用此 profile 的独立定时配置")
    args = parser.parse_args(argv)
    try:
        config_path = (
            args.config.expanduser().resolve() if args.config
            else profile_config_path(args.profile) if args.profile
            else DEFAULT_CONFIG
        )
        if args.command == "configure":
            if args.profile:
                output = configure_profile(
                    args.profile,
                    clock=args.time,
                    timezone_name=args.timezone,
                    python_executable=args.python,
                    config_path=config_path,
                    task_name=args.task_name,
                )
            else:
                if args.python or args.timezone not in {None, "Asia/Shanghai"}:
                    raise ScheduleError("--python 或其他时区须配合 --profile 使用。")
                output = configure(
                    config_path, args.source_url, args.sheet,
                    args.time or "09:00", args.task_name or DEFAULT_TASK_NAME,
                )
        elif args.command == "enable":
            output = enable(config_path)
        elif args.command == "disable":
            output = disable(config_path)
        elif args.command == "status":
            output = status(config_path)
        else:
            return run_once(config_path)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except ScheduleError as exc:
        if sys.stderr:
            print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
