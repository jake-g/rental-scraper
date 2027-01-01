"""Daily rental scraper runner with multi-source ingestion and archive tracking."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import logging
import os
from pathlib import Path
import re
from typing import Any
from urllib.error import URLError
from urllib.request import Request
from urllib.request import urlopen

from contract import load_contract
from craigslist_scraper import scrape_from_contract
from email_scraper import fetch_rental_emails
from report_generator import build_report_markdown
from report_generator import generate_plots
from scorer import rank_listings
from scorer import render_shortlist_markdown
from url_generator import build_url_bundle
from url_generator import inject_into_tracker

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"


def _load_dotenv(env_path: Path) -> None:
  """Loads simple KEY=VALUE lines from a local .env file if present."""
  if not env_path.exists():
    return
  for raw_line in env_path.read_text(encoding="utf-8").splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
      continue
    key, value = line.split("=", 1)
    key = key.strip()
    value = value.strip().strip('"').strip("'")
    if key and key not in os.environ:
      os.environ[key] = value


def _update_seen_store(
    scored_listings: list[dict[str, Any]],
    seen_path: Path,
    run_date: str,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
  """Updates cumulative seen-listings archive and returns newly seen URLs."""
  seen: dict[str, dict[str, Any]] = {}
  if seen_path.exists():
    seen = json.loads(seen_path.read_text(encoding="utf-8"))

  new_urls: set[str] = set()
  for item in scored_listings:
    url = str(item.get("url", ""))
    if not url:
      continue
    price = item.get("price")
    meta = {
        "title": item.get("title"),
        "source": item.get("source"),
        "neighborhood": item.get("neighborhood"),
        "property_type": item.get("property_type"),
        "beds": item.get("beds"),
        "baths": item.get("baths"),
        "sqft": item.get("sqft"),
        "score": item.get("score"),
        "excluded": bool(item.get("excluded", False)),
        "address": item.get("address"),
    }
    if url not in seen:
      new_urls.add(url)
      seen[url] = {
          **meta,
          "first_seen": run_date,
          "last_seen": run_date,
          "price_history": [{"date": run_date, "price": price}],
      }
    else:
      entry = seen[url]
      entry.update(meta)
      entry["last_seen"] = run_date
      history = entry.setdefault("price_history", [])
      if not history or history[-1].get("price") != price:
        history.append({"date": run_date, "price": price})

  seen_path.parent.mkdir(parents=True, exist_ok=True)
  seen_path.write_text(json.dumps(seen, indent=2), encoding="utf-8")
  return seen, new_urls


def _load_history(history_path: Path) -> list[dict[str, Any]]:
  """Reads JSONL run history into a list of dicts."""
  if not history_path.exists():
    return []
  rows = []
  for line in history_path.read_text(encoding="utf-8").splitlines():
    if line.strip():
      rows.append(json.loads(line))
  return rows


def _send_ntfy_alert(new_ranked: list[dict[str, Any]]) -> None:
  """Sends an optional ntfy.sh alert if NTFY_TOPIC is configured."""
  topic = os.environ.get("NTFY_TOPIC", "").strip()
  if not topic or not new_ranked:
    return
  min_score = int(os.environ.get("NTFY_MIN_SCORE", "35"))
  notable = [item for item in new_ranked if item["score"] >= min_score]
  if not notable:
    return

  top = notable[0]
  body_lines = [
      f"[{i['score']}] ${i.get('price', '?')}/mo ({i.get('source', '')}) - "
      f"{i['neighborhood']} - {i['title']}"
      for i in notable[:5]
  ]
  payload = "\n".join(body_lines).encode("utf-8")
  url = f"https://ntfy.sh/{topic}"
  req = Request(
      url,
      data=payload,
      headers={
          "Title": f"{len(notable)} new rental match(es) - top {top['score']}",
          "Click": str(top.get("url", "")),
          "Tags": "house",
      },
      method="POST",
  )
  try:
    with urlopen(req, timeout=10):
      logger.info("Sent ntfy alert for %d listings", len(notable))
  except (URLError, TimeoutError) as exc:
    logger.warning("Failed to send ntfy alert: %s", exc)


def render_daily_shortlist_md(
    ranked: list[dict[str, Any]],
    new_urls: set[str],
    run_date: str,
    total_raw: int,
) -> str:
  """Renders the daily shortlist Markdown with a New Today section."""
  new_ranked = [item for item in ranked if item.get("url") in new_urls]
  lines = [
      f"# Daily Rental Shortlist ({run_date})",
      "",
      f"* **Raw listings fetched:** `{total_raw}`",
      f"* **Qualified listings:** `{len(ranked)}`",
      f"* **New qualified today:** `{len(new_ranked)}`",
      "",
      "## New Today",
      "",
  ]
  if new_ranked:
    lines.append(render_shortlist_markdown(new_ranked))
  else:
    lines.append("No new qualified listings since the previous run.\n")

  lines.extend(["## Active Qualified Listings", ""])
  if ranked:
    lines.append(render_shortlist_markdown(ranked))
  else:
    lines.append("No active qualified listings in this run.\n")
  return "\n".join(lines)


def _compact_listing_for_dashboard(
    item: dict[str, Any],
    seen_entry: dict[str, Any] | None,
    is_new: bool,
) -> dict[str, Any]:
  """Builds a clean, frontend-ready listing dict for dashboard.json."""
  desc = str(item.get("description", ""))
  snippet = desc if len(desc) <= 340 else f"{desc[:337]}..."
  return {
      "url": item.get("url"),
      "source": item.get("source"),
      "title": item.get("title"),
      "price": item.get("price"),
      "effective_monthly": item.get("effective_monthly"),
      "utilities_included": item.get("utilities_included", False),
      "internet_included": item.get("internet_included", False),
      "beds": item.get("beds"),
      "baths": item.get("baths"),
      "sqft": item.get("sqft"),
      "property_type": item.get("property_type"),
      "neighborhood": item.get("neighborhood"),
      "neighborhood_id": item.get("neighborhood_id"),
      "neighborhood_tier": item.get("neighborhood_tier"),
      "location": item.get("location"),
      "address": item.get("address"),
      "zip": item.get("zip"),
      "lat": item.get("lat"),
      "lon": item.get("lon"),
      "distance_miles": item.get("distance_miles"),
      "ebike_min": item.get("ebike_min"),
      "bus_min": item.get("bus_min"),
      "bus_routes": item.get("bus_routes", []),
      "score": item.get("score"),
      "triage_tier": item.get("triage_tier"),
      "subscores": item.get("subscores", {}),
      "noise_risk": item.get("noise_risk"),
      "nearest_highway": item.get("nearest_highway"),
      "nearest_highway_m": item.get("nearest_highway_m"),
      "excluded": item.get("excluded", False),
      "outside_target": item.get("outside_target", False),
      "exclude_reasons": item.get("exclude_reasons", []),
      "breakdown": item.get("breakdown", []),
      "images": [
          img
          for img in (item.get("images") or [])[:10]
          if "maps.googleapis.com" not in str(img).lower()
          and "key=aiza" not in str(img).lower()
      ],
      "attributes": item.get("attributes", [])[:12],
      "available_on": item.get("available_on"),
      "posted_at": item.get("posted_at"),
      "snippet": snippet,
      "links": item.get("links", {}),
      "is_new": is_new,
      "first_seen": seen_entry.get("first_seen") if seen_entry else None,
      "last_seen": seen_entry.get("last_seen") if seen_entry else None,
      "price_history": (
          seen_entry.get("price_history", []) if seen_entry else []
      ),
  }


def _load_imported_listings(
    imported_path: Path, max_age_days: int = 21
) -> list[dict[str, Any]]:
  """Loads non-expired offline imported listings (Zillow/Redfin HTML seeds)."""
  if not imported_path.exists():
    return []
  try:
    items = json.loads(imported_path.read_text(encoding="utf-8"))
  except json.JSONDecodeError:
    return []
  cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
  fresh = []
  for item in items:
    ts_raw = item.get("imported_at")
    if ts_raw:
      try:
        ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
        if ts < cutoff:
          continue
      except ValueError:
        pass
    fresh.append(item)
  return fresh


def _norm_addr_key(item: dict[str, Any]) -> str:
  """Returns a normalized street-address key for cross-source deduplication."""
  addr = str(item.get("address") or "").strip().lower()
  if not addr:
    return ""
  # Normalize "Unit B" / "#B" / "Apt 1" and strip trailing unit designators.
  addr = re.sub(r"\b(?:unit|apt\.?|suite|ste\.?)\s*[#]?\w+\b", "", addr)
  addr = re.sub(r"#\s*\w+\b", "", addr)
  cleaned = re.sub(r"[^a-z0-9]", "", addr)
  return cleaned if len(cleaned) >= 6 else ""


def _merge_sources(batches: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
  """Deduplicates listings across Craigslist, email, and imported HTML.

  When the same property appears on multiple sources (for example Zillow and
  Redfin), combines their photo lists and keeps the richer description/specs.
  """
  merged: list[dict[str, Any]] = []
  by_url: dict[str, dict[str, Any]] = {}
  by_addr: dict[str, dict[str, Any]] = {}

  for batch in batches:
    for raw in batch:
      item = dict(raw)
      url = str(item.get("url", "")).strip()
      if not url:
        continue
      addr_key = _norm_addr_key(item)
      existing = by_url.get(url)
      if existing is None and addr_key and addr_key in by_addr:
        cand = by_addr[addr_key]
        p1, p2 = cand.get("price"), item.get("price")
        if p1 is None or p2 is None or abs(int(p1) - int(p2)) <= 250:
          existing = cand

      if existing is None:
        item.setdefault("images", [])
        merged.append(item)
        by_url[url] = item
        if addr_key:
          by_addr[addr_key] = item
      else:
        # Merge photos (prefer HTTPS).
        imgs = list(existing.get("images") or [])
        for img in item.get("images") or []:
          if img not in imgs and str(img).startswith("http"):
            imgs.append(img)
        existing["images"] = imgs[:12]
        # Keep longer description.
        if len(str(item.get("description") or "")) > len(
            str(existing.get("description") or "")
        ):
          existing["description"] = item["description"]
        # Fill missing scalar fields.
        for k in ("beds", "baths", "sqft", "lat", "lon", "zip", "address"):
          if existing.get(k) in (None, "") and item.get(k) not in (None, ""):
            existing[k] = item[k]
        if existing.get("property_type") == "unknown" and item.get("property_type"):
          existing["property_type"] = item["property_type"]
        # Prefer townhome over generic house if either source says townhome.
        if item.get("property_type") == "townhome" and existing.get("property_type") == "house":
          existing["property_type"] = "townhome"
        src = str(item.get("source") or "")
        if src and src != existing.get("source"):
          also = existing.setdefault("also_on", [])
          if src not in also:
            also.append(src)
        by_url[url] = existing

  return merged


def _build_archive_rows(
    seen: dict[str, dict[str, Any]], active_urls: set[str]
) -> list[dict[str, Any]]:
  """Builds a compact cumulative archive of qualified listings seen over time."""
  rows = []
  for url, entry in seen.items():
    if entry.get("excluded", False):
      continue
    ph = entry.get("price_history", [])
    first_price = ph[0].get("price") if ph else None
    last_price = ph[-1].get("price") if ph else None
    delta = (
        (last_price - first_price)
        if (first_price is not None and last_price is not None)
        else None
    )
    rows.append({
        "url": url,
        "title": entry.get("title") or url,
        "source": entry.get("source") or "unknown",
        "neighborhood": entry.get("neighborhood") or "Unknown",
        "beds": entry.get("beds"),
        "baths": entry.get("baths"),
        "score": entry.get("score"),
        "first_seen": entry.get("first_seen"),
        "last_seen": entry.get("last_seen"),
        "active": url in active_urls,
        "price": last_price,
        "price_delta": delta,
        "price_changes": max(0, len(ph) - 1),
    })
  return sorted(
      rows,
      key=lambda r: (str(r.get("last_seen") or ""), r.get("score") or -999),
      reverse=True,
  )[:250]


def main() -> None:
  """Runs the scrape, diff, score, report, and dashboard pipeline."""
  parser = argparse.ArgumentParser(description="Daily rental scraper runner")
  parser.add_argument(
      "--profile",
      type=str,
      default="",
      help="Optional local profile directory containing contract.json and tracker.md.",
  )
  parser.add_argument(
      "--contract",
      type=Path,
      help="Optional explicit contract JSON path (overrides --profile).",
  )
  parser.add_argument(
      "--delay",
      type=float,
      default=1.5,
      help="Delay in seconds between Craigslist requests.",
  )
  parser.add_argument(
      "--max-details",
      type=int,
      default=60,
      help="Max new listing detail pages to fetch per run.",
  )
  parser.add_argument(
      "--no-citywide",
      action="store_true",
      help="Skip the unfiltered Seattle citywide sweep.",
  )
  parser.add_argument(
      "--no-enrich",
      action="store_true",
      help="Skip detail-page enrichment.",
  )
  parser.add_argument(
      "--regenerate-only",
      action="store_true",
      help="Rebuild report, plots, and dashboard from cached craigslist_raw.json.",
  )
  parser.add_argument(
      "--update-tracker",
      action="store_true",
      help="Sync generated Search URLs block inside <profile>/tracker.md.",
  )
  args = parser.parse_args()

  logging.basicConfig(
      level=logging.INFO,
      format="%(asctime)s - %(levelname)s - %(message)s",
      datefmt="%Y-%m-%d %H:%M:%S",
  )

  _load_dotenv(BASE_DIR / ".env")
  profile_dir = (BASE_DIR / args.profile) if args.profile else BASE_DIR
  if args.contract:
    contract_path = args.contract
  elif (profile_dir / "contract.json").exists():
    contract_path = profile_dir / "contract.json"
  else:
    contract_path = BASE_DIR / "contract.json"
  contract = load_contract(contract_path)

  now_utc = datetime.now(timezone.utc)
  run_date = now_utc.strftime("%Y-%m-%d")
  updated_iso = now_utc.isoformat()
  DATA_DIR.mkdir(parents=True, exist_ok=True)

  if args.update_tracker:
    inject_into_tracker(contract, profile_dir / "tracker.md")

  raw_path = DATA_DIR / "craigslist_raw.json"
  email_stats: dict[str, Any] = {"enabled": False, "listings_found": 0}
  req_stats = {"requests": 0, "failures": 0}

  imported_path = DATA_DIR / "imported_listings.json"
  imported_listings = _load_imported_listings(imported_path)

  if args.regenerate_only:
    cl_cached = (
        json.loads(raw_path.read_text(encoding="utf-8"))
        if raw_path.exists()
        else []
    )
    raw_listings = _merge_sources([cl_cached, imported_listings])
    logger.info(
        "Regenerating from %d cached + %d imported -> %d merged listings",
        len(cl_cached),
        len(imported_listings),
        len(raw_listings),
    )
  else:
    cl_listings, req_stats = scrape_from_contract(
        contract,
        delay_sec=args.delay,
        include_citywide=not args.no_citywide,
        enrich=not args.no_enrich,
        cache_path=DATA_DIR / "detail_cache.json",
        max_new_details=args.max_details,
    )
    email_listings, email_stats = fetch_rental_emails(
        contract, cache_path=DATA_DIR / "email_cache.json"
    )
    raw_listings = _merge_sources(
        [cl_listings, email_listings, imported_listings]
    )

  history_path = DATA_DIR / "run_history.jsonl"
  dashboard_path = DATA_DIR / "dashboard.json"

  # Safeguard: never wipe previously published data when a scrape is blocked.
  if not args.regenerate_only and not raw_listings and dashboard_path.exists():
    status = "blocked_or_empty"
    logger.warning(
        "Scrape returned 0 listings (%d/%d failed). Preserving prior %s.",
        req_stats["failures"],
        req_stats["requests"],
        dashboard_path,
    )
    summary = {
        "date": run_date,
        "timestamp": updated_iso,
        "status": status,
        "raw_count": 0,
        "qualified_count": 0,
        "new_qualified_count": 0,
        "top_score": None,
        "failures": req_stats["failures"],
        "requests": req_stats["requests"],
        "email_enabled": email_stats.get("enabled", False),
        "email_mailbox": email_stats.get("mailbox"),
        "email_scanned": email_stats.get("emails_scanned", 0),
        "email_listings": email_stats.get("listings_found", 0),
        "email_error": email_stats.get("error"),
    }
    with history_path.open("a", encoding="utf-8") as handle:
      handle.write(json.dumps(summary) + "\n")
    existing = json.loads(dashboard_path.read_text(encoding="utf-8"))
    existing["last_attempted_at"] = updated_iso
    existing["last_status"] = status
    existing["history"] = _load_history(history_path)[-60:]
    dashboard_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return

  if not args.regenerate_only:
    raw_path.write_text(json.dumps(raw_listings, indent=2), encoding="utf-8")

  all_scored = rank_listings(raw_listings, contract, include_excluded=True)
  ranked = [item for item in all_scored if not item["excluded"]]
  excluded = [item for item in all_scored if item["excluded"]]

  seen_path = DATA_DIR / "seen_listings.json"
  seen, new_urls = _update_seen_store(all_scored, seen_path, run_date)
  active_urls = {str(i.get("url", "")) for i in all_scored}
  new_ranked = [item for item in ranked if item.get("url") in new_urls]

  (DATA_DIR / "all_scored.json").write_text(
      json.dumps(all_scored, indent=2), encoding="utf-8"
  )
  (DATA_DIR / "shortlist.json").write_text(
      json.dumps(ranked, indent=2), encoding="utf-8"
  )
  (DATA_DIR / "shortlist.md").write_text(
      render_daily_shortlist_md(ranked, new_urls, run_date, len(raw_listings)),
      encoding="utf-8",
  )

  source_counts = dict(Counter(i.get("source", "unknown") for i in all_scored))
  summary = {
      "date": run_date,
      "timestamp": updated_iso,
      "status": "ok",
      "raw_count": len(raw_listings),
      "qualified_count": len(ranked),
      "excluded_count": len(excluded),
      "new_qualified_count": len(new_ranked),
      "top_score": ranked[0]["score"] if ranked else None,
      "failures": req_stats["failures"],
      "requests": req_stats["requests"],
      "sources": source_counts,
      "email_enabled": email_stats.get("enabled", False),
      "email_mailbox": email_stats.get("mailbox"),
      "email_scanned": email_stats.get("emails_scanned", 0),
      "email_listings": email_stats.get("listings_found", 0),
      "email_error": email_stats.get("error"),
  }
  if not args.regenerate_only or not history_path.exists():
    with history_path.open("a", encoding="utf-8") as handle:
      handle.write(json.dumps(summary) + "\n")

  history = _load_history(history_path)
  plot_files = generate_plots(ranked, history, contract, DATA_DIR / "plots")
  report_md = build_report_markdown(
      contract,
      ranked,
      all_scored,
      history,
      run_date,
      archive_count=len(seen),
  )
  (BASE_DIR / "REPORT.md").write_text(report_md, encoding="utf-8")

  dashboard_payload = {
      "profile": args.profile,
      "profile_name": contract["profile_name"],
      "updated_at": updated_iso,
      "last_attempted_at": updated_iso,
      "last_status": "ok",
      "run_date": run_date,
      "destination": contract["destination"],
      "budget": contract["budget"],
      "baseline": contract.get("baseline", {}),
      "email_enabled": email_stats.get("enabled", False),
      "neighborhoods": [
          {
              "id": h["id"],
              "name": h["name"],
              "tier": h["tier"],
              "ebike_min": h["ebike_min"],
              "bus_min": h["bus_min"],
              "bus_routes": h["bus_routes"],
              "light_rail_access": h["light_rail_access"],
          }
          for h in contract["neighborhoods"]
      ],
      "stats": summary,
      "plots": plot_files,
      "history": history[-60:],
      "archive": _build_archive_rows(seen, active_urls),
      "search_urls": build_url_bundle(contract),
      "listings": [
          _compact_listing_for_dashboard(
              item,
              seen.get(str(item.get("url", ""))),
              item.get("url") in new_urls,
          )
          for item in ranked
      ],
      "excluded": [
          _compact_listing_for_dashboard(
              item,
              seen.get(str(item.get("url", ""))),
              item.get("url") in new_urls,
          )
          for item in excluded[:60]
      ],
      "report_markdown": report_md,
  }
  dashboard_path.write_text(
      json.dumps(dashboard_payload, indent=2), encoding="utf-8"
  )

  if not args.regenerate_only:
    _send_ntfy_alert(new_ranked)
  logger.info(
      "Done: %d raw, %d qualified, %d new (archive %d) -> %s",
      len(raw_listings),
      len(ranked),
      len(new_ranked),
      len(seen),
      dashboard_path,
  )


if __name__ == "__main__":
  main()
