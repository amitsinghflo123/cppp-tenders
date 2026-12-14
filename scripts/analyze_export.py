"""Audit an exported JSON snapshot without modifying it or the tender database."""
import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit


def normalize(value):
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def groups(rows, fields):
    found = defaultdict(list)
    for row in rows:
        key = tuple(normalize(row.get(f)) for f in fields)
        if all(key):
            found[key].append(row["tender_id"])
    return [{"key": list(k), "tender_ids": v, "count": len(v)}
            for k, v in found.items() if len(v) > 1]


def analyze(source, destination):
    raw = source.read_bytes()
    rows = json.loads(raw)
    fields = sorted(set().union(*(r.keys() for r in rows)))
    if not rows:
        raise ValueError("No records to analyze")
    as_of = max(datetime.fromisoformat(r["scraped_at"]) for r in rows)
    n = len(rows)
    flags = defaultdict(list)
    parsed = {}
    date_bases = ["bid_submission_closing_date", "tender_opening_date", "e_published_date"]
    for r in rows:
        tid = r["tender_id"]
        dates = {}
        for base in date_bases:
            value = r.get(base + "_iso")
            try:
                dt = datetime.fromisoformat(value) if value else None
                if dt is not None and dt.utcoffset() != timedelta(hours=5, minutes=30):
                    flags["unexpected_timezone"].append(tid)
                    dt = None
            except (ValueError, TypeError):
                dt = None
            dates[base] = dt
            if not dt:
                flags["missing_or_invalid_" + base].append(tid)
            if r.get(base):
                try:
                    shown = datetime.strptime(r[base], "%d-%B-%Y %I:%M:%S %p")
                    if dt and shown != dt.replace(tzinfo=None):
                        flags["raw_iso_mismatch"].append(tid)
                except ValueError:
                    flags["unparseable_display_date"].append(tid)
        close, opening, published = (dates[x] for x in date_bases)
        parsed[tid] = dates
        if close and published and close < published:
            flags["closing_before_publication"].append(tid)
        if opening and close and opening < close:
            flags["opening_before_closing"].append(tid)
        if published and published > as_of:
            flags["publication_after_snapshot"].append(tid)
        if close and close > as_of + timedelta(days=366):
            flags["closing_over_one_year_away"].append(tid)
        if close and close.year > as_of.year + 2:
            flags["closing_year_over_two_years_ahead"].append(tid)
        for field in ("title_link", "source_page"):
            url = urlsplit(r.get(field) or "")
            if url.scheme not in ("http", "https") or not url.netloc or re.search(r"\s", url.netloc):
                flags["invalid_or_missing_" + field].append(tid)

    dup = {
        "tender_id": groups(rows, ["tender_id"]),
        "organisation_and_reference": groups(rows, ["organisation_name", "ref_no"]),
        "organisation_reference_and_closing": groups(rows, ["organisation_name", "ref_no", "bid_submission_closing_date_iso"]),
        "title": groups(rows, ["title"]),
        "title_link": groups(rows, ["title_link"]),
    }
    exact = Counter(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in rows)
    buyers = Counter((r.get("organisation_name") or "Unknown").split("||")[0].strip() for r in rows)
    orgs = Counter(r.get("organisation_name") for r in rows)
    domains = Counter(urlsplit(r.get("title_link") or "").netloc.lower() for r in rows)
    published_months = Counter((r.get("e_published_date_iso") or "unknown")[:7] for r in rows)
    deadlines = Counter()
    lead_days = []
    closing_days = Counter()
    rules = {
        "IT hardware and networking": r"\b(computers?|laptops?|desktops?|servers?|printers?|scanners?|networking|routers?|switches|firewall|ups|cctv)\b",
        "Software, data and digital services": r"\b(software|data analytics|data analysis|artificial intelligence|machine learning|digitization|digitisation|website|web portal|erp|gis|cloud|cyber\w*|it services|application development)\b",
        "Civil works and infrastructure": r"\b(construction|building|roads?|bridges?|drainage|renovation|civil works|water supply)\b",
        "Maintenance and service contracts": r"\b(maintenance|amc|repair|repairs|overhauling|housekeeping|manpower|consultancy)\b",
    }
    matches = defaultdict(list)
    for r in rows:
        d = parsed[r["tender_id"]]
        close, published = d[date_bases[0]], d[date_bases[2]]
        if close:
            delta = (close.date() - as_of.date()).days
            bucket = ("already elapsed" if close <= as_of else "later today" if delta == 0 else
                      "next 1-7 calendar days" if delta <= 7 else "next 8-30 calendar days" if delta <= 30 else
                      "next 31-90 calendar days" if delta <= 90 else "more than 90 days")
            deadlines[bucket] += 1
            closing_days[close.date().isoformat()] += 1
        else:
            deadlines["unknown"] += 1
        if close and published and close >= published:
            lead_days.append((close-published).total_seconds()/86400)
        # Conservative shortlist: future deadline within 90 days, plausible publication.
        if close and as_of < close <= as_of + timedelta(days=90) and published and published <= as_of:
            text = r.get("title") or ""
            for label, pattern in rules.items():
                hit = sorted(set(m.group().lower() for m in re.finditer(pattern, text, re.I)))
                if hit:
                    matches[label].append({
                        "tender_id": r["tender_id"], "title": r["title"],
                        "organisation_name": r["organisation_name"],
                        "closing": close.isoformat(), "title_link": r["title_link"],
                        "matched_terms": hit,
                        "date_review_required": r["tender_id"] in flags["opening_before_closing"],
                    })
    for items in matches.values():
        items.sort(key=lambda r: (r["closing"], r["tender_id"]))
    missing = {f: sum(r.get(f) is None or r.get(f) == "" for r in rows) for f in fields}
    na = {f: sum(str(r.get(f)).strip().upper() == "N/A" for r in rows) for f in fields}
    summary = {
        "source_file": str(source.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
        "as_of_latest_scrape_IST": as_of.isoformat(), "records": n,
        "unique_ids": len({r["tender_id"] for r in rows}),
        "exact_duplicate_extra_rows": sum(c-1 for c in exact.values()),
        "duplicate_groups": {k: {"groups": len(v), "rows_in_groups": sum(x["count"] for x in v)} for k,v in dup.items()},
        "missing_fields": missing, "NA_fields": na,
        "quality_flags": {k: len(set(v)) for k,v in flags.items()},
        "distinct_organisation_strings": len(orgs), "distinct_parent_buyer_labels": len(buyers),
        "top_parent_buyers": buyers.most_common(20), "top_organisations": orgs.most_common(20),
        "link_domains": domains.most_common(), "deadline_buckets": dict(deadlines),
        "busiest_closing_dates": closing_days.most_common(15),
        "published_months": sorted(published_months.items()),
        "median_publication_to_deadline_days_nonnegative": round(median(lead_days),2) if lead_days else None,
        "keyword_shortlist_counts_overlapping": {k: len(v) for k,v in matches.items()},
        "keyword_rules": rules,
        "scrape_range": [min(r["scraped_at"] for r in rows), max(r["scraped_at"] for r in rows)],
    }
    destination.mkdir(parents=True, exist_ok=True)
    flag_sets = {k: set(v) for k,v in flags.items()}
    for name, value in [("summary.json", summary), ("duplicate_groups.json", dup),
                        ("quality_review.json", {k: [r for r in rows if r["tender_id"] in v] for k,v in flag_sets.items()}),
                        ("business_shortlists.json", matches)]:
        (destination/name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, default=Path("data/exports/cppp_tenders.json"))
    parser.add_argument("--output", type=Path, default=Path("data/exports/json_audit"))
    args = parser.parse_args()
    analyze(args.source, args.output)
