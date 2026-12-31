"""Author-facing IEEE Access status lookup using Selenium and the IEEE portal.

This adapter follows the normal web login flow only. It does not persist
browser state or attempt to bypass CAPTCHA, MFA, or access controls.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Iterable
from urllib.parse import urlparse

from selenium_compat import async_selenium
from submission_workbook import SubmissionRecord


PORTAL_URL = "https://ieee.atyponrex.com/journal/ieee-access"
PORTAL_FALLBACK_LOGIN = "https://publishingportal.ieee.org/app/login"
BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")
CHALLENGE_RE = re.compile(
    r"captcha|recaptcha|verify (?:that )?you(?:'|’)re human|"
    r"two[- ]factor|multi[- ]factor|one[- ]time (?:password|code)|"
    r"verification code|security code|identity verification|access denied|"
    r"request rejected",
    re.IGNORECASE,
)
ACTION_STATUS_RE = re.compile(
    r"^(?:continue|delete|edit|view|view submission|view details|details|open)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QueryResult:
    manuscript_id: str
    title: str
    journal: str
    status: str
    portal_update_date: str
    match_basis: str
    result_code: str
    screenshot_path: str
    detail: str

    def as_public_dict(self) -> dict[str, str]:
        from submission_rules import registration_status, registration_remark
        data = asdict(self)
        data["registration_status"] = registration_status(self.result_code, self.status)
        data["registration_remark"] = registration_remark(self.result_code, self.detail)
        return data


class AccessPortalError(Exception):
    def __init__(self, code: str, safe_message: str):
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


def _now_beijing() -> datetime:
    return datetime.now(BEIJING)


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned[:80] or "manuscript"


def _normalize_match(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


def _extract_status(text: str) -> str:
    lines = [part.strip() for part in text.splitlines()]
    for index, line in enumerate(lines):
        if re.fullmatch(r"submission\s+overview", line, re.IGNORECASE):
            nearby = [part for part in lines[index + 1:] if part][:3]
            for candidate in nearby:
                overview_status = re.fullmatch(
                    r"Initial Submission\s*[-–—]\s*(\S(?:.*\S)?)",
                    candidate,
                    re.IGNORECASE,
                )
                if overview_status:
                    status = overview_status.group(1).strip()
                    if not ACTION_STATUS_RE.fullmatch(status):
                        return status[:180]
        match = re.match(
            r"^(?:submission\s+status|manuscript\s+status|current\s+status|status)"
            r"\s*(?:[:：\-–]\s*(.*))?$",
            line,
            re.IGNORECASE,
        )
        if match:
            candidate = (match.group(1) or "").strip()
            if not candidate and index + 1 < len(lines):
                candidate = lines[index + 1]
            if candidate and not ACTION_STATUS_RE.fullmatch(candidate):
                return candidate[:180]
    return ""


def _extract_update_date(text: str) -> str:
    lines = [part.strip() for part in text.splitlines()]
    for index, line in enumerate(lines):
        match = re.match(
            r"^(?:last\s+modified|last\s+updated|updated|status\s+date|"
            r"submitted\s+on)\s*(?:[:：\-–]\s*(.*))?$",
            line,
            re.IGNORECASE,
        )
        if match:
            candidate = (match.group(1) or "").strip()
            if not candidate and index + 1 < len(lines):
                candidate = lines[index + 1]
            if candidate:
                return candidate[:100]
    return ""


def _result(
    record: SubmissionRecord,
    code: str,
    detail: str,
    *,
    status: str = "",
    update_date: str = "",
    match_basis: str = "",
    screenshot_path: str = "",
    title: str | None = None,
) -> QueryResult:
    return QueryResult(
        manuscript_id=record.manuscript_id,
        title=record.title if title is None else title,
        journal=record.journal,
        status=status,
        portal_update_date=update_date,
        match_basis=match_basis,
        result_code=code,
        screenshot_path=screenshot_path,
        detail=detail,
    )


async def _body_text(page) -> str:
    try:
        return await page.locator("body").inner_text(timeout=5000)
    except Exception:
        return ""


async def _challenge_message(page) -> str:
    text = await _body_text(page)
    try:
        title = await page.title()
    except Exception:
        title = ""
    if (
        CHALLENGE_RE.search(text)
        or CHALLENGE_RE.search(page.url)
        or CHALLENGE_RE.search(title)
    ):
        return "页面要求额外身份验证或访问验证；已停止该账号查询。"
    return ""


async def _session_expired(page) -> bool:
    text = await _body_text(page)
    has_login = await _first_locator(page, (
        'input[type="email"]',
        'input[name*="email" i]',
        'input[autocomplete="username"]',
        'input[type="password"]',
    ))
    return bool(has_login and not re.search(
        r"my submissions|my manuscripts|submission dashboard|author center",
        text,
        re.IGNORECASE,
    ))


async def _is_account_creation_page(page) -> bool:
    text = await _body_text(page)
    return bool(
        re.search(r"create an ieee account", text, re.IGNORECASE)
        and re.search(r"already have an ieee account", text, re.IGNORECASE)
    )


async def _close_ieee_cookie_banner(page) -> None:
    close = await _first_locator(page, (
        'button[aria-label*="close this consent" i]',
        'button[aria-label*="close consent" i]',
        "button.osano-cm-dialog__close",
    ))
    if close:
        try:
            await close.click(timeout=4000)
            await page.wait_for_timeout(500)
        except Exception:
            pass


async def _ieee_sign_in_button(page):
    return await _first_locator(page, (
        'button:has-text("Sign In")',
        'button:has-text("Sign in")',
        'input[type="submit"][value*="Sign In" i]',
        'input[type="submit"][value*="Sign in" i]',
    ))


async def _ensure_ieee_login_validation(page) -> None:
    """Restore a missing public email-validation asset on the IEEE SSO page.

    The current IEEE form calls validate.js before its normal POST. Its CDN
    asset can return 404, leaving the button's own handler unable to run.
    Restore the unchanged upstream library only on that identified form;
    credentials, form fields, SAML state and server authentication stay native.
    """
    if (urlparse(page.url).hostname or "").casefold() != "services10.ieee.org":
        return
    dependency = await page.evaluate(
        """() => ({
          ready: typeof window.validate === 'function',
          expected: Boolean(document.querySelector('#signinForm #username') &&
            document.querySelector('#signinForm #password') &&
            document.querySelector('#signinButton') &&
            [...document.scripts].some(s => s.src ===
              'https://dyh28w2y3a9av.cloudfront.net/static/assets/validate.min.js'))
        })"""
    )
    if dependency.get("ready") or not dependency.get("expected"):
        return
    for _ in range(6):
        await page.wait_for_timeout(500)
        if await page.evaluate("() => typeof window.validate === 'function'"):
            return
    library = Path(__file__).resolve().parent / "vendor" / "validatejs" / "validate.min.js"
    if not library.is_file():
        raise AccessPortalError(
            "login_dependency_unavailable", "IEEE 登录页校验脚本加载失败。"
        )
    source_bytes = library.read_bytes()
    # Pin this public dependency rather than executing an arbitrary local file.
    expected_hash = "c603faca2506b112d29ac0bca16d0aad15a22b67a4edc481ce720330471da7f5"
    if hashlib.sha256(source_bytes).hexdigest() != expected_hash:
        raise AccessPortalError(
            "login_dependency_unavailable", "IEEE 登录页校验脚本完整性核对失败。"
        )
    page.driver.execute_script(source_bytes.decode("utf-8"))
    if not await page.evaluate("() => typeof window.validate === 'function'"):
        raise AccessPortalError(
            "login_dependency_unavailable", "IEEE 登录页校验脚本无法初始化。"
        )


async def _first_locator(page, selectors: Iterable[str]):
    for selector in selectors:
        locator = page.locator(selector)
        try:
            for index in range(min(await locator.count(), 5)):
                candidate = locator.nth(index)
                if await candidate.is_visible():
                    return candidate
        except Exception:
            continue
    return None


async def _click_first_text(page, labels: Iterable[str]) -> bool:
    for label in labels:
        for role in ("link", "button"):
            locator = page.get_by_role(role, name=re.compile(re.escape(label), re.I))
            try:
                if await locator.count() and await locator.first.is_visible():
                    await locator.first.click(timeout=7000)
                    await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    await page.wait_for_timeout(900)
                    return True
            except Exception:
                continue
    return False


async def _login(page, record: SubmissionRecord) -> None:
    email_selectors = (
        'input[type="email"]',
        'input[name*="email" i]',
        'input[id*="email" i]',
        'input[autocomplete="username"]',
    )
    password_selectors = (
        'input[type="password"]',
        'input[name*="password" i]',
        'input[autocomplete="current-password"]',
    )
    try:
        await page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=45000)
    except Exception:
        raise AccessPortalError("portal_unavailable", "无法打开 IEEE Author Portal。")

    # The IEEE venue page now renders its login link through a client-side app.
    await page.wait_for_timeout(7000)
    await _close_ieee_cookie_banner(page)
    await page.wait_for_timeout(1200)
    login_link = await _first_locator(page, (
        'a[href="/app/login"]',
        'a[href$="/app/login"]',
        'a[aria-label*="log in to your account" i]',
    ))
    if login_link:
        try:
            await login_link.click(timeout=7000)
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            try:
                await page.goto(
                    PORTAL_FALLBACK_LOGIN,
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
            except Exception:
                raise AccessPortalError(
                    "portal_unavailable", "无法打开 IEEE 账号登录入口。"
                )
    elif not await _first_locator(page, email_selectors + password_selectors):
        try:
            await page.goto(
                PORTAL_FALLBACK_LOGIN,
                wait_until="domcontentloaded",
                timeout=30000,
            )
        except Exception:
            raise AccessPortalError(
                "login_form_not_found", "未能打开 IEEE Publishing Portal 登录表单。"
            )
    await page.wait_for_timeout(1000)
    await _close_ieee_cookie_banner(page)

    # The portal may take a while to redirect to IEEE Account. Its default
    # landing page is account creation, whose email/password fields must never
    # be mistaken for the sign-in form. Follow the visible existing-account
    # link first, then wait for the actual login form.
    sign_in_selected = False
    for _ in range(60):
        await _close_ieee_cookie_banner(page)
        challenge = await _challenge_message(page)
        if challenge:
            raise AccessPortalError("authentication_challenge", challenge)
        if await _is_account_creation_page(page):
            if not sign_in_selected:
                sign_in_selected = await _click_first_text(page, ("Sign In",))
                if not sign_in_selected:
                    raise AccessPortalError(
                        "login_choice_not_found",
                        "检测到 IEEE 账号注册页，但未找到“已有账号 / Sign In”入口。",
                    )
            await page.wait_for_timeout(1000)
            continue
        if await _first_locator(page, email_selectors + password_selectors):
            break
        await page.wait_for_timeout(1000)

    email_input = await _first_locator(page, email_selectors)
    password_input = await _first_locator(page, password_selectors)

    if await _is_account_creation_page(page):
        raise AccessPortalError(
            "account_creation_page",
            "IEEE Author Portal 仍显示账号注册页；未在注册表单中输入凭据。",
        )

    if not email_input and not password_input:
        await _click_first_text(page, ("Sign in", "Log in", "IEEE Account"))
        challenge = await _challenge_message(page)
        if challenge:
            raise AccessPortalError("authentication_challenge", challenge)
        email_input = await _first_locator(page, email_selectors)
        password_input = await _first_locator(page, password_selectors)

    if not email_input and not password_input:
        text = await _body_text(page)
        if re.search(
            r"my submissions|my manuscripts|author center|submission dashboard",
            text, re.I,
        ):
            return
        if (urlparse(page.url).hostname or "").casefold() == "www.ieee.org":
            raise AccessPortalError(
                "portal_access_rejected",
                "IEEE Access 入口将请求重定向到拒绝页面；未提交账号密码。",
            )
        raise AccessPortalError("login_form_not_found", "未识别到 IEEE 账号登录表单。")

    try:
        await _ensure_ieee_login_validation(page)
        if email_input:
            await email_input.fill(record.email)
        if password_input:
            await password_input.fill(record.password)
            submit = await _ieee_sign_in_button(page) or await _first_locator(page, (
                'button[type="submit"]',
                'input[type="submit"]',
                'input[value*="Log in" i]',
            ))
            if not submit:
                raise AccessPortalError("login_button_missing", "未找到登录提交按钮。")
            await submit.click(timeout=10000)
        else:
            next_button = await _first_locator(page, (
                'button[type="submit"]',
                'input[type="submit"]',
                'button:has-text("Continue")',
                'button:has-text("Next")',
            ))
            if not next_button:
                raise AccessPortalError("login_button_missing", "未找到登录继续按钮。")
            await next_button.click(timeout=10000)
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            challenge = await _challenge_message(page)
            if challenge:
                raise AccessPortalError("authentication_challenge", challenge)
            password_input = await _first_locator(page, password_selectors)
            if not password_input:
                raise AccessPortalError("password_form_not_found", "未识别到密码输入表单。")
            await password_input.fill(record.password)
            submit = await _ieee_sign_in_button(page) or await _first_locator(page, (
                'button[type="submit"]',
                'input[type="submit"]',
                'input[value*="Log in" i]',
            ))
            if not submit:
                raise AccessPortalError("login_button_missing", "未找到登录提交按钮。")
            await submit.click(timeout=10000)

        try:
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            pass
        # SSO completes several redirects and client-side loads after the POST.
        for _ in range(50):
            await page.wait_for_timeout(500)
            challenge = await _challenge_message(page)
            if challenge:
                raise AccessPortalError("authentication_challenge", challenge)
            current_text = await _body_text(page)
            if re.search(
                r"incorrect password|invalid email or password|invalid credentials|"
                r"email or password is incorrect",
                current_text, re.I,
            ):
                raise AccessPortalError(
                    "invalid_credentials", "IEEE 账号登录未成功，请核对账号凭据。"
                )
            host = (urlparse(page.url).hostname or "").casefold()
            if host in {"publishingportal.ieee.org", "ieee.atyponrex.com"} and (
                re.search(r"my submissions|my manuscripts|author center|submission dashboard|my articles",
                          current_text, re.I)
                and not await _first_locator(page, password_selectors)
            ):
                break
    except AccessPortalError:
        raise
    except Exception:
        raise AccessPortalError("login_failed", "IEEE 账号登录步骤未能完成。")

    challenge = await _challenge_message(page)
    if challenge:
        raise AccessPortalError("authentication_challenge", challenge)

    text = await _body_text(page)
    if any(pattern in text.casefold() for pattern in (
        "incorrect password", "invalid email or password", "invalid credentials",
        "email or password is incorrect",
    )):
        raise AccessPortalError("invalid_credentials", "IEEE 账号登录未成功，请核对账号凭据。")

    still_has_login = await _first_locator(page, email_selectors + password_selectors)
    if still_has_login and not re.search(
        r"my submissions|my manuscripts|author center|submission dashboard",
        text,
        re.IGNORECASE,
    ):
        raise AccessPortalError("login_unconfirmed", "登录状态无法确认，已停止查询。")


async def _open_submissions(page) -> str:
    await _close_ieee_cookie_banner(page)
    for _ in range(30):
        text = await _body_text(page)
        modern_list = await _first_locator(page, ('button[id="My Manuscripts-tab"]',))
        manuscript_links = await _first_locator(page, (
            'a[href*="ieee.submission.researchexchange.com/submission/"]',
            'a:has-text("Submission Overview")',
            'a:has-text("View Submission")',
            'a:has-text("Complete Submission")',
            'button:has-text("Complete Submission")',
        ))
        if modern_list and re.search(
            r"awaiting submission|under consideration|decision made", text, re.I
        ):
            if manuscript_links:
                return page.url
            await page.wait_for_timeout(500)
            continue
        if manuscript_links and not re.search(
            r"^\s*submission overview\s*$", text, re.I | re.M
        ):
            return page.url
        if await _first_locator(page, (
            'a[href="/app/dashboard"]', 'a[href$="/app/dashboard"]',
        )):
            await _first_locator_click(page, (
                'a[href="/app/dashboard"]', 'a[href$="/app/dashboard"]',
            ))
        else:
            break
        await page.wait_for_timeout(500)
    if await _click_first_text(page, (
        "My Submissions", "My Manuscripts", "Submissions", "Author Center", "My articles",
    )):
        challenge = await _challenge_message(page)
        if challenge:
            raise AccessPortalError("authentication_challenge", challenge)
        return page.url
    raise AccessPortalError("submission_list_not_found", "未找到作者稿件列表入口。")


async def _first_locator_click(page, selectors: Iterable[str]) -> bool:
    locator = await _first_locator(page, selectors)
    if locator:
        await locator.click(timeout=7000)
        return True
    return False


async def _find_submission_candidates(
    page,
    record: SubmissionRecord,
    *,
    allow_account_only: bool = False,
) -> list[dict[str, str]]:
    title_key = _normalize_match(record.title)
    identifiers = [value for value in (record.system_number, record.manuscript_id) if value]
    modern = await page.evaluate(
        r"""({titleKey, identifiers, allowAccountOnly}) => {
          const tab=document.querySelector('button[id="My Manuscripts-tab"]');
          if(!tab) return null;
          const normalize=s=>(s||'').normalize('NFKC').toLocaleLowerCase()
            .replace(/[\s\p{P}\p{S}_]+/gu,'');
          const links=[...document.querySelectorAll(
            'a[href*="ieee.submission.researchexchange.com/submission/"]'
          )].filter(a=>a.getBoundingClientRect().width &&
            /view submission/i.test(a.innerText||''));
          const all=[];
          const seen=new Set();
          const distinctLinks=new Set(links.map(a=>new URL(a.href).origin+new URL(a.href).pathname));
          const counts=[...document.querySelectorAll('.publication-status__item__count')]
            .map(n=>/^\d+$/.test(n.innerText.trim())?Number(n.innerText.trim()):NaN);
          const accountTotal=counts.length===4&&counts.every(Number.isFinite) ?
            counts.reduce((a,b)=>a+b,0) : null;
          for(const link of links){
            if(seen.has(link.href)) continue;
            let card=link.parentElement;
            for(let level=0;card&&level<10;level++,card=card.parentElement){
              const text=(card.innerText||'').trim();
              if(text.length>4500) break;
              if(!/\bAccess-\d{4}-\d+\b/i.test(text)||!/\bIEEE Access\b/i.test(text)) continue;
              if(card.querySelectorAll('a[href*="/submission/submissionBoard/"]').length!==1) break;
              const lines=text.split('\n').map(s=>s.trim()).filter(Boolean);
              const idIndex=lines.findIndex(s=>/^Access-\d{4}-\d+$/i.test(s));
              const journalIndex=lines.findIndex((s,i)=>i>idIndex&&/^IEEE Access$/i.test(s));
              const title=idIndex>=0&&journalIndex>idIndex ?
                lines.slice(idIndex+1,journalIndex).join(' ') : '';
              if(title.length<15) continue;
              const task=link.closest('.task');
              const workflow=(task?.querySelector('.task__section__workflow')?.innerText||'').trim();
              all.push({text,title,systemNumber:lines[idIndex],href:link.href,
                hasFields:true,idMatch:identifiers.some(id=>normalize(lines[idIndex])===normalize(id)),
                titleMatch:Boolean(titleKey&&normalize(title).includes(titleKey)),
                accountOnly:false,dashboardStatus:workflow});
              seen.add(link.href);
              break;
            }
          }
          // An account-only mapping is admissible only for one actual entry.
          if(allowAccountOnly&&accountTotal===1&&distinctLinks.size===1&&all.length===1)
            all[0].accountOnly=true;
          return all.filter(c=>c.idMatch||c.titleMatch||c.accountOnly);
        }""",
        {"titleKey": title_key, "identifiers": identifiers,
         "allowAccountOnly": allow_account_only},
    )
    if modern is not None:
        return modern
    try:
        candidates = await page.evaluate(
            """({titleKey, identifiers, allowAccountOnly}) => {
              const selectors = [
                'tr', '[role="row"]', 'article', '[role="article"]', 'li',
                '[class*="submission" i]', '[class*="manuscript" i]',
                '[class*="card" i]'
              ].join(',');
              const normalize = value => (value || '').normalize('NFKC').toLocaleLowerCase()
                .replace(/[\\s\\p{P}\\p{S}_]+/gu, '');
              const nodes = Array.from(document.querySelectorAll(selectors));
              const matches = [];
              for (const node of nodes) {
                const rect = node.getBoundingClientRect();
                if (!rect.width || !rect.height) continue;
                const text = (node.innerText || '').trim();
                if (!text || text.length > 5000) continue;
                const normalized = normalize(text);
                const idMatch = identifiers.some(id =>
                  normalized.includes(normalize(id))
                );
                const titleMatch = titleKey && normalized.includes(titleKey);
                const hasFields = /submission status|manuscript status|current status|last modified|last updated|submitted on/i.test(text);
                const links = Array.from(node.querySelectorAll('a[href]'));
                const titleLink = links.find(link =>
                  titleKey && normalize(link.innerText).includes(titleKey)
                );
                const actionLink = links.find(link =>
                  /^(?:submission overview|details|view|view details|view submission|open|open submission)$/i.test((link.innerText || '').trim())
                );
                const submissionLink = links.find(link =>
                  /\\/(?:submissions?|manuscripts?|articles?)\\/[a-z0-9_-]{6,}/i.test(link.href || '')
                  && (link.innerText || '').trim().length >= 15
                );
                const heading = node.querySelector('h1,h2,h3,h4,[role="heading"]');
                const candidateTitle = (
                  heading?.innerText || titleLink?.innerText ||
                  submissionLink?.innerText || ''
                ).replace(/\\s+/g, ' ').trim();
                const accountOnly = allowAccountOnly &&
                  Boolean(actionLink || submissionLink) &&
                  (hasFields || candidateTitle.length >= 20);
                if (!idMatch && !titleMatch && !accountOnly) continue;
                matches.push({
                  text,
                  title: candidateTitle,
                  href: (titleLink || actionLink || submissionLink || links[0] || {}).href || '',
                  hasFields,
                  idMatch,
                  titleMatch,
                  accountOnly
                });
              }
              matches.sort((a, b) =>
                Number(b.hasFields) - Number(a.hasFields) ||
                a.text.length - b.text.length
              );
              const unique = [];
              const seen = new Set();
              for (const item of matches) {
                const key = item.href || normalize(item.text);
                if (seen.has(key)) continue;
                seen.add(key);
                unique.push(item);
              }
              return unique.slice(0, 8);
            }""",
            {
                "titleKey": title_key,
                "identifiers": identifiers,
                "allowAccountOnly": allow_account_only,
            },
        )
    except Exception:
        raise AccessPortalError("submission_list_unreadable", "稿件列表结构无法读取。")
    return candidates or []


async def _open_detail(page, candidate: dict[str, str], record: SubmissionRecord) -> bool:
    current_url = page.url
    href = candidate.get("href", "")
    if href:
        parsed = urlparse(href)
        hostname = (parsed.hostname or "").casefold()
        if parsed.scheme == "https" and (
            hostname == "ieee.org"
            or hostname.endswith(".ieee.org")
            or hostname == "atyponrex.com"
            or hostname.endswith(".atyponrex.com")
            or hostname == "ieee.submission.researchexchange.com"
        ):
            try:
                link = page.locator(f'a[href="{href}"]')
                if not await link.count() or not await link.first.is_visible():
                    return False
                await link.first.click(timeout=10000)
                for _ in range(60):
                    await page.wait_for_timeout(500)
                    text = await _body_text(page)
                    if re.search(
                        r"^\s*(?:submission overview|submission details|manuscript details)\s*$",
                        text, re.I | re.M,
                    ):
                        return page.url != current_url
                    if await _challenge_message(page):
                        return False
                return False
            except Exception:
                return False
    try:
        target_title = record.title or candidate.get("title") or ""
        if not target_title:
            return False
        title_link = page.get_by_role("link", name=re.compile(re.escape(target_title), re.I))
        if await title_link.count() and await title_link.first.is_visible():
            await title_link.first.click(timeout=10000)
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            await page.wait_for_timeout(800)
            return page.url != current_url
    except Exception:
        pass
    return False


def _save_result_json(path: Path, result: QueryResult, checked_at: datetime) -> None:
    payload = {
        **result.as_public_dict(),
        "source": "IEEE Author Portal",
        "checked_at": checked_at.isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def _diagnostic_result(
    page,
    record: SubmissionRecord,
    evidence_root: Path,
    code: str,
    detail: str,
) -> QueryResult:
    """Capture the actual failure page after redacting account credentials."""
    checked_at = _now_beijing()
    record_dir = evidence_root / _safe_id(record.manuscript_id)
    record_dir.mkdir(parents=True, exist_ok=True)
    shot_path = record_dir / (
        f"{_safe_id(record.manuscript_id)}_{checked_at:%Y%m%d_%H%M%S}_error.png"
    )
    try:
        await page.evaluate(
            """({email, password}) => {
              const secrets = [email, password].filter(value => value);
              for (const input of document.querySelectorAll('input,textarea')) {
                if (input.type === 'password' ||
                    secrets.some(secret => (input.value || '').includes(secret))) {
                  input.value = '';
                  input.setAttribute('value', '');
                }
              }
              const walker = document.createTreeWalker(
                document.body, NodeFilter.SHOW_TEXT
              );
              const nodes = [];
              while (walker.nextNode()) nodes.push(walker.currentNode);
              for (const node of nodes) {
                let value = node.nodeValue || '';
                for (const secret of secrets) {
                  value = value.split(secret).join('[redacted]');
                }
                if (value !== node.nodeValue) node.nodeValue = value;
              }
              return null;
            }""",
            {"email": record.email, "password": record.password},
        )
        await _redact_account_email(page, record.email)
        if await page.screenshot(path=str(shot_path), full_page=False):
            return _result(
                record, code, detail,
                screenshot_path=str(shot_path.resolve()),
            )
    except Exception:
        pass
    return _result(record, code, detail)


async def _redact_account_email(page, email: str) -> None:
    if not email:
        return
    await page.evaluate(
        """email => {
          const needle = email.toLocaleLowerCase();
          const replaceInsensitive = value => {
            if (!value || !needle) return value;
            const lower = value.toLocaleLowerCase();
            let out = '', start = 0, index;
            while ((index = lower.indexOf(needle, start)) >= 0) {
              out += value.slice(start, index) + '[redacted]';
              start = index + needle.length;
            }
            return start ? out + value.slice(start) : value;
          };
          for (const input of document.querySelectorAll('input,textarea')) {
            const replaced = replaceInsensitive(input.value || '');
            if (replaced !== (input.value || '')) {
              input.value = replaced;
              input.setAttribute('value', replaced);
            }
          }
          const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          const nodes = [];
          while (walker.nextNode()) nodes.push(walker.currentNode);
          for (const node of nodes) {
            if (node.parentElement?.closest('script,style,noscript,template')) continue;
            const old = node.nodeValue || '';
            const replacement = replaceInsensitive(old);
            if (replacement !== old) node.nodeValue = replacement;
          }
        }""",
        email,
    )


async def _read_unique_access_draft(
    page,
    record: SubmissionRecord,
    allow_account_only: bool,
) -> dict[str, str] | None:
    """Read a uniquely identified draft card without opening its action."""
    try:
        return await page.evaluate(
            r"""({titleKey, identifiers, allowAccountOnly}) => {
              if (!document.querySelector('button[id="My Manuscripts-tab"]')) return null;
              const normalize = value => (value || '').normalize('NFKC')
                .toLocaleLowerCase().replace(/[\s\p{P}\p{S}_]+/gu, '');
              const counts = [...document.querySelectorAll('.publication-status__item__count')]
                .map(node => /^\d+$/.test(node.innerText.trim())
                  ? Number(node.innerText.trim()) : NaN);
              if (counts.length !== 4 || !counts.every(Number.isFinite)
                  || counts[0] !== 1 || counts.reduce((a, b) => a + b, 0) !== 1) return null;
              const drafts = new Map();
              for (const task of document.querySelectorAll('.task')) {
                const rect = task.getBoundingClientRect();
                if (!rect.width || !rect.height) continue;
                const text = (task.innerText || '').trim();
                const lines = text.split('\n').map(value => value.trim()).filter(Boolean);
                const idIndex = lines.findIndex(value =>
                  /^draft-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value));
                const journalIndex = lines.findIndex((value, index) =>
                  index > idIndex && /^IEEE Access$/i.test(value));
                const action = [...task.querySelectorAll('a,button,[role="button"]')]
                  .find(node => /^Complete\s+Submission\b/i.test(
                    (node.innerText || '').replace(/\s+/g, ' ').trim()));
                const workflow = (task.querySelector('.task__section__workflow')?.innerText
                  || '').replace(/\s+/g, ' ').trim();
                if (idIndex < 0 || journalIndex <= idIndex || !action
                    || !/^Awaiting(?: Corrected)? Submission$/i.test(workflow)) continue;
                const title = lines.slice(idIndex + 1, journalIndex).join(' ').trim();
                if (title.length < 15) continue;
                const draftId = lines[idIndex];
                const identityMatches = (
                  titleKey && normalize(title) === titleKey
                ) || identifiers.some(value => normalize(value) === normalize(draftId));
                if (!identityMatches && !allowAccountOnly) continue;
                drafts.set(draftId.toLocaleLowerCase(), {
                  draft_id: draftId, title, workflow, journal: 'IEEE Access'
                });
              }
              return drafts.size === 1 ? [...drafts.values()][0] : null;
            }""",
            {
                "titleKey": _normalize_match(record.title),
                "identifiers": [
                    value for value in (record.system_number, record.manuscript_id) if value
                ],
                "allowAccountOnly": allow_account_only,
            },
        )
    except Exception:
        return None


def _known_access_title(
    record: SubmissionRecord,
    evidence_root: Path,
) -> str:
    """Reuse verified manuscript identity while reading every status afresh."""
    if record.title or record.system_number:
        return ""
    record_dir = Path(evidence_root) / _safe_id(record.manuscript_id)
    titles: dict[str, str] = {}
    for result_path in record_dir.glob("*_result.json"):
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
            journal = re.sub(
                r"[\W_]+", "", str(payload.get("journal") or "").casefold()
            )
            if (
                journal not in {"access", "ieeeaccess"}
                or str(payload.get("manuscript_id") or "").casefold()
                != record.manuscript_id.casefold()
                or payload.get("result_code") not in {"success", "dashboard_only"}
            ):
                continue
            basis = str(payload.get("match_basis") or "").casefold()
            if not any(marker in basis for marker in ("unique_title", "verified_title")):
                continue
            title = str(payload.get("title") or "").strip()
            title_key = _normalize_match(title)
            screenshot = str(payload.get("screenshot_path") or "")
            if not title_key or not screenshot:
                continue
            screenshot_path = Path(screenshot)
            if not screenshot_path.is_absolute():
                screenshot_path = Path(evidence_root).parent / screenshot_path
            if not screenshot_path.is_file():
                continue
            titles[title_key] = title
        except (OSError, ValueError, TypeError):
            continue
    return next(iter(titles.values())) if len(titles) == 1 else ""


async def _query_account_group(
    page,
    records: list[SubmissionRecord],
    evidence_root: Path,
) -> list[QueryResult]:
    results: list[QueryResult] = []
    if not records:
        return results

    try:
        await _login(page, records[0])
        list_url = await _open_submissions(page)
    except AccessPortalError as exc:
        return [
            await _diagnostic_result(
                page, record, evidence_root, exc.code, exc.safe_message
            )
            for record in records
        ]

    for record in records:
        checked_at = _now_beijing()
        stamp = checked_at.strftime("%Y%m%d_%H%M%S")
        record_dir = evidence_root / _safe_id(record.manuscript_id)
        record_dir.mkdir(parents=True, exist_ok=True)

        try:
            if page.url != list_url:
                await page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(700)
            challenge = await _challenge_message(page)
            if challenge:
                raise AccessPortalError("authentication_challenge", challenge)

            allow_account_only = (
                len(records) == 1 and not record.title and not record.system_number
            )
            candidates = await _find_submission_candidates(
                page, record, allow_account_only=allow_account_only
            )
            verified_title = ""
            if not candidates and not record.title and not record.system_number:
                verified_title = _known_access_title(record, evidence_root)
                if verified_title:
                    candidates = await _find_submission_candidates(
                        page, replace(record, title=verified_title),
                        allow_account_only=False,
                    )
            if not candidates:
                draft = await _read_unique_access_draft(
                    page, record, allow_account_only
                )
                if draft:
                    await _redact_account_email(page, record.email)
                    await page.evaluate(
                        """draftId => {
                          const task = [...document.querySelectorAll('.task')]
                            .find(node => (node.innerText || '').includes(draftId));
                          task?.scrollIntoView({block:'center', inline:'nearest'});
                          return null;
                        }""",
                        draft["draft_id"],
                    )
                    draft_shot = record_dir / (
                        f"{_safe_id(record.manuscript_id)}_Access_{stamp}_dashboard.png"
                    )
                    saved = await page.screenshot(
                        path=str(draft_shot), full_page=False
                    )
                    if not saved or not draft_shot.is_file() or not draft_shot.stat().st_size:
                        raise RuntimeError("Draft dashboard screenshot was not saved.")
                    results.append(QueryResult(
                        manuscript_id=record.manuscript_id,
                        title=draft["title"],
                        journal=record.journal,
                        status=draft["workflow"],
                        portal_update_date="",
                        match_basis="unique_account_draft",
                        result_code="dashboard_only",
                        screenshot_path=str(draft_shot.resolve()),
                        detail=(
                            "看板原文显示当前待修正后提交；"
                            if draft["workflow"].casefold() == "awaiting corrected submission"
                            else "看板原文显示当前待提交；"
                        ) + "未打开详情，未操作 Complete Submission。",
                    ))
                    continue
                result = await _diagnostic_result(
                    page, record, evidence_root,
                    "manuscript_not_found",
                    "作者稿件列表中没有找到唯一匹配的稿件。",
                )
                results.append(result)
                continue

            exact_id_matches = [
                candidate for candidate in candidates if candidate.get("idMatch")
            ]
            match_basis = (
                "verified_title" if verified_title and candidates
                else "system_number" if exact_id_matches else "unique_title"
            )
            selected = exact_id_matches if exact_id_matches else [
                candidate for candidate in candidates if candidate.get("titleMatch")
            ]
            if not selected and allow_account_only:
                selected = [
                    candidate for candidate in candidates if candidate.get("accountOnly")
                ]
                match_basis = "unique_account_submission"
            if len(selected) != 1:
                result = await _diagnostic_result(
                    page, record, evidence_root,
                    "ambiguous_match",
                    "匹配到多条候选稿件，未自动选择。",
                )
                results.append(result)
                continue

            candidate = selected[0]
            dashboard_shot = None
            dashboard_status = candidate.get("dashboardStatus") or ""
            if dashboard_status:
                await _close_ieee_cookie_banner(page)
                await _redact_account_email(page, record.email)
                await page.evaluate(
                    """href => {
                      const link=[...document.querySelectorAll('a[href]')]
                        .find(a=>a.href===href);
                      (link?.closest('.task')||link)?.scrollIntoView({
                        block:'center',inline:'nearest'
                      });
                    }""",
                    candidate["href"],
                )
                dashboard_shot = (
                    record_dir
                    / f"{_safe_id(record.manuscript_id)}_Access_{stamp}_dashboard.png"
                )
                saved = await page.screenshot(path=str(dashboard_shot), full_page=False)
                if not saved or not dashboard_shot.is_file() or not dashboard_shot.stat().st_size:
                    dashboard_shot = None
            opened = await _open_detail(page, candidate, record)
            challenge = await _challenge_message(page)
            if not opened or challenge:
                if dashboard_status and dashboard_shot:
                    results.append(_result(
                        replace(record, title=verified_title) if verified_title else record,
                        "dashboard_only",
                        "看板已核实系统稿号、标题、期刊及状态；"
                        "外部详情入口未能打开，当前证据为看板视口截图。",
                        status=dashboard_status,
                        match_basis=f"{match_basis};dashboard_card",
                        screenshot_path=str(dashboard_shot.resolve()),
                        title=candidate.get("title") or record.title,
                    ))
                    if challenge:
                        results.extend(
                            _result(other, "account_stopped", "同一账号的详情登录遇到访问验证。")
                            for other in records[records.index(record) + 1:]
                        )
                        break
                    continue
                if challenge:
                    raise AccessPortalError("authentication_challenge", challenge)
            if await _session_expired(page):
                raise AccessPortalError("session_expired", "作者会话已失效，已停止该账号查询。")
            detail_text = await _body_text(page) if opened else ""
            candidate_title = candidate.get("title") or ""
            detail_title_match = bool(
                opened and (
                    (
                        _normalize_match(record.title)
                        and _normalize_match(record.title) in _normalize_match(detail_text)
                    )
                    or (
                        candidate_title
                        and _normalize_match(candidate_title) in _normalize_match(detail_text)
                    )
                    or (
                        (record.system_number or candidate.get("systemNumber"))
                        and re.search(
                            r"(?<![\w-])" + re.escape(
                                record.system_number or candidate["systemNumber"]
                            ) + r"(?![\w-])",
                            detail_text, re.I,
                        )
                    )
                )
            )
            if not opened or not detail_title_match:
                result = await _diagnostic_result(
                    page, record, evidence_root,
                    "detail_page_not_opened",
                    "已匹配到列表记录，但未能确认稿件详情页。",
                )
                results.append(result)
                continue

            status = _extract_status(detail_text)
            update_date = _extract_update_date(detail_text)
            shot_path = record_dir / f"{_safe_id(record.manuscript_id)}_{stamp}_detail.png"
            try:
                await _close_ieee_cookie_banner(page)
                await _redact_account_email(page, record.email)
                await page.evaluate("() => { window.scrollTo(0, 0); return null; }")
                saved = await page.screenshot(path=str(shot_path), full_page=False)
                if not saved or not shot_path.is_file() or not shot_path.stat().st_size:
                    raise RuntimeError("Screenshot was not saved.")
                if not status:
                    result = _result(
                        replace(record, title=verified_title) if verified_title else record,
                        "status_not_found",
                        "已打开详情页，但页面中未识别到明确的稿件状态。",
                        update_date=update_date,
                        match_basis=match_basis,
                        screenshot_path=str(shot_path.resolve()),
                        title=candidate_title or record.title,
                    )
                else:
                    result = _result(
                        replace(record, title=verified_title) if verified_title else record,
                        "success",
                        "已从 IEEE Author Portal 详情页读取状态。",
                        status=status,
                        update_date=update_date,
                        match_basis=match_basis,
                        screenshot_path=str(shot_path.resolve()),
                        title=candidate_title or record.title,
                    )
            except Exception:
                result = _result(
                    record,
                    "screenshot_failed",
                    "详情页截图保存失败。",
                    status=status,
                    update_date=update_date,
                    match_basis=match_basis,
                )
            results.append(result)
        except AccessPortalError as exc:
            results.append(await _diagnostic_result(
                page, record, evidence_root, exc.code, exc.safe_message
            ))
            if exc.code in {"authentication_challenge", "session_expired"}:
                results.extend(
                    _result(other, "account_stopped", "同一账号遇到身份验证，后续稿件已停止查询。")
                    for other in records[records.index(record) + 1:]
                )
                break
        except Exception:
            results.append(await _diagnostic_result(
                page, record, evidence_root, "query_failed",
                "查询过程中发生未分类错误；未保存异常细节。",
            ))

    return results


async def query_access_records(
    records: list[SubmissionRecord],
    evidence_root: Path,
) -> list[QueryResult]:
    """Query Access manuscripts, reusing one in-memory session per account."""
    results: list[QueryResult] = []
    groups: dict[str, list[SubmissionRecord]] = defaultdict(list)
    for record in records:
        if not record.email or not record.password:
            results.append(_result(record, "missing_credentials", "缺少登录账号或密码。"))
        else:
            groups[record.email.casefold()].append(record)

    async with async_selenium() as selenium:
        browser = None
        try:
            browser = await selenium.edge.launch(headless=True)
        except Exception:
            results.extend([
                _result(record, "browser_unavailable", "Selenium Edge 无法启动。")
                for group in groups.values()
                for record in group
            ])

        if browser is not None:
            try:
                for group in groups.values():
                    group_ids = ", ".join(record.manuscript_id for record in group)
                    print(f"Access 查询账号组稿件 {group_ids}", flush=True)
                    passwords = {record.password for record in group}
                    if len(passwords) > 1:
                        results.extend(
                            _result(
                                record,
                                "credential_conflict",
                                "同一邮箱在工作簿中对应多个密码，已停止该账号查询。",
                            )
                            for record in group
                        )
                        continue
                    context = await browser.new_context()
                    try:
                        page = await context.new_page()
                        group_results = await _query_account_group(
                            page, group, Path(evidence_root)
                        )
                        results.extend(group_results)
                        for result in group_results:
                            print(
                                f"Access {result.manuscript_id} {result.result_code}",
                                flush=True,
                            )
                    finally:
                        await context.close()
            finally:
                await browser.close()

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
