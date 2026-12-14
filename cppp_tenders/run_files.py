"""Easy-to-read result files for one run: new, changed, not changed, final.

changes.json stays the full technical log. These files regroup the same events per
tender so a reader (or LEAP) can see what happened without decoding event types.
The CPPP listing has no price column, so there are no price changes to report.
"""

from datetime import datetime

# Site text of a date -> its ISO twin. Both change together; they are shown as one item.
DATE_PAIRS = {
    "bid_submission_closing_date": "bid_submission_closing_date_iso",
    "tender_opening_date": "tender_opening_date_iso",
    "e_published_date": "e_published_date_iso",
}
FIELD_LABELS = {
    "bid_submission_closing_date_iso": "Closing date",
    "tender_opening_date_iso": "Opening date",
    "e_published_date_iso": "Published date",
    "tender_id": "Tender ID",
    "title": "Title",
    "ref_no": "Reference number",
    "title_link": "Tender document link",
    "organisation_name": "Organisation",
    "corrigendum": "Corrigendum",
    "gem_availability_report_id": "GeM availability report ID",
    "download": "Download",
}
CHANGE_EVENTS = (
    "deadline_extended",
    "deadline_brought_forward",
    "deadline_changed",
    "field_changed",
)


def tender_block(row):
    return {
        "tender_id": row.get("tender_id"),
        "title": row.get("title"),
        "ref_no": row.get("ref_no"),
        "organisation_name": row.get("organisation_name"),
        "closing_date": row.get("bid_submission_closing_date_iso"),
        "closing_date_display": row.get("bid_submission_closing_date"),
        "opening_date": row.get("tender_opening_date_iso"),
        "opening_date_display": row.get("tender_opening_date"),
        "published_date": row.get("e_published_date_iso"),
        "published_date_display": row.get("e_published_date"),
        "title_link": row.get("title_link"),
        "record_key": row["_tracking"]["record_key"],
    }


def _plural(number, word):
    return f"{number} {word}" + ("" if number == 1 else "s")


def date_difference(old, new):
    """'+3 days 0 hours' style difference between two ISO dates, or None."""
    try:
        delta = datetime.fromisoformat(new) - datetime.fromisoformat(old)
    except (ValueError, TypeError):
        return None
    sign = "-" if delta.total_seconds() < 0 else "+"
    delta = abs(delta)
    hours, rest = divmod(delta.seconds, 3600)
    text = f"{sign}{_plural(delta.days, 'day')} {_plural(hours, 'hour')}"
    return text + (f" {_plural(rest // 60, 'minute')}" if rest // 60 else "")


def group_changes(events):
    """One item per changed field; a site date and its ISO twin become one item."""
    items = {}
    for e in events:
        if e["event"] not in CHANGE_EVENTS:
            continue
        display = e["field"] in DATE_PAIRS
        field = DATE_PAIRS.get(e["field"], e["field"])
        item = items.setdefault(
            field,
            {
                "field": field,
                "label": FIELD_LABELS.get(field, field),
                "change_type": "field_changed",
                "old_value": None,
                "new_value": None,
            },
        )
        if display:
            item.update(old_display=e["old_value"], new_display=e["new_value"])
        else:
            item.update(
                change_type=e["event"], old_value=e["old_value"], new_value=e["new_value"]
            )
            if field.endswith("_iso"):
                item["difference"] = date_difference(e["old_value"], e["new_value"])
    for item in items.values():
        # Only the site text changed (e.g. an unreadable date): show that text.
        if item["old_value"] is None and item["new_value"] is None and "new_display" in item:
            item.update(old_value=item["old_display"], new_value=item["new_display"])
    return list(items.values())


def _published_after(row, since):
    if since is None:
        return None
    try:
        return datetime.fromisoformat(row["e_published_date_iso"]) >= since
    except (ValueError, TypeError, KeyError):
        return None


def build(snapshot, changes, observed, current_keys, previous_start):
    """Return ({file name: rows}, counts). previous_start = start of the last complete run."""
    since = datetime.fromisoformat(previous_start) if previous_start else None
    events = {}
    for e in changes:
        events.setdefault(e["record_key"], []).append(e)
    files = {
        name: []
        for name in (
            "new_tenders.json",
            "changed_tenders.json",
            "not_changed_data.json",
            "deadline_passed.json",
            "missing_and_reappeared.json",
            "final_tenders.json",
        )
    }
    counts = dict.fromkeys(
        ("new", "changed", "not_changed", "not_checked", "deadline_passed", "missing", "reappeared"),
        0,
    )
    for row in snapshot:
        tracking = row["_tracking"]
        key = tracking["record_key"]
        own = events.get(key, [])
        kinds = {e["event"] for e in own}
        field_changes = group_changes(own)
        if "newly_discovered" in kinds:
            this_run = "new"
            files["new_tenders.json"].append(
                {
                    **tender_block(row),
                    "first_seen": tracking["first_seen"],
                    "published_after_last_check": _published_after(row, since),
                }
            )
        elif field_changes:
            this_run = "changed"
            files["changed_tenders.json"].append(
                {
                    **tender_block(row),
                    "change_count": len(field_changes),
                    "changes": field_changes,
                    "last_verified": tracking["last_verified"],
                }
            )
        elif key in observed:
            this_run = "not_changed"
            files["not_changed_data.json"].append(
                {
                    **tender_block(row),
                    "confirmed_from_old_export": "legacy_record_verified" in kinds,
                    "last_verified": tracking["last_verified"],
                }
            )
        else:
            this_run = "not_checked"
        counts[this_run] += 1
        for e in own:
            if e["event"] == "deadline_state_changed":
                counts["deadline_passed"] += 1
                files["deadline_passed.json"].append(
                    {
                        **tender_block(row),
                        "old_state": e["old_value"],
                        "new_state": e["new_value"],
                        "checked_in_this_run": key in observed,
                    }
                )
            elif e["event"] in ("listing_missing", "reappeared"):
                counts["missing" if e["event"] == "listing_missing" else "reappeared"] += 1
                files["missing_and_reappeared.json"].append(
                    {
                        **tender_block(row),
                        "event": e["event"],
                        "old_state": e["old_value"],
                        "new_state": e["new_value"],
                        "last_verified": tracking["last_verified"],
                        "missing_scans": tracking["missing_scans"],
                    }
                )
        files["final_tenders.json"].append(
            {
                **{k: v for k, v in row.items() if k != "_tracking"},
                "status": {
                    "this_run": this_run,
                    "listing_state": tracking["listing_state"],
                    "deadline_state": tracking["deadline_state"],
                    "is_current": key in current_keys,
                    "source_verified": tracking["source_verified"],
                    "first_seen": tracking["first_seen"],
                    "last_verified": tracking["last_verified"],
                    "missing_scans": tracking["missing_scans"],
                    "cancellation_state": tracking["cancellation_state"],
                    "record_key": key,
                    "changes_this_run": field_changes,
                },
            }
        )
    return files, counts
