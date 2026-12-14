# CPPP Tenders scraper: project context (handoff)

## Latest update: readable result files (2026-10-31)

Run 3 (full-check --max-pages 3) showed that changes.json mixes real changes with
confirmations and clock-only events (1,627 events, 0 real changes). New module
`cppp_tenders/run_files.py` (called from `sync_reports.write_report`) now also writes
`new_tenders.json`, `changed_tenders.json` (per-field old/new, display + ISO merged,
date difference), `not_changed_data.json`, `deadline_passed.json`,
`missing_and_reappeared.json` and `final_tenders.json` (all tracked tenders + `status`
with `this_run`, `is_current`, `changes_this_run`; intended for LEAP). The user chose to
keep `changes.json` as the full log and put **all** tenders in the final file. Counts are in
summary `result_counts`. SNAPSHOT_SCHEMA_VERSION is now 3. 93 tests pass. The listing has no price
column. The first complete full check has still not been run. The site total fell from 18,010
to 14,673 between 29 and 31 Oct (likely removal of tenders whose deadline passed; unconfirmed).

## Latest update: GeM weekly-refresh rules applied (2026-10-30)

The user shared the GeM catalogue "Schema and Weekly Refresh" design (another
project) and approved applying its relevant parts (phases A + B; raw HTML evidence
not saved). Prices/stock/specifications/DuckDB parts do not apply.
Added to quick/full checks:
- Run folder now also has `current_tenders.json` (LEAP: listed + upcoming + verified
  within `--fresh-days`, default 10), `run_manifest.json` (versions, scope, pages,
  accepted/rejected/distinct/duplicate rows), `rejected_rows.json`,
  `review_missing_upcoming.json`, `checksums.json`.
- `data/runs/latest.json` pointer, moved forward only by complete runs (atomic replace).
- `records` gained `first_seen_run_id`, `last_seen_run_id`, `last_evaluated_run_id`,
  `first_missing_at` (exported in `_tracking` with `missing_scans`). tracking.db is
  copied once to `data/backups/before_lifecycle_columns/` before the upgrade.
- New `rejections` table, written in the same page transaction.
- Mass-missing guard: a safe full check reconciles nothing if >5% (and >=20) of
  not-absent upcoming-deadline records would go missing -> status `needs_review`,
  exit 2; override with `--missing-limit-pct`.
- `identity_version` stored in metadata; a mismatch stops before any change.
- Review warnings in summary/report/terminal (informational only).
- Versions: `cppp_tenders.__version__` 0.2.0, `parser.PARSER_VERSION`,
  `tracking.IDENTITY_VERSION`, `sync_reports.SNAPSHOT_SCHEMA_VERSION` 2.
86 tests pass. Upgrade + report verified on a copy of the real tracking.db (17,798
records, 0.7 s). The first complete full check has still not been run.

## Latest update: quick/full checks and immutable history (2026-10-29)

Use `python -m cppp_tenders quick-check` or `full-check` for the new workflow.
These preserve the legacy JSON/CSV and tenders.db, bootstrap once from the JSON,
and use a separate `data/tracking.db`. First-use backups are under
`data/backups/before_tracking/`. The older browser-run/run/export commands still
have their original overwrite behavior and should not be confused with these.

The prior full export had 17,781 records versus 18,010 source rows. The audit in
`data/exports/json_audit/` found weak IDs `1` and `2000` merging unrelated tenders.
New internal keys use source host, displayed ID, organisation and reference;
weak IDs are separated. Strong source IDs allow unambiguous corrections while
ambiguous identities require review. Legacy seeded records are unverified until
seen again. An initial full check is recommended; lost legacy rows need recrawling.

Modules: tracking.py (state/identity/locking/backup), sync.py (collection),
sync_reports.py (immutable per-attempt JSON snapshots and HTML reports).
Every attempt saves a NEW folder under `data/runs/` with tenders_snapshot.json,
changes.json, report.html, summary.json and quality_issues.json. Snapshot rows add
`_tracking` to the original 18 fields, including last verified time and whether
checked in the run. Reports include old/new values, coverage, deadline/listing
states, and a full-check reminder after 28 days or without a verified full baseline.

Quick mode defaults: 30-day deadline target, 25 pages per pass, minimum 14-day
publication lookback. Verified live: GET cdate/asc and pdate/desc sorting work.
Quick mode uses bounded publication and upcoming-deadline passes plus binary
search to bypass expired pages. It does NOT guarantee all new/updated tenders;
coverage flags explicitly show truncated windows. No absence decisions in quick.

Full mode checks all pages and requires exact distinct-record count, stable totals,
all expected pages/rows and no rejected rows before reconciling absence. First
absence -> missing_unconfirmed; second safe full absence -> absent. Reappearance
restores listed. Deadline state is separate and can be locally elapsed. Cancellation
stays unknown because tender document/detail links are not opened.

Ctrl+C preserves committed pages and generates a report. `--resume` resumes the
latest unfinished run within 24 hours (saved settings), with a NEW report folder;
older runs cannot resume after a newer run starts. Each command without --resume
starts a new scan. No scheduled task was installed.

Validation so far: 76 tests pass, covering collisions, unchanged exports, changed
deadlines/reference, absence/reappearance, partial checks, sort failures, bounded
search and transactional interruption/resume. Live small quick test: 15 pages,
150 distinct records in about 33 seconds, recovering 10 legacy merged records.
Live full-mode smoke test: 3 pages/30 tenders; correctly partial. A complete full
run of the NEW workflow has not yet been verified. Original JSON/CSV/database
hashes were unchanged after the live quick test. README has complete PowerShell steps.

Default quick check also verified live: 58 pages / 578 distinct records, about two
minutes. Accumulated snapshot grew to 17,798 records as 17 additional identities
were recovered across the two quick runs. Full baseline is still unverified.

This latest section takes precedence over the historical sections below.

## Update: visible-browser workflow approved and implemented (2026-10-29)

The user subsequently approved visible-browser collection, superseding the earlier
decision below against browser automation. `browser-run` uses Playwright with an
installed Edge (default) or Chrome (`--browser chrome`) in a visible window and a
separate profile under `data/browser-profile/`. It pauses for manual action on a
CAPTCHA, firewall block, unexpected address, or invalid listing. It does not solve
CAPTCHAs or use stealth settings. `--no-prompt` exits on these conditions.

Install with `python -m pip install -r requirements-browser.txt`; run with
`python -m cppp_tenders browser-run`. Existing `--max-pages`, `--start-page`, and
`--fresh` options apply. Omit `--fresh` to resume. Browser runs export JSON/CSV on
completion and handled failure/interruption, using the existing database pipeline.
Wrong-page responses now fail before being stored. Contact/helpdesk suggestions
were removed from the error message and README to respect the user's preference.

Verified live in Edge: pages 1-3 yielded 30 tenders, site total 18,010. All 56
offline tests passed. The full 1,801-page browser crawl has not been verified.
The HTTP crawler remains blocked. The linked external repository still uses the
old CPPP URL (404); its CSV is a multi-source, filtered dataset, not this listing.
The browser implementation is new code; no external scraper code was copied.

The remaining sections describe the earlier state and should be read with this
update taking precedence.

Written 2026-10-29. This is the state of the project and the decisions made so far, so work can
continue in a new session or with another assistant. Read this first, then `README.md`.

## 1. Goal

Collect every tender on **https://gem.gov.in/cppp**: tenders published on the Central Public
Procurement Portal (CPPP) and listed on GeM, about 18,010 tenders on 1,801 pages of 10. Store them
in SQLite and export **JSON + CSV** for LEAP, Flo Data Analytics' opportunities portal.

- Project folder: `C:\Users\amits\Desktop\CPPP Tenders`, Python package `cppp_tenders`.
- Sister project, the model for this one: `C:\Users\amits\Desktop\bidding` (package `gem_bids`).
  It scrapes GeM bids from `bidplus.gem.gov.in` and works there, because bidplus is not blocked.
  Patterns were copied from it, not imported.
- Contact in the User-Agent: datascience@flodataanalytics.com
- The user wants simple English and exact step-by-step PowerShell commands.

## 2. Current status

| Part | Status |
|---|---|
| Parser, database, export, EDA, stop/continue | Done. **46 offline tests pass** (`python -m pytest -q`) |
| Tested on real pages | Pages 1, 2 and 3 saved from Chrome: 30 tenders, all correct |
| Full automatic crawl (`python -m cppp_tenders run`) | **Blocked by GeM's security firewall** (see section 3) |
| Workaround that works today | Save pages in the browser, then run `python -m cppp_tenders import-html <folder>` |

## 3. The blocker and the decisions made (important)

- **gem.gov.in blocks every non-browser request**, on every path, even `/robots.txt`. It returns
  HTTP 200 with an HTML page: "GeM Information Security: The page is blocked due to Security Issue",
  plus a support ID. The code detects this (`client.check_blocked`) and exits with **code 3**.
- **Decision: do NOT bypass it.** No browser User-Agent spoofing, no headless browser or Playwright
  to get past the bot check, no copying browser cookies or headers. The crawler stays honest:
  `LEAP-CPPP-TenderSync/0.1 (+contact: datascience@flodataanalytics.com)`, 1 request every 2 seconds.
- **Decision (user): do NOT email or contact GeM** (no helpdesk email). Don't push this route again.
- **The CPP Portal (eprocure.gov.in) is not usable either:**
  - The old public pages `eprocure.gov.in/cppp/latestactivetendersnew/cpppdata?page=N` now return
    **404**. The portal was rebuilt as a Vue app ("GeM-CPPP").
  - The new data service is `https://eprocure.gov.in/cppp/cpppapi/cpppTenderDetailsPublic/getCpppCentralTenderGried`
    (POST JSON). Requests and replies are **encrypted with a session `auth_token`** (`preLoginPost`
    and `decrypt` in their `app.js`). Reimplementing that would defeat their protection, so it
    was declined.
  - The old Tapestry pages (`/eprocure/app?page=FrontEndLatestActiveTenders`) are behind a CAPTCHA,
    so they are not used.
- **External repo checked:** github.com/PranavTamada/Tender_Scraper. Its CPPP scraper uses the old
  eprocure URLs (now 404). Its GeM scraper uses bidplus, not gem.gov.in/cppp. It also spoofs a
  Chrome User-Agent, runs 60 parallel requests and sets `ssl=False`. Nothing from it was adopted.

## 4. Site facts: gem.gov.in/cppp (verified on real saved pages)

- Listing URL: `https://gem.gov.in/cppp/{page}?order_by=tid&type=desc`, with 1-based pages.
  "Last" links to `/cppp/1801`.
- Rows are **server-rendered HTML**. There is no XHR/JSON call and no CSRF token for the listing.
- Sort options in the header links: `order_by` = `cdate` (closing), `odate` (opening), `pdate`
  (published), `tid`, `org`, `co`, `rid`, `dwn`; `type` = `asc` or `desc`. The current sort column
  shows an `s_desc.png` or `s_asc.png` arrow.
- Count line: `<p class="result">Showing 20 to 30 of<span> 18,010 </span>entries</p>`.
  The start is (page-1)*10. Plain `/cppp` with no page says "Showing 1 to 10".
- The page's own address is in its script: `var goto = 'https://gem.gov.in/cppp/3';`.
- Filter form: POST to the same URL with fields `tid`, `title`, `orgname`, `enddate` (date),
  `t_outrefid`, `search`. Not used yet; filtering by closing date could make paging stable.
- Table `div.table-responsive table.table` has 8 columns: Bid Submission Closing Date | Tender
  Opening Date | e-Published Date | Title/Ref.No./Tender Id | Organisation Name | Corrigendum |
  GeM Availability Report Id | Download.
- Dates look like `07-December-2026 03:00:00 PM` (IST). The 3rd column has a leading space.
- Title cell: `<a href=LINK target=_blank>TITLE</a>/REF/NO/TENDER_ID`.
  - Split rule: **title = the link text** (titles can contain `/`); **tender_id = after the LAST `/`**
    of the text after the link; **ref_no = everything in between** (can contain `/` and spaces).
  - Railway (IREPS) titles are often wrapped in `[ ... ]`, and some start with `[i] ...`. They are
    kept exactly as shown. Some source titles are cut short ("...consumable ite").
  - The links go to the source: IREPS PDFs (`www.ireps.gov.in/.../viewNitPdf_*.pdf`), eProcure
    (`eprocure.gov.in/eprocure/app?page=FrontEndTenderDetailsExternal...&tnid=`), or other NIC
    portals (e.g. `eprocurebemlgsl.nic.in`).
  - Tender id formats: numeric (IREPS, e.g. `107219008`) or eProcure style (`2026_NHAI_295571_1`).
- Corrigendum and Download were "N/A" on every page seen. Availability Report Id was always empty.
- Organisation can contain `||` (e.g. `BEML Limited||Mysore Complex||Engine Division`); it is kept as is.

## 5. Output format (agreed with the user): 18 fields, JSON and CSV

`tender_id, title, ref_no, title_ref_tender_id, title_link, organisation_name,
bid_submission_closing_date, bid_submission_closing_date_iso, tender_opening_date,
tender_opening_date_iso, e_published_date, e_published_date_iso, corrigendum,
gem_availability_report_id, download, source_page, page_number, scraped_at`

- Dates are given twice: as shown on the site, and as ISO with `+05:30`.
- An empty cell is `null`, which is different from the text `"N/A"`. A link in a cell is stored as the URL.
- `page_number` = start // 10 + 1, from the "Showing" line. It is metadata: it moves as new
  tenders arrive and is not recorded as a change.
- `source_page`: the saved-from comment if present, else rebuilt from `var goto` plus the sort arrow.
- `data/exports/cppp_tenders.json` has **one tender per line** (the user asked for row format) and
  is still a valid JSON list. `cppp_tenders.csv` is UTF-8 with BOM so it opens in Excel.
  `export --all` adds closed/unlisted tenders and a `status` column.
- The title link is never opened (the user's requirement: name and link only).

## 6. Code map (`cppp_tenders/`)

| File | Role |
|---|---|
| `config.py` | `Settings` from `.env` (prefix `CPPP_`): data dir, delay (min 1 s, default 2 s), timeout, retries, User-Agent, sort, resume hours (24) |
| `client.py` | `CpppClient.get_page(n)`: polite GET with retry/backoff (5/10/20/40 s on network errors, 5xx, 429); `check_blocked()` raises `BlockedError` |
| `parser.py` | `FIELDS`, `parse_page(html, url, scraped_at)` returns `PageResult(total, start, rows, problems)`; `split_title_cell`, `ist_iso`, `page_address`; checks the header columns and fails loudly if the layout changes |
| `db.py` | SQLite: `tenders` (PK tender_id, status active/closed/unlisted, first/last_seen, content_hash), `tender_changes`, `listing_pages` (resume), `sync_runs` (audit); `upsert_tender`, `close_unseen`; auto-adds new columns |
| `pipeline.py` | `crawl` (tqdm bar, resume, stop-safe), `import_html`, `export`, `stats` |
| `eda.py` | Report: completeness, organisations, closing-date buckets, publish months, ID formats, link websites, data quality, change history. Writes `data/exports/eda/*.txt/csv` |
| `__main__.py` | CLI: `crawl`, `run`, `import-html`, `export`, `eda`, `stats` |

Tests are in `tests/`: `test_parser.py`, `test_pipeline.py`, `test_eda.py`. Fixtures:
`real_page_1.html` (Chrome save), `real_page_3_source.html` (raw page source, has eProcure and
BEML rows), `listing_page.html` (rebuilt from screenshots; only the IREPS link is real),
`blocked_page.html` (GeM's real firewall reply).

## 7. Safety rules (carried over from gem_bids)

1. No silent empty results. A blocked page, error page or layout change raises an error and exits
   non-zero (2 = failed, 3 = blocked, 130 = Ctrl+C).
2. A crawl counts as `success` only if it collected 99% or more of the site's total. Only then are
   missing tenders marked `closed` (closing date passed) or `unlisted`. Test runs, imports and
   stopped runs never close anything.
3. Upsert by `tender_id`; every changed field goes to `tender_changes`.
4. Every run is logged in `sync_runs` (expected vs collected).
5. Stop and continue: each page's rows and its "done" mark are committed together, and a
   half-finished page is rolled back. A re-run skips pages done within 24 hours; page 1 is always
   re-read for the total. `--fresh` starts over. `run` exports what it has on Ctrl+C.
6. Polite: one request at a time, at least 1 second apart, honest User-Agent.
7. NULL is not "N/A". No personal data. Always keep the source link.

## 8. How to run (Windows PowerShell)

```powershell
cd "C:\Users\amits\Desktop\CPPP Tenders"
.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt   # use "python -m pip": pip.exe breaks because the path has a space
copy .env.example .env                          # first time only
python -m pytest -q                             # 46 passed

python -m cppp_tenders import-html saved_pages  # pages saved from the browser
python -m cppp_tenders export                   # writes data\exports\cppp_tenders.json + .csv
python -m cppp_tenders eda                      # analysis report
python -m cppp_tenders stats                    # counts + run log
python -m cppp_tenders run                      # full crawl (currently blocked: exit code 3)
python -m cppp_tenders crawl --max-pages 3      # small test crawl (closes nothing)
```

## 9. Open points and ideas

- Not yet answered by the user: should the `[ ... ]` brackets around railway titles be removed
  (only when the whole title is wrapped)?
- Paging is offset-based and sorted by tender id, so new tenders shift rows during a long crawl.
  The 99% check catches big gaps. Crawling per closing date with the `enddate` filter (as gem_bids
  does per end-date day) could make it exact, if access is ever allowed.
- LEAP API/UI integration is not started.
- The project is not a git repository yet.
