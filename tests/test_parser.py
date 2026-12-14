import pytest

from cppp_tenders.client import BlockedError
from cppp_tenders.parser import FIELDS, ParseError, ist_iso, page_address, parse_page

from .conftest import FIXTURES, make_page

URL = "https://gem.gov.in/cppp/1?order_by=tid&type=desc"
AT = "2026-10-29T14:05:00+05:30"


@pytest.fixture
def page():
    return parse_page((FIXTURES / "listing_page.html").read_text(encoding="utf-8"), URL, AT)


def test_page_totals(page):
    assert (page.start, page.total) == (0, 18010)
    assert len(page.rows) == 5 and page.problems == []


def test_railway_row_exact(page):
    assert page.rows[0] == {
        "tender_id": "92433693",
        "title": "Railway works tender",
        "ref_no": "DRMWNGP-102-2026-03",
        "title_ref_tender_id": "Railway works tender/DRMWNGP-102-2026-03/92433693",
        "title_link": "https://www.ireps.gov.in/ireps/works/pdfdocs/112026/92433693/viewNitPdf_5570502.pdf",
        "organisation_name": "Ministry of Railways",
        "bid_submission_closing_date": "02-November-2026 03:00:00 PM",
        "bid_submission_closing_date_iso": "2026-11-02T15:00:00+05:30",
        "tender_opening_date": "09-October-2026 06:34:17 PM",
        "tender_opening_date_iso": "2026-10-09T18:34:17+05:30",
        "e_published_date": "09-October-2026 06:34:17 PM",  # leading space on the site removed
        "e_published_date_iso": "2026-10-09T18:34:17+05:30",
        "corrigendum": "N/A",
        "gem_availability_report_id": None,  # empty cell: not the same as "N/A"
        "download": "N/A",
        "source_page": URL,
        "page_number": 1,
        "scraped_at": AT,
    }
    assert list(page.rows[0]) == FIELDS


@pytest.mark.parametrize("i, title, ref_no, tender_id", [
    (1, "Operations Consultancy for Mumbai-Ahmedabad High-Speed Rail (MAHSR)",
     "NHSRCL/CO/OM/OC.PHASE1/2026/16", "2026_NHSRC_295569_1"),
    (2, "CNNCO-15/12/57/2026-AMBALA", "CNNCO-15/12/57/2026-AMBALA", "2026_BSNL_294614_1"),
    (3, "Making and fitting of Railings and repairing of platform and related parts",
     "BCCL/BII/EXC/REP/e-Tender/ 26-27 /97 Dt.22.10.26", "2026_BCCL_367560_1"),
    (4, "101/EE(E)/Mumbai-II (Erstwhile MCED-IV)/2026-27",
     "101/EE(E)/Mumbai-II (Erstwhile MCED-IV)/2026-27", "173285"),
])
def test_title_split(page, i, title, ref_no, tender_id):
    row = page.rows[i]
    assert (row["title"], row["ref_no"], row["tender_id"]) == (title, ref_no, tender_id)
    assert row["title_ref_tender_id"] == f"{title}/{ref_no}/{tender_id}"


def test_organisation_kept_as_shown(page):
    assert page.rows[1]["organisation_name"] == "National High Speed Rail Corporation Limited||Corporate Office"


@pytest.mark.parametrize("raw, iso", [
    ("07-December-2026 03:00:00 PM", "2026-12-07T15:00:00+05:30"),
    ("10-November-2026 12:00:00 PM", "2026-11-10T12:00:00+05:30"),
    ("10-November-2026 12:30:00 AM", "2026-11-10T00:30:00+05:30"),
    ("not a date", None),
    (None, None),
])
def test_ist_iso(raw, iso):
    assert ist_iso(raw) == iso


def test_links_in_other_cells_become_absolute():
    html = make_page(0, 1, [("T1", "07-December-2026 03:00:00 PM")]).replace(
        "<td>N/A</td></tr>", "<td><a href='/cppp/download/T1.pdf'>Download</a></td></tr>")
    row = parse_page(html, URL, AT).rows[0]
    assert row["download"] == "https://gem.gov.in/cppp/download/T1.pdf"


def test_blocked_page_raises():
    html = (FIXTURES / "blocked_page.html").read_text(encoding="utf-8-sig")
    with pytest.raises(BlockedError, match="822328397229280362"):
        parse_page(html, URL, AT)


def test_changed_columns_fail_loudly():
    html = make_page(0, 1, [("T1", "07-December-2026 03:00:00 PM")]).replace("Corrigendum", "Remarks")
    with pytest.raises(ParseError, match="columns changed"):
        parse_page(html, URL, AT)


def test_bad_row_is_reported_not_guessed():
    html = make_page(0, 2, [("T1", "07-December-2026 03:00:00 PM"), ("T2", "07-December-2026 03:00:00 PM")])
    html = html.replace("<td>Org</td>", "", 1)
    page = parse_page(html, URL, AT)
    assert [r["tender_id"] for r in page.rows] == ["T2"]
    assert "7 cells" in page.problems[0]


def test_empty_page_inside_range_is_an_error():
    with pytest.raises(ParseError, match="no usable rows"):
        parse_page(make_page(0, 50, []), URL, AT)


# --- a real page, saved from Chrome (Ctrl+S) on 2026-10-29 -------------------------------

@pytest.fixture
def real():
    return parse_page((FIXTURES / "real_page_1.html").read_text(encoding="utf-8"), URL, AT)


def test_real_page_totals(real):
    assert (real.start, real.total) == (0, 18010)
    assert len(real.rows) == 10 and real.problems == []
    assert {r["organisation_name"] for r in real.rows} == {"Ministry of Railways"}


def test_real_row_exact(real):
    row = next(r for r in real.rows if r["tender_id"] == "107218974")
    assert row["ref_no"] == "01265375"
    assert row["title_link"] == "https://www.ireps.gov.in/ireps/supply/pdfdocs/102026/107218974/viewNitPdf_5590888.pdf"
    # '/' inside the title (Allocation no-12/356/77) does not break the split
    assert row["title"].endswith("Machine blade size -10 mm. Allocation no-12/356/77]")
    assert row["title_ref_tender_id"] == row["title"] + "/01265375/107218974"
    assert row["bid_submission_closing_date_iso"] == "2026-10-29T12:00:00+05:30"
    assert row["tender_opening_date_iso"] == "2026-10-20T15:44:19+05:30"
    assert (row["corrigendum"], row["gem_availability_report_id"], row["download"]) == ("N/A", None, "N/A")


def test_real_html_entities_decoded(real):
    row = next(r for r in real.rows if r["tender_id"] == "107220185")
    assert "Supply Installation & Commissioning" in row["title"]
    assert "C&W/LKO/TMMSEM/NR/2023" in row["title"]


def test_real_works_tender(real):
    row = next(r for r in real.rows if r["tender_id"] == "92435683")
    assert row["ref_no"] == "TN-189-26-27"
    assert row["title"].startswith("[i] Renovation work at Narkeldanga Carshed")


@pytest.mark.parametrize("start, page", [(0, 1), (1, 1), (10, 2), (17820, 1783), (18000, 1801)])
def test_page_number_from_showing_text(start, page):
    html = make_page(start, 18010, [("T1", "07-December-2026 03:00:00 PM")])
    assert parse_page(html, URL, AT).rows[0]["page_number"] == page


# --- page 3, saved as raw page source (no "saved from" address in the file) ---------------

def test_page_address_rebuilt_from_the_page():
    html = (FIXTURES / "real_page_3_source.html").read_text(encoding="utf-8")
    assert page_address(html) == "https://gem.gov.in/cppp/3?order_by=tid&type=desc"
    chrome = (FIXTURES / "real_page_1.html").read_text(encoding="utf-8")
    assert page_address(chrome) == "https://gem.gov.in/cppp/1?order_by=tid&type=desc"
    assert page_address("<html>no address here</html>") is None


def test_real_page_3_other_portals():
    html = (FIXTURES / "real_page_3_source.html").read_text(encoding="utf-8")
    page = parse_page(html, URL, AT)
    assert (page.start, len(page.rows), page.problems) == (20, 10, [])
    rows = {r["tender_id"]: r for r in page.rows}
    assert {r["page_number"] for r in page.rows} == {3}
    musi = rows["2026_MRDCL_930734_1"]
    assert musi["ref_no"] == "07/CE/MRDCL/2026-27"
    assert musi["title_link"] == ("https://eprocure.gov.in/eprocure/app?page=FrontEndTenderDetailsExternal"
                                  "&service=page&tnid=978045")  # &amp; decoded
    assert musi["organisation_name"] == "Musi Riverfront Development Corporation Limited - ADB||Engineering Wing"
    beml = rows["2026_BEML_100437_2"]
    assert beml["title"] == "ZMF/HMV/2514 AND 2524/ TUBE RH, LH/2026-27"
    assert beml["ref_no"] == "ZMF/HMV/2514,2524/TUBE RH,LH/2026-27"
    assert beml["title_link"].startswith("https://eprocurebemlgsl.nic.in")
