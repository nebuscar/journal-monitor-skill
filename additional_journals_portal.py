"""Read PLOS ONE and PeerJ author status through their normal web portals.

Credentials stay in memory. The adapter saves viewport screenshots only and
requires an identified manuscript detail page before reporting success.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import os
from pathlib import Path
import re
from urllib.parse import urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

from ieee_access_portal import QueryResult, _extract_status, _extract_update_date
from submission_workbook import SubmissionRecord


PLOS_LOGIN = "https://www.editorialmanager.com/pone/login.ashx"
PEERJ_LOGIN = "https://peerj.com/login/"
CHALLENGE = re.compile(
    r"verify (?:that )?you(?:'|’)re human|verification code|security code|"
    r"two.factor|multi.factor|one.time (?:password|code)|"
    r"verify your identity|access denied|request rejected|"
    r"checking your browser|just a moment",
    re.I,
)
STATUS = re.compile(
    r"\b(?:under review|in review|with editor|editor assigned|"
    r"awaiting (?:academic editor|editor|reviewer|decision|author)[^\n]{0,65}|"
    r"reviewers? invited|reviews? (?:received|completed)|"
    r"required reviews completed|decision (?:in process|pending|made)|"
    r"major revision|minor revision|revision requested|"
    r"accepted|rejected|withdrawn|published|submitted)\b",
    re.I,
)


class PortalError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _safe(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")[:80] or "manuscript"


def _normalize(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def _diagnostic_detail(page, exc: Exception, fallback: str) -> str:
    """Describe a failure without serializing exception text or form values."""
    stage = getattr(page, "_journal_query_stage", "unknown")
    parsed = urlparse(page.url)
    location = f"{parsed.hostname or ''}{parsed.path}"
    return (
        f"{fallback} 阶段：{stage}；异常类型：{type(exc).__name__}；"
        f"页面：{location}。"
    )


def _peerj_status(text: str) -> str:
    status = _extract_status(text)
    # PeerJ places Status, Type and Journal on one line in its header.
    # Keep only the value of the Status field.
    return re.split(r"\s+(?:Type|Journal)\s*:", status, maxsplit=1, flags=re.I)[0].strip()


def _plos_letter_status(text: str, candidate: dict) -> str:
    """Confirm that the displayed decision is the list's latest disposition."""
    letter_date = re.search(
        r"\bDate:\s*([A-Za-z]{3}\s+\d{1,2}\s+\d{4}\s+\d{1,2}:\d{2}[AP]M)",
        text,
        re.I,
    )
    try:
        listed = datetime.strptime(candidate.get("date", ""), "%b %d %Y %I:%M%p")
        shown = datetime.strptime(letter_date.group(1), "%b %d %Y %I:%M%p") if letter_date else None
    except ValueError:
        shown = None
        listed = None
    if not shown or listed != shown:
        raise PortalError("decision_not_confirmed", "决定信日期与列表最新决定日期未能核对。")
    if (
        re.fullmatch(r"Reject(?:ed)?", candidate.get("disposition", ""), re.I)
        and re.search(
            r"\b(?:we are rejecting your manuscript|your manuscript.{0,80}rejected|"
            r"your submission is\s+not suitable for publication|"
            r"we cannot consider this submission\s+further)\b",
            text, re.I,
        )
    ):
        return "Rejected"
    raise PortalError("decision_not_confirmed", "已打开决定信，但未确认其明确决定与列表一致。")


def _result(record, code, detail, *, candidate=None, status="", screenshot="",
            update="", basis=""):
    return QueryResult(
        record.manuscript_id,
        record.title or (candidate or {}).get("title", ""),
        record.journal,
        status,
        update,
        basis,
        code,
        screenshot,
        detail,
    )


async def _first(scope, selectors):
    for selector in selectors:
        for locator in await scope.locator(selector).all():
            try:
                if await locator.is_visible():
                    return locator
            except Exception:
                pass
    return None


async def _dismiss_cookies(page):
    for selector in (
        "#onetrust-reject-all-handler",
        'button:has-text("Reject optional cookies")',
        'button:has-text("Reject non-essential")',
        'button:has-text("Reject all")',
        'button:has-text("Accept all")',
        'button:has-text("Accept all cookies")',
        "#onetrust-accept-btn-handler",
    ):
        try:
            button = await _first(page, [selector])
            if button:
                await button.click(timeout=2000)
                try:
                    await page.wait_for_timeout(150)
                except Exception:
                    pass
                return
        except Exception:
            pass


async def _check_challenge(page):
    text = (await page.locator("body").inner_text(timeout=8000))[:16000]
    title = await page.title()
    otp = await _first(page, [
        'input[autocomplete="one-time-code"]', 'input[name*="otp" i]',
    ])
    if otp or CHALLENGE.search(title) or CHALLENGE.search(text):
        raise PortalError("authentication_challenge", "投稿系统要求额外身份验证或拒绝本次访问。")
    return text


async def _error_screenshot(page, record, root):
    target = root / _safe(record.manuscript_id)
    target.mkdir(parents=True, exist_ok=True)
    path = target / (
        f"{_safe(record.manuscript_id)}_{_safe(record.journal)}_"
        f"{datetime.now().astimezone():%Y%m%d_%H%M%S}_error.png"
    )
    masks = []
    for frame in page.frames:
        masks.append(frame.locator("input"))
        if record.email:
            masks.append(frame.get_by_text(record.email, exact=False))
    try:
        await page.screenshot(path=str(path), full_page=False, mask=masks)
        return str(path.resolve())
    except Exception:
        return ""


async def _click_detail(page, locator):
    before_url = page.url
    before_text = await page.locator("body").inner_text()
    popup = None
    try:
        async with page.expect_popup(timeout=2500) as pending:
            await locator.click(timeout=10000)
        popup = await pending.value
    except PlaywrightTimeoutError:
        pass
    target = popup or page
    try:
        await target.wait_for_load_state("domcontentloaded", timeout=20000)
    except PlaywrightTimeoutError:
        pass
    await target.wait_for_timeout(1200)
    await _dismiss_cookies(target)
    text = await _check_challenge(target)
    changed = popup is not None or target.url != before_url or text != before_text
    return target, text, changed


async def _plos_login(page, record):
    page._journal_query_stage = "plos_login_navigation"
    await page.goto(PLOS_LOGIN, wait_until="domcontentloaded", timeout=45000)
    try:
        await page.frame_locator('iframe[name="content"]').locator("#username").wait_for(
            state="visible", timeout=15000
        )
    except PlaywrightTimeoutError:
        pass
    await _dismiss_cookies(page)
    await _check_challenge(page)
    login_frame = page.frame(name="content") or next(
        (frame for frame in page.frames if "/pone/login.asp" in frame.url), page
    )
    username = await _first(login_frame, ["#username", 'input[name="username"]'])
    password = await _first(login_frame, ["#passwordTextbox", 'input[type="password"]'])
    if not username or not password:
        raise PortalError("login_failed", "PLOS ONE 登录表单未就绪。")
    page._journal_query_stage = "plos_login_fill"
    await username.fill(record.email)
    await password.fill(record.password)
    submit = await _first(login_frame, [
        'input[name="authorLogin"]', "#btnAuthorLogin", "#loginButton",
    ])
    if not submit:
        raise PortalError("login_failed", "未找到 PLOS ONE 作者登录按钮。")
    page._journal_query_stage = "plos_login_submit"
    await submit.click(timeout=10000)
    try:
        await page.frame_locator('iframe[name="content"]').locator(
            "#left-nav-heading"
        ).wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        pass
    await _dismiss_cookies(page)
    await _check_challenge(page)
    content = page.frame(name="content") or page
    text = await content.locator("body").inner_text()
    if re.search(r"incorrect|invalid (?:user|password)|login failed", text, re.I):
        raise PortalError("login_failed", "PLOS ONE 未接受本次登录凭据。")
    if await _first(content, ['input[type="password"]']):
        raise PortalError("login_failed", "PLOS ONE 登录尚未完成。")


async def _plos_candidates(page):
    page._journal_query_stage = "plos_submission_categories"
    frame = page.frame(name="content") or page
    menu = frame.url
    categories = (
        "Submissions Being Processed",
        "Revisions Being Processed",
        "Submissions with a Decision",
        "Submissions Sent Back to Author",
        "Submissions Needing Revision",
        "Submissions with Production Completed",
    )
    candidates = {}
    for category in categories:
        frame = page.frame(name="content") or page
        links = frame.get_by_role("link").filter(has_text=category)
        if not await links.count():
            continue
        await links.first.click(timeout=10000)
        frame = page.frame(name="content") or page
        try:
            await frame.locator("#datatable").wait_for(state="visible", timeout=15000)
        except PlaywrightTimeoutError:
            raise PortalError("list_not_ready", "PLOS ONE 稿件列表尚未完成加载。")
        page._journal_query_stage = "plos_submission_list"
        rows = await frame.evaluate("""() => {
          const norm=s=>(s||'').replace(/\\s+/g,' ').trim();
          let headers=[];
          for(const tr of document.querySelectorAll('tr')){
            const a=[...tr.querySelectorAll('th,td')].map(x=>norm(x.innerText));
            if(a.some(x=>/Manuscript Number/i.test(x))&&a.some(x=>/^Title$/i.test(x))){
              headers=a; break;
            }
          }
          const col=pattern=>headers.findIndex(x=>pattern.test(x));
          const idCol=col(/Manuscript Number/i), titleCol=col(/^Title$/i);
          const statusCol=col(/Current Status/i);
          const dateCol=col(/Status Date|Date Final Disposition Set/i);
          const dispositionCol=col(/^Final Disposition$/i);
          if(idCol<0||titleCol<0) return [];
          return [...document.querySelectorAll('tr')].map(tr=>{
            const c=[...tr.querySelectorAll('td')].map(x=>norm(x.innerText));
            return {id:c[idCol]||'',title:c[titleCol]||'',
              status:c[statusCol]||'',date:c[dateCol]||'',
              disposition:c[dispositionCol]||'',text:norm(tr.innerText)};
          }).filter(x=>/PONE-D-\\d/i.test(x.id)&&x.title);
        }""")
        for row in rows:
            row["list_url"] = frame.url
            row["category"] = category
            candidates[row["id"]] = row
        await frame.goto(menu, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(500)
    return list(candidates.values())


async def _peerj_login(page, record):
    page._journal_query_stage = "peerj_login_navigation"
    await page.goto(PEERJ_LOGIN, wait_until="domcontentloaded", timeout=45000)
    try:
        await page.locator("#pw-login #username").wait_for(
            state="visible", timeout=8000
        )
    except PlaywrightTimeoutError:
        pass
    await _dismiss_cookies(page)
    await _check_challenge(page)
    password = await _first(page, ["#pw-login #password", 'input[name="_password"]'])
    if not password:
        switch = page.get_by_role("button", name=re.compile("Switch to login with password", re.I))
        if await switch.count():
            await switch.first.click()
            password = await _first(page, ["#pw-login #password", 'input[name="_password"]'])
    username = await _first(page, ["#pw-login #username", 'input[name="_username"]'])
    if not username or not password:
        raise PortalError("login_failed", "PeerJ 密码登录表单未就绪。")
    page._journal_query_stage = "peerj_login_fill"
    await username.fill(record.email)
    await password.fill(record.password)
    # PeerJ sets aria-label="_submit" on the visible Login button, so its
    # accessible role name is not "Login". Target the observed submit control.
    submit = page.locator("#pw-login button.btn-sign-in")
    if not await submit.count() or not await submit.is_visible():
        raise PortalError("login_button_missing", "PeerJ 登录提交按钮未就绪。")
    page._journal_query_stage = "peerj_login_submit"
    await submit.click(timeout=10000, no_wait_after=True)
    page._journal_query_stage = "peerj_login_response"
    try:
        await page.wait_for_function(
            """() => {
              const password = document.querySelector('#pw-login #password');
              return !password || Boolean(document.querySelector(
                '#pw-login [role="alert"], #pw-login .alert, #pw-login .error'
              ));
            }""",
            timeout=12000,
        )
    except PlaywrightTimeoutError:
        pass
    text = await _check_challenge(page)
    if re.search(r"invalid credentials|bad credentials|incorrect.*password", text, re.I):
        raise PortalError("login_failed", "PeerJ 未接受本次登录凭据。")
    if await _first(page, ['input[name="_password"]']):
        raise PortalError("login_failed", "PeerJ 登录尚未完成。")
    page._journal_query_stage = "peerj_dashboard_navigation"
    dashboard = await _first(page, [
        'a:has-text("Dashboard")',
        'a:has-text("My submissions")',
        'a:has-text("My manuscripts")',
    ])
    if dashboard:
        await dashboard.click(timeout=10000)
        await page.wait_for_timeout(1300)
    await _check_challenge(page)


async def _peerj_candidates(page):
    return await page.evaluate("""() => {
      const norm=s=>(s||'').replace(/\\s+/g,' ').trim();
      const found=new Map();
      for(const a of document.querySelectorAll('a[href]')){
        const u=new URL(a.href,location.href);
        if(!/(^|\\.)peerj\\.com$/.test(u.hostname)) continue;
        if(!/\\/(?:manuscripts?|submissions?)\\/\\d/i.test(u.pathname)) continue;
        // PeerJ puts action links such as "/validate/" under the same
        // manuscript path; they are not separate submissions.
        if(/\\/(?:validate|edit|submit)(?:\\/|$)/i.test(u.pathname)) continue;
        const title=norm(a.innerText);
        if(title.length<15||/^(view|details|edit|open|finalize\\s*&\\s*submit)$/i.test(title)) continue;
        const row=a.closest('tr,article,li,[class*="manuscript"],[class*="submission"]')||a.parentElement;
        const text=norm(row.innerText);
        if(/\\b(?:draft|incomplete submission)\\b/i.test(text)) continue;
        found.set(u.pathname,{id:u.pathname,title,href:a.href,text});
      }
      return [...found.values()];
    }""")


def _choose(record, candidates, account_record_count):
    if record.system_number:
        matches = [item for item in candidates if record.system_number.casefold()
                   in (item.get("id", "") + " " + item.get("text", "")).casefold()]
        basis = "system_number"
    elif record.title:
        matches = [item for item in candidates
                   if _normalize(record.title) == _normalize(item.get("title", ""))]
        basis = "unique_title"
    elif account_record_count == 1:
        matches = candidates
        basis = "unique_account_submission"
    else:
        raise PortalError("ambiguous_account", "表中同一邮箱有多篇该期刊稿件，缺少标题或系统稿号。")
    if len(matches) != 1:
        raise PortalError(
            "ambiguous_submission" if matches else "status_not_found",
            f"账号下匹配到 {len(matches)} 篇稿件，无法唯一对应此表格行。",
        )
    return matches[0], basis


async def _query_group(page, records, root, kind):
    results = []
    first = records[0]
    try:
        if kind == "plos":
            await _plos_login(page, first)
            candidates = await _plos_candidates(page)
        else:
            await _peerj_login(page, first)
            page._journal_query_stage = "peerj_submission_list"
            candidates = await _peerj_candidates(page)
        list_url = page.url
        for record in records:
            try:
                candidate, basis = _choose(record, candidates, len(records))
                detail_is_letter = False
                if kind == "plos":
                    frame = page.frame(name="content") or page
                    await frame.goto(candidate["list_url"], wait_until="domcontentloaded")
                    frame = page.frame(name="content") or page
                    await frame.locator("#datatable").wait_for(
                        state="visible", timeout=15000
                    )
                    rows = frame.locator("#datatable tr").filter(
                        has_text=re.compile(re.escape(candidate["id"]), re.I)
                    )
                    if await rows.count() != 1:
                        raise PortalError("status_not_found", "稿件状态行未能唯一核对。")
                    row = rows.first
                    live = await row.evaluate("""row => {
                        const table = row.closest('table');
                        const header = Array.from(table.rows).find(r => /Current Status/i.test(r.innerText));
                        const headers = header ? Array.from(header.cells).map(c => c.innerText.trim()) : [];
                        const cells = Array.from(row.cells).map(c => c.innerText.trim());
                        const statusIndex = headers.findIndex(t => /^Current Status$/i.test(t));
                        const dateIndex = headers.findIndex(t => /^(Status Date|Date Final Disposition Set)$/i.test(t));
                        return {status: statusIndex >= 0 ? cells[statusIndex] : '',
                                date: dateIndex >= 0 ? cells[dateIndex] : '', text: row.innerText};
                    }""")
                    status = live.get("status", "").strip()
                    if not status or _normalize(candidate["title"]) not in _normalize(live["text"]):
                        raise PortalError("status_not_found", "稿件标题或 Current Status 未能核对。")
                    await row.scroll_into_view_if_needed()
                    target = root / _safe(record.manuscript_id)
                    target.mkdir(parents=True, exist_ok=True)
                    path = target / (
                        f"{_safe(record.manuscript_id)}_{_safe(record.journal)}_"
                        f"{datetime.now().astimezone():%Y%m%d_%H%M%S}_status.png"
                    )
                    masks = [page.get_by_text(record.email, exact=False)] if record.email else []
                    await page.screenshot(path=str(path), full_page=False, mask=masks)
                    results.append(_result(
                        record, "success", "已核对稿号及标题，读取列表 Current Status 并保存视口截图。",
                        candidate=candidate, status=status, update=live.get("date", ""),
                        basis=basis + ";current_status_column", screenshot=str(path.resolve()),
                    ))
                    continue
                else:
                    await page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
                    detail = page.locator("a").filter(has_text=candidate["title"]).first
                detail_page, text, changed = await _click_detail(page, detail)
                expected = _normalize(candidate["title"])
                normalized_text = _normalize(text)
                if not changed or not expected or expected[:60] not in normalized_text:
                    raise PortalError("detail_page_not_opened", "详情页面变化或稿件标题未能核对。")
                if kind == "plos" and _normalize(candidate["id"]) not in normalized_text:
                    raise PortalError("detail_page_not_opened", "PLOS ONE 详情页稿号未能核对。")
                host = urlparse(detail_page.url).hostname or ""
                trusted = (
                    (kind == "plos" and host == "www.editorialmanager.com")
                    or (kind == "peerj" and (host == "peerj.com" or host.endswith(".peerj.com")))
                )
                if not trusted:
                    raise PortalError("unexpected_portal_origin", "详情页面来源无法确认。")
                status = (
                    _plos_letter_status(text, candidate) if detail_is_letter
                    else _peerj_status(text) if kind == "peerj" else _extract_status(text)
                )
                if not status and candidate.get("status"):
                    status = candidate["status"]
                if not status:
                    matches = list(STATUS.finditer(text))
                    if len({match.group().casefold() for match in matches}) == 1:
                        status = matches[0].group()
                if not status:
                    raise PortalError("status_not_found", "详情页未显示可识别的稿件状态。")
                target = root / _safe(record.manuscript_id)
                target.mkdir(parents=True, exist_ok=True)
                path = target / (
                    f"{_safe(record.manuscript_id)}_{_safe(record.journal)}_"
                    f"{datetime.now().astimezone():%Y%m%d_%H%M%S}_detail.png"
                )
                masks = [detail_page.get_by_text(record.email, exact=False)] if record.email else []
                await detail_page.screenshot(path=str(path), full_page=False, mask=masks)
                results.append(_result(
                    record, "success",
                    "已核对决定信中的稿号及标题，状态取已匹配的稿件列表，保存决定详情视口截图。"
                    if detail_is_letter else "已核对稿件详情页并保存视口截图。",
                    candidate=candidate, status=status,
                    update=_extract_update_date(text) or candidate.get("date", ""),
                    basis=basis, screenshot=str(path.resolve()),
                ))
                if detail_page != page:
                    await detail_page.close()
            except PortalError as exc:
                screenshot = await _error_screenshot(page, record, root)
                results.append(_result(record, exc.code, exc.message, screenshot=screenshot))
            except Exception as exc:
                screenshot = await _error_screenshot(page, record, root)
                results.append(_result(
                    record, "query_failed",
                    _diagnostic_detail(page, exc, "稿件详情查询未完成。"),
                    screenshot=screenshot,
                ))
    except PortalError as exc:
        for record in records:
            screenshot = await _error_screenshot(page, record, root)
            results.append(_result(record, exc.code, exc.message, screenshot=screenshot))
    except Exception as exc:
        for record in records:
            screenshot = await _error_screenshot(page, record, root)
            results.append(_result(
                record, "query_failed",
                _diagnostic_detail(page, exc, "投稿系统登录或列表读取未完成。"),
                screenshot=screenshot,
            ))
    return results


async def query_additional_records(records: list[SubmissionRecord],
                                   evidence_root: Path) -> list[QueryResult]:
    """Query PLOS ONE and PeerJ records, reusing one session per account."""
    groups = defaultdict(list)
    results = []
    for record in records:
        journal = _normalize(record.journal)
        kind = "plos" if journal in {"plosone", "plos1"} else "peerj" if journal == "peerj" else ""
        if not kind:
            results.append(_result(record, "unsupported_journal", "当前适配器不支持此期刊。"))
        elif not record.email or not record.password:
            results.append(_result(record, "missing_credentials", "缺少登录邮箱或密码。"))
        else:
            groups[kind, record.email.casefold()].append(record)
    if not groups:
        return results
    headless = os.environ.get("ADDITIONAL_HEADLESS", "1").casefold() not in {"0", "false", "no"}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=headless)
        try:
            for (kind, _), group in groups.items():
                if len({record.password for record in group}) > 1:
                    results.extend(_result(
                        record, "credential_conflict", "同一邮箱存在多个不同密码，未尝试登录。",
                    ) for record in group)
                    continue
                context = await browser.new_context(viewport={"width": 1440, "height": 960})
                try:
                    page = await context.new_page()
                    results.extend(await _query_group(page, group, Path(evidence_root), kind))
                finally:
                    await context.close()
        finally:
            await browser.close()
    return results
