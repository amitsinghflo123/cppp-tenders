"""Versioned sync state. The original tenders.db and export files are read-only inputs."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
import re
import sqlite3
from urllib.parse import urlsplit

from . import db
from .client import CpppError
from .parser import FIELDS, META_FIELDS

# Raise when identity() changes. A database built with another rule is refused,
# because its keys would no longer match and every tender would look new/missing.
IDENTITY_VERSION = "1"

# Lifecycle columns added after the first release; older databases gain them once.
LIFECYCLE_COLUMNS = {
    "first_seen_run_id": "INTEGER",
    "last_seen_run_id": "INTEGER",
    "last_evaluated_run_id": "INTEGER",
    "first_missing_at": "TEXT",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
 record_key TEXT PRIMARY KEY, source TEXT NOT NULL, tender_id TEXT NOT NULL,
 organisation TEXT NOT NULL, reference TEXT NOT NULL, data TEXT NOT NULL,
 listing_state TEXT NOT NULL, deadline_state TEXT NOT NULL,
 first_seen TEXT NOT NULL, last_verified TEXT NOT NULL, verified INTEGER NOT NULL,
 missing_scans INTEGER NOT NULL DEFAULT 0,
 first_seen_run_id INTEGER, last_seen_run_id INTEGER, last_evaluated_run_id INTEGER,
 first_missing_at TEXT
);
CREATE TABLE IF NOT EXISTS rejections (
 run_id INTEGER NOT NULL, lane TEXT NOT NULL, page INTEGER NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_id ON records(source,tender_id);
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY, mode TEXT NOT NULL, started TEXT NOT NULL, finished TEXT,
 status TEXT NOT NULL, config TEXT NOT NULL, summary TEXT
);
CREATE TABLE IF NOT EXISTS pages (
 run_id INTEGER NOT NULL, lane TEXT NOT NULL, page INTEGER NOT NULL,
 total INTEGER NOT NULL, row_count INTEGER NOT NULL, problems INTEGER NOT NULL,
 first_date TEXT, last_date TEXT, PRIMARY KEY(run_id,lane,page)
);
CREATE TABLE IF NOT EXISTS observations (
 run_id INTEGER NOT NULL, lane TEXT NOT NULL, page INTEGER NOT NULL,
 record_key TEXT NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(run_id,lane,page,record_key)
);
CREATE INDEX IF NOT EXISTS observed_record ON observations(run_id,lane,record_key);
CREATE TABLE IF NOT EXISTS changes (
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, record_key TEXT NOT NULL,
 event TEXT NOT NULL, field TEXT, old_value TEXT, new_value TEXT, detected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def normalized(value):
    return re.sub(r"\s+", " ", value or "").strip().casefold()


def identity(row):
    source = (
        (urlsplit(row.get("title_link") or "").hostname or "unknown")
        .lower()
        .removeprefix("www.")
    )
    pieces = [
        source,
        normalized(row["tender_id"]),
        normalized(row.get("organisation_name")),
        normalized(row.get("ref_no")),
    ]
    key = hashlib.sha256(json.dumps(pieces, ensure_ascii=False).encode()).hexdigest()
    return key, *pieces


def deadline_state(row, now):
    try:
        end = datetime.fromisoformat(row["bid_submission_closing_date_iso"])
        if end.utcoffset() != db.IST.utcoffset(None) or end.year > now.year + 2:
            return "needs_review"
        return "elapsed" if end <= now else "upcoming"
    except (ValueError, TypeError, KeyError):
        return "needs_review"


@contextmanager
def locked(data_dir):
    """OS-released lock prevents two sync jobs modifying the same tracking database."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "sync.lock").open("a+b") as handle:
        handle.seek(0)
        handle.write(b"0")
        handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CpppError(
                "Another quick/full check is already running in this data folder."
            ) from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def connect(settings):
    con = sqlite3.connect(settings.data_dir / "tracking.db")
    con.row_factory = sqlite3.Row
    have = {r["name"] for r in con.execute("PRAGMA table_info(records)")}
    if have and not set(LIFECYCLE_COLUMNS) <= have:
        # Copy the database once before its schema changes; never overwrite the copy.
        target = settings.data_dir / "backups" / "before_lifecycle_columns" / "tracking.db"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            copy = sqlite3.connect(target)
            try:
                con.backup(copy)
            finally:
                copy.close()
    con.executescript(SCHEMA)
    for name, kind in LIFECYCLE_COLUMNS.items():
        if have and name not in have:
            con.execute(f"ALTER TABLE records ADD COLUMN {name} {kind}")
    con.commit()
    return con


def check_identity_version(con):
    saved = con.execute(
        "SELECT value FROM metadata WHERE name='identity_version'"
    ).fetchone()
    if saved is None:
        con.execute(
            "INSERT INTO metadata VALUES ('identity_version',?)", (IDENTITY_VERSION,)
        )
        con.commit()
    elif saved[0] != IDENTITY_VERSION:
        raise CpppError(
            f"tracking.db uses identity rule version {saved[0]}, but this program uses "
            f"version {IDENTITY_VERSION}. Running now would make every tender look new or "
            "missing. Nothing was changed; the database needs a reviewed migration first."
        )


def observed_keys(con, run_id):
    return {
        r[0]
        for r in con.execute(
            "SELECT DISTINCT record_key FROM observations WHERE run_id=?", (run_id,)
        )
    }


def seed(con, settings):
    if con.execute("SELECT 1 FROM metadata WHERE name='seeded'").fetchone():
        return
    source = settings.export_dir / "cppp_tenders.json"
    rows = json.loads(source.read_text(encoding="utf-8")) if source.exists() else []
    now = datetime.fromisoformat(db.now_ist())
    for row in rows:
        key, host, tid, org, ref = identity(row)
        at = row.get("scraped_at") or now.isoformat()
        # Legacy rows have no run id: they come from the old export, not a check.
        con.execute(
            "INSERT OR IGNORE INTO records(record_key,source,tender_id,organisation,reference,"
            "data,listing_state,deadline_state,first_seen,last_verified,verified,missing_scans) "
            "VALUES (?,?,?,?,?,?,'unverified_legacy',?,?,?,0,0)",
            (
                key,
                host,
                tid,
                org,
                ref,
                json.dumps(row, ensure_ascii=False),
                deadline_state(row, now),
                at,
                at,
            ),
        )
    con.execute("INSERT INTO metadata VALUES ('seeded',?)", (str(len(rows)),))
    con.commit()


def event(con, run_id, key, kind, field=None, old=None, new=None):
    con.execute(
        "INSERT INTO changes(run_id,record_key,event,field,old_value,new_value,detected_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (run_id, key, kind, field, old, new, db.now_ist()),
    )


def upsert(con, run_id, row, now):
    key, host, tid, org, ref = identity(row)
    old = con.execute("SELECT * FROM records WHERE record_key=?", (key,)).fetchone()
    # Only reconcile a changed reference/buyer for a strong source-local ID, and
    # only when another identifying field agrees. Weak IDs (1, 2000) never merge.
    if old is None and re.fullmatch(
        r"(?:\d{6,}|\d{4}_[A-Za-z0-9]+_\d+_\d+)", row["tender_id"]
    ):
        candidates = con.execute(
            "SELECT * FROM records WHERE source=? AND tender_id=?", (host, tid)
        ).fetchall()
        if len(candidates) == 1 and (
            candidates[0]["organisation"] == org or candidates[0]["reference"] == ref
        ):
            old = candidates[0]
            key = old["record_key"]
    data = json.dumps(row, ensure_ascii=False)
    state = deadline_state(row, now)
    if old is None:
        con.execute(
            "INSERT INTO records(record_key,source,tender_id,organisation,reference,data,"
            "listing_state,deadline_state,first_seen,last_verified,verified,missing_scans,"
            "first_seen_run_id,last_seen_run_id) VALUES (?,?,?,?,?,?,'listed',?,?,?,1,0,?,?)",
            (
                key,
                host,
                tid,
                org,
                ref,
                data,
                state,
                now.isoformat(),
                now.isoformat(),
                run_id,
                run_id,
            ),
        )
        event(con, run_id, key, "newly_discovered")
    else:
        previous = json.loads(old["data"])
        for field in FIELDS:
            if field in META_FIELDS or field == "title_ref_tender_id":
                continue
            if previous.get(field) == row.get(field):
                continue
            kind = "field_changed"
            if field == "bid_submission_closing_date_iso":
                try:
                    a, b = datetime.fromisoformat(
                        previous[field]
                    ), datetime.fromisoformat(row[field])
                    kind = "deadline_extended" if b > a else "deadline_brought_forward"
                except (ValueError, TypeError):
                    kind = "deadline_changed"
            event(con, run_id, key, kind, field, previous.get(field), row.get(field))
        if old["listing_state"] in ("missing_unconfirmed", "absent"):
            event(
                con,
                run_id,
                key,
                "reappeared",
                "listing_state",
                old["listing_state"],
                "listed",
            )
        elif not old["verified"]:
            event(con, run_id, key, "legacy_record_verified")
        if old["deadline_state"] != state:
            event(
                con,
                run_id,
                key,
                "deadline_state_changed",
                "deadline_state",
                old["deadline_state"],
                state,
            )
        con.execute(
            "UPDATE records SET organisation=?,reference=?,data=?,listing_state='listed', "
            "deadline_state=?,last_verified=?,verified=1,missing_scans=0,"
            "last_seen_run_id=?,first_missing_at=NULL WHERE record_key=?",
            (org, ref, data, state, now.isoformat(), run_id, key),
        )
    return key


def unseen_upcoming(con, run_id, now):
    """Before reconciling a full check: (records it would mark missing although their
    deadline is still upcoming, number of not-absent records with an upcoming deadline)."""
    observed = observed_keys(con, run_id)
    missing, upcoming = [], 0
    for record in con.execute("SELECT * FROM records WHERE listing_state!='absent'"):
        row = json.loads(record["data"])
        if deadline_state(row, now) != "upcoming":
            continue
        upcoming += 1
        if record["record_key"] not in observed:
            missing.append(
                {
                    "record_key": record["record_key"],
                    "listing_state_before": record["listing_state"],
                    "last_verified": record["last_verified"],
                    **{
                        f: row.get(f)
                        for f in (
                            "tender_id",
                            "title",
                            "ref_no",
                            "organisation_name",
                            "bid_submission_closing_date_iso",
                            "title_link",
                        )
                    },
                }
            )
    return missing, upcoming


def reconcile(con, run_id, safe, now):
    observed = observed_keys(con, run_id)
    if safe:
        con.execute("UPDATE records SET last_evaluated_run_id=?", (run_id,))
    for record in con.execute("SELECT * FROM records").fetchall():
        key = record["record_key"]
        state = deadline_state(json.loads(record["data"]), now)
        if state != record["deadline_state"]:
            event(
                con,
                run_id,
                key,
                "deadline_state_changed",
                "deadline_state",
                record["deadline_state"],
                state,
            )
            con.execute(
                "UPDATE records SET deadline_state=? WHERE record_key=?", (state, key)
            )
        if safe and key not in observed:
            count = record["missing_scans"] + 1
            listing = "absent" if count >= 2 else "missing_unconfirmed"
            if listing != record["listing_state"]:
                event(
                    con,
                    run_id,
                    key,
                    "listing_missing",
                    "listing_state",
                    record["listing_state"],
                    listing,
                )
            con.execute(
                "UPDATE records SET listing_state=?,missing_scans=?,"
                "first_missing_at=COALESCE(first_missing_at,?) WHERE record_key=?",
                (listing, count, now.isoformat(), key),
            )


def backup_legacy(settings):
    marker = settings.data_dir / "backups" / "before_tracking"
    if (marker / "complete").exists():
        return
    marker.mkdir(parents=True, exist_ok=True)
    if settings.db_path.exists() and not (marker / "tenders.db").exists():
        with sqlite3.connect(
            settings.db_path.resolve().as_uri() + "?mode=ro", uri=True
        ) as source:
            with sqlite3.connect(marker / "tenders.db") as target:
                source.backup(target)
    original = settings.export_dir / "cppp_tenders.json"
    if original.exists() and not (marker / "cppp_tenders.json").exists():
        # Exclusive creation prevents overwriting an existing backup.
        with (marker / "cppp_tenders.json").open("xb") as output:
            output.write(original.read_bytes())
    (marker / "complete").write_text(db.now_ist(), encoding="utf-8")
