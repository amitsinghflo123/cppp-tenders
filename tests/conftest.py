from pathlib import Path

import pytest

from cppp_tenders.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings(data_dir=tmp_path, request_delay=0, timeout=5, max_retries=1, user_agent="test")
    s.export_dir.mkdir()
    s.log_dir.mkdir()
    return s


def make_page(start: int, total: int, tenders: list[tuple[str, str]]) -> str:
    """A minimal listing page. tenders = [(tender_id, closing date as on the site)]."""
    rows = "".join(
        f"<tr><td>{closing}</td><td>01-November-2026 10:00:00 AM</td><td>20-October-2026 10:00:00 AM</td>"
        f"<td><a href='https://example.org/{tid}'>Title {tid}</a>/REF/{tid}</td><td>Org</td>"
        f"<td>N/A</td><td></td><td>N/A</td></tr>"
        for tid, closing in tenders)
    heads = "".join(f"<th>{h}</th>" for h in (
        "Bid Submission Closing Date", "Tender Opening Date", "e-Published Date",
        "Title/Ref.No./Tender Id", "Organisation Name", "Corrigendum",
        "GeM Availability Report Id", "Download"))
    return (f"<html><body><div class='table-responsive'><table><thead><tr>{heads}</tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
            f"<div>Showing {start} to {start + 10} of {total:,} entries</div></body></html>")
