"""Small async-compatible Selenium surface used by the Access and Frontiers adapters.

The portal adapters share their existing page-reading logic, while all browser
actions in those adapters are executed by Selenium WebDriver for Microsoft Edge.
Each account gets a fresh in-memory browser session that is closed after use.
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from pathlib import Path
from typing import Any, Pattern

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


class SeleniumRuntime:
    def __init__(self) -> None:
        self.edge = SeleniumLauncher()
        self._browsers: list[SeleniumBrowser] = []

    async def __aenter__(self) -> "SeleniumRuntime":
        return self

    async def __aexit__(self, *_: object) -> None:
        for browser in self._browsers:
            await browser.close()


class SeleniumLauncher:
    async def launch(self, *, headless: bool = True) -> "SeleniumBrowser":
        return SeleniumBrowser(headless=headless)


class SeleniumBrowser:
    def __init__(self, *, headless: bool) -> None:
        self.headless = headless
        self._drivers: list[webdriver.Edge] = []
        self._first_driver = self._create_driver(headless=headless)
        self._drivers.append(self._first_driver)

    @staticmethod
    def _create_driver(*, headless: bool = True) -> webdriver.Edge:
        options = webdriver.EdgeOptions()
        # Avoid waiting for every third-party asset and analytics request.
        # The adapters apply their own bounded waits for page content.
        options.page_load_strategy = "eager"
        options.add_argument("--inprivate")
        options.add_argument("--window-size=1440,1100")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--no-sandbox")
        if headless:
            options.add_argument("--headless")
        return webdriver.Edge(options=options)

    async def new_context(self) -> "SeleniumContext":
        if self._first_driver is not None:
            driver = self._first_driver
            self._first_driver = None
        else:
            driver = self._create_driver(headless=self.headless)
            self._drivers.append(driver)
        return SeleniumContext(driver, self._drivers)

    async def close(self) -> None:
        for driver in list(self._drivers):
            try:
                driver.quit()
            except WebDriverException:
                pass
        self._drivers.clear()
        self._first_driver = None


class SeleniumContext:
    def __init__(
        self,
        driver: webdriver.Edge,
        drivers: list[webdriver.Edge],
    ) -> None:
        self.driver = driver
        self._drivers = drivers

    async def new_page(self) -> "SeleniumPage":
        self.driver.set_page_load_timeout(45)
        return SeleniumPage(self.driver)

    async def close(self) -> None:
        try:
            self.driver.quit()
        except WebDriverException:
            pass
        try:
            self._drivers.remove(self.driver)
        except ValueError:
            pass


def async_selenium() -> SeleniumRuntime:
    """Return an async context manager matching the adapters' browser lifecycle."""
    return SeleniumRuntime()


class SeleniumPage:
    def __init__(self, driver: webdriver.Edge) -> None:
        self.driver = driver

    @property
    def url(self) -> str:
        return self.driver.current_url

    async def title(self) -> str:
        return self.driver.title

    def locator(self, selector: str) -> "SeleniumLocator":
        return SeleniumLocator(self.driver, selector=selector)

    def get_by_role(
        self,
        role: str,
        *,
        name: str | Pattern[str] | None = None,
    ) -> "SeleniumLocator":
        return SeleniumLocator(self.driver, role=role, name=name)

    async def goto(
        self,
        url: str,
        *,
        wait_until: str | None = None,
        timeout: int | None = None,
    ) -> None:
        if timeout:
            self.driver.set_page_load_timeout(max(timeout / 1000, 1))
        self.driver.get(url)
        await self.wait_for_load_state(wait_until or "domcontentloaded", timeout=timeout)

    async def wait_for_load_state(
        self,
        state: str = "domcontentloaded",
        *,
        timeout: int | None = None,
    ) -> None:
        seconds = max((timeout or 15000) / 1000, 0.1)
        WebDriverWait(self.driver, seconds).until(
            lambda driver: driver.execute_script("return document.readyState")
            in ({"interactive", "complete"} if state == "domcontentloaded" else {"complete"})
        )

    async def wait_for_timeout(self, milliseconds: int) -> None:
        await asyncio.sleep(max(milliseconds, 0) / 1000)

    async def evaluate(self, expression: str, argument: Any = None) -> Any:
        script = f"const __journalMonitorFn = ({expression}); return __journalMonitorFn(arguments[0]);"
        return self.driver.execute_script(script, argument)

    async def screenshot(
        self,
        *,
        path: str,
        full_page: bool = False,
    ) -> bool:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        if not full_page:
            return bool(self.driver.save_screenshot(str(output)))

        try:
            metrics = self.driver.execute_cdp_cmd("Page.getLayoutMetrics", {})
            size = metrics.get("cssContentSize") or metrics["contentSize"]
            capture = self.driver.execute_cdp_cmd(
                "Page.captureScreenshot",
                {
                    "format": "png",
                    "captureBeyondViewport": True,
                    "clip": {
                        "x": 0,
                        "y": 0,
                        "width": max(float(size["width"]), 1),
                        "height": max(float(size["height"]), 1),
                        "scale": 1,
                    },
                },
            )
            output.write_bytes(base64.b64decode(capture["data"]))
            return True
        except (KeyError, TypeError, WebDriverException):
            return bool(self.driver.save_screenshot(str(output)))


class SeleniumLocator:
    def __init__(
        self,
        driver: webdriver.Edge,
        *,
        selector: str | None = None,
        role: str | None = None,
        name: str | Pattern[str] | None = None,
        root: "SeleniumLocator | None" = None,
        index: int | None = None,
    ) -> None:
        self.driver = driver
        self.selector = selector
        self.role = role
        self.name = name
        self.root = root
        self.index = index

    @property
    def first(self) -> "SeleniumLocator":
        return self.nth(0)

    def nth(self, index: int) -> "SeleniumLocator":
        return SeleniumLocator(
            self.driver,
            selector=self.selector,
            role=self.role,
            name=self.name,
            root=self.root,
            index=index,
        )

    def _search_roots(self) -> list[Any]:
        return self.root._elements() if self.root is not None else [self.driver]

    @staticmethod
    def _has_text_selector(selector: str) -> tuple[str, str] | None:
        match = re.fullmatch(
            r"\s*([A-Za-z][\w-]*)?:has-text\((['\"])(.*?)\2\)\s*",
            selector,
        )
        if not match:
            return None
        return match.group(1) or "*", match.group(3)

    def _css_elements(self, root: Any) -> list[Any]:
        selector = self.selector or ""
        has_text = self._has_text_selector(selector)
        if has_text:
            tag, wanted = has_text
            candidates = root.find_elements(By.CSS_SELECTOR, tag)
            return [
                element for element in candidates
                if wanted.casefold() in self._accessible_name(element).casefold()
            ]
        return root.find_elements(By.CSS_SELECTOR, selector)

    @staticmethod
    def _accessible_name(element: Any) -> str:
        try:
            return (
                element.get_attribute("aria-label")
                or element.get_attribute("innerText")
                or element.text
                or element.get_attribute("value")
                or ""
            ).strip()
        except WebDriverException:
            return ""

    def _role_elements(self, root: Any) -> list[Any]:
        role_selectors = {
            "link": "a, [role='link']",
            "button": "button, input[type='submit'], input[type='button'], [role='button']",
        }
        selector = role_selectors.get(self.role or "", f"[role='{self.role}']")
        candidates = root.find_elements(By.CSS_SELECTOR, selector)
        if self.name is None:
            return candidates
        matched = []
        for element in candidates:
            label = self._accessible_name(element)
            if isinstance(self.name, re.Pattern):
                if self.name.search(label):
                    matched.append(element)
            elif self.name.casefold() in label.casefold():
                matched.append(element)
        return matched

    def _elements(self) -> list[Any]:
        matches: list[Any] = []
        for root in self._search_roots():
            if self.role is not None:
                matches.extend(self._role_elements(root))
            else:
                matches.extend(self._css_elements(root))
        if self.index is not None:
            return matches[self.index:self.index + 1]
        return matches

    async def count(self) -> int:
        return len(self._elements())

    async def is_visible(self) -> bool:
        try:
            elements = self._elements()
            return bool(elements and elements[0].is_displayed())
        except WebDriverException:
            return False

    async def inner_text(self, *, timeout: int | None = None) -> str:
        del timeout
        elements = self._elements()
        if not elements:
            raise WebDriverException("No matching element was found.")
        return elements[0].text

    async def fill(self, value: str) -> None:
        elements = self._elements()
        if not elements:
            raise WebDriverException("No matching element was found.")
        element = elements[0]
        element.clear()
        element.send_keys(value)

    async def click(self, *, timeout: int | None = None) -> None:
        del timeout
        elements = self._elements()
        if not elements:
            raise WebDriverException("No matching element was found.")
        driver = self.driver
        previous_handles = set(driver.window_handles)
        elements[0].click()
        end = time.monotonic() + 2
        while time.monotonic() < end:
            handles = set(driver.window_handles)
            new_handles = handles - previous_handles
            if new_handles:
                driver.switch_to.window(sorted(new_handles)[-1])
                break
            time.sleep(0.1)

    def get_by_role(
        self,
        role: str,
        *,
        name: str | Pattern[str] | None = None,
    ) -> "SeleniumLocator":
        return SeleniumLocator(
            self.driver,
            role=role,
            name=name,
            root=self,
        )

    async def screenshot(self, *, path: str) -> bool:
        elements = self._elements()
        if not elements:
            return False
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        return bool(elements[0].screenshot(str(output)))
