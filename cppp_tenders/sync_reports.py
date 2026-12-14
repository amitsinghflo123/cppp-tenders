"""Immutable per-attempt snapshots and readable change reports."""

from collections import Counter
import csv
from datetime import datetime, timedelta
import hashlib
from html import escape
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4

from . import __version__, run_files
from .parser import FIELDS, PARSER_VERSION
from .tracking import IDENTITY_VERSION, deadline_state, observed_keys

# Raise when the snapshot/_tracking layout or the set of run files changes.
SNAPSHOT_SCHEMA_VERSION = "4"
# Listing sort order used by each collection lane.
LANES = {
    "all": ("tid", "desc"),
    "new_publications": ("pdate", "desc"),
    "upcoming": ("cdate", "asc"),
}
CLOCK_TOLERANCE = timedelta(minutes=5)
DEADLINE_EVENTS = ("deadline_extended", "deadline_brought_forward", "deadline_changed")


def write_json(path, value):
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")


def write_rows(path, rows):
    # One record per line, while retaining a valid JSON list.
    with path.open("x", encoding="utf-8") as output:
        output.write("[\n")
        for index, row in enumerate(rows):
            output.write((",\n" if index else "") + json.dumps(row, ensure_ascii=False))
        output.write("\n]\n")


def write_today_files(settings, stamp, rows):
    """Save this run's website tenders as data/today/cppp_tenders_<date>_<time>.json/.csv.

    Only tenders seen on the website in this run; no older data. A new pair of files
    every run (never overwritten), so a second run on the same day keeps the first.
    """
    folder = settings.data_dir / "today"
    folder.mkdir(parents=True, exist_ok=True)
    base = "cppp_tenders_" + stamp.replace("T", "_")
    name, extra = base, 1
    while (folder / f"{name}.json").exists() or (folder / f"{name}.csv").exists():
        extra += 1
        name = f"{base}_{extra}"
    json_path = folder / f"{name}.json"
    csv_path = folder / f"{name}.csv"
    write_rows(json_path, rows)
    with csv_path.open("x", encoding="utf-8-sig", newline="") as output:  # BOM: opens in Excel
        writer = csv.DictWriter(output, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return json_path, csv_path


def review_warnings(con, run_id, summary, changes, records, missing_upcoming):
    """Plausibility checks. Warnings ask for review; they never change any data."""
    warnings = []

    def warn(code, message):
        warnings.append({"code": code, "message": message})

    if summary["status"] == "needs_review":
        warn("mass_missing", summary["note"])
    elif missing_upcoming:
        warn(
            "missing_upcoming_deadline",
            f"{len(missing_upcoming):,} tender(s) left the listing before their deadline. They may "
            "have been cancelled or withdrawn; confirm on the source. See review_missing_upcoming.json.",
        )
    total = summary.get("expected_site_total")
    previous = con.execute(
        "SELECT summary FROM runs WHERE id<? AND summary IS NOT NULL ORDER BY id DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    before = json.loads(previous[0]).get("expected_site_total") if previous else None
    if total and before and abs(total - before) / before > 0.10:
        warn(
            "site_total_jump",
            f"The site total changed from {before:,} to {total:,} since the previous check.",
        )
    checked = summary["checked_distinct_records"]
    changed = Counter(
        field
        for field, _ in {
            (c["field"], c["record_key"])
            for c in changes
            if c["event"] in ("field_changed", *DEADLINE_EVENTS)
        }
    )
    for field, count in changed.items():
        if count >= 50 and count > 0.10 * checked:
            warn(
                "many_field_changes",
                f"{count:,} tenders changed {field} in one run. Check whether the site changed "
                "its format before treating these as real changes.",
            )
    baseline = con.execute(
        "SELECT started FROM runs WHERE id<? AND mode='full' AND status='complete' "
        "ORDER BY id DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if baseline:
        late = {
            c["record_key"]
            for c in changes
            if c["event"] == "newly_discovered"
            and (records[c["record_key"]].get("e_published_date_iso") or "9999")
            < baseline[0]
        }
        if len(late) >= 20 and len(late) > 0.01 * checked:
            warn(
                "late_discoveries",
                f"{len(late):,} tenders were seen for the first time although they were published "
                "before the last complete full check. Either that check missed them or their "
                "identity (buyer/reference) changed.",
            )
    started = datetime.fromisoformat(summary["started_at"]) - CLOCK_TOLERANCE
    finished = datetime.fromisoformat(summary["finished_at"]) + CLOCK_TOLERANCE
    outside = future = 0
    for (data,) in con.execute("SELECT data FROM observations WHERE run_id=?", (run_id,)):
        row = json.loads(data)
        try:
            if not started <= datetime.fromisoformat(row["scraped_at"]) <= finished:
                outside += 1
        except (ValueError, TypeError, KeyError):
            outside += 1
        try:
            if datetime.fromisoformat(row["e_published_date_iso"]) > finished:
                future += 1
        except (ValueError, TypeError, KeyError):
            pass
    if outside:
        warn(
            "capture_time_outside_run",
            f"{outside:,} observation(s) have a capture time outside this run's start/finish window.",
        )
    if future:
        warn(
            "future_publication",
            f"{future:,} checked tender(s) show a publication date in the future. "
            "Kept as shown; see quality_issues.json.",
        )
    return warnings


def manifest(con, run_id, summary, observed, files):
    lanes = {}
    accepted = rejected = 0
    for lane in con.execute(
        "SELECT lane, COUNT(*) pages, SUM(row_count) accepted, SUM(problems) rejected, "
        "MIN(total) low, MAX(total) high FROM pages WHERE run_id=? GROUP BY lane",
        (run_id,),
    ):
        order_by, direction = LANES[lane["lane"]]
        lanes[lane["lane"]] = {
            "order_by": order_by,
            "direction": direction,
            "pages_saved": lane["pages"],
            "site_total_min": lane["low"],
            "site_total_max": lane["high"],
        }
        accepted += lane["accepted"]
        rejected += lane["rejected"]
    return {
        "run_id": run_id,
        "mode": summary["mode"],
        "status": summary["status"],
        "versions": {
            "scraper": __version__,
            "parser": PARSER_VERSION,
            "identity": IDENTITY_VERSION,
            "snapshot_schema": SNAPSHOT_SCHEMA_VERSION,
        },
        "scope": {
            "source": "https://gem.gov.in/cppp",
            "settings": summary["config"],
            "lanes": lanes,
        },
        "timing": {
            "started_at": summary["started_at"],
            "finished_at": summary["finished_at"],
        },
        "pages": {
            "expected_pages": summary.get("expected_pages"),
            "saved": summary["pages_fetched"],
            "saved_before_this_attempt": summary["pages_saved_before_this_attempt"],
            "network_requests_this_attempt": summary["network_requests_this_attempt"],
        },
        # rows shown = accepted + rejected; accepted = distinct + duplicates
        "rows": {
            "expected_site_total": summary.get("expected_site_total"),
            "accepted_rows": accepted,
            "rejected_rows": rejected,
            "distinct_records": len(observed),
            "duplicate_rows": accepted - len(observed),
        },
        "raw_html_saved": False,
        "files": files,
    }


def update_latest(settings, run_id, summary, folder):
    """Point data/runs/latest.json at the newest complete run. Only moves forward."""
    if summary["status"] != "complete":
        return
    path = settings.data_dir / "runs" / "latest.json"
    try:
        pointers = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pointers = {}
    entry = {
        "run_id": run_id,
        "mode": summary["mode"],
        "folder": folder.name,
        "finished_at": summary["finished_at"],
    }
    for name in ["latest_complete"] + (
        ["latest_full_baseline"] if summary["absence_reconciled"] else []
    ):
        if (pointers.get(name) or {}).get("run_id", 0) <= run_id:
            pointers[name] = entry
    pointers["note"] = (
        "Folders are relative to data/runs. Partial, failed, stopped and needs_review "
        "runs never move these pointers."
    )
    temp = path.with_name(f"latest.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(pointers, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def write_report(con, settings, run_id, summary, missing_upcoming=None, save_folder=True):
    """Write today's JSON/CSV and, when save_folder, the full run folder.

    Without save_folder the run-folder files are built in a temporary folder (so the
    summary is filled in exactly the same way) and then removed; returns None.
    """
    stamp = (
        summary["finished_at"]
        .replace(":", "")
        .replace("+0530", "")
        .replace("+05:30", "")
    )
    folder = (
        settings.data_dir
        / "runs"
        / f"{stamp}_{summary['mode']}_run{run_id}_{uuid4().hex[:6]}"
    )
    if save_folder:
        folder.mkdir(parents=True)
    else:
        folder = Path(tempfile.mkdtemp(prefix="cppp_run_"))
    observed = observed_keys(con, run_id)
    snapshot = []
    records = {}
    for record in con.execute("SELECT * FROM records ORDER BY record_key"):
        row = json.loads(record["data"])
        row["_tracking"] = {
            "record_key": record["record_key"],
            "listing_state": record["listing_state"],
            "deadline_state": record["deadline_state"],
            "first_seen": record["first_seen"],
            "last_verified": record["last_verified"],
            "source_verified": bool(record["verified"]),
            "checked_in_this_run": record["record_key"] in observed,
            "cancellation_state": "unknown",
            "missing_scans": record["missing_scans"],
            "first_missing_at": record["first_missing_at"],
            "first_seen_run_id": record["first_seen_run_id"],
            "last_seen_run_id": record["last_seen_run_id"],
            "last_evaluated_run_id": record["last_evaluated_run_id"],
        }
        snapshot.append(row)
        records[record["record_key"]] = row
    changes = []
    for change in con.execute(
        "SELECT * FROM changes WHERE run_id=? ORDER BY id", (run_id,)
    ):
        item = dict(change)
        row = records[item["record_key"]]
        item.update(
            tender_id=row["tender_id"],
            title=row["title"],
            organisation_name=row["organisation_name"],
            title_link=row["title_link"],
        )
        changes.append(item)
    counts = Counter(item["event"] for item in changes)
    # Event counts are field-level; record counts avoid counting one tender twice.
    record_counts = {
        kind: len({e["record_key"] for e in changes if e["event"] == kind})
        for kind in counts
    }
    rejected = [
        dict(r)
        for r in con.execute(
            "SELECT lane, page, detail FROM rejections WHERE run_id=? ORDER BY rowid",
            (run_id,),
        )
    ]
    # LEAP-ready subset: still listed, deadline ahead, seen on the site recently.
    finished = datetime.fromisoformat(summary["finished_at"])
    fresh_days = summary["config"].get("fresh_days", 10)
    cutoff = finished - timedelta(days=fresh_days)
    current = [
        row
        for row in snapshot
        if row["_tracking"]["listing_state"] == "listed"
        and deadline_state(row, finished) == "upcoming"
        and datetime.fromisoformat(row["_tracking"]["last_verified"]) >= cutoff
    ]
    # Only what this run saw on the website: the 18 site fields, no tracking or history.
    on_website_now = [
        {k: v for k, v in row.items() if k != "_tracking"}
        for row in snapshot
        if row["_tracking"]["record_key"] in observed
    ]
    previous = con.execute(
        "SELECT started FROM runs WHERE id<? AND status='complete' ORDER BY id DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    readable, result_counts = run_files.build(
        snapshot,
        changes,
        observed,
        {row["_tracking"]["record_key"] for row in current},
        previous[0] if previous else None,
    )
    today_json, today_csv = write_today_files(settings, stamp, on_website_now)
    summary.update(
        today_files={"json": str(today_json), "csv": str(today_csv)},
        snapshot_records=len(snapshot),
        checked_distinct_records=len(observed),
        event_counts=dict(counts),
        changed_record_counts=record_counts,
        original_exports_overwritten=False,
        unverified_legacy_records=sum(
            not x["_tracking"]["source_verified"] for x in snapshot
        ),
        deadline_states=dict(
            Counter(x["_tracking"]["deadline_state"] for x in snapshot)
        ),
        listing_states=dict(Counter(x["_tracking"]["listing_state"] for x in snapshot)),
        rejected_rows=len(rejected),
        current_tenders=len(current),
        on_website_now=len(on_website_now),
        result_counts=result_counts,
        fresh_days=fresh_days,
        missing_with_upcoming_deadline=(
            None if missing_upcoming is None else len(missing_upcoming)
        ),
    )
    summary["review_warnings"] = review_warnings(
        con, run_id, summary, changes, records, missing_upcoming
    )
    write_json(folder / "summary.json", summary)
    write_rows(folder / "tenders_snapshot.json", snapshot)
    write_rows(folder / "current_tenders.json", current)
    write_rows(folder / "on_website_now.json", on_website_now)
    for name, rows in readable.items():
        write_rows(folder / name, rows)
    write_json(folder / "changes.json", changes)
    write_json(folder / "rejected_rows.json", rejected)
    write_json(folder / "review_missing_upcoming.json", missing_upcoming or [])
    issues = []
    for row in snapshot:
        flags = []
        if row["_tracking"]["deadline_state"] == "needs_review":
            flags.append("deadline_needs_review")
        if (
            row.get("tender_opening_date_iso")
            and row.get("bid_submission_closing_date_iso")
            and row["tender_opening_date_iso"] < row["bid_submission_closing_date_iso"]
        ):
            flags.append("opening_precedes_closing_source_verification_needed")
        if (
            row.get("e_published_date_iso")
            and row["e_published_date_iso"] > summary["finished_at"]
        ):
            flags.append("future_publication")
        url = urlsplit(row.get("title_link") or "")
        if (
            url.scheme not in ("http", "https")
            or not url.netloc
            or any(x.isspace() for x in url.netloc)
        ):
            flags.append("malformed_title_link")
        if flags:
            issues.append(
                {
                    "record_key": row["_tracking"]["record_key"],
                    "tender_id": row["tender_id"],
                    "flags": flags,
                }
            )
    write_json(folder / "quality_issues.json", issues)
    files = sorted(
        [p.name for p in folder.iterdir()]
        + ["run_manifest.json", "report.html", "checksums.json"]
    )
    write_json(
        folder / "run_manifest.json", manifest(con, run_id, summary, observed, files)
    )
    cells = []
    priority = {
        "deadline_brought_forward": 0,
        "deadline_extended": 1,
        "listing_missing": 2,
        "reappeared": 3,
        "field_changed": 4,
        "newly_discovered": 5,
        "legacy_record_verified": 9,
    }
    displayed_changes = sorted(
        changes, key=lambda item: (priority.get(item["event"], 6), item["id"])
    )
    for item in displayed_changes[:300]:
        cells.append(
            "<tr>"
            + "".join(
                "<td>" + escape(str(item.get(k) or "")) + "</td>"
                for k in (
                    "tender_id",
                    "title",
                    "event",
                    "field",
                    "old_value",
                    "new_value",
                )
            )
            + "</tr>"
        )
    review_cells = "".join(
        "<tr>"
        + "".join(
            "<td>" + escape(str(item.get(k) or "")) + "</td>"
            for k in (
                "tender_id",
                "title",
                "organisation_name",
                "bid_submission_closing_date_iso",
                "listing_state_before",
            )
        )
        + "</tr>"
        for item in (missing_upcoming or [])[:100]
    )
    review = (
        "<h2>Left the listing before the deadline</h2>"
        f"<p>{len(missing_upcoming):,} tender(s); first 100 shown. Possibly cancelled or withdrawn, "
        "not confirmed. Full list: review_missing_upcoming.json.</p>"
        "<table><thead><tr><th>ID</th><th>Title</th><th>Organisation</th><th>Closing date</th>"
        f"<th>State before</th></tr></thead><tbody>{review_cells}</tbody></table>"
        if missing_upcoming
        else ""
    )
    warning_items = "".join(
        f"<li><b>{escape(w['code'].replace('_', ' '))}</b>: {escape(w['message'])}</li>"
        for w in summary["review_warnings"]
    )
    metrics = "".join(
        f"<li>{escape(k.replace('_',' '))}: <b>{v}</b> tender(s)</li>"
        for k, v in record_counts.items()
    )
    guide = "".join(
        f'<tr><td><a href="{name}">{name}</a></td><td>{escape(text)}</td><td>{count}</td></tr>'
        for name, text, count in (
            ("new_tenders.json", "Seen for the first time in this run", result_counts["new"]),
            (
                "changed_tenders.json",
                "Dates or details changed (old and new value, size of date change)",
                result_counts["changed"],
            ),
            (
                "not_changed_data.json",
                "Checked on the site in this run; nothing changed",
                result_counts["not_changed"],
            ),
            (
                "deadline_passed.json",
                "Closing date passed since the last run (worked out from the clock)",
                result_counts["deadline_passed"],
            ),
            (
                "missing_and_reappeared.json",
                "Left the listing, or came back (full checks only)",
                result_counts["missing"] + result_counts["reappeared"],
            ),
            (
                "final_tenders.json",
                "Every tracked tender with its status; use this for LEAP",
                len(snapshot),
            ),
        )
    )
    coverage = escape(str(summary["coverage"]))
    instructions = (
        "This is a bounded quick check. Unchecked records retain their previous values. "
        "New publication discovery and deadline windows may be truncated by the page budget. "
        "Only a full check can reconcile absence."
        if summary["mode"] == "quick"
        else "All listing pages are targeted. Absence is reconciled only when the strict completeness checks pass."
    )
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>CPPP change report</title>
<style>body{{font:16px system-ui;margin:32px;color:#17263b}}table{{border-collapse:collapse;width:100%;font-size:13px;table-layout:fixed}}
td,th{{border:1px solid #ccd6e0;padding:9px;text-align:left;overflow-wrap:anywhere}}th{{background:#e8f0f9}}
.note{{padding:16px;background:#eef4fb}}.warn{{padding:16px;background:#fff4e0}}small{{color:#526276}}</style>
<h1>CPPP {escape(summary['mode'])} check — run {run_id}</h1>
<p>Status: <b>{escape(summary['status'])}</b> | Finished: {escape(summary['finished_at'])}</p>
<p class="note">{instructions}</p>
<h2>Which file to open</h2>
<table><colgroup><col style="width:28%"><col style="width:57%"><col style="width:15%"></colgroup>
<thead><tr><th>File</th><th>What is in it</th><th>Tenders</th></tr></thead><tbody>{guide}</tbody></table>
<p>Not checked in this run: <b>{result_counts['not_checked']:,}</b> tender(s); they keep their last known values.
The listing has no price column, so no price changes can be reported.</p>
<p>Coverage: <b>{coverage}</b>. Checked {len(observed):,} distinct records across {summary['pages_fetched']:,} saved pages.
Snapshot contains {len(snapshot):,} accumulated records, including unchecked historical records.
Rejected rows: <b>{len(rejected):,}</b>.</p>
<p>Absence reconciliation performed: <b>{summary['absence_reconciled']}</b>.
Cancellation confirmation is unavailable from these listing checks. Elapsed deadlines are computed locally.</p>
<p>Full baseline established: <b>{summary['has_full_baseline']}</b>.
Unverified legacy records: <b>{summary['unverified_legacy_records']:,}</b>.</p>
<p>Full check recommended now: <b>{summary['full_check_recommended']}</b>.
Last complete full check: {escape(str(summary['last_complete_full_check'] or 'none'))}.</p>
<p>Current tenders for LEAP (listed, deadline ahead, seen within {fresh_days} days): <b>{len(current):,}</b>.</p>
<p>{escape(summary.get('note',''))}</p>
<h2>Review warnings</h2><ul class="warn">{warning_items or '<li>None.</li>'}</ul>
<h2>Changes</h2><ul>{metrics or '<li>No recorded changes.</li>'}</ul>
<p>Counts below are field-level events; one tender can have several changes. Newly discovered means first seen in tracking,
not necessarily newly published. {len(changes):,} events in changes.json; first 300 shown here.</p>
<table><colgroup><col style="width:10%"><col style="width:28%"><col style="width:16%"><col style="width:12%">
<col style="width:17%"><col style="width:17%"></colgroup>
<thead><tr><th>ID</th><th>Title</th><th>Event</th><th>Field</th><th>Previous</th><th>New</th></tr></thead>
<tbody>{''.join(cells)}</tbody></table>{review}<h2>Files</h2>
<ul><li><a href="tenders_snapshot.json">Accumulated tender snapshot</a></li>
<li><a href="on_website_now.json">Only the tenders seen on the website in this run</a></li>
<li><a href="current_tenders.json">Current tenders for LEAP</a></li><li><a href="changes.json">Full technical event log</a></li>
<li><a href="summary.json">Run summary and coverage</a></li><li><a href="run_manifest.json">Run manifest (scope, versions, counts)</a></li>
<li><a href="quality_issues.json">Quality review flags</a></li><li><a href="rejected_rows.json">Rejected rows</a></li>
<li><a href="review_missing_upcoming.json">Left the listing before the deadline</a></li>
<li><a href="checksums.json">File checksums</a></li></ul>
<small>Earlier exports and run reports are preserved. Dates must be checked against source documents before bidding.</small></html>"""
    (folder / "report.html").write_text(html, encoding="utf-8")
    write_json(
        folder / "checksums.json",
        {
            "algorithm": "sha256",
            "files": {
                p.name: {
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    "bytes": p.stat().st_size,
                }
                for p in sorted(folder.iterdir())
            },
        },
    )
    if not save_folder:
        shutil.rmtree(folder, ignore_errors=True)
        return None
    update_latest(settings, run_id, summary, folder)
    return folder
