# AGENTS.md - Rental Scraper Rules

> **Created Date:** `2026-12-30`
> **Source:** `manual`
> **Tags:** #type/meta_doc #topic/home_living

Single source of agent instructions for the `rental-scraper` repository.

## Repository Layout

Keep scraping, scoring, reporting, and dashboard code at the repository root.

* **Core modules:** `contract.py`, `craigslist_scraper.py`, `scorer.py`, `url_generator.py`, `report_generator.py`, `run_daily.py`.
* **Static dashboard:** `index.html`, `app.js`, `.nojekyll` (served via GitHub Pages).
* **Generated outputs:** `data/` (`dashboard.json`, `report.md`, `shortlist.json`, `shortlist.md`, `seen_listings.json`, `run_history.jsonl`, `plots/*.svg`).
* **Config:** `contract.json` at repository root.

## Markdown Conventions

* **Un-enumerated headings:** Never use numbered headings (`## 1.`, `### A.`, `1.1`). Use clean, concise titles (two to six words).
* **Heading wording:** Never use `&` or `and` in section headings, titles, or table headers. Use concise nouns or compound terms (for example `## Risk Analysis` instead of `## Risks and Assumptions`).
* **Prose wording:** Avoid `&` in prose and document titles. Write `and`.
* **Restricted emojis:** Do not use decorative emojis in code, docs, logs, or responses. Only status circle emojis (`🔴`, `🟡`, `🟢`) are permitted where status indicators help.
* **Blank lines before lists:** Always insert a blank line before the first item of a Markdown list.
* **Table formatting:** Avoid raw LaTeX math triggers (`~`, `^`, `$`) inside table cells. Wrap currency or approximate values in backticks or note the unit in the column header.
* **Relative links:** Use relative paths for links between files inside this repository.
* **Timeless reports:** Keep auto-generated `REPORT.md` timeless and analytical with embedded `data/plots/*.svg`.
* **Inclusive terminology:** Avoid `master`, `blacklist`, and `whitelist`. Use `main`, `primary`, `allowlist`, and `denylist`. Reserve `telemetry` for literal sensor or phone-home streams; use `stats`, `summary`, or `status` for operational metrics.

## Python Style

* **Google Python Style Guide:** Two-space indentation, 80-character line limit, `from __future__ import annotations`, explicit type annotations, Google-style docstrings, and `logging` instead of `print`.
* **Import hygiene:** Place all imports at module top level sorted into four groups (`__future__`, standard library, third-party, project). Do not put imports inside functions or mutate `sys.path`.
* **Minimal dependencies:** Prefer Python standard library plus `beautifulsoup4` and `pytest`. Generate SVG plots without heavy plotting dependencies so CI stays fast.
* **Tests:** Keep synthetic unit tests in `*_test.py` files with zero real street numbers, names, or credentials.

## Repository Hygiene

* Never commit residential street numbers, names, API keys, `.env` files, or raw scrape caches.
* Keep raw scrape caches (`data/detail_cache.json`, `data/craigslist_raw.json`, `data/all_scored.json`) excluded so only compact dashboard artifacts publish to GitHub Pages.
* Store secrets exclusively in GitHub Actions repository secrets or local `.env` (documented via `.env.example`).

## Git Workflow

* Write plain-English imperative commit subjects with no conventional-commit prefixes (`feat:`, `fix:`, `chore:`).
* Group related edits into logical milestone commits with a blank line and bulleted body for multi-file changes.
