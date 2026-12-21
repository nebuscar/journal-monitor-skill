"""Source-independent rules for selecting manuscript status queries."""

import re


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
