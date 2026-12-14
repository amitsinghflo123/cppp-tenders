"""One CPPP listing page (HTML) -> clean tender rows in the agreed output format."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

from .client import check_blocked

# The output columns, in order (JSON keys and CSV header).
FIELDS = [
    "tender_id",
    "title",
    "ref_no",
    "title_ref_tender_id",
    "title_link",
    "organisation_name",
    "bid_submission_closing_date",
    "bid_submission_closing_date_iso",
    "tender_opening_date",
    "tender_opening_date_iso",
    "e_published_date",
    "e_published_date_iso",
    "corrigendum",
    "gem_availability_report_id",
    "download",
    "source_page",
    "page_number",
    "scraped_at",
]

# Fields that are not about the tender itself (left out of change detection).
# page_number moves whenever new tenders are published, so it is not a change of the tender.
META_FIELDS = {"source_page", "page_number", "scraped_at"}

ROWS_PER_PAGE = 10

# Raise when parsing rules change, so reports show which rules produced a row.
PARSER_VERSION = "1"

# The table header we expect, in order. If GeM changes the table, we stop instead of
# writing data into the wrong columns.
EXPECTED_HEADERS = [
    "bidsubmissionclosingdate",
    "tenderopeningdate",
    "e-publisheddate",
    "title/ref.no./tenderid",
    "organisationname",
    "corrigendum",
    "gemavailabilityreportid",
    "download",
]

# The page's own address, written into its script (var goto = 'https://gem.gov.in/cppp/3'),
# and the sorted column, marked with an s_desc.png / s_asc.png arrow in the table header.
GOTO_RE = re.compile(r"var\s+goto\s*=\s*'(https://gem\.gov\.in/cppp/\d+)'")
SORT_RE = re.compile(r"order_by=(\w+)&(?:amp;)?type=\w+[^>]*>[^<]*<img[^>]*s_(asc|desc)\.png")
SHOWING_RE = re.compile(r"Showing\s+([\d,]+)\s+to\s+([\d,]+)\s+of\s+([\d,]+)\s+entries", re.I)
DATE_FORMAT = "%d-%B-%Y %I:%M:%S %p"  # 07-December-2026 03:00:00 PM


class ParseError(ValueError):
    pass


@dataclass
class PageResult:
    total: int  # "of 18,010 entries"
    start: int  # "Showing 0 to ..."
    rows: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # rows we could not use


def _clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def ist_iso(value: str | None) -> str | None:
    """'07-December-2026 03:00:00 PM' (IST wall clock) -> '2026-12-07T15:00:00+05:30'."""
    if not value:
        return None
    try:
        dt = datetime.strptime(value, DATE_FORMAT)
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + "+05:30"


def _link(a: Tag | None, base_url: str) -> str | None:
    if a is None:
        return None
    href = (a.get("href") or "").strip()
    if not href or href == "#" or href.lower().startswith("javascript:"):
        return None
    return urljoin(base_url, href)


def _cell_value(td: Tag, base_url: str) -> str | None:
    """A link if the cell has one (e.g. a Download link), otherwise its text.
    An empty cell is None, which is different from the text 'N/A'."""
    return _link(td.find("a"), base_url) or _clean(td.get_text(" "))


def split_title_cell(td: Tag, base_url: str) -> dict:
    """'<a href=LINK>TITLE</a>/REF/NO/TENDER_ID' -> its parts.

    The title is the link text, so a '/' inside a title cannot break the split.
    The tender id is what follows the LAST '/'; the ref no (which often has '/' in it)
    is everything between the link and the tender id.
    """
    full = _clean(td.get_text(""))
    a = td.find("a")
    if a is not None:
        title = _clean(a.get_text(""))
        rest = "".join(s.get_text("") if isinstance(s, Tag) else str(s)
                       for s in a.next_siblings if isinstance(s, (Tag, NavigableString)))
    else:  # no link: we cannot tell where the title ends
        title, rest = None, full or ""
    rest = (_clean(rest) or "").lstrip("/")
    ref_no, _, tender_id = rest.rpartition("/")
    return {
        "title": title,
        "ref_no": _clean(ref_no) if a is not None else None,
        "tender_id": _clean(tender_id),
        "title_ref_tender_id": full,
        "title_link": _link(a, base_url),
    }


def page_address(html: str) -> str | None:
    """Rebuild a listing page's address from the page itself, for files saved without one
    (e.g. 'view source' saves): 'https://gem.gov.in/cppp/3?order_by=tid&type=desc'."""
    m = GOTO_RE.search(html)
    if not m:
        return None
    s = SORT_RE.search(html)
    # the header arrow shows the CURRENT order; its link points to the opposite one
    return f"{m.group(1)}?order_by={s.group(1)}&type={s.group(2)}" if s else m.group(1)


def _check_header(table: Tag) -> None:
    ths = table.select("thead th")
    got = [re.sub(r"\s+", "", th.get_text("")).lower() for th in ths]
    if len(got) != len(EXPECTED_HEADERS) or not all(e in g for e, g in zip(EXPECTED_HEADERS, got)):
        raise ParseError(f"table columns changed: {got}")


def parse_page(html: str, source_url: str, scraped_at: str) -> PageResult:
    """Parse one listing page. Raises ParseError if the page is not a listing page."""
    check_blocked(html)
    soup = BeautifulSoup(html, "html.parser")
    m = SHOWING_RE.search(soup.get_text(" "))
    if not m:
        raise ParseError("'Showing X to Y of N entries' not found (not a listing page?)")
    start, total = int(m.group(1).replace(",", "")), int(m.group(3).replace(",", ""))

    table = soup.select_one("div.table-responsive table")
    if table is None:
        raise ParseError("tender table not found")
    _check_header(table)

    result = PageResult(total=total, start=start)
    for i, tr in enumerate(table.select("tbody > tr"), 1):
        tds = tr.find_all("td", recursive=False)
        if len(tds) != len(EXPECTED_HEADERS):
            result.problems.append(f"row {i}: {len(tds)} cells instead of {len(EXPECTED_HEADERS)}")
            continue
        closing, opening, published = (_clean(td.get_text(" ")) for td in tds[:3])
        row = {
            **split_title_cell(tds[3], source_url),
            "organisation_name": _clean(tds[4].get_text(" ")),
            "bid_submission_closing_date": closing,
            "bid_submission_closing_date_iso": ist_iso(closing),
            "tender_opening_date": opening,
            "tender_opening_date_iso": ist_iso(opening),
            "e_published_date": published,
            "e_published_date_iso": ist_iso(published),
            "corrigendum": _cell_value(tds[5], source_url),
            "gem_availability_report_id": _cell_value(tds[6], source_url),
            "download": _cell_value(tds[7], source_url),
            "source_page": source_url,
            # "Showing 17820 to 17830" -> page 1783 (also works for saved files without a URL)
            "page_number": start // ROWS_PER_PAGE + 1,
            "scraped_at": scraped_at,
        }
        if not row["tender_id"]:
            result.problems.append(f"row {i}: no tender id in {row['title_ref_tender_id']!r}")
            continue
        result.rows.append({k: row[k] for k in FIELDS})

    if not result.rows and start < total:
        raise ParseError(f"no usable rows although the page says {start} of {total}")
    return result
