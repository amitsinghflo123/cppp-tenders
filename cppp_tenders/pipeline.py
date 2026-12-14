"""Jobs: crawl the listing, import saved pages, export JSON/CSV, show stats."""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from tqdm import tqdm

from . import db
from .client import BlockedError, CpppClient, CpppError
from .config import Settings
from .parser import FIELDS, ROWS_PER_PAGE, ParseError, page_address, parse_page

log = logging.getLogger(__name__)

COMPLETE_SHARE = 0.99  # a crawl must collect 99% of the site's total to count as complete
SAVED_FROM_RE = re.compile(r"<!--\s*saved from url=\(\d+\)(\S+)\s*-->")


def _store_page(con, result) -> dict[str, int]:
    counts = {"new": 0, "changed": 0, "same": 0}
    for row in result.rows:
        counts[db.upsert_tender(con, row)] += 1
    for p in result.problems:
        log.warning("skipped %s", p)
    return counts


def crawl(settings: Settings, max_pages: int | None = None, start_page: int = 1,
          fresh: bool = False, *, client=None) -> int:
    """Read every listing page into the database. Returns the sync_runs id.

    Raises BlockedError / CpppError / ParseError after logging the run as failed:
    a failure is never reported as "0 tenders".
    """
    con = db.connect(settings.db_path)
    run_id = db.start_run(con, "crawl")
    client = client if client is not None else CpppClient(settings)

    # resume after Ctrl+C: skip pages an unfinished crawl already read recently
    done: dict[int, str] = {}
    if not fresh and settings.resume_hours > 0:
        cutoff = (datetime.now(db.IST) - timedelta(hours=settings.resume_hours)).isoformat(timespec="seconds")
        done = {r["page"]: r["fetched_at"] for r in con.execute(
            "SELECT page, fetched_at FROM listing_pages WHERE fetched_at >= ?", (cutoff,))}
        if done:
            log.info("resuming: %d pages already read, skipping them (use --fresh to re-read)", len(done))
    else:
        con.execute("DELETE FROM listing_pages")
    crawl_since = min([db.now_ist(), *done.values()])

    total = expected_pages = None
    pages = rejected = 0
    totals = {"new": 0, "changed": 0, "same": 0}
    bar = tqdm(desc="CPPP pages", unit="page", dynamic_ncols=True)
    try:
        page = start_page
        while True:
            if expected_pages is not None and page > expected_pages:
                break
            if max_pages is not None and pages >= max_pages:
                break
            if page in done and expected_pages is not None:
                page += 1  # already read before the stop (counted on the bar at the start)
                continue
            url, html = client.get_page(page)
            scraped_at = db.now_ist()
            result = parse_page(html, url, scraped_at)
            if result.start != (page - 1) * ROWS_PER_PAGE and not (page == 1 and result.start == 1):
                raise ParseError(f"page {page} starts at row {result.start}, expected "
                                 f"{(page - 1) * ROWS_PER_PAGE}; page was not saved")
            total = result.total  # the site's count can move during a long crawl; keep the latest
            first = expected_pages is None
            expected_pages = math.ceil(total / ROWS_PER_PAGE)
            bar.total = expected_pages - start_page + 1
            if first and done:
                skipped = sum(1 for p in done if start_page <= p <= expected_pages and p != page)
                bar.update(skipped)
                log.info("resuming: %d of %d pages already read, %d to go",
                         skipped, bar.total, bar.total - skipped)
            for k, v in _store_page(con, result).items():
                totals[k] += v
            rejected += len(result.problems)
            # the page's tenders and its "done" mark are saved together, so a stop never
            # leaves a page half-recorded
            con.execute("INSERT OR REPLACE INTO listing_pages (page, fetched_at, rows) VALUES (?, ?, ?)",
                        (page, scraped_at, len(result.rows)))
            con.commit()
            pages += 1
            bar.update(1)
            bar.set_postfix(page=page, new=totals["new"], changed=totals["changed"],
                            same=totals["same"], skipped_rows=rejected)
            page += 1
    except (BlockedError, CpppError, ParseError, KeyboardInterrupt) as e:
        con.rollback()  # a page cut off half-way is read again on the next run
        stopped = isinstance(e, KeyboardInterrupt)
        note = (f"stopped with Ctrl+C after {pages} pages; run the same command again to continue"
                if stopped else str(e))
        db.finish_run(con, run_id, "stopped" if stopped else "failed", total, None, pages, note)
        con.close()
        raise
    finally:
        bar.close()

    collected = con.execute("SELECT COUNT(*) FROM tenders WHERE last_seen_at >= ?",
                            (crawl_since,)).fetchone()[0]
    summary = (f"new {totals['new']}, changed {totals['changed']}, unchanged {totals['same']}, "
               f"rows skipped {rejected}")
    full_crawl = max_pages is None and start_page == 1
    if full_crawl and total is not None and collected >= COMPLETE_SHARE * total:
        closed, unlisted = db.close_unseen(con, crawl_since)
        con.execute("DELETE FROM listing_pages")  # finished: the next run starts from page 1
        status, note = "success", f"{summary}; closed {closed}, unlisted {unlisted}"
    else:
        status = "partial"
        why = "test run (--max-pages / --start-page)" if not full_crawl else \
            f"only {collected} of {total} collected (< {COMPLETE_SHARE:.0%})"
        note = f"{summary}; {why}; nothing was closed"
    db.finish_run(con, run_id, status, total, collected, pages, note)
    log.info("crawl %s: site total %s, collected %s (%s)", status, total, collected, note)
    con.close()
    return run_id


def import_html(settings: Settings, paths: list[str]) -> int:
    """Parse listing pages saved from a browser (Ctrl+S). Never closes anything.
    Returns the number of tenders stored."""
    files: list[Path] = []
    for p in map(Path, paths):
        files.extend(sorted(p.glob("*.htm*")) if p.is_dir() else [p])
    con = db.connect(settings.db_path)
    run_id = db.start_run(con, "import")
    stored = rejected = 0
    totals = {"new": 0, "changed": 0, "same": 0}
    site_total = None
    for f in tqdm(files, desc="saved pages", unit="file"):
        html = f.read_text(encoding="utf-8", errors="replace")
        m = SAVED_FROM_RE.search(html)
        source = m.group(1) if m else page_address(html)
        if not source:
            log.warning("%s: page address not found in the file; source_page will be empty", f.name)
        captured = datetime.fromtimestamp(f.stat().st_mtime, db.IST).isoformat(timespec="seconds")
        try:
            result = parse_page(html, source or "https://gem.gov.in/cppp", captured)
        except (BlockedError, ParseError) as e:
            log.error("%s: %s", f.name, e)
            continue
        if not source:
            for row in result.rows:
                row["source_page"] = None
        for k, v in _store_page(con, result).items():
            totals[k] += v
        stored += len(result.rows)
        rejected += len(result.problems)
        site_total = result.total
        con.commit()
    db.finish_run(con, run_id, "partial", site_total, stored, len(files),
                  f"import of saved pages: new {totals['new']}, changed {totals['changed']}, "
                  f"unchanged {totals['same']}, rows skipped {rejected}; nothing was closed")
    con.close()
    return stored


def _atomic_write(path: Path, write) -> None:
    part = path.with_name(path.name + ".part")
    with open(part, "w", encoding="utf-8-sig" if path.suffix == ".csv" else "utf-8", newline="") as fh:
        write(fh)
    os.replace(part, path)


def export(settings: Settings, include_all: bool = False) -> tuple[Path, Path]:
    """Write tenders to cppp_tenders.json and cppp_tenders.csv (same columns, same order).
    By default only tenders still listed; --all adds closed/unlisted ones plus a status column."""
    con = db.connect(settings.db_path)
    cols = FIELDS + (["status"] if include_all else [])
    where = "" if include_all else "WHERE status='active'"
    rows = [{c: r[c] for c in cols} for r in con.execute(
        f"SELECT * FROM tenders {where} ORDER BY bid_submission_closing_date_iso, tender_id")]
    con.close()

    json_path = settings.export_dir / "cppp_tenders.json"
    csv_path = settings.export_dir / "cppp_tenders.csv"
    def write_json(fh):
        # one tender per line (row format), still a valid JSON list
        fh.write("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n"
                 if rows else "[]\n")

    _atomic_write(json_path, write_json)

    def write_csv(fh):
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    _atomic_write(csv_path, write_csv)
    log.info("exported %d tenders", len(rows))
    return json_path, csv_path


def stats(settings: Settings) -> str:
    con = db.connect(settings.db_path)
    lines = ["Tenders by status:"]
    for r in con.execute("SELECT status, COUNT(*) n FROM tenders GROUP BY status ORDER BY status"):
        lines.append(f"  {r['status']:<10} {r['n']}")
    lines.append("\nRecent runs:")
    for r in con.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 5"):
        lines.append(f"  #{r['id']} {r['kind']:<6} {r['started_at']} {r['status']:<8} "
                     f"expected={r['expected']} collected={r['collected']} pages={r['pages']}  {r['note'] or ''}")
    con.close()
    return "\n".join(lines)
