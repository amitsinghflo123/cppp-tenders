"""Command line:  python -m cppp_tenders <command> [options]

  crawl        read every page of https://gem.gov.in/cppp into the database
  run          crawl, then export (what a daily scheduled job should call)
  browser-run  collect in a visible Edge/Chrome window, then export
  quick-check  bounded browser check; save a NEW snapshot and change report
  full-check   full browser check; save a NEW snapshot and change report
  import-html  parse listing pages saved from a browser (Ctrl+S) into the database
  export       write cppp_tenders.json and cppp_tenders.csv
  eda          exploratory data analysis of the collected tenders (report + CSV tables)
  stats        show counts and recent runs

Stop at any time with Ctrl+C: every page read so far is already saved. Run the same
command again and it continues with the pages that are left.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from tqdm import tqdm

from . import pipeline
from .client import BlockedError, CpppError
from .config import load_settings
from .parser import ParseError


class _TqdmHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            tqdm.write(self.format(record), file=sys.stdout)
        except Exception:
            self.handleError(record)


def _positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _percent(value):
    number = float(value)
    if not 0 < number <= 100:
        raise argparse.ArgumentTypeError("must be above 0 and at most 100")
    return number


def _setup_logging(settings) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = _TqdmHandler()  # prints above the progress bar instead of breaking it
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    logfile = logging.FileHandler(settings.log_dir / "cppp_tenders.log", encoding="utf-8")
    logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(console)
    root.addHandler(logfile)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cppp_tenders", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("quick-check", "full-check"):
        p = sub.add_parser(name, help="weekly check with new snapshot and change report")
        p.add_argument("--browser", choices=("msedge", "chrome"), default="msedge")
        p.add_argument("--no-prompt", action="store_true", help="exit rather than wait on a blocked page")
        p.add_argument("--resume", action="store_true", help="resume the latest unfinished check within 24 hours")
        p.add_argument("--save-run-folder", action="store_true",
                       help="also save the full run folder in data/runs (report, history; about 56 MB)")
        p.add_argument("--fresh-days", type=_positive, default=10,
                       help="current_tenders.json keeps tenders seen on the site within this many days (default 10)")
        if name == "quick-check":
            p.add_argument("--days", type=_positive, default=30, help="upcoming deadline window (default 30 days)")
            p.add_argument("--pages-per-pass", type=_positive, default=25,
                           help="page budget for each of new publications and upcoming deadlines (default 25)")
            p.add_argument("--lookback-days", type=_positive, default=14,
                           help="minimum publication lookback (default 14 days; extended for gaps between checks)")
        else:
            p.add_argument("--max-pages", type=_positive, help="test only; never reconciles missing tenders")
            p.add_argument("--missing-limit-pct", type=_percent, default=5.0,
                           help="make no missing decisions if more than this %% of tenders with an upcoming "
                                "deadline disappear at once (default 5)")
    for name in ("crawl", "run", "browser-run"):
        p = sub.add_parser(name, help="read the listing" + (" and export" if name == "run" else ""))
        p.add_argument("--max-pages", type=int, help="stop after N pages (test runs; closes nothing)")
        p.add_argument("--start-page", type=int, default=1, help="begin at this page (test runs)")
        p.add_argument("--fresh", action="store_true", help="ignore saved progress, read every page again")
        if name == "browser-run":
            p.add_argument("--browser", choices=("msedge", "chrome"), default="msedge")
            p.add_argument("--no-prompt", action="store_true", help="stop on a block instead of waiting for input")
    p = sub.add_parser("import-html", help="parse saved listing pages")
    p.add_argument("paths", nargs="+", help="saved .html files, or folders containing them")
    p = sub.add_parser("export", help="write JSON + CSV")
    p.add_argument("--all", action="store_true", help="include closed/unlisted tenders (+ status column)")
    p = sub.add_parser("eda", help="exploratory data analysis report")
    p.add_argument("--all", action="store_true", help="include closed/unlisted tenders")
    sub.add_parser("stats", help="show counts")

    args = ap.parse_args(argv)
    settings = load_settings()
    _setup_logging(settings)

    if args.cmd in ("quick-check", "full-check"):
        from . import sync
        options = {"resume": args.resume, "browser": args.browser, "interactive": not args.no_prompt,
                   "fresh_days": args.fresh_days, "save_run_folder": args.save_run_folder}
        if args.cmd == "quick-check":
            options.update(days=args.days, pages_per_pass=args.pages_per_pass, lookback_days=args.lookback_days)
        else:
            options.update(max_pages=args.max_pages, missing_limit_pct=args.missing_limit_pct)
        try:
            code, folder = sync.run(settings, "quick" if args.cmd == "quick-check" else "full", **options)
        except (CpppError, ValueError, OSError) as exc:
            logging.error("Could not start check: %s", exc)
            return 2
        result = sync.last_summary(settings)
        counts = result["result_counts"]
        print(f"\nTODAY'S TENDERS (only what is on the website now, no old data): {result['on_website_now']}\n"
              f"  JSON: {result['today_files']['json']}\n"
              f"  CSV:  {result['today_files']['csv']}\n"
              f"  Deadline still ahead: {result['current_tenders']}")
        print(f"\nNew {counts['new']}, changed {counts['changed']}, deadline passed {counts['deadline_passed']}, "
              f"missing {counts['missing']}, reappeared {counts['reappeared']}.")
        if folder:
            print(f"Report and other files (history, changes): {folder}")
        print(f"Status: {result['status']}; coverage: {result['coverage']}")
        if result["status"] != "complete":
            print(result["note"])
        for warning in result["review_warnings"]:
            print(f"Review: {warning['message']}")
        if result["full_check_recommended"]:
            print("A full-check is recommended to establish or refresh the complete baseline.")
        return code
    elif args.cmd == "browser-run":
        from .browser import BrowserClient
        code = 0
        try:
            with BrowserClient(settings, args.browser, interactive=not args.no_prompt) as client:
                pipeline.crawl(settings, args.max_pages, args.start_page, args.fresh, client=client)
        except BlockedError as e:
            logging.error("%s", e)
            code = 3
        except (CpppError, ParseError) as e:
            logging.error("browser crawl failed: %s", e)
            code = 2
        except KeyboardInterrupt:
            logging.warning("Stopped. Run the same command to continue.")
            code = 130
        finally:
            for path in pipeline.export(settings):
                print(path)
        return code
    elif args.cmd in ("crawl", "run"):
        try:
            pipeline.crawl(settings, args.max_pages, args.start_page, args.fresh)
        except BlockedError as e:
            logging.error("%s", e)
            return 3
        except (CpppError, ParseError) as e:
            logging.error("crawl failed: %s", e)
            return 2  # non-zero so a scheduler notices; never a silent "0 tenders"
        except KeyboardInterrupt:
            logging.warning("stopped. Everything read so far is saved; run the same command "
                            "again to continue with the remaining pages.")
            if args.cmd == "run":
                json_path, csv_path = pipeline.export(settings)
                print(f"Tenders collected so far:\n  {json_path}\n  {csv_path}")
            return 130
        if args.cmd == "run":
            json_path, csv_path = pipeline.export(settings)
            print(f"\nDone. Results:\n  {json_path}\n  {csv_path}")
    elif args.cmd == "import-html":
        n = pipeline.import_html(settings, args.paths)
        print(f"{n} tenders stored. Now run:  python -m cppp_tenders export")
    elif args.cmd == "export":
        for path in pipeline.export(settings, args.all):
            print(path)
    elif args.cmd == "eda":
        from . import eda
        text, out_dir = eda.report(settings, args.all)
        print(text)
        print(f"\nReport and tables saved in {out_dir}")
    elif args.cmd == "stats":
        print(pipeline.stats(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
