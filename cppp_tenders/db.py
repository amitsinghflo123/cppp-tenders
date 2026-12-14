"""SQLite storage (plain SQL, so it can move to Postgres later)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .parser import FIELDS, META_FIELDS

IST = timezone(timedelta(hours=5, minutes=30))

DATA_FIELDS = [f for f in FIELDS if f not in META_FIELDS and f != "tender_id"]
INTEGER_FIELDS = {"page_number"}


def _col_type(f: str) -> str:
    return "INTEGER" if f in INTEGER_FIELDS else "TEXT"


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS tenders (
    tender_id TEXT PRIMARY KEY,
    {", ".join(f"{f} {_col_type(f)}" for f in FIELDS if f != "tender_id")},
    status TEXT NOT NULL DEFAULT 'active',      -- active | closed | unlisted
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tenders_status ON tenders(status);

CREATE TABLE IF NOT EXISTS tender_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tender_id TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT
);
CREATE INDEX IF NOT EXISTS tender_changes_id ON tender_changes(tender_id);

-- resume support: when each listing page was last read
CREATE TABLE IF NOT EXISTS listing_pages (
    page INTEGER PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    rows INTEGER NOT NULL
);

-- audit of every run: what the site said it had vs what we collected
CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',     -- running | success | partial | stopped | failed
    expected INTEGER,
    collected INTEGER,
    pages INTEGER,
    note TEXT
);
"""


def now_ist() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # auto-migration: add output columns introduced after the database was created
    have = {r["name"] for r in con.execute("PRAGMA table_info(tenders)")}
    for f in FIELDS:
        if f not in have:
            con.execute(f"ALTER TABLE tenders ADD COLUMN {f} {_col_type(f)}")
    return con


def content_hash(row: dict) -> str:
    data = {f: row.get(f) for f in DATA_FIELDS}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def upsert_tender(con: sqlite3.Connection, row: dict) -> str:
    """Insert or update one tender. Returns 'new', 'changed' or 'same'.
    Every changed field is recorded in tender_changes."""
    h = content_hash(row)
    seen = row["scraped_at"]
    old = con.execute("SELECT * FROM tenders WHERE tender_id=?", (row["tender_id"],)).fetchone()
    if old is None:
        cols = FIELDS + ["status", "first_seen_at", "last_seen_at", "content_hash"]
        vals = [row.get(f) for f in FIELDS] + ["active", seen, seen, h]
        con.execute(f"INSERT INTO tenders ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    vals)
        return "new"
    if old["status"] != "active":
        con.execute("INSERT INTO tender_changes (tender_id, changed_at, field, old_value, new_value) "
                    "VALUES (?, ?, 'status', ?, 'active')", (row["tender_id"], seen, old["status"]))
    changed = old["content_hash"] != h
    if changed:
        for f in DATA_FIELDS:
            if old[f] != row.get(f):
                con.execute(
                    "INSERT INTO tender_changes (tender_id, changed_at, field, old_value, new_value) "
                    "VALUES (?, ?, ?, ?, ?)", (row["tender_id"], seen, f, old[f], row.get(f)))
    sets = ", ".join(f"{f}=?" for f in FIELDS if f != "tender_id")
    con.execute(
        f"UPDATE tenders SET {sets}, status='active', last_seen_at=?, content_hash=? WHERE tender_id=?",
        [row.get(f) for f in FIELDS if f != "tender_id"] + [seen, h, row["tender_id"]])
    return "changed" if changed else "same"


def close_unseen(con: sqlite3.Connection, seen_since: str) -> tuple[int, int]:
    """After a COMPLETE crawl: active tenders not seen since `seen_since` are gone from the list.
    Closing date passed -> 'closed', otherwise 'unlisted'. Returns (closed, unlisted)."""
    now = now_ist()
    counts = {"closed": 0, "unlisted": 0}
    for r in con.execute("SELECT tender_id, bid_submission_closing_date_iso FROM tenders "
                         "WHERE status='active' AND last_seen_at < ?", (seen_since,)).fetchall():
        end = r["bid_submission_closing_date_iso"]
        new = "closed" if end and datetime.fromisoformat(end) <= datetime.fromisoformat(now) else "unlisted"
        con.execute("UPDATE tenders SET status=? WHERE tender_id=?", (new, r["tender_id"]))
        con.execute("INSERT INTO tender_changes (tender_id, changed_at, field, old_value, new_value) "
                    "VALUES (?, ?, 'status', 'active', ?)", (r["tender_id"], now, new))
        counts[new] += 1
    return counts["closed"], counts["unlisted"]


def start_run(con: sqlite3.Connection, kind: str) -> int:
    cur = con.execute("INSERT INTO sync_runs (kind, started_at) VALUES (?, ?)", (kind, now_ist()))
    con.commit()
    return cur.lastrowid


def finish_run(con: sqlite3.Connection, run_id: int, status: str, expected: int | None,
               collected: int | None, pages: int | None, note: str = "") -> None:
    con.execute("UPDATE sync_runs SET finished_at=?, status=?, expected=?, collected=?, pages=?, note=? "
                "WHERE id=?", (now_ist(), status, expected, collected, pages, note, run_id))
    con.commit()
