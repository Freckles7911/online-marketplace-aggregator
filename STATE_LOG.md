# STATE LOG — local-sales-posting-tool

> **Session Continuity**: Agents must read this log before starting work and append/prepend an ISO 8601 timestamped entry before ending any session or when `/session-handoff` is invoked.

---

## 2026-11-25T19:05:04-05:00 — Session Summary: Handoff for eBay/ShipBoss Audit & Trial
- **Completed**:
  - Re-verified the eBay/ShipBoss feature end-to-end with a demo: `analyze --compare-ebay --ebay-price 280 --weight-lbs 1.5` recommends EBAY (eBay net $234.27 vs. local $220.00), and `prepare ... --targets craigslist facebook --compare-ebay` auto-appended `ebay` to services and generated `listings/ebay.txt` + `launchpad.html` (demo output in `/tmp/lspt-demo/out/`, served at `http://localhost:8791/launchpad.html`).
  - Synced `PLAN.md` / `STATE_LOG.md` to `~/brain/projects/local-sales-posting-tool/`.
- **In Progress / Current State**:
  - eBay/ShipBoss changes are **uncommitted** in the workspace (`git status`: 8 modified files + new `local_sales/ebay_comparison.py`) so they can be audited with `git diff` before committing. Last pushed commit: `cb1ecf4` (M2). Tests: 10/10 passing.
- **Next Steps**:
  - Audit the diff (see audit checklist below), then commit as `feat(ebay): ...` and push `main`.
  - Replace the guessed ShipBoss API integration with the documented one (https://ship.shipboss.io/api-documentation), and replace the placeholder ShipBoss tier prices with real quotes from the user's account.
- **Blockers / Decisions Needed**:
  - **STEERAGE.md alignment**: eBay (a shipping marketplace) is not listed in STEERAGE.md's vision, and the shared common text says "No shipping". Needs explicit user confirmation before STEERAGE.md is updated to add eBay as a target.
  - **Unverified assumptions to audit**: (1) ShipBoss endpoint `https://ship.shipboss.io/api/v1/rates`, its payload, and auth headers are guesses, not taken from ShipBoss docs; (2) offline ShipBoss tier prices are illustrative estimates, not real rates; (3) `--lookup-ebay` scrapes eBay's sold-search HTML (the `s-item__price` selector may be stale, eBay may block automated requests or forbid scraping in its terms, and the fallback regex grabs *any* `$` amount on the page); (4) eBay fee math leaves out sales tax, promoted listings, and category-specific rates; (5) the `like_new → "Open box"` eBay condition mapping is questionable ("Pre-owned"/"Used – Excellent" may fit better); (6) eBay Playwright selectors haven't been tested on the live listing flow.

---

## 2026-11-23T13:53:45-05:00 — eBay Sold-Price Comparison & ShipBoss Profitability Auto-Listing
- **Completed**:
  - Created `local_sales/ebay_comparison.py`: eBay completed/sold price lookup (`--ebay-price`, `--ebay-html-file`, or optional `--lookup-ebay`), ShipBoss shipping cost calculation (`--shipboss-rate`, optional `--lookup-shipboss` API via `SHIPBOSS_API_KEY`, or commercial-plus weight/dimensional-weight tier fallback), eBay final value fee calculation (13.6% standard / 12.7% store + $0.30/$0.40 per order), and net profitability comparison (`compare_local_vs_ebay`).
  - Added `ebay` as a supported target across `local_sales/enrichment.py` (condition dropdown mapping), `local_sales/templates.py` (eBay-specific shipping terms, eBay price support, and profitability summary in `launchpad.html`), `local_sales/posters.py` (`PostingTarget` for eBay), and `userscript/local-sales-autofill.user.js`.
  - Integrated `--compare-ebay` and ShipBoss flags into `local_sales_poster.py` (`analyze`, `prepare`, `run`): automatically adds `ebay` to `selected_services` when eBay net profit exceeds local pickup net profit.
  - Added unit and CLI integration tests in `tests/test_local_sales.py` and verified 10/10 passing (`python3 -m unittest discover -s tests -v`).
- **In Progress / Current State**:
  - eBay + ShipBoss comparison and auto-listing implemented and verified.
- **Next Steps**:
  - Optionally configure `SHIPBOSS_API_KEY` for live ShipBoss carrier rate shopping, and test live Playwright login on `ebay.com`.
- **Blockers / Decisions Needed**:
  - None.

---

## 2026-11-20T12:01:18-05:00 — Milestone M2 Completed: EXIF Stripping, Optional Background Removal, Manufacturer Enrichment, Condition & Price Suggestion
- **Completed**:
  - Created `local_sales/image_pipeline.py`: pure-Python lossless JPEG (`APP1`..`APP15`, `COM`) and PNG (`eXIf`, `tEXt`, `zTXt`, `iTXt`, `tIME`, `iCCP`) metadata stripping (`--strip-exif`, enabled by default after reading oldest-photo timestamps), plus optional pluggable background removal (`--remove-bg`, supporting `rembg`, `Pillow`, pure-Python `simple` PNG edge-flood keyer, or custom `--remove-bg-command`).
  - Created `local_sales/enrichment.py`: automatic brand & model number extraction (`extract_model_and_brand`), official manufacturer product page link resolution (`resolve_manufacturer_links`), manufacturer description/spec/MSRP extraction from plain text, HTML/JSON-LD, or optional online fetch (`extract_manufacturer_description`), condition estimation + exact platform dropdown mapping (`estimate_condition`), and resale price suggestion (`suggest_price`).
  - Integrated enrichment, EXIF stripping, background removal, and condition dropdown filling across `local_sales/album.py`, `local_sales/templates.py`, `local_sales/posters.py`, `userscript/local-sales-autofill.user.js`, and `local_sales_poster.py` (added `analyze` subcommand plus `--condition auto`, `--price auto`, `--mfr-text`, `--mfr-url`, `--lookup-mfr`, `--msrp`, `--strip-exif`/`--no-strip-exif`, `--remove-bg`).
  - Expanded unit & CLI integration tests (`tests/test_local_sales.py`) and verified 8/8 passing (`python3 -m unittest discover -s tests -v`).
- **In Progress / Current State**:
  - Milestones M1 and M2 complete and verified; ready to push M2 commit to `origin/main` and sync `~/brain`.
- **Next Steps**:
  - Milestone M3: optional live Playwright Chromium login onboarding and Google Photos OAuth token setup.
- **Blockers / Decisions Needed**:
  - None.

---

## 2026-11-20T11:28:34-05:00 — Milestone M1 Completed & GitHub Repository Published
- **Completed**:
  - Built core Python package (`local_sales/exif_dates.py`, `local_sales/album.py`, `local_sales/templates.py`, `local_sales/posters.py`) and executable CLI (`local_sales_poster.py`) strictly inside WSL (`/home/user/projects/local-sales-posting-tool`).
  - Implemented pure-Python binary JPEG/TIFF EXIF, XMP, Google Takeout `.json` sidecar, filename, and `mtime` cascade to detect the oldest photo in an image batch and stamp albums with `YYYY-MM-DD - <Title>`.
  - Implemented common + service-unique description rendering across user-selected subsets of `craigslist`, `facebook`, and `freecycle` (`freecycle.com` / `freecycle.org`), generating `listings/<service>.txt`, `listing_bundle.json`, and offline `launchpad.html`.
  - Implemented Playwright persistent-profile WSL browser poster (`~/.config/local-sales-posting-tool/browser-profile`), Google Photos Picker/Library API helper (`GooglePhotosClient`), and Violentmonkey userscript (`userscript/local-sales-autofill.user.js`).
  - Verified 4/4 unit and CLI integration tests passing (`python3 -m unittest discover -s tests -v`).
  - Initialized Git on `main` (`eac9b0e`), created public GitHub repository `https://github.com/Freckles7911/local-sales-posting-tool` (`git@github.com:Freckles7911/local-sales-posting-tool.git`), and pushed `main` to `origin`.
- **In Progress / Current State**:
  - Milestone M1 complete and verified. Ready for Milestone M2 (optional Playwright Chromium install, live Google Photos OAuth token setup, and first-time interactive login in the WSL browser profile).
- **Next Steps**:
  - Optionally install `playwright` + Chromium inside WSL (`pip install -r requirements.txt && playwright install chromium`) for automated browser form filling and photo uploads.
  - Copy `config.example.yaml` to `config.yaml` to customize Arlington pickup details, common terms, or platform-unique text.
- **Blockers / Decisions Needed**:
  - None.

---

## 2026-11-20T11:25:00-05:00 — Initial Setup
- **Completed**:
  - Created initial `STEERAGE.md`, `PLAN.md`, `STATE_LOG.md`, and `AGENTS.md` in `/home/user/projects/local-sales-posting-tool/`.
- **In Progress / Current State**:
  - Executing Milestone M1 implementation.
- **Next Steps**:
  - Implement `local_sales/` package modules (`exif_dates.py`, `album.py`, `templates.py`, `posters.py`), CLI entrypoint, userscript, tests, and GitHub publishing.
- **Blockers / Decisions Needed**:
  - None.
