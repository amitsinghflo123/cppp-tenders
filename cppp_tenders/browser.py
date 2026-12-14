"""Visible browser collection, with manual intervention on blocked/challenge pages."""

from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit, parse_qs

from bs4 import BeautifulSoup

from .client import BlockedError, CpppError, check_blocked, page_url
from .parser import ParseError, parse_page

log = logging.getLogger(__name__)


def validate_listing(html: str, actual_url: str, expected_url: str, page: int) -> None:
    """Reject challenges and manual navigation away from the requested listing."""
    check_blocked(html)
    soup = BeautifulSoup(html, "html.parser")
    if soup.select('input[name*="captcha" i], iframe[src*="recaptcha" i], '
                   'iframe[src*="hcaptcha" i], .g-recaptcha, .h-captcha'):
        raise BlockedError("A CAPTCHA is displayed. Complete it yourself in the browser.")
    actual, expected = urlsplit(actual_url), urlsplit(expected_url)
    if (actual.scheme, actual.netloc, actual.path.rstrip('/'), parse_qs(actual.query)) != (
            expected.scheme, expected.netloc, expected.path.rstrip('/'), parse_qs(expected.query)):
        raise ParseError(f"Browser is on a different address. Open {expected_url}")
    result = parse_page(html, actual_url, "")
    if result.start != (page - 1) * 10 and not (page == 1 and result.start == 1):
        raise ParseError(f"Expected page {page}, but the listing starts at row {result.start}.")


class BrowserClient:
    def __init__(self, settings, channel="msedge", interactive=True):
        self.s = settings
        self.channel = channel
        self.interactive = interactive
        self._pw = self._context = None
        self._next_at = 0.0

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright, Error, TimeoutError
        except ImportError as exc:
            raise CpppError("Install browser support: python -m pip install -r requirements-browser.txt") from exc
        self._error, self._timeout = Error, TimeoutError
        try:
            self._pw = sync_playwright().start()
            self._context = self._pw.chromium.launch_persistent_context(
                str(self.s.data_dir / "browser-profile" / self.channel),
                channel=self.channel, headless=False, no_viewport=True,
                accept_downloads=False,
            )
            self.page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self.page.set_default_timeout(self.s.timeout * 1000)
        except Error as exc:
            self.__exit__(None, None, None)
            raise CpppError(f"Could not open {self.channel}. Close any previous scraper browser "
                            f"using this profile and retry. {exc}") from exc
        return self

    def __exit__(self, *_):
        try:
            if self._context:
                self._context.close()
        except Exception:
            log.debug("Browser already closed", exc_info=True)
        finally:
            if self._pw:
                self._pw.stop()

    def _pause(self, reason, url):
        if not self.interactive:
            raise reason
        print(f"\nCollection paused: {reason}\nRequested listing: {url}\n"
              "Use the browser to load this listing. Complete any CAPTCHA yourself.\n"
              "If the site remains blocked, enter q to stop; saved pages are retained.", flush=True)
        try:
            answer = input("Press Enter when the listing is visible, or q to stop: ").strip().lower()
        except EOFError:
            raise reason
        if answer == "q":
            raise reason

    def get_page(self, page: int) -> tuple[str, str]:
        return self.get_listing(page, self.s.order_by, self.s.order_type)

    def get_listing(self, page: int, order_by: str, order_type: str) -> tuple[str, str]:
        url = page_url(page, order_by, order_type)
        try:
            time.sleep(max(0, self._next_at - time.monotonic()))
            self._next_at = time.monotonic() + max(1.0, self.s.request_delay)
            try:
                response = self.page.goto(url, wait_until="domcontentloaded")
            except self._timeout:
                self._pause(CpppError(f"Timed out loading page {page}."), url)
            else:
                if response and response.status >= 400:
                    self._pause(CpppError(f"HTTP {response.status} on page {page}."), url)
            while True:
                html = self.page.content()
                try:
                    validate_listing(html, self.page.url, url, page)
                except (BlockedError, ParseError) as exc:
                    self._pause(exc, url)
                    continue
                return self.page.url, html
        except self._error as exc:
            raise CpppError(f"Browser closed or failed on page {page}: {exc}") from exc
