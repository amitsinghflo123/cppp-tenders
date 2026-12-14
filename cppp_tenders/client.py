"""HTTP access to the public CPPP tender listing on gem.gov.in.

  GET https://gem.gov.in/cppp/{page}?order_by=tid&type=desc  -> HTML, 10 tenders per page

The rows are server-rendered HTML (no JSON call, no CSRF token). No login, CAPTCHA
or OTP is involved. If GeM's security firewall blocks the request, we stop at once
with BlockedError: we never disguise the crawler to get past it.
"""

from __future__ import annotations

import logging
import re
import time

import requests

from .config import Settings

BASE = "https://gem.gov.in"
BLOCK_MARKER = "page is blocked due to Security Issue"
SUPPORT_ID_RE = re.compile(r"support ID is:\s*(\d+)", re.I)

log = logging.getLogger(__name__)


class CpppError(RuntimeError):
    """Raised when the site returns something we cannot trust as a valid answer."""


class BlockedError(CpppError):
    """GeM's firewall refused the request."""


def page_url(page: int, order_by: str = "tid", order_type: str = "desc") -> str:
    return f"{BASE}/cppp/{page}?order_by={order_by}&type={order_type}"


def check_blocked(html: str) -> None:
    if BLOCK_MARKER.lower() in html.lower():
        m = SUPPORT_ID_RE.search(html)
        sid = m.group(1) if m else "?"
        raise BlockedError(
            f"GeM's security firewall blocked the request (support ID {sid}). "
            "Use browser-run for the visible-browser workflow, or import-html for saved pages.")


class CpppClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": settings.user_agent, "Accept-Language": "en"})
        self._next_at = 0.0

    def _wait(self) -> None:
        now = time.monotonic()
        if self._next_at > now:
            time.sleep(self._next_at - now)
        self._next_at = time.monotonic() + self.s.request_delay

    def _request(self, url: str) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(1, self.s.max_retries + 1):
            self._wait()
            try:
                r = self.session.get(url, timeout=self.s.timeout)
            except requests.RequestException as e:
                last_exc = e
                log.warning("network error %s (attempt %d): %s", url, attempt, e)
            else:
                if r.status_code == 429 or r.status_code >= 500:
                    last_exc = CpppError(f"HTTP {r.status_code}")
                    log.warning("HTTP %s for %s (attempt %d)", r.status_code, url, attempt)
                else:
                    return r
            time.sleep(min(60, 5 * 2 ** (attempt - 1)))  # 5, 10, 20, 40 s
        raise CpppError(f"giving up on {url}: {last_exc}")

    def get_page(self, page: int) -> tuple[str, str]:
        """Return (url, html) of one listing page. Raises instead of returning an empty page."""
        url = page_url(page, self.s.order_by, self.s.order_type)
        r = self._request(url)
        check_blocked(r.text)
        if r.status_code != 200:
            raise CpppError(f"page {page}: HTTP {r.status_code}, body={r.text[:200]!r}")
        return url, r.text
