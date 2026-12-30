# rental-scraper

[![Live Dashboard](https://img.shields.io/badge/GitHub_Pages-Dashboard-1e3a5f?logo=github&style=flat)](https://jake-g.github.io/rental-scraper/)

Reusable, contract-driven Seattle rental discovery tool, automated report generator, and static GitHub Pages dashboard.

* **Live Dashboard:** [https://jake-g.github.io/rental-scraper/](https://jake-g.github.io/rental-scraper/)
* **Market Report:** [REPORT.md](REPORT.md) (auto-generated with SVG trend plots and tables)

## Overview

`rental-scraper` loads a declarative rental search contract (budget, neighborhood bounding boxes, commute baselines, property rules, and weighted feature keywords), scrapes public Craigslist listings with cached detail-page enrichment, scores every match, generates timeless SVG trend plots plus `data/report.md`, and publishes a zero-build static dashboard (`index.html`).

* **Photo galleries:** Detail-page enrichment extracts beds, baths, square footage, coordinates, address, descriptions, and Craigslist image galleries.
* **Safe refreshes:** If a scrape is blocked or returns zero listings, prior published data in `data/dashboard.json` is preserved and flagged.
* **Browser triage:** Starred and hidden listing states persist locally in `localStorage`.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run unit tests
pytest -q

# Run one scrape and regenerate report
./run_daily.sh

# Preview the static dashboard locally
python3 -m http.server 8000 --bind 127.0.0.1
```

## Repository Structure

| Path | Purpose |
| :--- | :--- |
| `contract.py` | Loads, validates, and matches profile contracts |
| `craigslist_scraper.py` | Scrapes Seattle search pages with cached detail enrichment |
| `email_scraper.py` | Optional Gmail IMAP parser for Zillow, Redfin, and Rent.com alerts |
| `scorer.py` | Scores listings, computes distance, builds map links |
| `url_generator.py` | Builds parameterized links for Craigslist, Zillow, Redfin, Rent.com, HotPads, Trulia |
| `report_generator.py` | Generates standalone SVG plots and `data/report.md` |
| `run_daily.py` | Orchestrates scrape, diffing, scoring, reporting, alerts, and `dashboard.json` |
| `run_daily.sh` | Shell wrapper supporting `--push` for server cron |
| `index.html`, `app.js` | Static slate-blue dashboard with dark mode |
| `contract.json` | Declarative rental search contract and scoring weights |
| `REPORT.md` | Auto-generated, timeless market report with embedded `data/plots/*.svg` |
| `data/` | Auto-generated dashboard JSON, shortlist, history, and SVG plots |

## Automation Setup

Three GitHub Actions workflows live under `.github/workflows/`:

* **`ci.yml`:** Runs `pytest` on code changes to `main` and pull requests.
* **`scrape.yml`:** Runs three times daily (`15 14,20,2 * * *` UTC, roughly 06:15, 12:15, and 18:15 PST) plus manual dispatch, committing updated `data/` artifacts when changed.
* **`pages.yml`:** Deploys the static site artifact to GitHub Pages on pushes to `main` and after `scrape.yml` succeeds.

### Server Fallback

Craigslist occasionally blocks or rate-limits shared cloud datacenter IP addresses. If `scrape.yml` logs `blocked_or_empty`, run the scraper from a residential host via cron:

```cron
15 6,12,18 * * * cd /path/to/rental-scraper && ./run_daily.sh --push >> /tmp/rental-scraper.log 2>&1
```

### Optional Secrets

Copy `.env.example` to `.env` locally, or configure the same keys as GitHub Actions repository secrets:

* `NTFY_TOPIC`: Optional `ntfy.sh` topic for push alerts on new high-scoring listings.
* `NTFY_MIN_SCORE`: Minimum score threshold for push alerts (default `30`).
* `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD`: Optional Gmail IMAP credentials for Zillow, Redfin, and Rent.com rental email-alert ingestion (plus optional `GMAIL_MAILBOX`, default `inbox`).
