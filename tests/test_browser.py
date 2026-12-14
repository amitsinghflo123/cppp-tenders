import pytest

from cppp_tenders import pipeline, db
from cppp_tenders.browser import BrowserClient, validate_listing
from cppp_tenders.client import BlockedError, CpppError, page_url
from cppp_tenders.parser import ParseError
from .conftest import make_page


def listing(start=0):
    return make_page(start, 20, [(f"T{start}", "07-December-2030 03:00:00 PM")])


def test_browser_rejects_wrong_page_and_address():
    with pytest.raises(ParseError):
        validate_listing(listing(), page_url(2), page_url(2), 2)
    with pytest.raises(ParseError):
        validate_listing(listing(), "https://example.com", page_url(1), 1)


@pytest.mark.parametrize("html", [
    "The page is blocked due to Security Issue",
    '<input name="captchaText">',
    '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>',
])
def test_browser_detects_challenges(html):
    with pytest.raises(BlockedError):
        validate_listing(html, page_url(1), page_url(1), 1)


def test_browser_reads_listing(settings):
    validate_listing(listing(), page_url(1), page_url(1), 1)
    validate_listing(listing(1), page_url(1), page_url(1), 1)


class FakePage:
    url = page_url(1)
    html = 'The page is blocked due to Security Issue'
    calls = 0

    def goto(self, url, **kwargs):
        self.calls += 1
        self.url = url

    def content(self):
        return self.html


def client(settings, monkeypatch):
    class BrowserError(Exception):
        pass
    obj = BrowserClient(settings)
    obj.page = FakePage()
    obj._error = BrowserError
    obj._timeout = TimeoutError
    monkeypatch.setattr("cppp_tenders.browser.time.sleep", lambda _: None)
    return obj


def test_pause_then_read_without_reloading(settings, monkeypatch):
    obj = client(settings, monkeypatch)
    def answer(_):
        obj.page.html = listing()
        return ""
    monkeypatch.setattr("builtins.input", answer)
    assert obj.get_page(1) == (page_url(1), listing())
    assert obj.page.calls == 1


def test_quit_preserves_block_error(settings, monkeypatch):
    obj = client(settings, monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _: "q")
    with pytest.raises(BlockedError):
        obj.get_page(1)
    assert obj.page.calls == 1


def test_no_prompt_stops_on_block(settings, monkeypatch):
    obj = client(settings, monkeypatch)
    obj.interactive = False
    with pytest.raises(BlockedError):
        obj.get_page(1)


def test_injected_browser_failure_keeps_previous_page(settings):
    class Client:
        def get_page(self, page):
            if page == 2:
                raise CpppError("Browser closed")
            return page_url(page), listing()
    with pytest.raises(CpppError):
        pipeline.crawl(settings, client=Client())
    con = db.connect(settings.db_path)
    assert con.execute("SELECT COUNT(*) FROM tenders").fetchone()[0] == 1
    assert con.execute("SELECT status FROM sync_runs").fetchone()[0] == "failed"
    assert con.execute("SELECT page FROM listing_pages").fetchone()[0] == 1
    con.close()


def test_wrong_page_never_committed(settings):
    class Client:
        def get_page(self, page):
            return page_url(page), listing(10)
    with pytest.raises(ParseError):
        pipeline.crawl(settings, client=Client())
    con = db.connect(settings.db_path)
    assert con.execute("SELECT COUNT(*) FROM tenders").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM listing_pages").fetchone()[0] == 0
    con.close()
