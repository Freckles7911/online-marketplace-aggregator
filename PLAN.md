# PLAN — local-sales-posting-tool

> **Alignment**: All tasks in this plan implement the intent defined in `STEERAGE.md`. Check off (`[x]`) tasks as they are verified and completed.

## Milestone: M1 — Core CLI, Album Builder, Multi-Service Posters & Publishing
- [x] Initialize project governance files (`STEERAGE.md`, `PLAN.md`, `STATE_LOG.md`, `AGENTS.md`)
- [x] Implement pure-Python EXIF/XMP/sidecar/filename oldest-photo detection (`local_sales/exif_dates.py`)
- [x] Implement date-stamped album creator & optional Google Photos API client (`local_sales/album.py`)
- [x] Implement common + service-unique description composer & offline HTML launchpad (`local_sales/templates.py`)
- [x] Implement Playwright persistent-profile browser poster (`local_sales/posters.py`) and Violentmonkey userscript (`userscript/local-sales-autofill.user.js`)
- [x] Implement CLI entrypoint (`local_sales_poster.py`), `config.example.yaml`, `requirements.txt`, `.gitignore`, and `README.md`
- [x] Write and verify unit & CLI integration tests (`tests/test_local_sales.py`)
- [x] Initialize Git on `main`, create GitHub repo `Freckles7911/local-sales-posting-tool`, push `main`, and sync `~/brain/projects/local-sales-posting-tool/`

## Milestone: M2 — EXIF Stripping, Optional Background Removal, Manufacturer Enrichment, Condition & Price Suggestion
- [x] Implement pure-Python lossless JPEG/PNG metadata stripping & optional background removal pipeline (`local_sales/image_pipeline.py`)
- [x] Implement brand/model extraction, manufacturer product links & text/HTML description extraction, condition estimation + dropdown mapping, and price suggestion (`local_sales/enrichment.py`)
- [x] Integrate EXIF stripping & optional background removal into `create_dated_album` (`local_sales/album.py`) after reading oldest-photo timestamps
- [x] Integrate enrichment, condition dropdown auto-selection, and price suggestions into `templates.py`, `posters.py`, `userscript/local-sales-autofill.user.js`, and `local_sales_poster.py` (`analyze` + `prepare`/`run` flags)
- [x] Expand unit and CLI test suite (`tests/test_local_sales.py` — 8/8 passing) and push updates to GitHub & `~/brain`

## Milestone: M2.5 — eBay Sold-Price Comparison & ShipBoss Profitability Auto-Listing
- [x] Implement eBay sold-price lookup/HTML parser, ShipBoss rate-shopping & commercial-tier estimator, and net profitability comparison (`local_sales/ebay_comparison.py`)
- [x] Add `ebay` service support across `enrichment.py`, `templates.py`, `posters.py`, and `userscripts/local-sales-autofill.user.js`
- [x] Integrate `--compare-ebay` and ShipBoss options into `local_sales_poster.py` (`analyze`, `prepare`, `run`) to auto-list on eBay when more profitable
- [x] Add unit & CLI integration tests (`tests/test_local_sales.py` — 10/10 passing)
- [x] Confirm with user to add eBay and unified Buy + Sell scope to `STEERAGE.md`
- [ ] Align ShipBoss API client with official docs (https://ship.shipboss.io/api-documentation) and calibrate tier rates from real ShipBoss quotes
- [ ] Review eBay condition mapping (`like_new` → `Open box`) and fees (sales tax, promoted listings, category rates)
- [ ] Verify eBay Playwright selectors against live listing flow (review mode)

## Milestone: M3 — Desktop Buy + Sell Unification, `Alt+Z` Element Zapper & Local Junk Learner
- [x] Update `STEERAGE.md`, `.gitignore`, and consolidate userscripts under `userscripts/`
- [x] Implement zero-dependency `local_sales/buying/` package (`watchlist.py`, `storage.py`, `junk_learner.py`, `ebay_buyer.py`, `alerts_ingest.py`, `digest.py`) + `watchlist.example.yaml`
- [x] Implement desktop `userscripts/marketplace-zapper-scrubber.user.js` (`Alt+Z` Element Zapper, live Naive Bayes junk predictor, deal badges, Vault & JSON sync)
- [x] Integrate `watch` CLI subcommands (`init`, `add`, `list`, `ingest`, `train`, `check`, `export-scrubber`, `schedule-unit`) into `local_sales_poster.py` and update `README.md`
- [x] Add comprehensive buying/zapper/learner unit & CLI tests (`tests/test_buying.py`) and verify full suite (`15/15` passing)

## Upcoming Milestones

### M4 — Live Credentials & Interactive Onboarding
- [ ] Configure `EBAY_CLIENT_ID` / `EBAY_CLIENT_SECRET` for live Browse API weekly checks and enable `systemctl --user enable --now local-sales-watch.timer`
- [ ] Configure CamelCamelCamel watchlist RSS / alert email ingestion (`.eml` or dedicated IMAP label)
- [ ] Document and test interactive Google Photos OAuth 2.0 client credentials setup (`credentials.json`)
- [ ] Verify persistent Playwright profile login sessions for Craigslist, Facebook Marketplace, Freecycle, and eBay in WSL

## Backlog / Icebox
- [ ] Add optional interactive TUI picker for selecting subset of photos from a directory
- [ ] Add optional image downscaling option before marketplace upload
