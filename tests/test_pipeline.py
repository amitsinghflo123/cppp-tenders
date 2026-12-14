import csv
import json
import sqlite3

import pytest

from cppp_tenders import db, pipeline
from cppp_tenders.client import BlockedError, CpppClient, page_url
from cppp_tenders.parser import ist_iso

from .conftest import FIXTURES, make_page

FUTURE = "07-December-2030 03:00:00 PM"
PAST = "01-January-2020 03:00:00 PM"


def serve(monkeypatch, pages: dict[int, str]):
    """Replace the network: page number -> HTML."""
    def get_page(self, page):
        html = pages[page]
        if "blocked" in html:
            from cppp_tenders.client import check_blocked
            check_blocked(html)
        return page_url(page), html
    monkeypatch.setattr(CpppClient, "get_page", get_page)


def two_pages(ids):
    return {1: make_page(0, len(ids), [(t, FUTURE) for t in ids[:10]]),
            2: make_page(10, len(ids), [(t, FUTURE) for t in ids[10:]])}


def runs(settings):
    con = sqlite3.connect(settings.db_path)
    con.row_factory = sqlite3.Row
    return con, con.execute("SELECT * FROM sync_runs ORDER BY id").fetchall()


def test_full_crawl_collects_everything(settings, monkeypatch):
    ids = [f"T{i:02d}" for i in range(15)]
    serve(monkeypatch, two_pages(ids))
    pipeline.crawl(settings)
    con, r = runs(settings)
    assert (r[-1]["status"], r[-1]["expected"], r[-1]["collected"], r[-1]["pages"]) == ("success", 15, 15, 2)
    assert con.execute("SELECT COUNT(*) FROM tenders WHERE status='active'").fetchone()[0] == 15
    pages = dict(con.execute("SELECT tender_id, page_number FROM tenders"))
    assert (pages["T00"], pages["T09"], pages["T10"], pages["T14"]) == (1, 1, 2, 2)


def test_complete_crawl_closes_vanished_tenders(settings, monkeypatch):
    con = db.connect(settings.db_path)
    for tid, closing in (("GONE_PAST", PAST), ("GONE_FUTURE", FUTURE)):
        row = dict.fromkeys(db.FIELDS)
        row.update(tender_id=tid, scraped_at="2026-10-01T10:00:00+05:30",
                   bid_submission_closing_date_iso=ist_iso(closing))
        db.upsert_tender(con, row)
    con.commit()
    con.close()
    serve(monkeypatch, two_pages([f"T{i:02d}" for i in range(15)]))
    pipeline.crawl(settings)
    con, _ = runs(settings)
    status = dict(con.execute("SELECT tender_id, status FROM tenders WHERE tender_id LIKE 'GONE%'"))
    assert status == {"GONE_PAST": "closed", "GONE_FUTURE": "unlisted"}


def test_test_run_closes_nothing(settings, monkeypatch):
    con = db.connect(settings.db_path)
    row = dict.fromkeys(db.FIELDS)
    row.update(tender_id="OLD", scraped_at="2026-10-01T10:00:00+05:30")
    db.upsert_tender(con, row)
    con.commit()
    con.close()
    serve(monkeypatch, two_pages([f"T{i:02d}" for i in range(15)]))
    pipeline.crawl(settings, max_pages=1)
    con, r = runs(settings)
    assert r[-1]["status"] == "partial"
    assert con.execute("SELECT status FROM tenders WHERE tender_id='OLD'").fetchone()[0] == "active"


def test_short_crawl_is_partial(settings, monkeypatch):
    pages = two_pages([f"T{i:02d}" for i in range(15)])
    pages[2] = make_page(10, 15, [("T10", FUTURE)])  # site says 15, only 11 arrive
    serve(monkeypatch, pages)
    pipeline.crawl(settings)
    _, r = runs(settings)
    assert (r[-1]["status"], r[-1]["collected"]) == ("partial", 11)
    assert "nothing was closed" in r[-1]["note"]


def test_blocked_crawl_fails_and_is_logged(settings, monkeypatch):
    serve(monkeypatch, {1: (FIXTURES / "blocked_page.html").read_text(encoding="utf-8-sig")})
    with pytest.raises(BlockedError):
        pipeline.crawl(settings)
    _, r = runs(settings)
    assert r[-1]["status"] == "failed" and "firewall" in r[-1]["note"]


def test_resume_skips_pages_already_read(settings, monkeypatch):
    ids = [f"T{i:02d}" for i in range(15)]
    pages = two_pages(ids)
    pages[2] = "<html>broken</html>"  # crawl dies on page 2
    serve(monkeypatch, pages)
    with pytest.raises(pipeline.ParseError):
        pipeline.crawl(settings)
    calls = []
    good = two_pages(ids)

    def get_page(self, page):
        calls.append(page)
        return page_url(page), good[page]
    monkeypatch.setattr(CpppClient, "get_page", get_page)
    pipeline.crawl(settings)
    _, r = runs(settings)
    assert calls == [1, 2]  # page 1 is always read again (it gives the total)
    assert r[-1]["status"] == "success"


def test_changes_are_recorded(settings, monkeypatch):
    serve(monkeypatch, {1: make_page(0, 1, [("T1", FUTURE)])})
    pipeline.crawl(settings)
    serve(monkeypatch, {1: make_page(0, 1, [("T1", "08-December-2030 03:00:00 PM")])})
    pipeline.crawl(settings, fresh=True)
    con, _ = runs(settings)
    changes = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT field, old_value, new_value FROM tender_changes WHERE tender_id='T1'")}
    assert changes["bid_submission_closing_date"] == (FUTURE, "08-December-2030 03:00:00 PM")
    assert con.execute("SELECT COUNT(*) FROM tenders").fetchone()[0] == 1


def test_export_json_and_csv(settings, monkeypatch):
    serve(monkeypatch, {1: make_page(0, 2, [("T1", FUTURE), ("T2", FUTURE)])})
    pipeline.crawl(settings)
    json_path, csv_path = pipeline.export(settings)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert [d["tender_id"] for d in data] == ["T1", "T2"]
    assert list(data[0]) == pipeline.FIELDS
    lines = json_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 and lines[1].startswith('{"tender_id": "T1"')  # one tender per line
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0]) == pipeline.FIELDS
    assert rows[0]["gem_availability_report_id"] == ""  # null -> empty CSV cell
    assert data[0]["page_number"] == 1  # a number in JSON, not text


def test_page_moving_is_not_a_change(settings, monkeypatch):
    serve(monkeypatch, {1: make_page(0, 1, [("T1", FUTURE)])})
    pipeline.crawl(settings)
    serve(monkeypatch, {1: make_page(0, 11, [(f"N{i}", FUTURE) for i in range(10)]),
                        2: make_page(10, 11, [("T1", FUTURE)])})
    pipeline.crawl(settings, fresh=True)
    con, _ = runs(settings)
    assert con.execute("SELECT page_number FROM tenders WHERE tender_id='T1'").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM tender_changes WHERE tender_id='T1'").fetchone()[0] == 0


def test_old_database_gets_new_column(settings):
    con = sqlite3.connect(settings.db_path)
    cols = ", ".join(f"{f} TEXT" for f in db.FIELDS if f not in ("tender_id", "page_number"))
    con.execute(f"CREATE TABLE tenders (tender_id TEXT PRIMARY KEY, {cols}, status TEXT, "
                "first_seen_at TEXT, last_seen_at TEXT, content_hash TEXT)")
    con.close()
    con = db.connect(settings.db_path)
    assert "page_number" in {r["name"] for r in con.execute("PRAGMA table_info(tenders)")}


def test_import_real_saved_page(settings):
    assert pipeline.import_html(settings, [str(FIXTURES / "real_page_1.html")]) == 10
    con, _ = runs(settings)
    assert con.execute("SELECT DISTINCT source_page FROM tenders").fetchone()[0] == \
        "https://gem.gov.in/cppp/1?order_by=tid&type=desc"


def test_import_saved_pages(settings, tmp_path):
    saved = tmp_path / "saved"
    saved.mkdir()
    html = (FIXTURES / "listing_page.html").read_text(encoding="utf-8")
    url = "https://gem.gov.in/cppp/1?order_by=tid&type=desc"
    (saved / "page1.html").write_text(f"<!-- saved from url=({len(url):04d}){url} -->\n{html}",
                                      encoding="utf-8")
    assert pipeline.import_html(settings, [str(saved)]) == 5
    con, r = runs(settings)
    assert r[-1]["status"] == "partial"
    assert con.execute("SELECT DISTINCT source_page FROM tenders").fetchone()[0] == url


def four_pages():
    ids = [f"T{i:02d}" for i in range(40)]
    return {p: make_page((p - 1) * 10, 40, [(t, FUTURE) for t in ids[(p - 1) * 10:p * 10]])
            for p in range(1, 5)}


def test_ctrl_c_keeps_data_and_rerun_reads_only_the_rest(settings, monkeypatch):
    pages, calls, pressed = four_pages(), [], []

    def get_page(self, page):
        calls.append(page)
        if page == 3 and not pressed:
            pressed.append(True)
            raise KeyboardInterrupt  # the user presses Ctrl+C while page 3 is loading
        return page_url(page), pages[page]
    monkeypatch.setattr(CpppClient, "get_page", get_page)

    with pytest.raises(KeyboardInterrupt):
        pipeline.crawl(settings)
    con, r = runs(settings)
    assert r[-1]["status"] == "stopped" and r[-1]["pages"] == 2
    assert con.execute("SELECT COUNT(*) FROM tenders").fetchone()[0] == 20  # pages 1-2 are saved

    calls.clear()
    pipeline.crawl(settings)
    con, r = runs(settings)
    assert calls == [1, 3, 4]  # page 2 is skipped; page 1 is always re-read (it gives the total)
    assert (r[-1]["status"], r[-1]["collected"]) == ("success", 40)


def test_stop_in_the_middle_of_a_page_saves_none_of_it(settings, monkeypatch):
    serve(monkeypatch, four_pages())
    real_upsert, n = db.upsert_tender, {"calls": 0}

    def upsert(con, row):
        n["calls"] += 1
        if n["calls"] == 15:  # 5th tender of page 2
            raise KeyboardInterrupt
        return real_upsert(con, row)
    monkeypatch.setattr(db, "upsert_tender", upsert)
    with pytest.raises(KeyboardInterrupt):
        pipeline.crawl(settings)
    con, _ = runs(settings)
    assert con.execute("SELECT COUNT(*) FROM tenders").fetchone()[0] == 10  # only page 1
    assert [r[0] for r in con.execute("SELECT page FROM listing_pages")] == [1]


def test_fresh_ignores_saved_progress(settings, monkeypatch):
    calls = []
    pages = four_pages()

    def get_page(self, page):
        calls.append(page)
        return page_url(page), pages[page]
    monkeypatch.setattr(CpppClient, "get_page", get_page)
    pipeline.crawl(settings, max_pages=2)
    calls.clear()
    pipeline.crawl(settings, fresh=True)
    assert calls == [1, 2, 3, 4]


def test_import_page_source_without_saved_address(settings):
    assert pipeline.import_html(settings, [str(FIXTURES / "real_page_3_source.html")]) == 10
    con, _ = runs(settings)
    assert [r[0] for r in con.execute("SELECT DISTINCT source_page FROM tenders")] == \
        ["https://gem.gov.in/cppp/3?order_by=tid&type=desc"]
