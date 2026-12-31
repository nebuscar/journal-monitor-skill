"""Portable, credential-free configuration for journal status queries."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse


VERSION = "1.0.0"
SOURCE_TYPES = {"workbook", "feishu_sheet", "feishu_base"}
COLUMN_KEYS = {
    "manuscript_id", "journal", "email", "password", "title",
    "system_number", "phase", "status", "query_date", "evidence", "query_remark",
    "query_enabled",
}


class ProfileError(ValueError):
    """A configuration error safe to show without exposing source records."""


def state_root() -> Path:
    configured = os.environ.get("JOURNAL_MONITOR_HOME")
    return Path(configured).expanduser().resolve() if configured else Path.home() / ".journal-monitor"


def default_profile() -> Path:
    return state_root() / "profiles" / "default.json"


def resolve_path(value: str | Path, base: Path) -> Path:
    path = Path(os.path.expandvars(str(value))).expanduser()
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def parse_column_arguments(values: list[str] | None) -> dict[str, str]:
    mapping = {}
    for value in values or []:
        key, separator, header = value.partition("=")
        if not separator or key.strip() not in COLUMN_KEYS or not header.strip():
            raise ProfileError(
                "--column-map 格式为 canonical=实际表头；可用字段："
                + ", ".join(sorted(COLUMN_KEYS))
            )
        key = key.strip()
        if key in mapping:
            raise ProfileError(f"字段映射重复：{key}")
        mapping[key] = header.strip()
    return mapping


def _allowed_keys(value: dict, allowed: set[str], label: str) -> None:
    if set(value) - allowed:
        raise ProfileError(f"{label} 含不支持的配置键；不要在配置中存放账号密码。")


def validate_profile(profile: dict) -> dict:
    if not isinstance(profile, dict) or profile.get("schema_version") != 1:
        raise ProfileError("配置必须为 schema_version=1 的 JSON 对象。")
    _allowed_keys(
        profile, {"schema_version", "name", "source", "output", "selection", "schedule"},
        "配置",
    )
    source = profile.get("source")
    output = profile.get("output")
    selection = profile.get("selection", {})
    schedule = profile.get("schedule", {})
    if not all(isinstance(item, dict) for item in (source, output, selection, schedule)):
        raise ProfileError("source、output、selection、schedule 必须为对象。")
    _allowed_keys(source, {"type", "path", "url", "sheet", "table", "columns"}, "source")
    _allowed_keys(output, {"directory", "report", "report_directory", "writeback"}, "output")
    _allowed_keys(selection, {"journals", "manuscript_ids", "skip_rejected"}, "selection")
    _allowed_keys(schedule, {"time", "timezone"}, "schedule")
    source_type = source.get("type")
    if source_type not in SOURCE_TYPES:
        raise ProfileError("source.type 支持 workbook、feishu_sheet、feishu_base。")
    if source_type == "workbook":
        if not isinstance(source.get("path"), str) or not source["path"].strip():
            raise ProfileError("本地表格需设置 source.path。")
        if Path(source["path"]).suffix.casefold() != ".xlsx":
            raise ProfileError("本地输入支持 .xlsx 文件。")
    else:
        url = urlparse(str(source.get("url", "")))
        if url.scheme != "https" or not url.netloc or url.username or url.password:
            raise ProfileError("飞书输入需设置不包含登录凭据的 HTTPS 链接。")
        field = "sheet" if source_type == "feishu_sheet" else "table"
        if not isinstance(source.get(field), str) or not source[field].strip():
            raise ProfileError(f"请明确设置 source.{field}，不要假定其他人的表名。")
    columns = source.get("columns", {})
    if not isinstance(columns, dict) or set(columns) - COLUMN_KEYS:
        raise ProfileError("source.columns 含未知字段。")
    if any(not isinstance(value, str) or not value.strip() for value in columns.values()):
        raise ProfileError("列名映射必须为非空文本。")
    if len(set(columns.values())) != len(columns):
        raise ProfileError("不同字段不能映射到相同的列名。")
    if not isinstance(output.get("directory"), str) or not output["directory"].strip():
        raise ProfileError("请设置 output.directory。")
    for field in ("report", "writeback"):
        if field in output and not isinstance(output[field], bool):
            raise ProfileError(f"output.{field} 必须是 true 或 false。")
    if output.get("writeback") and source_type != "feishu_sheet":
        raise ProfileError("当前仅支持飞书普通表格回写；Excel 和多维表格输出到证据目录。")
    for field in ("journals", "manuscript_ids"):
        if field in selection and (
            not isinstance(selection[field], list)
            or any(not isinstance(item, str) or not item.strip() for item in selection[field])
        ):
            raise ProfileError(f"selection.{field} 必须为文本数组。")
    if "skip_rejected" in selection and not isinstance(selection["skip_rejected"], bool):
        raise ProfileError("selection.skip_rejected 必须为 true 或 false。")
    if schedule:
        import re
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(schedule.get("time", "09:00"))):
            raise ProfileError("schedule.time 格式须为 HH:MM。")
        if not isinstance(schedule.get("timezone", "Asia/Shanghai"), str):
            raise ProfileError("schedule.timezone 须为 IANA 时区名称。")
    return profile


def load_profile(path: Path) -> dict:
    path = path.expanduser().resolve()
    try:
        profile = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ProfileError("无法读取配置；请先运行 configure 并指定自己的输入源。") from exc
    validate_profile(profile)
    # Paths are interpreted relative to the profile, never the install folder.
    profile["output"]["directory"] = str(resolve_path(profile["output"]["directory"], path.parent))
    if profile["output"].get("report_directory"):
        profile["output"]["report_directory"] = str(
            resolve_path(profile["output"]["report_directory"], path.parent)
        )
    if profile["source"]["type"] == "workbook":
        profile["source"]["path"] = str(resolve_path(profile["source"]["path"], path.parent))
    return profile


def save_profile(path: Path, profile: dict, *, overwrite: bool = False) -> Path:
    validate_profile(profile)
    path = path.expanduser().resolve()
    if path.exists() and not overwrite:
        raise ProfileError("配置已存在；更换名称，或使用 --overwrite 明确更新此配置。")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path
