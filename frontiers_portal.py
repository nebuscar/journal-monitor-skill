"""Author-facing Frontiers manuscript status lookup using Selenium.

This adapter uses the ordinary My Frontiers sign-in flow and only reads
author-visible submission information. It does not persist browser state or
attempt to bypass authentication challenges.
"""

from __future__ import annotations

from collections import defaultdict
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html import unescape
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlparse

from selenium_compat import async_selenium
from ieee_access_portal import QueryResult
from submission_workbook import SubmissionRecord


FRONTIERS_HOME_URL = "https://www.frontiersin.org/"
FRONTIERS_LOGIN_URL = "https://www.frontiersin.org/people/login"
FRONTIERS_HOST = "frontiersin.org"
MY_FRONTIERS_URL = "https://myfrontiers.frontiersin.org"
BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")
CHALLENGE_RE = re.compile(
    r"captcha|recaptcha|verify (?:that )?you(?:'|’)re human|"
    r"two[- ]factor|multi[- ]factor|one[- ]time (?:password|code)|"
    r"verification code|security code|identity verification|access denied|"
    r"request rejected|too many attempts",
    re.IGNORECASE,
)
STATUS_LABEL_RE = re.compile(
    r"^(?:(?:current|submission|manuscript|review)\s+)?status"
    r"\s*(?:[:：\-–]\s*(.*))?$",
    re.IGNORECASE,
)
VISIBLE_STATUS_RE = re.compile(
    r"\b(?:under review|in review|interactive review|"
    r"revision requested|revisions requested|revision required|"
    r"revisions required|initial review|awaiting editor|"
    r"initial validation|editorial assignment|independent review|"
    r"review finalized|final validation|final decision|"
    r"submitted|accepted|rejected|declined)\b",
    re.IGNORECASE,
)


class FrontiersPortalError(Exception):
    def __init__(self, code: str, safe_message: str):
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


def _now_beijing() -> datetime:
    return datetime.now(BEIJING)


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned[:80] or "manuscript"


def _normalize(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


async def _body_text(page) -> str:
    try:
        return await page.locator("body").inner_text(timeout=2500)
    except Exception:
        return ""


async def _wait_for_body_pattern(page, pattern: re.Pattern[str], timeout_ms: int = 20000) -> str:
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        text = await _body_text(page)
        if pattern.search(text):
            return text
        await page.wait_for_timeout(300)
    return await _body_text(page)


async def _challenge_message(page) -> str:
    text = await _body_text(page)
    try:
        title = await page.title()
    except Exception:
        title = ""
    if CHALLENGE_RE.search(text) or CHALLENGE_RE.search(title) or CHALLENGE_RE.search(page.url):
        return "Frontiers 页面要求额外身份验证或拒绝访问，已停止查询。"
    return ""


async def _first_locator(page, selectors: tuple[str, ...]):
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if await locator.count() and await locator.is_visible():
                return locator
        except Exception:
            continue
    return None


async def _dismiss_cookies(page) -> None:
    for label in ("Reject non-essential cookies", "Reject all", "Accept cookies"):
        try:
            button = page.get_by_role(
                "button", name=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
            ).first
            if await button.count() and await button.is_visible():
                await button.click(timeout=4000)
                return
        except Exception:
            continue


async def _click_first_text(page, labels: tuple[str, ...]) -> bool:
    for label in labels:
        try:
            locator = page.get_by_role(
                "link", name=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
            ).first
            if await locator.count() and await locator.is_visible():
                await locator.click(timeout=10000)
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                return True
        except Exception:
            pass
        try:
            locator = page.get_by_role(
                "button", name=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
            ).first
            if await locator.count() and await locator.is_visible():
                await locator.click(timeout=10000)
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                return True
        except Exception:
            pass
    return False


async def _login(page, record: SubmissionRecord) -> None:
    try:
        await page.goto(FRONTIERS_HOME_URL, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(800)
        challenge = await _challenge_message(page)
        if challenge:
            raise FrontiersPortalError("authentication_challenge", challenge)

        email_selectors = (
            'input[type="email"]',
            'input[autocomplete="username"]',
            'input[name*="email" i]',
            'input[name*="user" i]',
        )
        password_selectors = (
            'input[type="password"]',
            'input[autocomplete="current-password"]',
            'input[name*="password" i]',
        )
        email_input = await _first_locator(page, email_selectors)
        password_input = await _first_locator(page, password_selectors)

        # Start from the requested public homepage, then use Frontiers' regular
        # email/password sign-in page when the homepage has no login form.
        if not email_input and not password_input:
            await page.goto(FRONTIERS_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(700)
            challenge = await _challenge_message(page)
            if challenge:
                raise FrontiersPortalError("authentication_challenge", challenge)
            email_input = await _first_locator(page, email_selectors)
            password_input = await _first_locator(page, password_selectors)
            if not email_input and not password_input:
                if not await _click_first_text(page, ("Log in with email",)):
                    raise FrontiersPortalError(
                        "login_form_not_found",
                        "Frontiers 常规登录页未显示邮箱登录表单。",
                    )
                await page.wait_for_timeout(700)
                challenge = await _challenge_message(page)
                if challenge:
                    raise FrontiersPortalError("authentication_challenge", challenge)
                email_input = await _first_locator(page, email_selectors)
                password_input = await _first_locator(page, password_selectors)

        if email_input:
            await email_input.fill(record.email)
            if not password_input:
                if not await _click_first_text(page, ("Continue", "Next", "Log in", "Sign in")):
                    submit = await _first_locator(page, (
                        'button[type="submit"]', 'input[type="submit"]',
                    ))
                    if not submit:
                        raise FrontiersPortalError(
                            "login_button_missing", "未找到 Frontiers 登录继续按钮。"
                        )
                    await submit.click(timeout=10000)
                await page.wait_for_timeout(700)
                challenge = await _challenge_message(page)
                if challenge:
                    raise FrontiersPortalError("authentication_challenge", challenge)
                password_input = await _first_locator(page, password_selectors)

        if password_input:
            await password_input.fill(record.password)
            submit = await _first_locator(page, (
                'button[type="submit"]',
                'input[type="submit"]',
                'button:has-text("Log in")',
                'button:has-text("Sign in")',
            ))
            if not submit:
                raise FrontiersPortalError(
                    "login_button_missing", "未找到 Frontiers 登录提交按钮。"
                )
            await submit.click(timeout=10000)

        try:
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(1200)
    except FrontiersPortalError:
        raise
    except Exception:
        raise FrontiersPortalError("login_failed", "Frontiers 登录步骤未能完成。")

    challenge = await _challenge_message(page)
    if challenge:
        raise FrontiersPortalError("authentication_challenge", challenge)

    text = await _body_text(page)
    if re.search(
        r"incorrect password|invalid (?:email|username|credentials)|"
        r"email or password is incorrect|account does not exist",
        text,
        re.I,
    ):
        raise FrontiersPortalError(
            "invalid_credentials", "Frontiers 登录未成功，请核对账号凭据。"
        )

    # The email login page can remain open after a successful post. Return to
    # the public homepage in the same browser context before using its signed-in
    # My Frontiers header entry.
    if page.url.rstrip("/") != FRONTIERS_HOME_URL.rstrip("/"):
        try:
            await page.goto(
                FRONTIERS_HOME_URL,
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await _wait_for_body_pattern(
                page, re.compile(r"my frontiers|log in|sign in", re.I),
                timeout_ms=7000,
            )
        except Exception:
            raise FrontiersPortalError(
                "login_unconfirmed", "登录后无法返回 Frontiers 首页确认会话。"
            )
        challenge = await _challenge_message(page)
        if challenge:
            raise FrontiersPortalError("authentication_challenge", challenge)

    still_has_login = await _first_locator(page, email_selectors + password_selectors)
    if still_has_login:
        raise FrontiersPortalError(
            "login_unconfirmed", "Frontiers 登录页面仍可见，已停止查询。"
        )
    text = await _body_text(page)
    authenticated_markers = (
        r"my submissions|my projects|in preparation|assignments|"
        r"welcome back|active assignment"
    )
    if not re.search(authenticated_markers, text, re.I):
        if not await _click_first_text(page, ("My Frontiers",)):
            raise FrontiersPortalError(
                "login_unconfirmed",
                "登录后未找到右上角 My Frontiers 入口，无法进入稿件区。",
            )
        await page.wait_for_timeout(1000)
        challenge = await _challenge_message(page)
        if challenge:
            raise FrontiersPortalError("authentication_challenge", challenge)
        text = await _wait_for_body_pattern(
            page, re.compile(authenticated_markers, re.I), timeout_ms=10000
        )
    if not re.search(
        r"my submissions|my projects|in preparation|assignments|"
        r"welcome back|active assignment", text, re.I
    ):
        if await _click_first_text(page, ("My Submissions", "My projects", "Assignments")):
            text = await _body_text(page)
    if not re.search(
        r"my submissions|my projects|in preparation|assignments|"
        r"welcome back|active assignment", text, re.I
    ):
        raise FrontiersPortalError(
            "login_unconfirmed", "未能确认进入 Frontiers 作者稿件区域。"
        )


async def _author_assignments(page) -> list[dict]:
    """Read the same account-scoped list used by the current My Frontiers UI."""
    response = await page.evaluate("""async () => {
      try {
        const r = await fetch('https://ebhub-api.frontiersin.org/v2/projects', {
          credentials:'include', headers:{Accept:'application/json'},
          signal:AbortSignal.timeout(15000)
        });
        if (!r.ok) return {status:r.status};
        const body = await r.json();
        const data = body?.data ?? body;
        if (!Array.isArray(data?.items) || data.total !== data.items.length)
          return {status:r.status, complete:false};
        return {status:r.status, complete:true, items:data.items
          .filter(x => x.assignmentType === 'authoring')
          .map(x => ({
            id:x.id, manuscriptId:x.manuscriptId, title:x.title,
            journal:typeof x.journal === 'string' ? x.journal
              : (x.journal?.name || x.journal?.title || ''),
            stage:x.stage, filterLabel:x.filterLabel,
            actionUrl:x.actionUrl, projectDetailsUrl:x.projectDetailsUrl
          }))};
      } catch (e) { return {error_type:e.name}; }
    }""")
    if response.get("status") in {401, 403}:
        raise FrontiersPortalError(
            "session_expired", "Frontiers 作者列表接口未确认登录权限。"
        )
    if response.get("status") != 200 or not response.get("complete"):
        raise FrontiersPortalError(
            "submission_list_unreadable",
            "Frontiers 作者列表未完整加载，未将空白界面判为没有稿件。",
        )
    return response["items"]


def _previous_verified_titles(record, evidence_root) -> set[str]:
    """Reuse manuscript identity only; status always comes from this live run."""
    titles = set()
    folder = Path(evidence_root) / _safe_id(record.manuscript_id)
    for path in folder.glob("*_result.json"):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            screenshot = Path(saved.get("screenshot_path") or "")
            if (
                saved.get("result_code") == "success"
                and saved.get("manuscript_id") == record.manuscript_id
                and _normalize(saved.get("journal") or "") == _normalize(record.journal)
                and saved.get("match_basis") in {"unique_title", "system_number", "previous_verified_title"}
                and screenshot.is_file()
                and screenshot.name.endswith("_detail.png")
                and screenshot.resolve().is_relative_to(Path(evidence_root).resolve())
                and saved.get("title")
            ):
                titles.add(_normalize(unescape(saved["title"])))
        except (ValueError, OSError, TypeError):
            continue
    return titles


def _choose_assignment(record, assignments, account_records, evidence_root):
    journal_key = _normalize(record.journal)
    eligible = [
        item for item in assignments
        if not item.get("journal")
        or _normalize(item["journal"]) == journal_key
    ]
    if record.system_number:
        matches = [
            item for item in eligible
            if record.system_number.strip()
            in {str(item.get("id", "")), str(item.get("manuscriptId", ""))}
        ]
        basis = "system_number"
    elif record.title:
        title_key = _normalize(unescape(record.title))
        matches = [
            item for item in eligible
            if _normalize(unescape(item.get("title") or "")) == title_key
        ]
        basis = "unique_title"
    else:
        same_journal_rows = [
            row for row in account_records
            if _normalize(row.journal) == journal_key
        ]
        if len(same_journal_rows) != 1:
            raise FrontiersPortalError(
                "ambiguous_account", "同一账号和期刊有多条记录，缺少标题或系统稿号。"
            )
        matches = eligible
        basis = "unique_account_journal_submission"
    # Research Topic contributions can repeat a manuscript; only authoring
    # assignments were admitted above, and portal IDs must still be unique.
    unique = {str(item.get("manuscriptId") or item.get("id")): item for item in matches}
    if len(unique) > 1 and not record.title and not record.system_number:
        known_titles = _previous_verified_titles(record, evidence_root)
        verified = {
            key: item for key, item in unique.items()
            if _normalize(unescape(item.get("title") or "")) in known_titles
        }
        if len(verified) == 1:
            unique = verified
            basis = "previous_verified_title"
    if len(unique) != 1:
        raise FrontiersPortalError(
            "ambiguous_match" if unique else "manuscript_not_found",
            f"账号下匹配到 {len(unique)} 篇作者稿件，无法唯一对应投稿表。",
        )
    return next(iter(unique.values())), basis


def _assignment_stage(value: str) -> str:
    labels = {
        "initialvalidation": "Initial validation",
        "editorialassignment": "Editorial assignment",
        "inindependentreview": "Independent review",
        "independentreview": "Independent review",
        "ininteractivereview": "Interactive review",
        "interactivereview": "Interactive review",
        "reviewfinalized": "Review finalized",
        "finalvalidation": "Final validation",
        "finaldecision": "Final decision",
        "accepted": "Accepted", "rejected": "Rejected",
        "withdrawn": "Withdrawn", "published": "Published",
    }
    return labels.get(_normalize(value), "")


async def _open_assignment_panel(page, assignment) -> tuple[str, str]:
    route = "/assignments/past" if assignment.get("filterLabel") == "completed" else "/assignments"
    await page.goto(
        MY_FRONTIERS_URL + route, wait_until="domcontentloaded", timeout=30000
    )
    title = unescape(assignment.get("title") or "")
    if not title.strip():
        raise FrontiersPortalError(
            "detail_identity_unconfirmed", "Frontiers 作者稿件缺少可核对的标题。"
        )
    for attempt in range(24):
        await _dismiss_cookies(page)
        found = await page.evaluate("""({title}) => {
          const norm=s=>(s||'').normalize('NFKC').toLowerCase().replace(/[\\s\\p{P}\\p{S}_]+/gu,'');
          const cards=[...document.querySelectorAll('[data-testid="assignment-card"]')];
          const card=cards.find(c=>norm(c.querySelector('[data-testid="assignment-card-manuscript"]')?.innerText)===norm(title)
            && !/part of the research topic/i.test(c.innerText||''));
          if (!card) return false;
          card.setAttribute('data-journal-monitor-selected','true');
          card.scrollIntoView({block:'center'});
          return true;
        }""", {"title": title})
        if found:
            break
        if attempt in {8, 16}:
            await page.evaluate("() => window.scrollTo(0,document.body.scrollHeight)")
        await page.wait_for_timeout(350)
    else:
        raise FrontiersPortalError(
            "submission_list_not_found", "已读取作者稿件，但其页面卡片未加载。"
        )
    card = page.locator('[data-journal-monitor-selected="true"]').first
    await card.click(timeout=8000)
    panel_title = page.locator('[data-testid="assignment-detail-panel-title"]').first
    for _ in range(20):
        if await panel_title.count() and await panel_title.is_visible():
            text = await panel_title.inner_text()
            if _normalize(text) == _normalize(title):
                break
        await page.wait_for_timeout(300)
    else:
        raise FrontiersPortalError(
            "detail_identity_unconfirmed", "Frontiers 稿件详情面板的标题未能核对。"
        )
    header = page.locator('[data-testid="assignment-detail-panel-header"]').first
    header_text = await header.inner_text() if await header.count() else ""
    if not re.search(
        rf"\bID\s+{re.escape(str(assignment['id']))}\b", header_text, re.I
    ):
        raise FrontiersPortalError(
            "detail_identity_unconfirmed", "Frontiers 稿件详情面板的系统稿号未能核对。"
        )
    stage_locator = page.locator('[data-testid="assignment-detail-panel-stage"]').first
    journal_locator = page.locator('[data-testid="assignment-detail-panel-journal"]').first
    stage = await stage_locator.inner_text() if await stage_locator.count() else ""
    journal = await journal_locator.inner_text() if await journal_locator.count() else ""
    return stage.strip(), journal.strip()


async def _query_current_frontiers(page, records, evidence_root) -> list[QueryResult]:
    assignments = await _author_assignments(page)
    results = []
    for index, record in enumerate(records):
        try:
            assignment, basis = _choose_assignment(
                record, assignments, records, evidence_root
            )
            expected_stage = _assignment_stage(assignment.get("stage") or "")
            if not expected_stage:
                raise FrontiersPortalError(
                    "status_not_found", "Frontiers 返回了尚未适配的稿件阶段，未推断状态。"
                )
            stage, journal = await _open_assignment_panel(page, assignment)
            if (
                _normalize(stage) != _normalize(expected_stage)
                or _normalize(record.journal) not in _normalize(journal)
            ):
                raise FrontiersPortalError(
                    "detail_identity_unconfirmed",
                    "Frontiers 详情页的期刊或阶段与目标稿件未能核对。",
                )
            confirmed = replace(
                record, title=unescape(assignment.get("title") or ""),
                system_number=str(assignment.get("manuscriptId") or assignment["id"]),
            )
            record_dir = Path(evidence_root) / _safe_id(record.manuscript_id)
            record_dir.mkdir(parents=True, exist_ok=True)
            stamp = _now_beijing().strftime("%Y%m%d_%H%M%S")
            shot = record_dir / f"{_safe_id(record.manuscript_id)}_Frontiers_{stamp}_detail.png"
            await _dismiss_cookies(page)
            saved = await page.screenshot(path=str(shot), full_page=False)
            if not saved or not shot.is_file() or not shot.stat().st_size:
                raise FrontiersPortalError(
                    "screenshot_failed", "Frontiers 稿件详情页截图未保存成功。"
                )
            source = "已打开并核对 Frontiers Assignment 稿件详情面板。"

            # Prefer the normal Review Forum action if it clearly shows the
            # same current stage. Retain the confirmed detail panel otherwise.
            action = assignment.get("actionUrl") or ""
            if action and _trusted_frontiers_url(urljoin(MY_FRONTIERS_URL, action)):
                try:
                    await page.goto(
                        urljoin(MY_FRONTIERS_URL, action),
                        wait_until="domcontentloaded", timeout=30000,
                    )
                    await _wait_for_body_pattern(
                        page, re.compile(
                            rf"{re.escape(confirmed.system_number)}|{re.escape(confirmed.title[:60])}",
                            re.I,
                        ), timeout_ms=8000,
                    )
                    if await _challenge_message(page):
                        raise FrontiersPortalError(
                            "authentication_challenge", "Frontiers Review Forum 要求额外身份验证。"
                        )
                    text = await _body_text(page)
                    identity = (
                        _normalize(confirmed.title) in _normalize(text)
                        and re.search(rf"\b{re.escape(confirmed.system_number)}\b", text)
                    )
                    forum_stage, located = await _extract_status(page, {})
                    if identity and located and _normalize(forum_stage) == _normalize(stage):
                        await _dismiss_cookies(page)
                        forum_shot = shot.with_name(shot.stem + "_forum.png")
                        saved = await page.screenshot(path=str(forum_shot), full_page=False)
                        if saved and forum_shot.is_file() and forum_shot.stat().st_size:
                            forum_shot.replace(shot)
                            source = "已打开并核对 Frontiers Review Forum 稿件详情页。"
                except FrontiersPortalError:
                    raise
                except Exception:
                    pass
            results.append(_result(
                confirmed, "success", source, status=stage,
                match_basis=basis, screenshot_path=str(shot.resolve()),
            ))
        except FrontiersPortalError as exc:
            stamp = _now_beijing().strftime("%Y%m%d_%H%M%S")
            diagnostic = await _save_diagnostic_screenshot(
                page, record, Path(evidence_root), stamp
            )
            results.append(_result(
                record, exc.code, exc.safe_message, screenshot_path=diagnostic
            ))
            if exc.code in {"authentication_challenge", "session_expired"}:
                results.extend(_result(
                    other, "account_stopped",
                    "同一账号遇到身份验证问题，后续稿件已停止查询。",
                ) for other in records[index + 1:])
                break
        except Exception as exc:
            stamp = _now_beijing().strftime("%Y%m%d_%H%M%S")
            diagnostic = await _save_diagnostic_screenshot(
                page, record, Path(evidence_root), stamp
            )
            results.append(_result(
                record, "query_failed",
                f"Frontiers 详情查询未完成（{type(exc).__name__}）。",
                screenshot_path=diagnostic,
            ))
    return results


async def _open_submission_list(page) -> str:
    text = await _body_text(page)
    # Legacy My Frontiers shows My Projects. The current Assignments UI,
    # including author submissions and completed work, is handled separately.
    overview = page.get_by_role(
        "link", name=re.compile(r"^\s*Overview\s*$", re.I)
    ).first
    try:
        if await overview.count() and await overview.is_visible():
            await overview.click(timeout=5000)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=2500)
            except Exception:
                pass
    except Exception:
        pass

    list_pattern = re.compile(
        r"my projects|my submissions|submitted manuscripts|"
        r"no (?:projects|submissions|manuscripts)|in preparation",
        re.I,
    )
    text = await _wait_for_body_pattern(page, list_pattern, timeout_ms=15000)
    challenge = await _challenge_message(page)
    if challenge:
        raise FrontiersPortalError("authentication_challenge", challenge)

    if re.search(r"my projects|my submissions|submitted manuscripts|in preparation", text, re.I):
        return page.url

    if await _click_first_text(page, ("My Projects", "My Submissions")):
        text = await _wait_for_body_pattern(page, list_pattern, timeout_ms=10000)
        challenge = await _challenge_message(page)
        if challenge:
            raise FrontiersPortalError("authentication_challenge", challenge)
        if re.search(
            r"my projects|my submissions|submitted manuscripts|in preparation|"
            r"no (?:projects|submissions|manuscripts)",
            text, re.I,
        ):
            return page.url

    raise FrontiersPortalError(
        "submission_list_not_found", "未找到 Frontiers 作者稿件列表。"
    )


async def _find_submission_candidates(page, record: SubmissionRecord) -> list[dict[str, str]]:
    title_key = _normalize(record.title)
    identifiers = [value for value in (record.system_number, record.manuscript_id) if value]
    try:
        candidates = await page.evaluate(
            """({titleKey, identifiers}) => {
              const selector = [
                'tr', '[role="row"]', 'article', '[role="article"]', 'li',
                '[class*="submission" i]', '[class*="manuscript" i]',
                '[class*="project" i]', '[class*="card" i]'
              ].join(',');
              const normalize = value => (value || '').normalize('NFKC')
                .toLocaleLowerCase().replace(/[\\s\\p{P}\\p{S}_]+/gu, '');
              const hasBoundedId = (text, id) => {
                const source = normalize(text), needle = normalize(id);
                if (!needle) return false;
                let start = source.indexOf(needle);
                while (start >= 0) {
                  const before = source[start - 1] || '';
                  const after = source[start + needle.length] || '';
                  if (!/[a-z0-9]/i.test(before) && !/[a-z0-9]/i.test(after)) return true;
                  start = source.indexOf(needle, start + 1);
                }
                return false;
              };
              const nodes = Array.from(document.querySelectorAll(selector));
              const rows = [];
              for (let i = 0; i < nodes.length; i++) {
                const node = nodes[i], rect = node.getBoundingClientRect();
                if (!rect.width || !rect.height) continue;
                const text = (node.innerText || '').trim();
                if (!text || text.length > 4000) continue;
                const idMatch = identifiers.some(id => hasBoundedId(text, id));
              const normalizedText = normalize(text);
              const titlePrefix = titleKey.slice(0, Math.min(96, titleKey.length));
              const titleMatch = Boolean(titleKey) &&
                (normalizedText.includes(titleKey) || normalizedText.includes(titlePrefix));
                if (!idMatch && !titleMatch) continue;
                node.setAttribute('data-journal-monitor-candidate', String(i));
                const links = Array.from(node.querySelectorAll('a[href]'));
                const preferred = links.find(a =>
                /enter review forum|access review forum|review forum|view submission|go to manuscript|details/i.test(a.innerText || '')
                ) || links.find(a => titleKey && normalize(a.innerText).includes(titleKey));
                const statusNodes = Array.from(node.querySelectorAll(
                  '[class*="status" i], [data-testid*="status" i], [aria-label*="status" i]'
                )).map(n => (n.innerText || n.getAttribute('aria-label') || '').trim())
                  .filter(s => s && s.length < 180);
                rows.push({
                  text, href: preferred ? preferred.href : '',
                  idMatch, titleMatch: Boolean(titleMatch),
                  statusHints: Array.from(new Set(statusNodes)),
                  targetKey: String(i)
                });
              }
              rows.sort((a, b) => a.text.length - b.text.length);
              const unique = [];
              const seen = new Set();
              for (const item of rows) {
                const key = item.href || normalize(item.text);
                if (seen.has(key)) continue;
                seen.add(key);
                unique.push(item);
              }
              return unique;
            }""",
            {"titleKey": title_key, "identifiers": identifiers},
        )
    except Exception:
        raise FrontiersPortalError(
            "submission_list_unreadable", "Frontiers 稿件列表结构无法读取。"
        )
    return candidates or []


def _trusted_frontiers_url(url: str) -> bool:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").casefold()
    return parsed.scheme == "https" and (
        hostname == FRONTIERS_HOST or hostname.endswith(f".{FRONTIERS_HOST}")
    )


async def _open_review_forum(page, candidate: dict[str, str], record: SubmissionRecord) -> bool:
    href = candidate.get("href", "")
    if href and _trusted_frontiers_url(href):
        try:
            await page.goto(href, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(900)
            return True
        except Exception:
            return False

    target = page.locator(
        f'[data-journal-monitor-candidate="{candidate.get("targetKey", "")}"]'
    ).first
    for label in (
        "Enter Review Forum", "Access review forum", "Review Forum",
        "View submission", "Go to manuscript",
    ):
        try:
            link = target.get_by_role("link", name=re.compile(re.escape(label), re.I)).first
            if await link.count() and await link.is_visible():
                await link.click(timeout=10000)
                await page.wait_for_load_state("domcontentloaded", timeout=20000)
                await page.wait_for_timeout(700)
                return True
        except Exception:
            continue
    try:
        title_link = target.get_by_role("link", name=re.compile(re.escape(record.title), re.I)).first
        if await title_link.count() and await title_link.is_visible():
            await title_link.click(timeout=10000)
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            await page.wait_for_timeout(700)
            return True
    except Exception:
        pass
    return False


async def _extract_status(page, candidate: dict[str, str]) -> tuple[str, object | None]:
    # Prefer a status node tied to the selected submission row. Never infer a
    # manuscript's status from arbitrary text elsewhere on the page.
    candidate_key = candidate.get("targetKey", "")
    for hint in candidate.get("statusHints", []):
        match = VISIBLE_STATUS_RE.search(hint)
        if match:
            status = match.group(0).strip()
            if await _status_locator(page, status, candidate_key):
                return status, True

    # The Review Forum's status sentence is tied to the current workflow
    # stage, while activity history can contain older words such as
    # "submitted". Prefer the explicit "in the ... stage" wording.
    try:
        narrative_stage = await page.evaluate(
            """() => {
              const bodyText = (document.body?.innerText || '').replace(/\\s+/g, ' ');
              const match = bodyText.match(/\\bin the (initial validation|editorial assignment|independent review|interactive review|review finalized|final validation|final decision) stage\\b/i);
              if (!match) return '';
              const phrase = match[0].toLowerCase();
              const candidates = [];
              for (const node of document.querySelectorAll('body *')) {
                const rect = node.getBoundingClientRect();
                const text = (node.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                if (rect.width && rect.height && text.includes(phrase)) {
                  candidates.push({node, area: rect.width * rect.height});
                }
              }
              if (candidates.length) {
                candidates.sort((a, b) => a.area - b.area);
                candidates[0].node.setAttribute('data-journal-monitor-status', 'true');
              }
              return match[1];
            }"""
        )
    except Exception:
        narrative_stage = ""
    if narrative_stage:
        return narrative_stage.strip(), True

    # Frontiers Review Forum uses a workflow progress bar for the live stage.
    # Prefer its unique active stage over generic status-like text that may
    # also contain historical events such as "submitted manuscript".
    try:
        stages = await page.evaluate(
            """() => {
              const wanted = /^(initial validation|editorial assignment|independent review|interactive review|review finalized|final validation|final decision)$/i;
              const matches = [];
              for (const node of document.querySelectorAll('body *')) {
                const rect = node.getBoundingClientRect();
                const text = (node.innerText || '').trim().replace(/\\s+/g, ' ');
                if (rect.width && rect.height && wanted.test(text)) {
                  matches.push({node, text, area: rect.width * rect.height});
                }
              }
              const ranked = matches.map(item => {
                let score = 0, ancestor = item.node;
                for (let depth = 0; ancestor && depth < 5; depth++, ancestor = ancestor.parentElement) {
                  const current = (ancestor.getAttribute('aria-current') || '').toLowerCase();
                  const classes = typeof ancestor.className === 'string' ? ancestor.className : '';
                  if (current === 'step' || current === 'true') score = Math.max(score, 100);
                  if (/active|current|in-progress|selected/i.test(classes)) score = Math.max(score, 50);
                }
                const weight = Number.parseInt(getComputedStyle(item.node).fontWeight, 10) || 400;
                if (weight >= 600) score = Math.max(score, 10);
                return {...item, score};
              });
              const maxScore = Math.max(...ranked.map(item => item.score));
              if (!maxScore) return [];
              const leaders = ranked.filter(item => item.score === maxScore);
              const leaderLabels = Array.from(new Set(leaders.map(item => item.text.toLowerCase())));
              if (leaderLabels.length !== 1) return [];
              leaders.sort((a, b) => a.area - b.area);
              leaders[0].node.setAttribute('data-journal-monitor-status', 'true');
              return [leaders[0].text];
            }"""
        )
    except Exception:
        stages = []
    if len(stages) == 1:
        return stages[0].strip(), True

    try:
        hints = await page.evaluate(
            """() => {
              const selectors = [
                '[class*="status" i]', '[data-testid*="status" i]',
                '[aria-label*="status" i]'
              ].join(',');
              const values = [];
              for (const node of document.querySelectorAll(selectors)) {
                const rect = node.getBoundingClientRect();
                const value = (node.innerText || node.getAttribute('aria-label') || '').trim();
                if (!rect.width || !rect.height || !value || value.length >= 180) continue;
                const match = value.match(/\\b(?:under review|in review|interactive review|revision requested|revisions requested|revision required|revisions required|initial review|awaiting editor|submitted|accepted|rejected|declined)\\b/i);
                if (!match) continue;
                node.setAttribute('data-journal-monitor-status', 'true');
                values.push(match[0]);
              }
              return Array.from(new Set(values));
            }"""
        )
    except Exception:
        hints = []
    possible = set(hints)
    if len(possible) == 1:
        return next(iter(possible)).strip(), True
    return "", None


async def _status_locator(page, status: str, candidate_key: str = ""):
    try:
        return await page.evaluate(
            """({status, candidateKey}) => {
              const normalize = value => (value || '').trim().replace(/\\s+/g, ' ');
              const wanted = normalize(status);
              const root = candidateKey
                ? document.querySelector(`[data-journal-monitor-candidate="${CSS.escape(candidateKey)}"]`)
                : null;
              const selectors = '[class*="status" i], [data-testid*="status" i], [aria-label*="status" i]';
              const nodes = Array.from((root || document).querySelectorAll(selectors))
                .filter(node => {
                  const rect = node.getBoundingClientRect();
                  const value = normalize(node.innerText || node.getAttribute('aria-label'));
                  return rect.width && rect.height && (value === wanted || value.includes(wanted));
                })
                .sort((a, b) => a.getBoundingClientRect().width * a.getBoundingClientRect().height
                  - b.getBoundingClientRect().width * b.getBoundingClientRect().height);
              if (!nodes.length) return false;
              nodes[0].setAttribute('data-journal-monitor-status', 'true');
              return true;
            }""",
            {"status": status, "candidateKey": candidate_key},
        )
    except Exception:
        return False


def _result(record: SubmissionRecord, code: str, detail: str, **fields) -> QueryResult:
    return QueryResult(
        manuscript_id=record.manuscript_id,
        title=record.title,
        journal=record.journal,
        status=fields.get("status", ""),
        portal_update_date=fields.get("update_date", ""),
        match_basis=fields.get("match_basis", ""),
        result_code=code,
        screenshot_path=fields.get("screenshot_path", ""),
        detail=detail,
    )


async def _take_status_screenshot(page, path: Path, locator_found: object | None) -> bool:
    try:
        status_locator = page.locator(
            '[data-journal-monitor-status="true"]'
        ).first
        if not locator_found or not await status_locator.count():
            return False
        await status_locator.screenshot(path=str(path))
        return True
    except Exception:
        return False


def _save_result_json(path: Path, result: QueryResult, checked_at: datetime) -> None:
    payload = {
        **result.as_public_dict(),
        "source": (
            "Frontiers Assignment details"
            if "Frontiers Assignment" in result.detail
            else
            "Frontiers My Submissions"
            if "My Submissions 状态字段" in result.detail
            else "Frontiers Review Forum"
            if result.result_code == "success"
            else "Frontiers My Frontiers"
        ),
        "checked_at": checked_at.isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def _save_diagnostic_screenshot(
    page, record: SubmissionRecord, evidence_root: Path, stamp: str
) -> str:
    record_dir = evidence_root / _safe_id(record.manuscript_id)
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"{_safe_id(record.manuscript_id)}_{stamp}_frontiers.png"
    try:
        # SeleniumPage does not implement Playwright's screenshot mask/get_by_text
        # helpers. Clear form values before taking a viewport diagnostic instead.
        await page.evaluate("""() => {
          document.querySelectorAll('input,textarea').forEach(node => {
            if ('value' in node) node.value = '';
            node.setAttribute('value', '');
          });
        }""")
        await page.screenshot(path=str(path), full_page=False)
        return str(path.resolve())
    except Exception:
        return ""


async def _query_account_group(
    page,
    records: list[SubmissionRecord],
    evidence_root: Path,
) -> list[QueryResult]:
    try:
        await _login(page, records[0])
        if urlparse(page.url).hostname == "myfrontiers.frontiersin.org":
            return await _query_current_frontiers(page, records, evidence_root)
        list_url = await _open_submission_list(page)
    except FrontiersPortalError as exc:
        results = []
        stamp = _now_beijing().strftime("%Y%m%d_%H%M%S")
        for record in records:
            screenshot = await _save_diagnostic_screenshot(
                page, record, Path(evidence_root), stamp
            )
            results.append(_result(
                record, exc.code, exc.safe_message, screenshot_path=screenshot
            ))
        return results

    results: list[QueryResult] = []
    for index, record in enumerate(records):
        checked_at = _now_beijing()
        stamp = checked_at.strftime("%Y%m%d_%H%M%S")
        record_dir = evidence_root / _safe_id(record.manuscript_id)
        record_dir.mkdir(parents=True, exist_ok=True)

        try:
            if page.url != list_url:
                await page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(600)
            challenge = await _challenge_message(page)
            if challenge:
                raise FrontiersPortalError("authentication_challenge", challenge)

            candidates = await _find_submission_candidates(page, record)
            id_matches = [item for item in candidates if item.get("idMatch")]
            selected = id_matches if id_matches else [
                item for item in candidates if item.get("titleMatch")
            ]
            if len(selected) != 1:
                diagnostic_path = record_dir / f"{_safe_id(record.manuscript_id)}_{stamp}_assignments.png"
                try:
                    await page.screenshot(path=str(diagnostic_path), full_page=True)
                    diagnostic_path_value = str(diagnostic_path.resolve())
                except Exception:
                    diagnostic_path_value = ""
                results.append(_result(
                    record,
                    "ambiguous_match" if selected else "manuscript_not_found",
                    "Frontiers 作者稿件列表未能唯一匹配到目标稿件。",
                    screenshot_path=diagnostic_path_value,
                ))
                continue

            candidate = selected[0]
            if not candidate.get("idMatch") and not candidate.get("titleMatch"):
                results.append(_result(
                    record,
                    "ambiguous_match",
                    "候选稿件缺少可确认的稿件编号或标题匹配。",
                ))
                continue
            match_basis = "system_number" if candidate.get("idMatch") else "unique_title"

            if not _trusted_frontiers_url(page.url):
                raise FrontiersPortalError(
                    "unexpected_portal_origin", "Frontiers 页面来源无法确认，已停止查询。"
                )
            opened = await _open_review_forum(page, candidate, record)
            challenge = await _challenge_message(page)
            if challenge:
                raise FrontiersPortalError("authentication_challenge", challenge)
            if not _trusted_frontiers_url(page.url):
                raise FrontiersPortalError(
                    "unexpected_portal_origin", "Frontiers 页面来源无法确认，已停止查询。"
                )
            if not opened:
                status, locator_found = await _extract_status(page, candidate)
                if status:
                    shot_path = record_dir / f"{_safe_id(record.manuscript_id)}_{stamp}_status.png"
                    if await _take_status_screenshot(page, shot_path, locator_found):
                        results.append(_result(
                            record,
                            "success",
                            "未打开 Review Forum；已从唯一匹配稿件的 My Submissions 状态字段读取并截图。",
                            status=status,
                            match_basis=match_basis,
                            screenshot_path=str(shot_path.resolve()),
                        ))
                    else:
                        results.append(_result(
                            record,
                            "screenshot_failed",
                            "已从 My Submissions 状态字段读取状态，但无法对该字段截图。",
                            status=status,
                            match_basis=match_basis,
                        ))
                    continue
                results.append(_result(
                    record,
                    "review_forum_not_opened",
                    "已定位稿件，但未能打开其 Review Forum。",
                    match_basis=match_basis,
                ))
                continue

            detail_text = await _body_text(page)
            if (
                _normalize(record.title) not in _normalize(detail_text)
                and not any(
                    _normalize(identifier) in _normalize(detail_text)
                    for identifier in (record.system_number, record.manuscript_id)
                    if identifier
                )
            ):
                results.append(_result(
                    record,
                    "detail_identity_unconfirmed",
                    "Review Forum 页面未能确认稿件身份。",
                    match_basis=match_basis,
                ))
                continue

            status, locator_found = await _extract_status(page, candidate)
            if not status:
                results.append(_result(
                    record,
                    "status_not_found",
                    "Review Forum 未显示可明确识别的当前状态。",
                    match_basis=match_basis,
                ))
                continue

            shot_path = record_dir / f"{_safe_id(record.manuscript_id)}_{stamp}_detail.png"
            try:
                # Keep evidence to the detail page viewport. This is easier to
                # inspect and much faster to upload than a very tall full-page image.
                screenshot_saved = await page.screenshot(path=str(shot_path), full_page=False)
            except Exception:
                screenshot_saved = False
            if not locator_found or not screenshot_saved:
                results.append(_result(
                    record,
                    "screenshot_failed",
                    "已读取状态，但无法保存 Frontiers 详情页截图。",
                    status=status,
                    match_basis=match_basis,
                ))
                continue

            results.append(_result(
                record,
                "success",
                "已从 Frontiers Review Forum 读取当前状态。",
                status=status,
                match_basis=match_basis,
                screenshot_path=str(shot_path.resolve()),
            ))
        except FrontiersPortalError as exc:
            results.append(_result(record, exc.code, exc.safe_message))
            if exc.code in {"authentication_challenge", "session_expired"}:
                results.extend(
                    _result(
                        other, "account_stopped",
                        "同一账号遇到身份验证问题，后续稿件已停止查询。",
                    )
                    for other in records[index + 1:]
                )
                break
        except Exception:
            results.append(_result(
                record, "query_failed", "Frontiers 查询过程中发生错误；未保存异常细节。"
            ))

    return results


async def query_frontiers_records(
    records: list[SubmissionRecord],
    evidence_root: Path,
) -> list[QueryResult]:
    """Query selected Frontiers manuscripts with one in-memory session per account."""
    results: list[QueryResult] = []


    groups: dict[str, list[SubmissionRecord]] = defaultdict(list)
    for record in records:
        if not record.email or not record.password:
            results.append(_result(record, "missing_credentials", "缺少登录账号或密码。"))
        elif any(
            marker in re.sub(r"\s+", "", record.phase).casefold()
            for marker in ("待投稿", "未投稿", "准备中", "草稿", "inpreparation", "notsubmitted")
        ):
            results.append(_result(
                record,
                "unsupported_frontiers_phase",
                "该 Frontiers 记录标记为草稿或尚未投稿，未登录投稿系统查询。",
            ))
        else:
            groups[record.email.casefold()].append(record)

    async def isolated_account(group):
        async with async_selenium() as selenium:
            browser = None
            try:
                browser = await selenium.edge.launch(headless=True)
                context = await browser.new_context()
                try:
                    page = await context.new_page()
                    return await _query_account_group(page, group, Path(evidence_root))
                finally:
                    await context.close()
            except Exception as exc:
                return [_result(
                    record,
                    "browser_unavailable" if browser is None else "query_failed",
                    f"Frontiers 查询未完成（{type(exc).__name__}）。",
                ) for record in group]
            finally:
                if browser is not None:
                    await browser.close()

    # Selenium's WebDriver calls are synchronous. Separate threads keep three
    # independent account browsers moving without sharing drivers or cookies.
    semaphore = asyncio.Semaphore(3)

    async def run_account(group):
        if len({record.password for record in group}) > 1:
            return [_result(
                record, "credential_conflict",
                "同一邮箱在工作簿中对应多个密码，已停止该账号查询。",
            ) for record in group]
        async with semaphore:
            return await asyncio.to_thread(
                lambda: asyncio.run(isolated_account(group))
            )

    for account_results in await asyncio.gather(*(
        run_account(group) for group in groups.values()
    )):
        results.extend(account_results)

    for result in results:
        checked_at = _now_beijing()
        result_dir = Path(evidence_root) / _safe_id(result.manuscript_id)
        result_dir.mkdir(parents=True, exist_ok=True)
        result_path = result_dir / (
            f"{_safe_id(result.manuscript_id)}_"
            f"{checked_at.strftime('%Y%m%d_%H%M%S_%f')}_result.json"
        )
        _save_result_json(result_path, result, checked_at)

    return results
