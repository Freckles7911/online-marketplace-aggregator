# STEERAGE — local-sales-posting-tool

> **Authoritative Human Intent**: Agents must read this file before starting work and treat its directives, constraints, and non-goals as authoritative.

## Vision & Objective
- **Primary Goal**: Automate local-first **Buy + Sell** workflows from WSL Linux (desktop-first):
  - **Selling Pipeline**:
    1. Point to a batch of local images, a directory, a Google Takeout ZIP, or an optional Google Photos Picker selection.
    2. Automatically determine the **oldest photo** in the batch (EXIF -> XMP -> Google Takeout `.json` sidecar -> filename -> filesystem `mtime`), create a date-stamped album (`YYYY-MM-DD - <Title>` / `YYYY-MM-DD_<slug>`), strip all EXIF/XMP/IPTC/comment/PNG metadata from staged copies by default (`--strip-exif`), and optionally remove backgrounds (`--remove-bg`) with optional sync to Google Photos.
    3. Enrich listings by extracting brand & model numbers, linking manufacturer product pages, extracting manufacturer descriptions/specs/MSRP from text or HTML, estimating condition + platform dropdown mappings, suggesting resale prices, and comparing local cash vs. eBay + ShipBoss profitability (`--compare-ebay`).
    4. Compose descriptions for user-selected targets among **Craigslist**, **Facebook Marketplace**, **Freecycle** (`freecycle.com` / `freecycle.org`), and **eBay** combining **common policy text** (e.g., cash only, no shipping, no checks, meet in Arlington for local targets) and **service-unique text** (e.g., Craigslist chat/email relay only, or ShipBoss shipping terms for eBay).
    5. Upload photos and populate listing forms (including condition dropdowns when present) via a WSL-isolated Playwright persistent browser profile (`~/.config/local-sales-posting-tool/browser-profile`), an offline HTML launchpad (`launchpad.html`), and a Violentmonkey userscript (`userscripts/local-sales-autofill.user.js`).
  - **Buying & Deal-Hunting Pipeline (Desktop-First)**:
    1. Maintain a local `watchlist.yaml`/`watchlist.json` covering both specific products (brand, model, Amazon ASIN, CamelCamelCamel benchmarks, target price) and broad local category searches (Arlington `22201`).
    2. Run automated weekly checks (via `systemd --user` timer with `Persistent=true`) querying the official free **eBay Browse API** (`sort=bestMatch` -> deterministic anti-junk filtering -> landed-cost re-ranking), plus sanctioned ingestion of **CamelCamelCamel** RSS/alert emails, **Craigslist** saved-search emails, **Freecycle / Trash Nothing** town alerts, and desktop userscript captures.
    3. Store deduplicated listings and weekly price-history snapshots in local SQLite (`~/.config/local-sales-posting-tool/buy_history.sqlite3`) and generate a self-contained **Weekly HTML Deal Digest** (`deal_digest.html`) with cross-platform comparison matrices, inline SVG price-history sparklines, and 1-click verification links.
    4. Provide a desktop uBlock-style **`Alt+Z` Element Zapper** (`userscripts/marketplace-zapper-scrubber.user.js` + `deal_digest.html`) paired with a local self-learning Naive Bayes junk predictor (`local_sales/buying/junk_learner.py`) that trains on user zaps and restores without auto-submitting platform report forms.
- **Repository**:
  - Local Path: `/home/user/projects/local-sales-posting-tool`
  - GitHub Remote: `Freckles7911/local-sales-posting-tool` (`https://github.com/Freckles7911/local-sales-posting-tool`)
- **Target Audience / Environment**: Windows Subsystem for Linux (WSL2 / Ubuntu Linux) with Python 3.9+ (tested on Python 3.14). Strictly self-contained inside WSL without touching the Windows host installation.

## Architectural Principles & Constraints
- **Local & Offline-First Core**: Core EXIF binary parsing, oldest-photo detection, date-stamped album assembly, listing description templating, `listing_bundle.json`, `launchpad.html`, and the entire buying package (`local_sales/buying/`: watchlist, SQLite history, Naive Bayes junk learner, eBay Browse API client, alert email/RSS ingestion, and `deal_digest.html`) must require **zero mandatory third-party packages** (pure Python standard library, with optional `PyYAML` support when available).
- **WSL Isolation**: All files, browser profiles (`~/.config/local-sales-posting-tool/browser-profile`), SQLite databases (`~/.config/local-sales-posting-tool/buy_history.sqlite3`), `systemd --user` timers, temporary staging directories, and caches stay inside Linux/WSL (`/home/user/...` or `/tmp`), never touching `/mnt/c` or the Windows installation.
- **Modular & Reviewable Architecture**: Separate timestamp extraction (`local_sales/exif_dates.py`), lossless metadata stripping & background removal (`local_sales/image_pipeline.py`), album/Google Photos integration (`local_sales/album.py`), product/condition/price enrichment (`local_sales/enrichment.py`), eBay profitability comparison (`local_sales/ebay_comparison.py`), template composition (`local_sales/templates.py`), browser automation (`local_sales/posters.py`), buying suite (`local_sales/buying/`), and CLI entrypoint (`local_sales_poster.py`).
- **Safe Default Review Mode & Sanctioned Access**: Browser posting defaults to `--submit-mode review`; buying ingestion uses only official APIs (eBay Browse API), user alert emails/RSS, and desktop userscript-assisted capture.

## Non-Goals (Out of Scope)
- Modifying, reading, or installing software on the host Windows filesystem (`/mnt/c/...`).
- Solving, bypassing, or circumventing CAPTCHAs, anti-bot challenges, or platform authentication walls.
- Auto-submitting platform report/flag forms or scraping login-gated Facebook Marketplace feeds headless.
- Heavyweight native GUI toolkits or cloud-hosted backend servers.
- Modifying `/home/user/projects/fb-marketplace-scrubber` (kept untouched for mobile Pixel 6 use while desktop features live in `userscripts/`).

## Key Decisions & Trade-offs
| Date (ISO 8601) | Decision | Rationale |
| :--- | :--- | :--- |
| 2026-11-20 | Pure-Python binary JPEG/TIFF EXIF parser for oldest-photo detection | Eliminates external dependency on `Pillow` or `exiftool` so core album creation works everywhere in WSL out of the box |
| 2026-11-20 | Two-layer posting automation: `prepare` bundle/HTML launchpad + Playwright persistent WSL profile + Violentmonkey userscript | Craigslist, Facebook Marketplace, and Freecycle lack free public consumer write APIs; persistent WSL browser sessions + userscript give reliable automation without fragile unauthenticated scraping |
| 2026-11-20 | Default `--submit-mode review` before final publish click | Prevents accidental mispriced or incomplete public postings while automating 100% of photo uploads and form entry |
| 2026-11-20 | Normalize `freecycle.com` and `freecycle.org` to `freecycle` | Matches natural user terminology while targeting Freecycle's active web posting domain (`freecycle.org`) |
| 2026-11-20 | Pure-Python JPEG/PNG metadata stripping AFTER oldest-photo timestamp extraction | Preserves accurate album date stamping from original files while ensuring staged/uploaded photos contain zero EXIF/XMP/GPS metadata |
| 2026-11-20 | Pluggable background removal (`rembg`, `Pillow`, pure-Python `simple` PNG edge keyer, or `command`) | Allows zero-dependency fallback on PNGs while supporting full AI cutouts (`rembg`) when installed |
| 2026-12-03 | Desktop-first `Alt+Z` Element Zapper + pure-stdlib Naive Bayes junk learner | Lets users 1-click zap bait listings (`$1` make-offer, parts, accessories) and continuously train both browser scrubbing and weekly eBay/alert ranking without cloud ML or platform-report automation |
| 2026-12-03 | eBay Browse API (`sort=bestMatch` + anti-junk re-rank) & sanctioned alerts/RSS | Solves eBay lowest-price search noise using free official APIs while avoiding Cloudflare/CAPTCHA bypasses on Amazon/CCC/Craigslist/FB/Freecycle |
