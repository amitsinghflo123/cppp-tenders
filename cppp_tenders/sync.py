"""Quick and full listing checks with persistent progress and immutable reports."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
import math
import sys

from tqdm import tqdm

from . import db, tracking
from .browser import BrowserClient
from .client import CpppError, BlockedError
from .parser import PageResult, ParseError, ROWS_PER_PAGE, parse_page
from .sync_reports import write_report

log = logging.getLogger(__name__)

# A safe full check still makes no absence decisions when more than this share of
# tenders with an upcoming deadline would disappear at once (likely an identity or
# site-format change, not real withdrawals). Small counts never trip it.
MISSING_LIMIT_PCT = 5.0
MASS_MISSING_MIN = 20


class Check:
    def __init__(self, con, run_id, client, as_of):
        self.con, self.run_id, self.client, self.as_of = con, run_id, client, as_of
        self.network_requests = 0
        saved = con.execute(
            "SELECT COUNT(*) FROM pages WHERE run_id=?", (run_id,)
        ).fetchone()[0]
        self.saved_before = saved
        self.bar = tqdm(
            desc="CPPP check",
            unit="page",
            dynamic_ncols=True,
            initial=saved,
            file=sys.stdout,
        )

    def close(self):
        self.bar.close()

    def fetch(self, lane, page, order, direction, field=None):
        cached = self.con.execute(
            "SELECT * FROM pages WHERE run_id=? AND lane=? AND page=?",
            (self.run_id, lane, page),
        ).fetchone()
        if cached:
            rows = [
                json.loads(r[0])
                for r in self.con.execute(
                    "SELECT data FROM observations WHERE run_id=? AND lane=? AND page=? ORDER BY rowid",
                    (self.run_id, lane, page),
                )
            ]
            return PageResult(
                cached["total"],
                (page - 1) * ROWS_PER_PAGE,
                rows,
                ["previously rejected row"] * cached["problems"],
            )
        self.network_requests += 1
        url, html = self.client.get_listing(page, order, direction)
        at = db.now_ist()
        result = parse_page(html, url, at)
        if result.start != (page - 1) * ROWS_PER_PAGE and not (
            page == 1 and result.start == 1
        ):
            raise ParseError(
                f"Expected page {page}; got start row {result.start}. Nothing on this page was saved."
            )
        values = [r.get(field) for r in result.rows] if field else []
        if field:
            try:
                dates = [datetime.fromisoformat(v) for v in values]
            except (ValueError, TypeError) as exc:
                raise ParseError(
                    f"Cannot trust {order} ordering: invalid dates on page {page}."
                ) from exc
            if dates != sorted(dates, reverse=direction == "desc"):
                raise ParseError(
                    f"The site did not return sorted {order} values on page {page}."
                )
            previous = self.con.execute(
                "SELECT last_date FROM pages WHERE run_id=? AND lane=? AND page<? "
                "ORDER BY page DESC LIMIT 1",
                (self.run_id, lane, page),
            ).fetchone()
            following = self.con.execute(
                "SELECT first_date FROM pages WHERE run_id=? AND lane=? AND page>? "
                "ORDER BY page LIMIT 1",
                (self.run_id, lane, page),
            ).fetchone()
            for a, b in [
                (previous[0] if previous else None, values[0] if values else None),
                (values[-1] if values else None, following[0] if following else None),
            ]:
                if (
                    a
                    and b
                    and (
                        (direction == "asc" and a > b)
                        or (direction == "desc" and a < b)
                    )
                ):
                    raise ParseError(
                        f"{order} ordering changed between pages. Retry a new check."
                    )
        # Rows, change events, observations and checkpoint commit together.
        try:
            for row in result.rows:
                key = tracking.upsert(
                    self.con, self.run_id, row, datetime.fromisoformat(at)
                )
                other = self.con.execute(
                    "SELECT data FROM observations WHERE run_id=? AND lane=? AND record_key=? LIMIT 1",
                    (self.run_id, lane, key),
                ).fetchone()
                if other:
                    prior = json.loads(other[0])
                    if any(
                        prior.get(f) != row.get(f)
                        for f in ("title", "ref_no", "organisation_name", "title_link")
                    ):
                        raise ParseError(
                            "Two different identities matched the same internal key during this pass; "
                            "collection stopped to avoid overwriting a tender."
                        )
                self.con.execute(
                    "INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?)",
                    (self.run_id, lane, page, key, json.dumps(row, ensure_ascii=False)),
                )
            for detail in result.problems:
                self.con.execute(
                    "INSERT INTO rejections VALUES (?,?,?,?)",
                    (self.run_id, lane, page, detail),
                )
            self.con.execute(
                "INSERT INTO pages VALUES (?,?,?,?,?,?,?,?)",
                (
                    self.run_id,
                    lane,
                    page,
                    result.total,
                    len(result.rows),
                    len(result.problems),
                    values[0] if values else None,
                    values[-1] if values else None,
                ),
            )
            self.con.commit()
        except BaseException:
            self.con.rollback()
            raise
        self.bar.update(1)
        self.bar.set_postfix(
            phase={"new_publications": "new", "upcoming": "due", "all": "full"}[lane],
            page=page,
        )
        return result

    def full(self, max_pages=None):
        first = self.fetch("all", 1, "tid", "desc")
        total = first.total
        pages = max(1, math.ceil(total / ROWS_PER_PAGE))
        self.bar.total = min(pages, max_pages) if max_pages else pages
        self.bar.refresh()
        for page in range(2, pages + 1):
            if max_pages is not None and page > max_pages:
                break
            self.fetch("all", page, "tid", "desc")
        checkpoints = self.con.execute(
            "SELECT * FROM pages WHERE run_id=? AND lane='all'", (self.run_id,)
        ).fetchall()
        unique = self.con.execute(
            "SELECT COUNT(DISTINCT record_key) FROM observations WHERE run_id=?",
            (self.run_id,),
        ).fetchone()[0]
        rows_ok = all(
            r["row_count"]
            == min(ROWS_PER_PAGE, max(0, total - (r["page"] - 1) * ROWS_PER_PAGE))
            and not r["problems"]
            for r in checkpoints
        )
        safe = (
            total > 0
            and max_pages is None
            and len(checkpoints) == pages
            and all(r["total"] == total for r in checkpoints)
            and rows_ok
            and unique == total
        )
        return {
            "expected_site_total": total,
            "expected_pages": pages,
            "coverage": "whole listing" if safe else "incomplete full check",
            "absence_reconciled": safe,
            "status": "complete" if safe else "partial",
            "note": (
                "All pages and distinct records reconciled."
                if safe
                else "No absence decisions: page coverage, stable totals, row counts or distinct-record count did not reconcile exactly."
            ),
        }

    def quick(self, days, pages_per_pass, since):
        publication = "e_published_date_iso"
        discovery_complete = False
        for page in range(1, pages_per_pass + 1):
            result = self.fetch("new_publications", page, "pdate", "desc", publication)
            if (
                not result.rows
                or datetime.fromisoformat(result.rows[-1][publication]) < since
                or page * 10 >= result.total
            ):
                discovery_complete = True
                break
        closing = "bid_submission_closing_date_iso"
        first = self.fetch("upcoming", 1, "cdate", "asc", closing)
        total = first.total
        last = max(1, math.ceil(total / 10))
        # Binary search bypasses expired rows without downloading every earlier page.
        low, high = 1, last
        while low < high:
            middle = (low + high) // 2
            result = self.fetch("upcoming", middle, "cdate", "asc", closing)
            if not result.rows:
                raise ParseError(
                    "Cannot locate upcoming deadlines: an expected listing page is empty."
                )
            if datetime.fromisoformat(result.rows[-1][closing]) < self.as_of:
                low = middle + 1
            else:
                high = middle
        deadline_complete = False
        end = self.as_of + timedelta(days=days)
        for page in range(low, min(last + 1, low + pages_per_pass)):
            result = self.fetch("upcoming", page, "cdate", "asc", closing)
            if (
                not result.rows
                or datetime.fromisoformat(result.rows[-1][closing]) > end
                or page == last
            ):
                deadline_complete = True
                break
        return {
            "expected_site_total": total,
            "coverage": "selected pages only; not a full listing reconciliation",
            "absence_reconciled": False,
            "status": "complete",
            "publication_since": since.isoformat(),
            "deadline_window_end": end.isoformat(),
            "publication_window_complete": discovery_complete,
            "deadline_window_complete": deadline_complete,
            "note": "Quick pass finished. Page budgets may leave part of either window unchecked. "
            "Sorting is checked on every downloaded page; offset pagination may still shift. "
            "This pass does not establish that every new tender was found.",
        }


def run(
    settings,
    mode,
    *,
    resume=False,
    days=30,
    pages_per_pass=25,
    lookback_days=14,
    max_pages=None,
    fresh_days=10,
    missing_limit_pct=MISSING_LIMIT_PCT,
    browser="msedge",
    interactive=True,
    client_factory=None,
    save_run_folder=True,
):
    """Return (exit_code, report_folder). All artifacts are new files, including on resume.

    report_folder is None when save_run_folder is False (only today's JSON/CSV are saved).
    """
    config = {
        "days": days,
        "pages_per_pass": pages_per_pass,
        "lookback_days": lookback_days,
        "max_pages": max_pages,
        "fresh_days": fresh_days,
        "missing_limit_pct": missing_limit_pct,
        "browser": browser,
    }
    factory = client_factory or (lambda: BrowserClient(settings, browser, interactive))
    with tracking.locked(settings.data_dir):
        tracking.backup_legacy(settings)
        con = tracking.connect(settings)
        check = None
        try:
            tracking.check_identity_version(con)
            tracking.seed(con, settings)
            now = datetime.fromisoformat(db.now_ist())
            if resume:
                previous = con.execute(
                    "SELECT * FROM runs WHERE mode=? AND status IN ('running','stopped','failed','partial') "
                    "ORDER BY id DESC LIMIT 1",
                    (mode,),
                ).fetchone()
                if previous is None:
                    raise CpppError(
                        f"No unfinished {mode} check to resume. Run without --resume."
                    )
                if (
                    con.execute("SELECT MAX(id) FROM runs").fetchone()[0]
                    != previous["id"]
                ):
                    raise CpppError(
                        "A newer check has already started. Start a new check instead of resuming older data."
                    )
                if now - datetime.fromisoformat(previous["started"]) > timedelta(
                    hours=24
                ):
                    raise CpppError(
                        "Progress is over 24 hours old. Start a new check without --resume."
                    )
                run_id = previous["id"]
                # Runs saved before these settings existed get today's defaults.
                config = {
                    "fresh_days": fresh_days,
                    "missing_limit_pct": missing_limit_pct,
                    **json.loads(previous["config"]),
                }
                as_of = datetime.fromisoformat(previous["started"])
                con.execute(
                    "UPDATE runs SET status='running',finished=NULL WHERE id=?",
                    (run_id,),
                )
            else:
                as_of = now
                latest = con.execute(
                    "SELECT started,summary FROM runs WHERE status='complete' ORDER BY id DESC"
                ).fetchall()
                since = now - timedelta(days=lookback_days)
                for prior in latest:
                    info = json.loads(prior["summary"] or "{}")
                    if info.get("publication_window_complete") or info.get(
                        "absence_reconciled"
                    ):
                        since = min(
                            since,
                            datetime.fromisoformat(prior["started"])
                            - timedelta(days=1),
                        )
                        break
                config["since"] = since.isoformat()
                cursor = con.execute(
                    "INSERT INTO runs(mode,started,status,config) VALUES (?,?,'running',?)",
                    (mode, as_of.isoformat(), json.dumps(config)),
                )
                run_id = cursor.lastrowid
            con.commit()
            summary = {
                "run_id": run_id,
                "mode": mode,
                "started_at": as_of.isoformat(),
                "config": config,
                "status": "failed",
                "coverage": "partial; interrupted before planned coverage completed",
                "absence_reconciled": False,
                "note": "",
            }
            code = 0
            missing_upcoming = None
            log.info(
                "%s check #%d: %s",
                mode,
                run_id,
                "resuming saved pages" if resume else "new collection",
            )
            try:
                with factory() as client:
                    check = Check(con, run_id, client, as_of)
                    if mode == "full":
                        summary.update(check.full(config["max_pages"]))
                    else:
                        summary.update(
                            check.quick(
                                config["days"],
                                config["pages_per_pass"],
                                datetime.fromisoformat(config["since"]),
                            )
                        )
                evaluated = datetime.fromisoformat(db.now_ist())
                if summary["absence_reconciled"]:
                    missing_upcoming, upcoming = tracking.unseen_upcoming(
                        con, run_id, evaluated
                    )
                    share = 100 * len(missing_upcoming) / upcoming if upcoming else 0
                    limit = config["missing_limit_pct"]
                    if len(missing_upcoming) >= MASS_MISSING_MIN and share > limit:
                        summary.update(
                            status="needs_review",
                            absence_reconciled=False,
                            note=f"{len(missing_upcoming):,} of {upcoming:,} tenders with an upcoming "
                            f"deadline ({share:.1f}%) were not found, above the {limit:g}% safety "
                            "limit. No tender was marked missing. Review "
                            "review_missing_upcoming.json; if the list is genuine, run full-check "
                            "again with a higher --missing-limit-pct.",
                        )
                # Updating states and finalizing the run are transactional.
                tracking.reconcile(
                    con, run_id, summary["absence_reconciled"], evaluated
                )
                if summary["absence_reconciled"]:
                    con.execute(
                        "INSERT OR REPLACE INTO metadata VALUES ('full_baseline',?)",
                        (str(run_id),),
                    )
                if summary["status"] in ("partial", "needs_review"):
                    code = 2
            except KeyboardInterrupt:
                con.rollback()
                missing_upcoming = None
                summary.update(
                    status="stopped",
                    absence_reconciled=False,
                    note="Stopped by user. Use --resume within 24 hours.",
                )
                code = 130
            except Exception as exc:
                con.rollback()
                missing_upcoming = None
                summary.update(status="failed", absence_reconciled=False, note=str(exc))
                code = 3 if isinstance(exc, BlockedError) else 2
                log.error(
                    "%s check failed: %s",
                    mode,
                    exc,
                    exc_info=not isinstance(exc, (CpppError, ParseError)),
                )
            finally:
                if check:
                    check.close()
            summary["finished_at"] = db.now_ist()
            summary["pages_fetched"] = con.execute(
                "SELECT COUNT(*) FROM pages WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            summary["network_requests_this_attempt"] = (
                check.network_requests if check else 0
            )
            summary["pages_saved_before_this_attempt"] = (
                check.saved_before if check else summary["pages_fetched"]
            )
            summary["has_full_baseline"] = bool(
                con.execute(
                    "SELECT 1 FROM metadata WHERE name='full_baseline'"
                ).fetchone()
            )
            baseline = con.execute(
                "SELECT finished FROM runs WHERE mode='full' AND status='complete' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            last_full = (
                summary["finished_at"]
                if summary["absence_reconciled"]
                else (baseline[0] if baseline else None)
            )
            summary["last_complete_full_check"] = last_full
            summary["full_check_recommended"] = (
                last_full is None
                or datetime.fromisoformat(summary["finished_at"])
                - datetime.fromisoformat(last_full)
                >= timedelta(days=28)
            )
            folder = write_report(
                con, settings, run_id, summary, missing_upcoming, save_run_folder
            )
            con.execute(
                "UPDATE runs SET status=?,finished=?,summary=? WHERE id=?",
                (
                    summary["status"],
                    summary["finished_at"],
                    json.dumps(summary),
                    run_id,
                ),
            )
            con.commit()
            return code, folder
        finally:
            if con.in_transaction:
                con.rollback()
            con.close()


def last_summary(settings):
    """Summary of the newest finished run, read from tracking.db (no run folder needed)."""
    import sqlite3

    path = (settings.data_dir / "tracking.db").resolve()
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT summary FROM runs WHERE summary IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    return json.loads(row[0])
