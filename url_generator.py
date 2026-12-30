"""Generates parameterized rental search URLs from a contract."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from contract import combined_bounds
from contract import load_contract

logger = logging.getLogger(__name__)


def _format_redfin_price(amount: int) -> str:
  """Formats a monthly rent price in Redfin compact syntax."""
  if amount % 1000 == 0:
    return f"{amount // 1000}k"
  return f"{amount / 1000:.1f}k"


def build_craigslist_url(
    contract: dict[str, Any],
    query: str = "",
) -> str:
  """Builds a Craigslist Seattle rental search URL for houses and townhomes."""
  budget = contract["budget"]
  prop = contract["property"]
  cl_cfg = contract["sources"]["craigslist"]

  params: list[tuple[str, str]] = [
      ("min_price", str(budget["hard_rent_min"])),
      ("max_price", str(budget["hard_rent_max"])),
      ("min_bedrooms", str(prop["min_beds"])),
      ("availabilityMode", "0"),
      ("bundleDuplicates", "1"),
  ]
  for housing_type in cl_cfg.get("housing_types", ["6", "9"]):
    params.append(("housing_type", str(housing_type)))
  if query:
    params.append(("query", query))

  return f"{cl_cfg['base_url']}?{urlencode(params)}"


def build_zillow_url(
    contract: dict[str, Any],
    bounds: dict[str, float],
) -> str:
  """Builds a Zillow for-rent search URL excluding apartments and condos."""
  budget = contract["budget"]
  prop = contract["property"]
  state = {
      "isMapVisible": True,
      "mapBounds": bounds,
      "filterState": {
          "fr": {"value": True},
          "fsba": {"value": False},
          "fsbo": {"value": False},
          "nc": {"value": False},
          "cmsn": {"value": False},
          "auc": {"value": False},
          "fore": {"value": False},
          "mp": {
              "min": budget["hard_rent_min"],
              "max": budget["hard_rent_max"],
          },
          "price": {
              "min": budget["hard_rent_min"],
              "max": budget["hard_rent_max"],
          },
          "beds": {"min": prop["min_beds"]},
          "baths": {"min": prop["min_baths"]},
          "apco": {"value": False},
          "apa": {"value": False},
          "con": {"value": False},
          "sf": {"value": True},
          "tow": {"value": True},
      },
      "isListVisible": True,
  }
  query_state = json.dumps(state, separators=(",", ":"))
  return (
      "https://www.zillow.com/seattle-wa/rentals/?"
      f"{urlencode({'searchQueryState': query_state})}"
  )


def build_redfin_url(
    contract: dict[str, Any],
    bounds: dict[str, float],
) -> str:
  """Builds a Redfin Seattle rental search URL for houses and townhomes."""
  budget = contract["budget"]
  prop = contract["property"]
  min_p = _format_redfin_price(budget["hard_rent_min"])
  max_p = _format_redfin_price(budget["hard_rent_max"])
  viewport = (
      f"{bounds['north']:.4f}:{bounds['south']:.4f}:"
      f"{bounds['east']:.4f}:{bounds['west']:.4f}"
  )
  filters = (
      f"property-type=house+townhouse,"
      f"min-price={min_p},max-price={max_p},"
      f"min-beds={prop['min_beds']},min-baths={int(prop['min_baths'])},"
      f"viewport={viewport}"
  )
  return (
      "https://www.redfin.com/city/16163/WA/Seattle/"
      f"rentals/filter/{filters}"
  )


def build_rent_com_url(
    contract: dict[str, Any],
    property_slug: str = "houses",
) -> str:
  """Builds a Rent.com Seattle search URL for houses or townhouses."""
  budget = contract["budget"]
  prop = contract["property"]
  params = {
      "price": f"{budget['hard_rent_min']}-{budget['hard_rent_max']}",
      "beds": f"{prop['min_beds']}-max",
  }
  base = f"https://www.rent.com/washington/seattle-{property_slug}"
  return f"{base}?{urlencode(params)}"


def build_hotpads_url(
    contract: dict[str, Any],
    bounds: dict[str, float],
) -> str:
  """Builds a HotPads map-based search URL for houses and townhomes."""
  budget = contract["budget"]
  prop = contract["property"]
  center_lat = (bounds["north"] + bounds["south"]) / 2
  center_lon = (bounds["west"] + bounds["east"]) / 2
  params = {
      "beds": f"{prop['min_beds']}-8",
      "baths": f"{int(prop['min_baths'])}-8",
      "lat": f"{center_lat:.4f}",
      "lon": f"{center_lon:.4f}",
      "orderBy": "activated",
      "price": f"{budget['hard_rent_min']}-{budget['hard_rent_max']}",
      "propertyTypes": "house-townhouse",
      "z": "14",
  }
  return f"https://hotpads.com/seattle-wa/houses-for-rent?{urlencode(params)}"


def build_trulia_url(contract: dict[str, Any]) -> str:
  """Builds a Trulia Seattle search URL for houses and townhomes."""
  budget = contract["budget"]
  prop = contract["property"]
  return (
      "https://www.trulia.com/for_rent/Seattle,WA/"
      f"{prop['min_beds']}p_beds/{int(prop['min_baths'])}p_baths/"
      f"{budget['hard_rent_min']}-{budget['hard_rent_max']}_price/"
      "SINGLE-FAMILY_HOME,TOWNHOUSE_type/"
  )


def build_url_bundle(contract: dict[str, Any]) -> dict[str, Any]:
  """Builds structured combined and per-neighborhood search URL records."""
  tier12 = combined_bounds(contract, max_tier=2)
  combined = [
      {
          "source": "Craigslist",
          "mode": "Direct scraper",
          "url": build_craigslist_url(contract),
      },
      {
          "source": "Zillow",
          "mode": "Saved search alert",
          "url": build_zillow_url(contract, tier12),
      },
      {
          "source": "Redfin",
          "mode": "Saved search alert",
          "url": build_redfin_url(contract, tier12),
      },
      {
          "source": "Rent.com Houses",
          "mode": "Manual URL",
          "url": build_rent_com_url(contract, "houses"),
      },
      {
          "source": "Rent.com Townhomes",
          "mode": "Manual URL",
          "url": build_rent_com_url(contract, "townhouses"),
      },
      {
          "source": "HotPads",
          "mode": "Manual URL",
          "url": build_hotpads_url(contract, tier12),
      },
      {
          "source": "Trulia",
          "mode": "Manual URL",
          "url": build_trulia_url(contract),
      },
  ]

  neighborhoods = []
  for hood in contract["neighborhoods"]:
    query_name = hood["id"].replace("_qa_east", "").replace("_proper", "")
    query_name = query_name.replace("_", " ")
    neighborhoods.append({
        "id": hood["id"],
        "name": hood["name"],
        "tier": hood["tier"],
        "craigslist": build_craigslist_url(contract, query=query_name),
        "zillow": build_zillow_url(contract, hood["bounds"]),
        "redfin": build_redfin_url(contract, hood["bounds"]),
        "hotpads": build_hotpads_url(contract, hood["bounds"]),
    })

  return {"combined": combined, "neighborhoods": neighborhoods}


def render_tracker_section(contract: dict[str, Any]) -> str:
  """Renders a compact Markdown URL table for embedding in tracker.md."""
  bundle = build_url_bundle(contract)
  lines = [
      "<!-- SEARCH_URLS_START -->",
      "### Combined Target Area",
      "",
      "| Source | Mode | Link |",
      "| :--- | :--- | :--- |",
  ]
  for row in bundle["combined"]:
    lines.append(
        f"| **{row['source']}** | {row['mode']} | [Open]({row['url']}) |"
    )

  lines.extend([
      "",
      "### Neighborhood Links",
      "",
      "| Tier | Neighborhood | CL | Zillow | Redfin | HotPads |",
      "| :---: | :--- | :--- | :--- | :--- | :--- |",
  ])
  for hood in bundle["neighborhoods"]:
    lines.append(
        f"| {hood['tier']} | **{hood['name']}** | "
        f"[CL]({hood['craigslist']}) | [Z]({hood['zillow']}) | "
        f"[RF]({hood['redfin']}) | [HP]({hood['hotpads']}) |"
    )
  lines.append("<!-- SEARCH_URLS_END -->")
  return "\n".join(lines)


def inject_into_tracker(contract: dict[str, Any], tracker_path: Path) -> bool:
  """Updates the marked Search URLs block inside a tracker markdown file."""
  if not tracker_path.exists():
    return False
  content = tracker_path.read_text(encoding="utf-8")
  section = render_tracker_section(contract)
  start_marker = "<!-- SEARCH_URLS_START -->"
  end_marker = "<!-- SEARCH_URLS_END -->"
  if start_marker in content and end_marker in content:
    before = content.split(start_marker, 1)[0]
    after = content.split(end_marker, 1)[1]
    updated = f"{before}{section}{after}"
  else:
    updated = f"{content.rstrip()}\n\n## Search URLs\n\n{section}\n"
  if updated != content:
    tracker_path.write_text(updated, encoding="utf-8")
    logger.info("Updated search URLs block in %s", tracker_path)
    return True
  return False


def main() -> None:
  """CLI entrypoint to print search URL bundle or update tracker.md."""
  parser = argparse.ArgumentParser(description="Generate rental search URLs")
  parser.add_argument("--contract", type=Path, help="Path to contract JSON.")
  parser.add_argument(
      "--update-tracker",
      type=Path,
      help="Update Search URLs section inside the given tracker.md.",
  )
  args = parser.parse_args()

  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  contract = load_contract(args.contract) if args.contract else load_contract()
  if args.update_tracker:
    inject_into_tracker(contract, args.update_tracker)
  else:
    logger.info("\n%s", render_tracker_section(contract))


if __name__ == "__main__":
  main()
