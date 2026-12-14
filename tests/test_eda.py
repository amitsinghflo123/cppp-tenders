from cppp_tenders import eda, pipeline

from .conftest import FIXTURES


def test_empty_database(settings):
    text, _ = eda.report(settings)
    assert "No tenders yet" in text


def test_report_on_real_page(settings):
    pipeline.import_html(settings, [str(FIXTURES / "real_page_1.html"),
                                    str(FIXTURES / "listing_page.html")])
    text, out_dir = eda.report(settings)
    assert "15 tenders" in text
    assert "Ministry of Railways" in text and "www.ireps.gov.in" in text
    assert "numeric (e.g. IREPS)" in text and "eProcure style" in text
    assert "titles wrapped in [ ] (railway style): 8" in text
    for name in ("eda_report.txt", "organisations.csv", "closing_by_day.csv",
                 "published_by_month.csv", "field_completeness.csv"):
        assert (out_dir / name).exists()
    orgs = (out_dir / "organisations.csv").read_text(encoding="utf-8-sig").splitlines()
    assert orgs[0] == "organisation_name,tenders" and orgs[1] == "Ministry of Railways,11"
