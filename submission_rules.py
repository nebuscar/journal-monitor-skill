"""Source-independent rules for selecting manuscript status queries."""

import re


LOGIN_ERROR_CODES = frozenset({
    "missing_credentials", "invalid_credentials", "login_failed",
    "login_unconfirmed", "login_button_missing", "authentication_challenge",
    "session_expired", "account_stopped",
})
QUERY_ERROR_CODES = frozenset({
    "query_failed", "adapter_failed", "browser_unavailable",
    "portal_unavailable", "list_not_ready", "navigation_failed",
    "timeout", "network_error", "unsupported_journal",
})
SKIPPED_RESULT_CODES = frozenset({
    "skipped_rejected", "skipped_withdrawn", "skipped_by_query_flag",
    "skipped_not_submitted",
})


def registration_status(result_code: str, status: str = "") -> str:
    """Return a stable cell value; diagnostics belong in a separate remark."""
    code = str(result_code or "").strip()
    value = str(status or "").strip()
    if code in SKIPPED_RESULT_CODES:
        return value or "待查询"
    if code in {"success", "dashboard_only", "screenshot_failed"} and value:
        return value
    if code in LOGIN_ERROR_CODES:
        return "无法登录"
    if code in QUERY_ERROR_CODES:
        return "无法查询"
    return "其他异常"


def registration_remark(result_code: str, detail: str = "") -> str:
    """Return a label-free remark of at most ten characters."""
    if result_code in {"success", "dashboard_only"} | SKIPPED_RESULT_CODES:
        return ""
    labels = {
        "missing_credentials": "缺少账号密码",
        "invalid_credentials": "账号密码错误",
        "login_failed": "登录失败",
        "login_unconfirmed": "登录未确认",
        "authentication_challenge": "需要身份验证",
        "session_expired": "登录已过期",
        "portal_unavailable": "系统暂不可用",
        "browser_unavailable": "浏览器启动失败",
        "adapter_failed": "查询程序异常",
        "query_failed": "页面读取失败",
        "network_error": "网络连接失败",
        "timeout": "查询超时",
        "detail_page_not_opened": "详情页打开失败",
        "status_not_found": "未识别到状态",
        "manuscript_not_found": "未找到稿件",
        "not_found": "未找到稿件",
        "ambiguous_submission": "稿件匹配冲突",
        "ambiguous_account": "稿件匹配冲突",
        "ambiguous_match": "稿件匹配冲突",
        "ambiguous_duplicate_id": "稿件编号重复",
        "screenshot_failed": "截图保存失败",
    }
    return labels.get(result_code, "查询异常")


def is_rejected_status(value: str) -> bool:
    """Recognize explicit final rejection labels without substring guessing."""
    status = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    status = status.rstrip(".。")
    if status in {
        "reject", "rejected", "rejection",
        "desk reject", "desk rejected", "desk rejection",
        "manuscript rejected", "submission rejected", "article rejected",
        "rejected manuscript", "rejected submission",
        "rejected by editor", "rejected by the editor", "editor rejected",
        "rejected by editorial office", "rejected by the editorial office",
        "拒稿", "已拒稿", "拒绝", "已拒绝",
        "稿件已拒稿", "稿件已拒绝", "投稿已拒稿", "编辑拒稿", "直接拒稿",
    }:
        return True
    return bool(re.fullmatch(
        r"(?:final decision|decision|最终决定|决定)\s*[:：-]\s*"
        r"(?:reject|rejected|rejection|拒稿|已拒稿|拒绝|已拒绝)",
        status,
    ))


def is_withdrawn_status(value: str) -> bool:
    """Recognize explicit withdrawal labels that should not be queried again."""
    status = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    status = status.rstrip(".。")
    return status in {
        "withdrawn", "withdraw", "manuscript withdrawn",
        "submission withdrawn", "article withdrawn",
        "withdrawn by author", "withdrawn by the author",
        "withdrawn by editor", "withdrawn by the editor",
        "withdrawn by editorial office", "withdrawn by the editorial office",
        "撤稿", "已撤稿", "撤回", "已撤回",
        "投稿已撤回", "稿件已撤回", "作者撤稿", "已撤回投稿",
    }
