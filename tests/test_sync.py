from pathlib import Path
from datetime import datetime, timedelta
import hashlib
import json
import math

from bs4 import BeautifulSoup
import pytest

from cppp_tenders import db, sync, tracking
from cppp_tenders.client import BlockedError, CpppError, page_url
from cppp_tenders.parser import parse_page
from .conftest import make_page

NOW = "2026-10-29T17:00:00+05:30"
FUTURE = "07-November-2026 03:00:00 PM"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(db, "now_ist", lambda: NOW)


def listing(
    ids, *, page=1, total=None, closing=FUTURE, refs=None, orgs=None, published=None
):
    html = make_page(
        (page - 1) * 10,
        total if total is not None else len(ids),
        [(tid, closing) for tid in ids],
    )
    soup = BeautifulSoup(html, "html.parser")
    for i, tr in enumerate(soup.select("tbody tr")):
        cells = tr.find_all("td")
        if refs:
            cells[3].contents[-1].replace_with(f"/{refs[i]}/{ids[i]}")
        if orgs:
            cells[4].string = orgs[i]
        if published:
            cells[2].string = published[i]
    return str(soup)


class Client:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def get_listing(self, page, order, direction):
        self.calls.append((page, order, direction))
        html = (
            self.pages[(order, page)]
            if (order, page) in self.pages
            else self.pages[page]
        )
        if isinstance(html, BaseException):
            raise html
        return page_url(page, order, direction), html


def run(settings, client, mode="full", **kwargs):
    code, folder = sync.run(settings, mode, client_factory=lambda: client, **kwargs)
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    snapshot = json.loads(
        (folder / "tenders_snapshot.json").read_text(encoding="utf-8")
    )
    changes = json.loads((folder / "changes.json").read_text(encoding="utf-8"))
    return code, folder, summary, snapshot, changes


def test_original_preserved_seed_and_new_snapshot(settings):
    row = parse_page(listing(["123456"]), page_url(1), NOW).rows[0]
    original = settings.export_dir / "cppp_tenders.json"
    original.write_text(json.dumps([row]), encoding="utf-8")
    before = original.read_bytes()
    code, folder, summary, rows, changes = run(
        settings, Client({1: listing(["123456"])})
    )
    assert code == 0 and summary["has_full_baseline"]
    assert original.read_bytes() == before
    assert (
        settings.data_dir / "backups/before_tracking/cppp_tenders.json"
    ).read_bytes() == before
    assert rows[0]["_tracking"]["source_verified"]
    assert any(c["event"] == "legacy_record_verified" for c in changes)
    assert not settings.db_path.exists()
    assert (folder / "report.html").exists()


def test_colliding_short_ids_remain_distinct(settings):
    code, _, summary, rows, _ = run(
        settings,
        Client(
            {1: listing(["1", "1"], refs=["REF-A", "REF-B"], orgs=["HAL", "AIIMS"])}
        ),
    )
    assert code == 0 and summary["absence_reconciled"]
    assert len(rows) == 2 and len({r["_tracking"]["record_key"] for r in rows}) == 2
    assert {r["ref_no"] for r in rows} == {"REF-A", "REF-B"}


def test_deadline_extension_then_reduction_and_immutable_reports(settings):
    _, first, _, before, _ = run(settings, Client({1: listing(["123456"])}))
    snapshot_before = (first / "tenders_snapshot.json").read_bytes()
    code, second, _, after, events = run(
        settings,
        Client({1: listing(["123456"], closing="10-November-2026 03:00:00 PM")}),
    )
    assert code == 0 and first != second
    assert after[0]["_tracking"]["record_key"] == before[0]["_tracking"]["record_key"]
    assert (first / "tenders_snapshot.json").read_bytes() == snapshot_before
    extension = next(c for c in events if c["event"] == "deadline_extended")
    assert extension["old_value"].startswith("2026-11-07") and extension[
        "new_value"
    ].startswith("2026-11-10")
    *_, events = run(
        settings,
        Client({1: listing(["123456"], closing="08-November-2026 03:00:00 PM")}),
    )
    assert any(c["event"] == "deadline_brought_forward" for c in events)


def test_reference_change_strong_id_keeps_identity(settings):
    *_, before, _ = run(settings, Client({1: listing(["123456"], refs=["OLD"])}))
    *_, after, events = run(settings, Client({1: listing(["123456"], refs=["NEW"])}))
    assert (
        len(after) == 1
        and after[0]["_tracking"]["record_key"] == before[0]["_tracking"]["record_key"]
    )
    assert any(c["field"] == "ref_no" for c in events)


def test_missing_two_full_checks_and_reappearance(settings):
    run(settings, Client({1: listing(["123456", "123457"])}))
    *_, rows, _ = run(settings, Client({1: listing(["123456"])}))
    missing = next(r for r in rows if r["tender_id"] == "123457")
    assert missing["_tracking"]["listing_state"] == "missing_unconfirmed"
    *_, rows, _ = run(settings, Client({1: listing(["123456"])}))
    assert (
        next(r for r in rows if r["tender_id"] == "123457")["_tracking"][
            "listing_state"
        ]
        == "absent"
    )
    *_, rows, events = run(settings, Client({1: listing(["123456", "123457"])}))
    assert all(r["_tracking"]["listing_state"] == "listed" for r in rows)
    assert any(c["event"] == "reappeared" for c in events)
    assert all(r["_tracking"]["cancellation_state"] == "unknown" for r in rows)


def test_partial_full_does_not_mark_unseen_missing(settings):
    run(settings, Client({1: listing(["999999"])}))
    code, _, summary, rows, _ = run(
        settings,
        Client({1: listing([str(100000 + i) for i in range(10)], total=20)}),
        max_pages=1,
    )
    assert (
        code == 2
        and summary["status"] == "partial"
        and not summary["absence_reconciled"]
    )
    assert (
        next(r for r in rows if r["tender_id"] == "999999")["_tracking"][
            "listing_state"
        ]
        == "listed"
    )


def test_quick_never_marks_missing(settings):
    run(settings, Client({1: listing(["999999"])}))
    client = Client(
        {("pdate", 1): listing(["123456"]), ("cdate", 1): listing(["123456"])}
    )
    code, _, summary, rows, _ = run(settings, client, "quick", pages_per_pass=1)
    assert code == 0 and not summary["absence_reconciled"]
    old = next(r for r in rows if r["tender_id"] == "999999")
    assert (
        not old["_tracking"]["checked_in_this_run"]
        and old["_tracking"]["listing_state"] == "listed"
    )


def test_interruption_resume_and_earlier_attempt_preserved(settings):
    ids = [str(100000 + i) for i in range(15)]
    first = listing(ids[:10], total=15)
    second = listing(ids[10:], page=2, total=15)
    code, folder, summary, rows, _ = run(
        settings, Client({1: first, 2: KeyboardInterrupt()})
    )
    assert code == 130 and len(rows) == 10 and summary["status"] == "stopped"
    old_hash = hashlib.sha256(
        (folder / "tenders_snapshot.json").read_bytes()
    ).hexdigest()
    client = Client({1: first, 2: second})
    code, new, summary, rows, _ = run(settings, client, resume=True)
    assert code == 0 and len(rows) == 15 and summary["absence_reconciled"]
    assert client.calls == [(2, "tid", "desc")]
    assert (
        new != folder
        and old_hash
        == hashlib.sha256((folder / "tenders_snapshot.json").read_bytes()).hexdigest()
    )


def test_half_page_rolls_back_records_events_and_progress(settings, monkeypatch):
    actual = tracking.upsert
    calls = []

    def fail(*args):
        calls.append(1)
        if len(calls) == 5:
            raise KeyboardInterrupt()
        return actual(*args)

    monkeypatch.setattr(tracking, "upsert", fail)
    code, _, summary, rows, events = run(
        settings, Client({1: listing([str(100000 + i) for i in range(10)])})
    )
    assert code == 130 and rows == [] and events == [] and summary["pages_fetched"] == 0


def test_block_report_and_no_cancellation(settings):
    code, _, summary, rows, events = run(settings, Client({1: BlockedError("blocked")}))
    assert (
        code == 3
        and summary["status"] == "failed"
        and not summary["absence_reconciled"]
    )
    assert not rows and not events


def test_quick_bounded_search_skips_expired_pages(settings):
    total = 400
    start = datetime.fromisoformat(NOW) - timedelta(days=14)
    all_rows = []
    pages = {}
    for i in range(total):
        all_rows.append((str(100000 + i), start + timedelta(hours=i)))
    for page in range(1, 41):
        subset = all_rows[(page - 1) * 10 : page * 10]
        html = make_page(
            (page - 1) * 10,
            total,
            [(tid, end.strftime("%d-%B-%Y %I:%M:%S %p")) for tid, end in subset],
        )
        pages[("cdate", page)] = html
        publications = [
            (datetime.fromisoformat(NOW) - timedelta(minutes=i)).strftime(
                "%d-%B-%Y %I:%M:%S %p"
            )
            for i in range((page - 1) * 10, page * 10)
        ]
        pages[("pdate", page)] = listing(
            [tid for tid, _ in subset], page=page, total=total, published=publications
        )
    client = Client(pages)
    code, _, summary, _, _ = run(settings, client, "quick", pages_per_pass=2)
    assert code == 0 and not summary["publication_window_complete"]
    deadline_pages = [p for p, order, _ in client.calls if order == "cdate"]
    assert 34 in deadline_pages and 35 in deadline_pages
    assert len(client.calls) <= 2 + math.ceil(math.log2(40)) + 3
    assert len(client.calls) < 40


def test_sort_failure_stops_quick_check(settings):
    bad = listing(
        ["100000", "100001"],
        published=["01-October-2026 10:00:00 AM", "20-October-2026 10:00:00 AM"],
    )
    code, _, summary, rows, _ = run(settings, Client({("pdate", 1): bad}), "quick")
    assert code == 2 and summary["status"] == "failed" and rows == []
    assert "sorted" in summary["note"]


def test_duplicate_rows_prevent_absence_reconciliation(settings):
    code, _, summary, rows, _ = run(settings, Client({1: listing(["1", "1"])}))
    assert code == 2 and not summary["absence_reconciled"] and len(rows) == 1


def test_newer_run_blocks_old_resume(settings):
    run(settings, Client({1: KeyboardInterrupt()}))
    run(settings, Client({1: listing(["100000"])}))
    with pytest.raises(CpppError, match="newer check"):
        run(settings, Client({1: listing(["100000"])}), resume=True)


def test_elapsed_deadline_flag_is_separate_from_listing(settings):
    *_, rows, _ = run(
        settings,
        Client({1: listing(["100000"], closing="28-October-2026 03:00:00 PM")}),
    )
    assert rows[0]["_tracking"]["listing_state"] == "listed"
    assert rows[0]["_tracking"]["deadline_state"] == "elapsed"


def test_empty_listing_never_marks_all_records_missing(settings):
    run(settings, Client({1: listing(["100000"])}))
    code, _, summary, rows, _ = run(settings, Client({1: listing([], total=0)}))
    assert code == 2 and not summary["absence_reconciled"]
    assert rows[0]["_tracking"]["listing_state"] == "listed"


def test_simultaneous_sync_lock_is_rejected(settings):
    with tracking.locked(settings.data_dir):
        with pytest.raises(CpppError, match="already running"):
            with tracking.locked(settings.data_dir):
                pytest.fail("Second lock should not succeed")


def test_resume_after_24_hours_is_rejected(settings, monkeypatch):
    run(settings, Client({1: KeyboardInterrupt()}))
    monkeypatch.setattr(db, "now_ist", lambda: "2026-10-31T17:00:00+05:30")
    with pytest.raises(CpppError, match="24 hours"):
        run(settings, Client({1: listing(["100000"])}), resume=True)


def test_title_and_link_changes_are_reported(settings):
    run(settings, Client({1: listing(["100000"])}))
    updated = (
        listing(["100000"])
        .replace("Title 100000", "Updated specification")
        .replace("https://example.org/100000", "https://example.org/new-document")
    )
    *_, rows, events = run(settings, Client({1: updated}))
    assert len(rows) == 1
    assert {c["field"] for c in events} >= {"title", "title_link"}


def test_beyond_budget_discovery_does_not_advance_watermark(settings):
    recent = listing(["100000"], total=20, published=["28-October-2026 10:00:00 AM"])
    due = listing(["100000"])
    con = tracking.connect(settings)
    previous_started = (datetime.fromisoformat(NOW) - timedelta(days=40)).isoformat()
    con.execute(
        "INSERT INTO runs(mode,started,status,config,summary) VALUES ('full',?,'complete','{}',?)",
        (previous_started, json.dumps({"absence_reconciled": True})),
    )
    con.commit()
    con.close()
    run(
        settings,
        Client({("pdate", 1): recent, ("cdate", 1): due}),
        "quick",
        pages_per_pass=1,
    )
    _, _, summary, _, _ = run(
        settings,
        Client({("pdate", 1): recent, ("cdate", 1): due}),
        "quick",
        pages_per_pass=1,
    )
    assert datetime.fromisoformat(
        summary["publication_since"]
    ) <= datetime.fromisoformat(previous_started)


def read(folder, name):
    return json.loads((folder / name).read_text(encoding="utf-8"))


def latest(settings):
    return json.loads(
        (settings.data_dir / "runs" / "latest.json").read_text(encoding="utf-8")
    )


def state(rows, tid):
    return next(r for r in rows if r["tender_id"] == tid)["_tracking"]


def test_manifest_counts_versions_and_checksums(settings):
    ids = [str(100000 + i) for i in range(10)]
    code, folder, *_ = run(settings, Client({1: listing(ids + [ids[0]], total=11)}))
    manifest = read(folder, "run_manifest.json")
    rows = manifest["rows"]
    assert rows["accepted_rows"] == 11 and rows["rejected_rows"] == 0
    assert rows["distinct_records"] == 10 and rows["duplicate_rows"] == 1
    assert manifest["versions"]["identity"] == tracking.IDENTITY_VERSION
    assert manifest["scope"]["lanes"]["all"]["order_by"] == "tid"
    assert manifest["pages"]["saved"] == 1 and not manifest["raw_html_saved"]
    sums = read(folder, "checksums.json")["files"]
    assert set(sums) == set(manifest["files"]) - {"checksums.json"}
    for name, info in sums.items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == info["sha256"]


def test_rejected_row_is_saved_and_run_is_partial(settings):
    soup = BeautifulSoup(listing(["100000", "100001"]), "html.parser")
    soup.select("tbody tr")[1].find_all("td")[-1].decompose()
    code, folder, summary, *_ = run(settings, Client({1: str(soup)}))
    assert code == 2 and summary["status"] == "partial"
    rejected = read(folder, "rejected_rows.json")
    assert len(rejected) == 1 and rejected[0]["page"] == 1
    assert "7 cells" in rejected[0]["detail"]
    assert read(folder, "run_manifest.json")["rows"]["rejected_rows"] == 1


def test_latest_pointer_moves_only_for_complete_runs(settings):
    run(settings, Client({1: listing(["100000"])}))
    first = latest(settings)
    assert first["latest_complete"]["run_id"] == 1
    assert first["latest_full_baseline"]["run_id"] == 1
    run(
        settings,
        Client({1: listing([str(100000 + i) for i in range(10)], total=20)}),
        max_pages=1,
    )
    assert latest(settings) == first
    quick = Client({("pdate", 1): listing(["100000"]), ("cdate", 1): listing(["100000"])})
    _, folder, *_ = run(settings, quick, "quick", pages_per_pass=1)
    pointers = latest(settings)
    assert pointers["latest_complete"] == {
        "run_id": 3,
        "mode": "quick",
        "folder": folder.name,
        "finished_at": NOW,
    }
    assert pointers["latest_full_baseline"]["run_id"] == 1
    assert not list((settings.data_dir / "runs").glob("*.tmp"))


def test_current_tenders_keep_only_listed_upcoming_and_fresh(settings, monkeypatch):
    later = "07-December-2026 03:00:00 PM"
    page = listing(["100000", "100001", "100002"], closing=later)
    page = page.replace(later, "28-October-2026 03:00:00 PM", 1)  # 100000 elapsed
    run(settings, Client({1: page}))
    _, folder, *_ = run(settings, Client({1: listing(["100001"], closing=later)}))
    assert [r["tender_id"] for r in read(folder, "current_tenders.json")] == ["100001"]
    monkeypatch.setattr(db, "now_ist", lambda: "2026-11-09T17:00:00+05:30")
    quick = Client(
        {
            ("pdate", 1): listing(["200000"], closing=later),
            ("cdate", 1): listing(["200000"], closing=later),
        }
    )
    _, folder, summary, *_ = run(settings, quick, "quick", pages_per_pass=1)
    current = read(folder, "current_tenders.json")
    assert [r["tender_id"] for r in current] == ["200000"]
    assert summary["current_tenders"] == 1 and summary["fresh_days"] == 10


def test_mass_missing_guard_blocks_absence_until_limit_raised(settings):
    ids = [str(100000 + i) for i in range(25)]
    pages = {p: listing(ids[(p - 1) * 10 : p * 10], page=p, total=25) for p in (1, 2, 3)}
    run(settings, Client(pages))
    before = latest(settings)
    code, folder, summary, rows, events = run(settings, Client({1: listing(ids[:3])}))
    assert code == 2 and summary["status"] == "needs_review"
    assert not summary["absence_reconciled"]
    assert not any(e["event"] == "listing_missing" for e in events)
    assert all(r["_tracking"]["listing_state"] == "listed" for r in rows)
    assert len(read(folder, "review_missing_upcoming.json")) == 22
    assert summary["review_warnings"][0]["code"] == "mass_missing"
    assert latest(settings) == before
    code, _, summary, rows, _ = run(
        settings, Client({1: listing(ids[:3])}), missing_limit_pct=100
    )
    assert code == 0 and summary["absence_reconciled"]
    assert state(rows, ids[24])["listing_state"] == "missing_unconfirmed"


def test_failed_run_between_full_checks_does_not_count_as_missing(settings):
    run(settings, Client({1: listing(["100000", "100001"])}))
    *_, rows, _ = run(settings, Client({1: listing(["100000"])}))
    gone = state(rows, "100001")
    assert gone["missing_scans"] == 1 and gone["first_missing_at"] == NOW
    assert gone["last_evaluated_run_id"] == 2 and gone["last_seen_run_id"] == 1
    code, *_ = run(settings, Client({1: BlockedError("blocked")}))
    assert code == 3
    *_, rows, _ = run(settings, Client({1: listing(["100000"])}))
    gone = state(rows, "100001")
    assert gone["missing_scans"] == 2 and gone["listing_state"] == "absent"
    assert gone["last_evaluated_run_id"] == 4
    *_, rows, _ = run(settings, Client({1: listing(["100000", "100001"])}))
    back = state(rows, "100001")
    assert back["missing_scans"] == 0 and back["first_missing_at"] is None
    assert back["first_seen_run_id"] == 1 and back["last_seen_run_id"] == 5


def test_resumed_run_counts_missing_once(settings):
    run(settings, Client({1: listing(["999998", "999999"])}))
    ids = [str(100000 + i) for i in range(15)]
    first = listing(ids[:10], total=15)
    run(settings, Client({1: first, 2: KeyboardInterrupt()}))
    code, _, summary, rows, _ = run(
        settings, Client({1: first, 2: listing(ids[10:], page=2, total=15)}), resume=True
    )
    assert code == 0 and summary["absence_reconciled"]
    assert state(rows, "999999")["missing_scans"] == 1


def test_identity_version_mismatch_is_refused(settings):
    run(settings, Client({1: listing(["100000"])}))
    con = tracking.connect(settings)
    con.execute("UPDATE metadata SET value='0' WHERE name='identity_version'")
    con.commit()
    runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    con.close()
    with pytest.raises(CpppError, match="identity rule"):
        run(settings, Client({1: listing(["100001"])}))
    con = tracking.connect(settings)
    assert con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == runs
    assert con.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    con.close()


def test_missing_with_upcoming_deadline_is_listed_for_review(settings):
    run(settings, Client({1: listing(["100000", "100001"])}))
    _, folder, summary, *_ = run(settings, Client({1: listing(["100000"])}))
    review = read(folder, "review_missing_upcoming.json")
    assert [r["tender_id"] for r in review] == ["100001"]
    assert summary["missing_with_upcoming_deadline"] == 1
    assert summary["review_warnings"][0]["code"] == "missing_upcoming_deadline"
    report = (folder / "report.html").read_text(encoding="utf-8")
    assert "Left the listing before the deadline" in report


def final(folder, tid):
    return next(r for r in read(folder, "final_tenders.json") if r["tender_id"] == tid)


def test_new_then_not_changed_files(settings):
    _, folder, summary, *_ = run(settings, Client({1: listing(["100000"])}))
    new = read(folder, "new_tenders.json")
    assert [r["tender_id"] for r in new] == ["100000"]
    assert new[0]["closing_date_display"] == FUTURE and new[0]["published_after_last_check"] is None
    assert final(folder, "100000")["status"]["this_run"] == "new"
    assert summary["result_counts"]["new"] == 1
    _, folder, summary, *_ = run(settings, Client({1: listing(["100000"])}))
    assert read(folder, "new_tenders.json") == [] and read(folder, "changed_tenders.json") == []
    unchanged = read(folder, "not_changed_data.json")
    assert [r["tender_id"] for r in unchanged] == ["100000"]
    assert not unchanged[0]["confirmed_from_old_export"]
    assert final(folder, "100000")["status"]["this_run"] == "not_changed"
    assert summary["result_counts"]["not_changed"] == 1


def test_legacy_confirmation_goes_to_not_changed(settings):
    row = parse_page(listing(["123456"]), page_url(1), NOW).rows[0]
    (settings.export_dir / "cppp_tenders.json").write_text(json.dumps([row]), encoding="utf-8")
    _, folder, *_ = run(settings, Client({1: listing(["123456"])}))
    unchanged = read(folder, "not_changed_data.json")
    assert len(unchanged) == 1 and unchanged[0]["confirmed_from_old_export"]


def test_changed_tenders_merge_dates_and_show_difference(settings):
    run(settings, Client({1: listing(["123456"])}))
    updated = listing(["123456"], closing="10-November-2026 03:00:00 PM").replace(
        "Title 123456", "Updated title"
    )
    _, folder, summary, *_ = run(settings, Client({1: updated}))
    changed = read(folder, "changed_tenders.json")
    assert len(changed) == 1 and changed[0]["change_count"] == 2
    items = {c["label"]: c for c in changed[0]["changes"]}
    closing = items["Closing date"]
    assert closing["change_type"] == "deadline_extended"
    assert closing["difference"] == "+3 days 0 hours"
    assert closing["old_display"] == FUTURE
    assert closing["new_display"] == "10-November-2026 03:00:00 PM"
    assert items["Title"]["old_value"] == "Title 123456"
    assert items["Title"]["new_value"] == "Updated title"
    status = final(folder, "123456")["status"]
    assert status["this_run"] == "changed" and len(status["changes_this_run"]) == 2
    assert summary["result_counts"]["changed"] == 1
    assert read(folder, "not_changed_data.json") == []


def test_brought_forward_difference_is_negative(settings):
    run(settings, Client({1: listing(["123456"])}))
    _, folder, *_ = run(
        settings, Client({1: listing(["123456"], closing="06-November-2026 01:00:00 PM")})
    )
    item = read(folder, "changed_tenders.json")[0]["changes"][0]
    assert item["change_type"] == "deadline_brought_forward"
    assert item["difference"] == "-1 day 2 hours"


def test_clock_deadline_pass_on_unchecked_tender(settings, monkeypatch):
    run(settings, Client({1: listing(["100000"])}))
    monkeypatch.setattr(db, "now_ist", lambda: "2026-11-08T17:00:00+05:30")
    quick = Client({("pdate", 1): listing(["200000"]), ("cdate", 1): listing(["200000"], closing="07-December-2026 03:00:00 PM")})
    _, folder, summary, *_ = run(settings, quick, "quick", pages_per_pass=1)
    passed = {r["tender_id"]: r for r in read(folder, "deadline_passed.json")}
    assert passed["100000"]["old_state"] == "upcoming"
    assert passed["100000"]["new_state"] == "elapsed"
    assert not passed["100000"]["checked_in_this_run"]
    assert final(folder, "100000")["status"]["this_run"] == "not_checked"
    assert summary["result_counts"]["not_checked"] == 1


def test_missing_and_reappeared_file(settings):
    run(settings, Client({1: listing(["100000", "100001"])}))
    _, folder, summary, *_ = run(settings, Client({1: listing(["100000"])}))
    [gone] = read(folder, "missing_and_reappeared.json")
    assert gone["tender_id"] == "100001" and gone["event"] == "listing_missing"
    assert (gone["old_state"], gone["new_state"]) == ("listed", "missing_unconfirmed")
    assert summary["result_counts"]["missing"] == 1
    _, folder, summary, *_ = run(settings, Client({1: listing(["100000", "100001"])}))
    [back] = read(folder, "missing_and_reappeared.json")
    assert back["event"] == "reappeared" and back["new_state"] == "listed"
    assert summary["result_counts"]["reappeared"] == 1


def test_final_file_covers_snapshot_and_matches_current(settings):
    run(settings, Client({1: listing(["999999"])}))
    quick = Client({("pdate", 1): listing(["123456"]), ("cdate", 1): listing(["123456"])})
    _, folder, _, snapshot, _ = run(settings, quick, "quick", pages_per_pass=1)
    rows = read(folder, "final_tenders.json")
    assert len(rows) == len(snapshot)
    assert all("_tracking" not in r for r in rows)
    current = {r["_tracking"]["record_key"] for r in read(folder, "current_tenders.json")}
    assert {r["status"]["record_key"] for r in rows if r["status"]["is_current"]} == current
    sums = read(folder, "checksums.json")["files"]
    assert {"final_tenders.json", "changed_tenders.json", "not_changed_data.json"} <= set(sums)


def test_old_tracking_database_is_backed_up_and_upgraded(settings):
    import sqlite3

    old = sqlite3.connect(settings.data_dir / "tracking.db")
    old.executescript(
        "CREATE TABLE records (record_key TEXT PRIMARY KEY, source TEXT NOT NULL, "
        "tender_id TEXT NOT NULL, organisation TEXT NOT NULL, reference TEXT NOT NULL, "
        "data TEXT NOT NULL, listing_state TEXT NOT NULL, deadline_state TEXT NOT NULL, "
        "first_seen TEXT NOT NULL, last_verified TEXT NOT NULL, verified INTEGER NOT NULL, "
        "missing_scans INTEGER NOT NULL DEFAULT 0);"
    )
    old.close()
    code, _, _, rows, _ = run(settings, Client({1: listing(["100000"])}))
    assert code == 0 and rows[0]["_tracking"]["first_seen_run_id"] == 1
    assert (settings.data_dir / "backups/before_lifecycle_columns/tracking.db").exists()


def test_on_website_now_has_only_tenders_seen_in_this_run(settings):
    run(settings, Client({1: listing(["100000", "100001"])}))
    _, folder, summary, snapshot, _ = run(settings, Client({1: listing(["100000"])}))
    rows = read(folder, "on_website_now.json")
    assert [r["tender_id"] for r in rows] == ["100000"]
    assert len(snapshot) > len(rows)
    assert all("_tracking" not in r and "status" not in r for r in rows)
    assert summary["on_website_now"] == 1
    assert "on_website_now.json" in read(folder, "checksums.json")["files"]


def test_today_files_hold_only_this_run_and_never_overwrite(settings):
    import csv as csv_module

    run(settings, Client({1: listing(["100000", "100001"])}))
    _, _, summary, _, _ = run(settings, Client({1: listing(["100000"])}))
    today_json = Path(summary["today_files"]["json"])
    today_csv = Path(summary["today_files"]["csv"])
    assert today_json.parent == settings.data_dir / "today"
    rows = json.loads(today_json.read_text(encoding="utf-8"))
    assert [r["tender_id"] for r in rows] == ["100000"]
    with today_csv.open(encoding="utf-8-sig", newline="") as fh:
        assert [r["tender_id"] for r in csv_module.DictReader(fh)] == ["100000"]
    files = sorted(p.name for p in (settings.data_dir / "today").iterdir())
    assert len(files) == 4  # two runs, two pairs, nothing overwritten


def test_without_run_folder_only_today_files_are_saved(settings):
    code, folder = sync.run(
        settings, "full", client_factory=lambda: Client({1: listing(["100000"])}),
        save_run_folder=False,
    )
    assert folder is None
    assert not (settings.data_dir / "runs").exists() or not any(
        p.is_dir() for p in (settings.data_dir / "runs").iterdir()
    )
    summary = sync.last_summary(settings)
    assert summary["on_website_now"] == 1
    rows = json.loads(Path(summary["today_files"]["json"]).read_text(encoding="utf-8"))
    assert [r["tender_id"] for r in rows] == ["100000"]
    assert Path(summary["today_files"]["csv"]).exists()
