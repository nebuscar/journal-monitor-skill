"""Springer Nature Profile reader for author-side manuscript status checks.

The public author help identifies "Your research" in Springer Nature Profile
as the author-facing status view. This adapter deliberately fails closed when
that view or a recognizable manuscript row is not present.
"""

import asyncio
import os
import re
from datetime import datetime
from pathlib import Path

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright


PROFILE_URL = "https://my-profile.springernature.com/"
STATUS_PATTERNS = (
    r"needs action",
    r"submission received",
    r"submitted",
    r"initial checks?",
    r"editor assigned",
    r"with editor",
    r"peer review",
    r"under (?:editorial )?consideration",
    r"under review",
    r"reviewers? invited",
    r"reviewers? assigned",
    r"reviews? (?:received|completed)",
    r"required reviews completed",
    r"decision (?:in process|pending|made)",
    r"revision requested",
    r"major revision",
    r"minor revision",
    r"accepted",
    r"rejected",
    r"declined",
    r"withdrawn",
    r"published",
)
STATUS_RE = re.compile(
    r"\b(" + "|".join(STATUS_PATTERNS) + r")\b",
    re.IGNORECASE,
)


def _credential(journal_cfg, field):
    env_key = journal_cfg.get(f"{field}_env")
    if env_key and os.environ.get(env_key):
        return os.environ[env_key]
    return journal_cfg.get(field, "")


async def _first(locator_list):
    for locator in locator_list:
        try:
            if await locator.count():
                return locator.first
        except Exception:
            continue
    return None


async def _dismiss_optional_cookies(page):
    button = await _first([
        page.get_by_role(
            "button", name=re.compile(r"reject optional cookies", re.I)
        ),
        page.get_by_text(
            re.compile(r"^reject optional cookies$", re.I)
        ),
    ])
    if button:
        try:
            await button.click(timeout=2500)
            await page.wait_for_timeout(300)
        except Exception:
            pass


async def _dismiss_transfer_banner(page):
    for locator in [
        page.get_by_role("button", name=re.compile(r"^dismiss$", re.I)),
        page.get_by_text(re.compile(r"^dismiss$", re.I)),
    ]:
        try:
            if await locator.count():
                await locator.first.click(timeout=2500)
                await page.wait_for_timeout(500)
                return
        except Exception:
            pass


async def _extract_rows(page):
    return await page.evaluate(
        """() => {
          const norm = value => (value || '').replace(/\\s+/g, ' ').trim();
          const selectors = [
            'tr', '[role="row"]', 'article', 'li',
            '[class*="submission" i]', '[class*="manuscript" i]'
          ];
          const seen = new Set();
          const result = [];
          for (const node of document.querySelectorAll(selectors.join(','))) {
            const text = norm(node.innerText || node.textContent);
            if (text.length < 18 || text.length > 1800 || seen.has(text)) continue;
            seen.add(text);
            const heading = node.querySelector('h1,h2,h3,h4,[role="heading"]');
            const link = node.querySelector('a[href]');
            result.push({
              text,
              title: norm(heading?.innerText) || norm(link?.innerText),
              href: link?.href || '',
              links: [...node.querySelectorAll('a[href]')].map(a => ({
                text: norm(a.innerText),
                href: a.href
              })).filter(a => a.text && a.href)
            });
          }
          return result;
        }"""
    )


async def fetch(journal_cfg, config):
    name = journal_cfg["name"]
    username = _credential(journal_cfg, "username")
    password = _credential(journal_cfg, "password")
    if not username or not password:
        return [], f"RuntimeError: 未设置 {name} 登录账号或密码（请在本机环境变量中设置）"

    url = journal_cfg.get("url") or PROFILE_URL
    if not url.startswith("https://my-profile.springernature.com/"):
        return [], "RuntimeError: Springer Nature Profile URL 未通过安全校验"

    headless = os.environ.get("SPRINGER_HEADLESS", "1").strip().lower() not in {
        "0", "false", "no"
    }
    screenshot_dir = Path(journal_cfg.get("evidence_dir") or (
        Path(__file__).parent / ".journal-monitor"
    ))
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=headless,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context()
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(1000)
            await _dismiss_optional_cookies(page)

            username_input = await _first([
                page.locator('input[type="email"]'),
                page.locator('input[autocomplete="username"]'),
                page.locator('input[name*="email" i]'),
                page.locator('input[name*="user" i]'),
            ])
            password_input = await _first([
                page.locator('input[type="password"]'),
                page.locator('input[autocomplete="current-password"]'),
            ])
            if username_input:
                await username_input.fill(username)
                if not password_input:
                    continue_button = await _first([
                        page.locator('button[type="submit"]'),
                        page.locator('input[type="submit"]'),
                        page.get_by_role(
                            "button",
                            name=re.compile(r"continue|next|sign in|log in", re.I),
                        ),
                    ])
                    if continue_button:
                        await continue_button.click()
                        await page.wait_for_timeout(1200)
                    password_input = await _first([
                        page.locator('input[type="password"]'),
                        page.locator('input[autocomplete="current-password"]'),
                    ])
            if password_input:
                await password_input.fill(password)
                submit = await _first([
                    page.locator('button[type="submit"]'),
                    page.locator('input[type="submit"]'),
                    page.get_by_role("button", name=re.compile(r"sign in|log in|continue", re.I)),
                ])
                if not submit:
                    raise RuntimeError("未找到登录提交按钮")
                await submit.click()
                await page.wait_for_timeout(2500)

            body_text = (await page.locator("body").inner_text()).strip()
            challenge = await page.locator(
                'input[autocomplete="one-time-code"], input[name*="otp" i], '
                'iframe[src*="captcha" i], [id*="captcha" i]'
            ).count()
            challenge_pattern = (
                r"verification code|one.time code|multi.factor|captcha|"
                r"verify your identity"
            )
            needs_human = bool(challenge or re.search(
                challenge_pattern, body_text, re.IGNORECASE
            ))
            if needs_human:
                if headless:
                    raise RuntimeError(
                        "登录需要验证码/人工身份验证；当前为无头模式，已停止。"
                        "请设置 SPRINGER_HEADLESS=0 后由本人完成验证"
                    )
                try:
                    max_wait = max(
                        30, min(600, int(os.environ.get(
                            "SPRINGER_MANUAL_AUTH_TIMEOUT", "240"
                        )))
                    )
                except ValueError:
                    max_wait = 240
                print(
                    f"Springer Nature 登录需要人工验证。请在已打开的浏览器窗口"
                    f"完成验证；脚本最多等待 {max_wait} 秒。",
                    flush=True,
                )
                deadline = asyncio.get_running_loop().time() + max_wait
                while asyncio.get_running_loop().time() < deadline:
                    await page.wait_for_timeout(1500)
                    body_text = (await page.locator("body").inner_text()).strip()
                    challenge = await page.locator(
                        'input[autocomplete="one-time-code"], input[name*="otp" i], '
                        'iframe[src*="captcha" i], [id*="captcha" i]'
                    ).count()
                    if not challenge and not re.search(
                        challenge_pattern, body_text, re.IGNORECASE
                    ):
                        break
                else:
                    raise RuntimeError(
                        f"人工身份验证在 {max_wait} 秒内未完成；已停止查询"
                    )
            if await page.locator('input[type="password"]').count():
                raise RuntimeError("登录未完成；请确认账号、密码或账户状态")

            research = await _first([
                page.get_by_role("link", name=re.compile(r"your research", re.I)),
                page.get_by_role("button", name=re.compile(r"your research", re.I)),
                page.get_by_text(re.compile(r"^your research$", re.I)),
            ])
            if research:
                await research.click()
            await _dismiss_transfer_banner(page)
            await page.wait_for_timeout(1800)
            research_section = await _first([
                page.get_by_text(re.compile(r"^your research$", re.I)),
                page.get_by_text(re.compile(r"^my submissions$", re.I)),
            ])
            if research_section:
                try:
                    await research_section.scroll_into_view_if_needed()
                except Exception:
                    pass

            submitted = await _first([
                page.get_by_role("tab", name=re.compile(r"submitted", re.I)),
                page.get_by_role("link", name=re.compile(r"submitted", re.I)),
                page.get_by_role("button", name=re.compile(r"submitted", re.I)),
            ])
            if submitted:
                await submitted.click()
                await page.wait_for_timeout(1800)
            await _dismiss_transfer_banner(page)
            await _dismiss_optional_cookies(page)

            body_text = (await page.locator("body").inner_text()).strip()
            if not re.search(r"submitted|scientific reports|bmc psychology|"
                             r"bmc psychiatry|bmc public health", body_text, re.IGNORECASE):
                raise RuntimeError(
                    "已登录 Springer Nature Profile，但投稿区域尚未加载"
                )

            rows = await _extract_rows(page)
            tokens = [
                token.casefold()
                for token in journal_cfg.get("manuscript_match_tokens", [])
                if token
            ]
            journal_filter = (journal_cfg.get("journal_filter") or "").casefold()
            selected = []
            selected_ids = set()
            for row in rows:
                text = row["text"]
                folded = text.casefold()
                if tokens and not any(token in folded for token in tokens):
                    continue
                if not tokens and journal_filter and journal_filter not in folded:
                    continue
                matches = list(STATUS_RE.finditer(text))
                if not matches:
                    continue
                match = matches[-1]
                update_match = re.search(
                    r"\bUpdated\s+(?:\d+\s+(?:day|week|month|year)s?\s+ago|today|yesterday)\b",
                    text,
                    re.IGNORECASE,
                )
                manuscript_id = next(
                    (token for token in journal_cfg.get("manuscript_match_tokens", [])
                     if token.casefold() in folded),
                    row.get("href") or row.get("title") or name,
                )
                if manuscript_id in selected_ids:
                    continue
                selected_ids.add(manuscript_id)
                selected.append({
                    "journal": name,
                    "id": manuscript_id,
                    "title": row.get("title", ""),
                    "_detail_links": row.get("links", []),
                    "status": match.group(0),
                    "status_date": update_match.group(0) if update_match else "",
                    "submitted": "",
                    "disposition": "",
                    "category": "Springer Nature Profile / Submitted",
                    "letter": "",
                })

            if not selected:
                raise RuntimeError(
                    "Submitted 页面已打开，但没有找到符合稿件筛选条件且带可识别状态的记录；"
                    "为避免把空结果误报为查询成功，已按异常处理"
                )
            for article in selected:
                title = article.get("title", "").strip()
                article.pop("_detail_links", None)
                title_link = page.get_by_text(title, exact=True) if title else None
                title_count = await title_link.count() if title_link else 0
                if title and title_count != 1:
                    title_link = page.get_by_text(
                        re.compile(re.escape(title[:48]), re.I)
                    )
                    title_count = await title_link.count()
                if title_count == 0:
                    raise RuntimeError(
                        "已找到目标稿件列表项，但页面标题无法定位；未保存列表页作为详情证据"
                    )
                # Springer Nature renders the manuscript card as a clickable
                # element; nested text locators can legitimately match more
                # than once, so use the first exact-title text node.
                title_link = title_link.first
                before_url = page.url
                before_text = (await page.locator("body").inner_text()).strip()
                detail_page = None
                try:
                    async with page.expect_popup(timeout=2500) as popup_info:
                        await title_link.click(timeout=10000)
                    detail_page = await popup_info.value
                except PlaywrightTimeoutError:
                    # The portal may open details in the current tab or inline.
                    pass
                if detail_page:
                    try:
                        await detail_page.wait_for_load_state(
                            "domcontentloaded", timeout=15000
                        )
                    except PlaywrightTimeoutError:
                        pass
                    page = detail_page
                await page.wait_for_timeout(900)
                await _dismiss_optional_cookies(page)
                detail_text = (await page.locator("body").inner_text()).strip()
                title_key = re.sub(r"\s+", " ", title).strip().casefold()
                title_key = re.sub(r"(?:\.{2,}|…)+$", "", title_key).strip()
                body_key = re.sub(r"\s+", " ", detail_text).casefold()
                title_confirmed = bool(
                    title_key
                    and (
                        title_key in body_key
                        or (
                            len(title_key) >= 40
                            and title_key[:40] in body_key
                        )
                    )
                )
                if not title_confirmed:
                    raise RuntimeError(
                        "打开目标链接后未能在页面确认稿件标题；未保存为详情页证据"
                    )
                if page.url == before_url and detail_text == before_text:
                    raise RuntimeError(
                        "点击稿件标题后页面内容未变化；未保存列表页作为详情证据"
                    )
                detail_status = list(STATUS_RE.finditer(detail_text))
                if detail_status:
                    article["status"] = detail_status[-1].group(0)
                update_match = re.search(
                    r"Last\s+update\s*:\s*([^\n]+)",
                    detail_text,
                    re.IGNORECASE,
                )
                if update_match:
                    article["status_date"] = update_match.group(1).strip()
                manuscript_tag = re.sub(
                    r"[^A-Za-z0-9._-]+", "_",
                    str(journal_cfg.get("evidence_tag") or article.get("id") or name),
                ).strip("._")[:80] or "SR"
                evidence_path = screenshot_dir / (
                    f"{manuscript_tag}_{datetime.now().astimezone():%Y%m%d_%H%M%S}_detail.png"
                )
                await page.screenshot(path=str(evidence_path), full_page=False)
                article["evidence_path"] = str(evidence_path)
            return selected, None
        except Exception as exc:
            error_tag = re.sub(
                r"[^A-Za-z0-9._-]+", "_",
                str(journal_cfg.get("evidence_tag") or name),
            ).strip("._")[:80] or "SR"
            screenshot = screenshot_dir / (
                f"{error_tag}_{datetime.now().astimezone():%Y%m%d_%H%M%S}_error.png"
            )
            try:
                await page.evaluate(
                    """credentials => {
                        for (const input of document.querySelectorAll('input')) {
                            if (['email', 'password'].includes(input.type)
                                || credentials.includes(input.value)) input.value = '';
                        }
                        const walker = document.createTreeWalker(
                            document.body, NodeFilter.SHOW_TEXT
                        );
                        while (walker.nextNode()) {
                            const node = walker.currentNode;
                            if (['SCRIPT','STYLE'].includes(node.parentElement?.tagName)) continue;
                            for (const credential of credentials.filter(Boolean)) {
                                node.textContent = node.textContent.split(credential).join('[hidden]');
                            }
                        }
                    }""", [username, password],
                )
                await page.screenshot(path=str(screenshot), full_page=False)
            except Exception:
                screenshot = None
            detail = f"{type(exc).__name__}: {str(exc)[:220]}"
            if screenshot:
                detail += f"（本机截图：{screenshot}）"
            return [], detail
        finally:
            await context.close()
            await browser.close()
