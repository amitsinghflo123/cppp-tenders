import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    request_delay: float
    timeout: int
    max_retries: int
    user_agent: str
    order_by: str = "tid"
    order_type: str = "desc"
    resume_hours: int = 24

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tenders.db"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


def load_settings() -> Settings:
    s = Settings(
        data_dir=Path(os.getenv("CPPP_DATA_DIR", "data")).resolve(),
        # safety cap: never faster than one page per second
        request_delay=max(1.0, float(os.getenv("CPPP_REQUEST_DELAY", "2.0"))),
        timeout=int(os.getenv("CPPP_TIMEOUT", "60")),
        max_retries=int(os.getenv("CPPP_MAX_RETRIES", "4")),
        user_agent=os.getenv(
            "CPPP_USER_AGENT", "LEAP-CPPP-TenderSync/0.1 (+contact: datascience@flodataanalytics.com)"
        ),
        order_by=os.getenv("CPPP_ORDER_BY", "tid"),
        order_type=os.getenv("CPPP_ORDER_TYPE", "desc"),
        resume_hours=max(0, int(os.getenv("CPPP_RESUME_HOURS", "24"))),
    )
    for d in (s.data_dir, s.export_dir, s.log_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s
