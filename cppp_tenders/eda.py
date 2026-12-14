"""Exploratory data analysis of the collected tenders: a plain-text report plus CSV tables."""

from __future__ import annotations

import csv
import re
import statistics
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from tqdm import tqdm

from . import db
from .config import Settings
from .parser import FIELDS

CPPP_ID_RE = re.compile(r"^\d{4}_[A-Z0-9]+_\d+_\d+$")  # 2026_NHAI_295571_1 (eProcure style)
TOP = 15


def _d(iso: str | None) -> date | None:
    return datetime.fromisoformat(iso).date() if iso else None


def _pct(n: int, total: int) -> str:
    return f"{100 * n / total:5.1f}%" if total else "    -"


def _table(rows: list[tuple], headers: tuple, total: int | None = None) -> list[str]:
    """Rows of (label, count) -> aligned text lines, with a share column when total is given."""
    w = max([len(str(headers[0]))] + [len(str(r[0])) for r in rows]) if rows else len(headers[0])
    out = [f"  {headers[0]:<{w}}  {headers[1]:>7}" + ("   share" if total else "")]
    for label, n in rows:
        out.append(f"  {str(label):<{w}}  {n:>7}" + (f"  {_pct(n, total)}" if total else ""))
    return out


def _write_csv(path: Path, headers: tuple, rows: list[tuple]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        w.writerows(rows)


def _closing_bucket(days: int) -> str:
    if days < 0:
        return "1 already closed"
    if days == 0:
        return "2 closes today"
    if days <= 7:
        return "3 in 1-7 days"
    if days <= 30:
        return "4 in 8-30 days"
    if days <= 90:
        return "5 in 31-90 days"
    return "6 in more than 90 days"


def report(settings: Settings, include_all: bool = False) -> tuple[str, Path]:
    """Build the report. Returns (text, folder with the CSV tables)."""
    con = db.connect(settings.db_path)
    where = "" if include_all else "WHERE status='active'"
    tenders = [dict(r) for r in con.execute(f"SELECT * FROM tenders {where}")]
    status_counts = con.execute("SELECT status, COUNT(*) FROM tenders GROUP BY status").fetchall()
    last_run = con.execute("SELECT * FROM sync_runs WHERE kind='crawl' ORDER BY id DESC LIMIT 1").fetchone()
    changes = con.execute("SELECT field, COUNT(*) FROM tender_changes GROUP BY field "
                          "ORDER BY COUNT(*) DESC").fetchall()
    con.close()

    out_dir = settings.export_dir / "eda"
    out_dir.mkdir(parents=True, exist_ok=True)
    n = len(tenders)
    today = datetime.now(db.IST).date()
    L = [f"CPPP tenders - exploratory data analysis ({db.now_ist()})",
         f"Scope: {'all tenders in the database' if include_all else 'tenders still listed (active)'}"
         f" - {n} tenders", ""]
    if not n:
        L.append("No tenders yet. Run `python -m cppp_tenders run` or `import-html` first.")
        return "\n".join(L), out_dir

    org, ids, hosts, by_close_day, buckets = Counter(), Counter(), Counter(), Counter(), Counter()
    by_pub_month = Counter()
    lead_days, title_len = [], []
    bracketed = anomalies = 0
    filled = Counter()
    na = Counter()
    for t in tqdm(tenders, desc="analysing", unit="tender", leave=False):
        for f in FIELDS:
            if t.get(f) not in (None, ""):
                filled[f] += 1
            if t.get(f) == "N/A":
                na[f] += 1
        org[t["organisation_name"] or "(empty)"] += 1
        tid = t["tender_id"] or ""
        ids["eProcure style (2026_ORG_123456_1)" if CPPP_ID_RE.match(tid)
            else "numeric (e.g. IREPS)" if tid.isdigit() else "other"] += 1
        hosts[urlparse(t["title_link"]).hostname if t["title_link"] else "(no link)"] += 1
        close = _d(t["bid_submission_closing_date_iso"])
        pub = _d(t["e_published_date_iso"])
        if close:
            by_close_day[close.isoformat()] += 1
            buckets[_closing_bucket((close - today).days)] += 1
        if pub:
            by_pub_month[pub.strftime("%Y-%m")] += 1
        if close and pub:
            lead_days.append((close - pub).days)
            if close < pub:
                anomalies += 1
        title = t["title"] or ""
        title_len.append(len(title))
        bracketed += title.startswith("[") and title.endswith("]")

    # 1. overview
    L.append("1. OVERVIEW")
    L += _table(sorted(status_counts), ("status (whole database)", "tenders"))
    if last_run:
        L.append(f"  last crawl: {last_run['started_at']}  {last_run['status']}  "
                 f"site total {last_run['expected']}, collected {last_run['collected']}")
    pages = [t["page_number"] for t in tenders if t.get("page_number")]
    if pages:
        L.append(f"  pages covered: {len(set(pages))} (page {min(pages)} to {max(pages)})")
    L.append("")

    # 2. completeness per field
    L.append("2. FIELD COMPLETENESS (filled = not empty; N/A = the site says N/A)")
    w = max(map(len, FIELDS))
    L.append(f"  {'field':<{w}}  {'filled':>7}   share  {'N/A':>6}")
    for f in FIELDS:
        L.append(f"  {f:<{w}}  {filled[f]:>7}  {_pct(filled[f], n)}  {na[f]:>6}")
    L.append("")

    # 3. organisations
    L.append(f"3. ORGANISATIONS: {len(org)} different, top {TOP}")
    L += _table(org.most_common(TOP), ("organisation", "tenders"), n)
    L.append("")

    # 4. closing dates
    L.append(f"4. BID SUBMISSION CLOSING DATE (from today, {today.isoformat()})")
    L += _table([(k[2:], v) for k, v in sorted(buckets.items())], ("closes", "tenders"), n)
    busiest = by_close_day.most_common(5)
    L.append("  busiest closing days: " + ", ".join(f"{d} ({c})" for d, c in busiest))
    L.append("")

    # 5. publishing
    L.append("5. E-PUBLISHED MONTH")
    L += _table(sorted(by_pub_month.items()), ("month", "tenders"), n)
    if lead_days:
        L.append(f"  days from publishing to closing: min {min(lead_days)}, "
                 f"median {statistics.median(lead_days):g}, max {max(lead_days)}")
    L.append("")

    # 6. identifiers and sources
    L.append("6. TENDER ID FORMATS")
    L += _table(ids.most_common(), ("format", "tenders"), n)
    L.append("   TITLE LINK WEBSITES")
    L += _table(hosts.most_common(TOP), ("website", "tenders"), n)
    L.append("")

    # 7. text and data quality
    L.append("7. TEXT AND DATA QUALITY")
    L.append(f"  title length (characters): min {min(title_len)}, median "
             f"{statistics.median(title_len):g}, max {max(title_len)}")
    L.append(f"  titles wrapped in [ ] (railway style): {bracketed} ({_pct(bracketed, n).strip()})")
    L.append(f"  dates that could not be read: "
             f"{sum(1 for t in tenders if t['bid_submission_closing_date'] and not t['bid_submission_closing_date_iso'])}")
    L.append(f"  closing date before e-published date: {anomalies}")
    dup_refs = sum(c - 1 for c in Counter(t["ref_no"] for t in tenders if t["ref_no"]).values() if c > 1)
    L.append(f"  extra tenders sharing a ref no with another tender: {dup_refs}")
    L.append("")

    # 8. change history
    L.append("8. CHANGES RECORDED BETWEEN RUNS (whole database)")
    L += _table([tuple(r) for r in changes], ("field", "changes")) if changes else ["  none yet"]

    _write_csv(out_dir / "organisations.csv", ("organisation_name", "tenders"), org.most_common())
    _write_csv(out_dir / "closing_by_day.csv", ("closing_date", "tenders"), sorted(by_close_day.items()))
    _write_csv(out_dir / "published_by_month.csv", ("month", "tenders"), sorted(by_pub_month.items()))
    _write_csv(out_dir / "field_completeness.csv", ("field", "filled", "na"),
               [(f, filled[f], na[f]) for f in FIELDS])
    text = "\n".join(L)
    (out_dir / "eda_report.txt").write_text(text, encoding="utf-8")
    return text, out_dir
