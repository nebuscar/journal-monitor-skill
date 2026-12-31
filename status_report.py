"""Create one self-contained HTML report for a completed journal query run."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import base64
import os
import html
import json
import mimetypes
from pathlib import Path
import re
from submission_rules import registration_status


BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")

STYLE = """
:root{color-scheme:light;--ink:#1d2939;--muted:#667085;--line:#d9e1ea;--brand:#164e8a;--surface:#f5f8fc;--accent:#eaf2fb}
*{box-sizing:border-box}body{margin:0;background:#eef2f6;color:var(--ink);font:15px/1.6 "Segoe UI","Microsoft YaHei",Arial,sans-serif}
main{max-width:1120px;margin:28px auto;padding:0 18px 40px}.sheet{background:#fff;border:1px solid var(--line);border-radius:14px;box-shadow:0 8px 30px #172b4d12;overflow:hidden}
header{padding:28px 32px;background:linear-gradient(120deg,#123d68,#1f659c);color:#fff}h1{margin:0 0 5px;font-size:27px}header p{margin:0;color:#e3eef9}
section{padding:24px 32px;border-top:1px solid var(--line)}h2{margin:0 0 12px;color:var(--brand);font-size:21px}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:9px}table{width:100%;border-collapse:collapse;min-width:780px}
th,td{text-align:left;padding:9px 11px;border-bottom:1px solid var(--line);vertical-align:top}th{background:var(--accent);color:#173f68}
tbody tr:last-child td{border-bottom:0}td:first-child{font-weight:600;white-space:nowrap}.gallery{display:grid;grid-template-columns:1fr;gap:18px}
figure{margin:0;padding:11px;border:1px solid var(--line);border-radius:10px;background:var(--surface)}figure img{display:block;max-width:100%;height:auto;margin:auto}
figcaption{padding:8px 3px 0;font-size:14px;color:#344054}.empty{color:var(--muted)}footer{padding:16px 32px 22px;color:var(--muted);font-size:13px}
@media(min-width:850px){.gallery{grid-template-columns:repeat(2,minmax(0,1fr))}}@media print{body{background:#fff}main{margin:0;max-width:none;padding:0}.sheet{box-shadow:none;border:0}section,figure{break-inside:avoid}}
"""


def _value(item, *names: str) -> str:
    for name in names:
        value = item.get(name) if isinstance(item, dict) else getattr(item, name, None)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _image_data(path_text: str, allowed_roots: tuple[Path, ...]) -> tuple[str, str] | None:
    if not path_text:
        return None
    path = Path(path_text).expanduser().resolve()
    if not any(_is_within(path, root) for root in allowed_roots):
        return None
    if not path.is_file():
        return None
    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if mime_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        return None
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return mime_type, encoded


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except ValueError:
        return False


RESULT_LABELS = {
    "success": "",
    "authentication_challenge": "需人工验证",
    "account_stopped": "已停止查询",
    "session_expired": "会话已过期",
    "browser_unavailable": "浏览器不可用",
    "ambiguous_match": "稿件匹配不唯一",
    "manuscript_not_found": "未找到稿件",
    "detail_page_not_opened": "未打开详情页",
    "detail_identity_unconfirmed": "稿件身份未确认",
    "review_forum_not_opened": "未打开 Review Forum",
    "login_unconfirmed": "未确认登录状态",
    "login_failed": "登录凭据未通过",
    "login_form_not_found": "未识别到登录表单",
    "portal_access_rejected": "投稿门户拒绝访问",
    "login_choice_not_found": "未找到登录入口",
    "portal_unavailable": "投稿门户不可用",
    "unsupported_frontiers_phase": "草稿或尚未投稿，未查询",
    "status_not_found": "未识别到状态",
    "screenshot_failed": "截图未保存",
    "missing_credentials": "缺少登录凭据",
    "missing_match_fields": "缺少稿件匹配信息",
    "adapter_failed": "查询适配器启动失败",
    "query_failed": "查询失败",
    "unsupported_journal": "暂不支持该期刊",
    "skipped_by_query_flag": "本轮跳过",
    "skipped_not_submitted": "尚未投稿",
    "invalid_query_flag": "查询标记无效",
    "ambiguous_duplicate_id": "稿件编号重复",
    "not_found_in_workbook": "工作簿中未找到",
}


def _make_entries(
    items: list[object],
    queried_at: str,
    allowed_roots: tuple[Path, ...],
) -> list[dict[str, str]]:
    entries = []
    for item in items:
        manuscript_id = _value(item, "manuscript_id", "id")
        journal = _value(item, "journal")
        if not manuscript_id or not journal:
            continue
        result_code = _value(item, "result_code")
        raw_status = _value(item, "status")
        status = (
            registration_status(result_code, raw_status)
            if result_code else raw_status or "待查询"
        )
        entry = {
            "manuscript_id": manuscript_id,
            "journal": journal,
            "status": status,
            "queried_at": _value(item, "queried_at") or queried_at,
            "portal_update_date": _value(item, "portal_update_date", "status_date"),
            "screenshot_type": _value(item, "screenshot_type") or "稿件状态详情页",
            "screenshot_mime": "",
            "screenshot_base64": "",
        }
        screenshot_path = _value(item, "screenshot_path", "evidence_path")
        image = _image_data(screenshot_path, allowed_roots)
        if image:
            entry["screenshot_mime"], entry["screenshot_base64"] = image
        entries.append(entry)
    return entries


def _entry_key(entry: dict[str, str]) -> tuple[str, str]:
    return entry["journal"].casefold(), entry["manuscript_id"].casefold()


@contextmanager
def _report_lock(lock_path: Path):
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _render_rows(entries: list[dict[str, str]]) -> tuple[str, str]:
    table_rows: list[str] = []
    figures: list[str] = []
    for item in entries:
        manuscript_id = item["manuscript_id"]
        journal = item["journal"]
        status = item["status"]
        queried_at = item["queried_at"]
        update_date = item["portal_update_date"] or "—"
        table_rows.append(
            "<tr>"
            f"<td>{html.escape(manuscript_id)}</td>"
            f"<td>{html.escape(journal)}</td>"
            f"<td>{html.escape(status)}</td>"
            f"<td>{html.escape(queried_at)}</td>"
            f"<td>{html.escape(update_date)}</td>"
            "</tr>"
        )

        if item["screenshot_base64"] and item["screenshot_mime"]:
            caption = f"{journal}｜稿件 {manuscript_id}｜{item['screenshot_type']}"
            figures.append(
                "<figure>"
                f'<img src="data:{html.escape(item["screenshot_mime"])};base64,'
                f'{item["screenshot_base64"]}" '
                f'alt="{html.escape(caption, quote=True)}">'
                f"<figcaption><strong>{html.escape(caption)}</strong></figcaption>"
                "</figure>"
            )

    if not table_rows:
        table_html = '<tr><td colspan="5" class="empty">本轮没有可展示的稿件记录</td></tr>'
    else:
        table_html = "".join(table_rows)
    if not figures:
        gallery_html = '<p class="empty">本轮没有可嵌入的证据截图。</p>'
    else:
        gallery_html = '<div class="gallery">' + "".join(figures) + "</div>"
    return table_html, gallery_html


def _read_embedded_entries(html_path: Path) -> list[dict[str, str]]:
    """Load the merge data stored inside the single self-contained HTML file."""
    if not html_path.exists():
        return []
    content = html_path.read_text(encoding="utf-8")
    match = re.search(
        r'<script id="report-data" type="application/json">(.*?)</script>',
        content,
        flags=re.DOTALL,
    )
    if not match:
        return []
    entries = json.loads(match.group(1))
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("invalid embedded report data")
    return entries


def write_html_report(
    items: list[object],
    output_dir: Path,
    *,
    queried_at: datetime | None = None,
    asset_roots: tuple[Path, ...] = (),
) -> Path:
    """Update one daily HTML report shared by all journal query entry points."""
    run_time = queried_at or datetime.now(BEIJING)
    run_time = run_time.astimezone(BEIJING)
    display_time = run_time.strftime("%Y-%m-%d %H:%M:%S（北京时间）")
    day = run_time.strftime("%Y-%m-%d")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    allowed_roots = (
        destination.parent,
        Path(__file__).resolve().parent / ".journal-monitor",
        *asset_roots,
    )
    report_entries = _make_entries(items, display_time, allowed_roots)
    html_path = destination / f"journal_status_report_{day}.html"
    with _report_lock(destination / ".journal_status_report.lock"):
        try:
            prior_entries = _read_embedded_entries(html_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError(f"无法读取当日简报中的合并数据：{html_path}") from exc

        merged = {_entry_key(entry): entry for entry in prior_entries}
        for entry in report_entries:
            merged[_entry_key(entry)] = entry
        entries = sorted(merged.values(), key=_entry_key)

        table_html, gallery_html = _render_rows(entries)
        embedded_data = (
            json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
            .replace("&", "\\u0026")
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
        )
        content = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>期刊稿件状态查询简报｜{html.escape(day)}</title>
<style>{STYLE}</style></head><body><main><article class="sheet">
<header><h1>期刊稿件状态查询简报</h1><p>报告日期：{html.escape(day)}（北京时间）</p></header>
<section><h2>稿件状态</h2><div class="table-wrap"><table>
<thead><tr><th>稿件编号</th><th>期刊</th><th>当前状态</th><th>查询时间</th><th>系统更新时间</th></tr></thead>
<tbody>{table_html}</tbody></table></div></section>
<section><h2>查询证据截图</h2>{gallery_html}</section>
<footer>证据截图以内嵌方式保存，可离线打开。</footer>
</article></main><script id="report-data" type="application/json">{embedded_data}</script></body></html>"""

        html_tmp = html_path.with_suffix(".html.tmp")
        html_tmp.write_text(content, encoding="utf-8")
        html_tmp.replace(html_path)
    return html_path
