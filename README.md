# CPPP tenders: daily run

This program reads every tender listed on **https://gem.gov.in/cppp** (tenders from the
Central Public Procurement Portal shown on GeM). It saves **today's list** as a JSON file
and a CSV file for LEAP.

- It opens a **visible Microsoft Edge window**, because GeM's firewall blocks plain scripts.
- It reads only the listing table. Tender links are saved but never opened.
- It never solves a CAPTCHA. If one appears, it waits for you.
- It never changes or deletes old files. Every run adds two new files to `data\today\`.

Updated 14 December 2026. Old files (earlier run folders, the October export, the old
database, backups, documentation and the old README) were moved to
`C:\Users\amits\Desktop\CPPP Tenders_archive\`. Nothing was deleted.

---

## 1. Daily run (do this every day)

Open PowerShell (or the VS Code terminal) and run:

```powershell
cd "C:\Users\amits\Desktop\CPPP Tenders"
.venv\Scripts\python.exe -m cppp_tenders full-check
```

1. Edge opens and reads every listing page by itself. Do not close it or click in it.
2. On 14 December 2026 the site had **288 tenders (29 pages)**, and the run took about **1 minute**.
3. When it finishes, the terminal shows:

```text
TODAY'S TENDERS (only what is on the website now, no old data): 286
  JSON: C:\Users\amits\Desktop\CPPP Tenders\data\today\cppp_tenders_2026-12-14_151647.json
  CSV:  C:\Users\amits\Desktop\CPPP Tenders\data\today\cppp_tenders_2026-12-14_151647.csv
  Deadline still ahead: 224

New 0, changed 0, deadline passed 0, missing 0, reappeared 0.
Status: partial; coverage: incomplete full check
```

**Use `full-check` for the daily run, not `quick-check`.** Only a full check reads every
page, so only it gives the whole website. A quick check reads only some pages.

### Open today's file

```powershell
# Newest JSON in VS Code
$today = Get-ChildItem ".\data\today\*.json" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
code $today.FullName

# Newest CSV in Excel
$today = Get-ChildItem ".\data\today\*.csv" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Invoke-Item $today.FullName
```

To open a file by its path, type `code` first and put the path in quotes:

```powershell
code "C:\Users\amits\Desktop\CPPP Tenders\data\today\cppp_tenders_2026-12-14_151647.json"
```

(Pasting a path on its own gives the red "is not recognized" error.)

### If something goes wrong

| What you see | What to do |
|---|---|
| A CAPTCHA or "blocked" page in Edge | Solve it in the Edge window, then press **Enter** in PowerShell. If it stays blocked, type `q` and try later. |
| You pressed Ctrl+C, or the internet dropped | Within 24 hours run: `.venv\Scripts\python.exe -m cppp_tenders full-check --resume` |
| "Could not start check" / lock message | Another run is still open. Close the old scraper Edge window and terminal, then try again. Never run two checks at once. |
| `Status: partial` | Expected right now. See section 4. Today's file is still correct. |
| `Status: needs_review` | Many tenders left the site at once. Nothing was marked missing. Run again with `--save-run-folder` and look at `review_missing_upcoming.json` in that run folder before you do anything else. |

---

## 2. Today's files: `data\today\`

**This is the folder to use every day.**

```text
data\today\
  cppp_tenders_2026-12-14_151647.json
  cppp_tenders_2026-12-14_151647.csv
  cppp_tenders_2026-12-15_...json      <- tomorrow's run
  ...
```

| | |
|---|---|
| **What is in it** | Only the tenders seen on the website **in that run**. No old data. |
| **Name** | `cppp_tenders_<date>_<time>`. The time is when the run finished (Indian time). |
| **JSON** | One tender per line, still a valid JSON list. |
| **CSV** | The same rows. Opens directly in Excel (UTF-8). |
| **Two runs on one day** | You get two pairs of files. Nothing is overwritten. Use the newest. |
| **A stopped run (Ctrl+C)** | Its file has only the pages read before you stopped. |

### Columns (the same 18 in JSON and CSV)

| Column | Example / meaning |
|---|---|
| `tender_id` | `2026_MES_794127_1` or `107219008` |
| `title` | The tender title (the blue link text on the site) |
| `ref_no` | Reference number, for example `8151/2026-2027/E8` |
| `title_ref_tender_id` | The whole cell as shown: `title/ref no/tender id` |
| `title_link` | Link to the tender on its source portal (never opened by the program) |
| `organisation_name` | Buyer, for example `NTPC Limited`. Can contain `\|\|` between levels. |
| `bid_submission_closing_date` | As shown: `12-November-2026 06:00:00 PM` |
| `bid_submission_closing_date_iso` | Same date as ISO: `2026-11-12T18:00:00+05:30` |
| `tender_opening_date` / `_iso` | Opening date, in the same two forms |
| `e_published_date` / `_iso` | Publication date, in the same two forms |
| `corrigendum` | `N/A`, or a link |
| `gem_availability_report_id` | Usually empty (`null`) |
| `download` | `N/A`, or a link |
| `source_page` | The listing page address the row came from |
| `page_number` | The page it was on when read. It moves as the list changes; this is not a change to the tender. |
| `scraped_at` | When it was read (Indian time) |

`N/A` means the site showed "N/A". `null` means the cell was empty. The two are kept
apart. Dates and titles are saved exactly as the site shows them, even when they look odd.

**Note:** the site's list can include a few tenders whose closing date has already
passed. The terminal's "Deadline still ahead" line counts only the tenders that are still open.

---

## 3. Full report (optional)

By default a run saves **only** today's JSON and CSV. The history of every tender (first
seen, changes, deadlines) is still kept inside `data\tracking.db`, so tomorrow's run can still
tell what is new or changed.

When you want the full report for one run, add `--save-run-folder`:

```powershell
.venv\Scripts\python.exe -m cppp_tenders full-check --save-run-folder
```

This also makes a folder `data\runs\<date>_full_run<N>_<code>\` (about **56 MB**) with
`report.html`, `new_tenders.json`, `changed_tenders.json` (old and new values),
`deadline_passed.json`, `missing_and_reappeared.json`, `current_tenders.json`,
`final_tenders.json` (all ~18,000 tenders ever tracked), `summary.json` and checks.
Open its report with:

```powershell
$latestRun = Get-ChildItem ".\data\runs" -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Invoke-Item (Join-Path $latestRun.FullName "report.html")
```

**Disk space:** daily runs without `--save-run-folder` add only about 0.5 MB a day.

---

## 4. Known issues (December 2026)

- **Every full check says `partial`.** The GeM website itself shows two NTPC tenders twice on
  the same page (`NTPC_R3_0000073172` and `NTPC_R3_0000070568`). The site says 288 rows, but
  there are only 286 different tenders. The strict check expects 288 different tenders, so
  it says `partial` and does not mark any tender as missing. **Today's file is still
  complete.** Changing this rule is waiting for a decision.
- **The site has shrunk.** About 18,000 tenders on 29 Oct, 14,147 on 2 Nov, and 288 on 14 Dec,
  with no new tenders since 2 Nov. The cause is unknown (it is GeM's side).
- **If the site grows back to thousands of tenders,** a full check takes longer: about
  50 minutes for 14,000 tenders. Then you can run `quick-check` on most days (reads about 60
  pages and gives only part of the site) and `full-check` once a week.
- The CPPP list has no price column, so price changes cannot be tracked.
- Absence from the list does not prove a tender was cancelled; tender links are not opened.

---

## 5. Setup (only once, already done on this computer)

```powershell
cd "C:\Users\amits\Desktop\CPPP Tenders"
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
copy .env.example .env
```

Use `.venv\Scripts\python.exe -m pip`, not `pip`: `pip.exe` breaks because the folder
name has a space. Microsoft Edge must be installed. To use Chrome instead, add
`--browser chrome` to the run command.

Check that everything works (offline, about 10 seconds):

```powershell
.venv\Scripts\python.exe -m pytest -q
```

It should end with `96 passed`.

---

## 6. Extra options

```powershell
# Full check, keep tenders seen in the last 7 days in current_tenders.json (default 10)
.venv\Scripts\python.exe -m cppp_tenders full-check --fresh-days 7

# Exit instead of waiting when a CAPTCHA/block appears
.venv\Scripts\python.exe -m cppp_tenders full-check --no-prompt

# Quick check: only some pages (newest + closing soon)
.venv\Scripts\python.exe -m cppp_tenders quick-check
.venv\Scripts\python.exe -m cppp_tenders quick-check --days 14 --pages-per-pass 100
```

Do not use `--missing-limit-pct` unless you have checked `review_missing_upcoming.json`.
It turns off a safety guard for that run.

### Old commands: do not use for the daily run

`run`, `crawl`, `browser-run`, `import-html` and `export` are the first version of this
program. `run` and `crawl` are blocked by GeM's firewall. `browser-run` and `export`
write `data\exports\cppp_tenders.json` and `.csv`. The old export of about 17,782 tenders
is now in the archive. Their details are in
`C:\Users\amits\Desktop\CPPP Tenders_archive\documentation\README_before_2026-12-14.md`.

---

## 7. Where everything is

```text
CPPP Tenders\
  README.md                  this file
  PROJECT_CONTEXT.md         project history and decisions
  cppp_tenders\              the program
  tests\                     offline tests
  data\
    today\                   <- DAILY FILES: only today's website tenders (JSON + CSV)
    tracking.db              needed: all tenders ever seen and all changes (do not delete)
    browser-profile\         needed: the Edge profile the run uses (do not delete)
    logs\                    run log
    sync.lock                stops two runs at once (do not delete)
    runs\                    only appears when you use --save-run-folder

CPPP Tenders_archive\        old files moved out on 14 Dec 2026 (safe to keep or delete later)
  data\runs\                 8 old run folders (29 Oct - 14 Dec)
  data\exports\              October export (cppp_tenders.json/.csv, json_audit)
  data\tenders.db            old database
  data\backups\              backups made before upgrades
  data\feature-check\, data\browser-live-check\, saved_pages\   old test files
  documentation\             manager report, technical documentation, old README
```

Exit codes: `0` finished, `2` failed or needs review, `3` blocked by the firewall,
`130` stopped with Ctrl+C.
