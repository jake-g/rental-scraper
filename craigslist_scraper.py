"""Polite Craigslist Seattle rental HTML scraper with detail enrichment."""

from __future__ import annotations

import argparse
from datetime import datetime
from datetime import timezone
import json
import logging
from pathlib import Path
import re
import time
from typing import Any
from urllib.error import HTTPError
from urllib.error import URLError
from urllib.request import Request
from urllib.request import urlopen

from bs4 import BeautifulSoup
from contract import load_contract
from url_generator import build_craigslist_url

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

PRICE_RE = re.compile(r"\$\s*([\d,]+)")
BEDS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:br|bd|bed|beds|bedroom|bedrooms)\b", re.IGNORECASE
)
BATHS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:ba|bath|baths|bathroom|bathrooms)\b", re.IGNORECASE
)
SQFT_RE = re.compile(
    r"([\d,]+)\s*(?:ft\s*2|ft²|sqft|sq\.?\s*ft\.?|square\s*feet)",
    re.IGNORECASE,
)
IMG_LIST_RE = re.compile(r"imgList\s*=\s*(\[.*?\]);", re.DOTALL)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_PATH = BASE_DIR / "data" / "craigslist_raw.json"
DEFAULT_CACHE_PATH = BASE_DIR / "data" / "detail_cache.json"


def _parse_int(pattern: re.Pattern[str], text: str) -> int | None:
  """Extracts the first integer matching ``pattern`` from ``text``."""
  match = pattern.search(text)
  if not match:
    return None
  try:
    return int(match.group(1).replace(",", ""))
  except ValueError:
    return None


def _parse_float(pattern: re.Pattern[str], text: str) -> float | None:
  """Extracts the first float matching ``pattern`` from ``text``."""
  match = pattern.search(text)
  if not match:
    return None
  try:
    return float(match.group(1).replace(",", ""))
  except ValueError:
    return None


def _to_float(value: Any) -> float | None:
  """Safely converts a scalar value to float."""
  if value is None or value == "":
    return None
  try:
    return float(value)
  except (TypeError, ValueError):
    return None


def _infer_property_type(text: str) -> str:
  """Infers a normalized property type from listing text."""
  lowered = text.lower()
  if re.search(r"\btown\s*house\b|\btown\s*home\b", lowered):
    return "townhome"
  if re.search(
      r"\bsingle[\s-]family\b|\bsfh\b|\bcottage\b|\bdadu\b|\bcarriage\s*house\b",
      lowered,
  ):
    return "house"
  if re.search(r"\bcondo\b", lowered):
    return "condo"
  if re.search(r"\bapartment\b|\bapt\b", lowered):
    return "apartment"
  if re.search(r"\bduplex\b", lowered):
    return "duplex"
  if re.search(r"\bhouse\b", lowered):
    return "house"
  return "unknown"


def _is_obviously_excluded_location(
    listing: dict[str, Any], contract: dict[str, Any]
) -> bool:
  """Checks whether a search-card location, title, or URL is in an excluded area."""
  excluded = contract.get("features", {}).get("hard_exclude_neighborhoods", [])
  url_slug = str(listing.get("url", "")).replace("-", " ")
  haystack = (
      f"{listing.get('location', '')} {listing.get('title', '')} {url_slug}"
  ).lower()
  for area in excluded:
    if re.search(rf"\b{re.escape(area.lower())}\b", haystack):
      return True
  return False


def parse_search_html(
    html: str,
    query_label: str = "",
) -> list[dict[str, Any]]:
  """Parses Craigslist search result HTML into structured listing dicts.

  Supports both the modern ``li.cl-static-search-result`` layout and the
  classic ``li.result-row`` layout.

  Args:
    html: Raw HTML string from a Craigslist search results page.
    query_label: Optional label identifying the neighborhood/query used.

  Returns:
    List of normalized listing dictionaries.
  """
  soup = BeautifulSoup(html, "html.parser")
  listings: list[dict[str, Any]] = []
  seen_urls: set[str] = set()

  for node in soup.select("li.cl-static-search-result"):
    link = node.find("a", href=True)
    if not link:
      continue
    url = str(link["href"]).strip()
    if not url or url in seen_urls:
      continue
    seen_urls.add(url)

    title_el = node.select_one(".title")
    title = (
        title_el.get_text(" ", strip=True)
        if title_el
        else str(node.get("title", "")).strip()
    )
    price_el = node.select_one(".price")
    price_text = price_el.get_text(" ", strip=True) if price_el else ""
    loc_el = node.select_one(".location")
    location = loc_el.get_text(" ", strip=True) if loc_el else ""

    combined = f"{title} {location} {node.get_text(' ', strip=True)}"
    listings.append({
        "source": "craigslist",
        "url": url,
        "title": title,
        "price": _parse_int(PRICE_RE, price_text or combined),
        "beds": _parse_float(BEDS_RE, combined),
        "baths": _parse_float(BATHS_RE, combined),
        "sqft": _parse_int(SQFT_RE, combined),
        "location": location or query_label,
        "property_type": _infer_property_type(combined),
        "description": title,
        "query_label": query_label,
        "images": [],
    })

  for node in soup.select("li.result-row"):
    link = node.select_one("a.result-title")
    if not link or not link.get("href"):
      continue
    url = str(link["href"]).strip()
    if not url or url in seen_urls:
      continue
    seen_urls.add(url)

    title = link.get_text(" ", strip=True)
    price_el = node.select_one(".result-price")
    price_text = price_el.get_text(" ", strip=True) if price_el else ""
    hood_el = node.select_one(".result-hood")
    location = hood_el.get_text(" ", strip=True).strip(" ()") if hood_el else ""
    housing_el = node.select_one(".housing")
    housing_text = housing_el.get_text(" ", strip=True) if housing_el else ""

    combined = f"{title} {housing_text} {location}"
    listings.append({
        "source": "craigslist",
        "url": url,
        "title": title,
        "price": _parse_int(PRICE_RE, price_text or combined),
        "beds": _parse_float(BEDS_RE, housing_text or combined),
        "baths": _parse_float(BATHS_RE, housing_text or combined),
        "sqft": _parse_int(SQFT_RE, housing_text or combined),
        "location": location or query_label,
        "property_type": _infer_property_type(combined),
        "description": f"{title} {housing_text}".strip(),
        "query_label": query_label,
        "images": [],
    })

  return listings


def parse_detail_html(html: str) -> dict[str, Any]:
  """Extracts rich metadata, description, coords, and images from a detail page.

  Args:
    html: Raw HTML string of a Craigslist posting page.

  Returns:
    Dictionary of extracted detail fields (only non-empty values populated).
  """
  soup = BeautifulSoup(html, "html.parser")
  detail: dict[str, Any] = {}

  # 1. JSON-LD structured data (address, coords, beds, baths, type).
  for script in soup.find_all("script", type="application/ld+json"):
    raw_json = (script.string or script.get_text() or "").strip()
    if not raw_json:
      continue
    try:
      payload = json.loads(raw_json)
    except json.JSONDecodeError:
      continue
    entries = payload if isinstance(payload, list) else [payload]
    for entry in entries:
      if not isinstance(entry, dict):
        continue
      ld_type = str(entry.get("@type", "")).lower()
      if ld_type in (
          "house",
          "singlefamilyresidence",
          "residence",
          "apartment",
          "accommodation",
      ):
        beds = _to_float(entry.get("numberOfBedrooms"))
        if beds is not None:
          detail["beds"] = beds
        baths = _to_float(entry.get("numberOfBathroomsTotal"))
        if baths is not None:
          detail["baths"] = baths
        lat = _to_float(entry.get("latitude"))
        lon = _to_float(entry.get("longitude"))
        if lat is not None and lon is not None:
          detail["lat"] = lat
          detail["lon"] = lon
        addr = entry.get("address")
        if isinstance(addr, dict):
          street = str(addr.get("streetAddress", "")).strip()
          postal = str(addr.get("postalCode", "")).strip()
          if street:
            detail["address"] = street
          if postal:
            detail["zip"] = postal
        if ld_type in ("house", "singlefamilyresidence"):
          detail["property_type"] = "house"
        elif ld_type == "apartment":
          detail["property_type"] = "apartment"

  # 2. Map element coordinates fallback.
  map_el = soup.find(id="map")
  if map_el and "lat" not in detail:
    lat = _to_float(map_el.get("data-latitude"))
    lon = _to_float(map_el.get("data-longitude"))
    if lat is not None and lon is not None:
      detail["lat"] = lat
      detail["lon"] = lon

  # 3. Attribute groups (exact 2.5Ba, sqft, housing type, move-in date).
  attrs: list[str] = []
  for group in soup.select(".attrgroup"):
    for span in group.select("span, .attr"):
      text = span.get_text(" ", strip=True)
      if text and text not in attrs:
        attrs.append(text)
  attr_text = " | ".join(attrs)
  if attrs:
    detail["attributes"] = attrs[:25]

  housing_el = soup.select_one(".housing")
  housing_text = housing_el.get_text(" ", strip=True) if housing_el else ""
  spec_text = f"{attr_text} {housing_text}"

  # Prefer explicit attrgroup bath count (JSON-LD often rounds 2.5 -> 3).
  parsed_baths = _parse_float(BATHS_RE, spec_text)
  if parsed_baths is not None:
    detail["baths"] = parsed_baths
  parsed_beds = _parse_float(BEDS_RE, spec_text)
  if parsed_beds is not None:
    detail["beds"] = parsed_beds
  parsed_sqft = _parse_int(SQFT_RE, spec_text)
  if parsed_sqft is not None:
    detail["sqft"] = parsed_sqft

  movein_el = soup.select_one(".housing_movein_now")
  if movein_el:
    avail = movein_el.get_text(" ", strip=True)
    if avail:
      detail["available_on"] = avail

  for raw_attr in attrs:
    low = raw_attr.lower().strip()
    if low == "townhouse":
      detail["property_type"] = "townhome"
    elif low == "house":
      detail["property_type"] = "house"
    elif low == "condo":
      detail["property_type"] = "condo"
    elif low == "apartment":
      detail["property_type"] = "apartment"
    elif low == "cottage/cabin":
      detail["property_type"] = "house"
    elif low == "duplex":
      detail["property_type"] = "duplex"

  # 4. Posting body description.
  body_el = soup.find(id="postingbody")
  if body_el:
    for qr in body_el.select(".print-information"):
      qr.decompose()
    body_text = re.sub(r"\s+", " ", body_el.get_text(" ", strip=True)).strip()
    if body_text:
      detail["description"] = body_text[:4000]

  # 5. Posted timestamp.
  time_el = soup.select_one("time.date.timeago")
  if time_el and time_el.get("datetime"):
    detail["posted_at"] = str(time_el["datetime"]).strip()

  # 6. Images (imgList JSON array + og:image fallback).
  images: list[str] = []
  img_match = IMG_LIST_RE.search(html)
  if img_match:
    try:
      img_list = json.loads(img_match.group(1))
      for entry in img_list:
        if isinstance(entry, dict) and entry.get("url"):
          img_url = str(entry["url"]).strip()
          if img_url not in images:
            images.append(img_url)
    except json.JSONDecodeError:
      pass
  og_img = soup.find("meta", property="og:image")
  if og_img and og_img.get("content"):
    og_url = str(og_img["content"]).strip()
    if og_url not in images:
      images.insert(0, og_url)
  detail["images"] = images[:12]

  return detail


def fetch_url(url: str, timeout_sec: int = 20) -> str:
  """Fetches HTML from a URL with a standard browser User-Agent."""
  req = Request(url, headers={"User-Agent": USER_AGENT})
  with urlopen(req, timeout=timeout_sec) as resp:
    charset = resp.headers.get_content_charset() or "utf-8"
    return resp.read().decode(charset, errors="replace")


def enrich_listings(
    listings: list[dict[str, Any]],
    contract: dict[str, Any],
    cache_path: Path = DEFAULT_CACHE_PATH,
    delay_sec: float = 1.2,
    max_new_fetches: int = 30,
) -> list[dict[str, Any]]:
  """Enriches listing dicts using cached or freshly fetched detail pages.

  Args:
    listings: Raw listing dicts from search pages.
    contract: Loaded contract dict (used to skip obviously excluded areas).
    cache_path: Path to JSON detail cache.
    delay_sec: Polite delay between live detail requests.
    max_new_fetches: Cap on new detail-page HTTP fetches per run.

  Returns:
    Enriched list of listing dicts.
  """
  cache: dict[str, dict[str, Any]] = {}
  if cache_path.exists():
    try:
      cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
      logger.warning("Corrupt detail cache at %s; starting fresh", cache_path)
      cache = {}

  fetched = 0
  cache_dirty = False
  enriched: list[dict[str, Any]] = []

  for item in listings:
    url = str(item.get("url", ""))
    merged = dict(item)

    if not url or _is_obviously_excluded_location(item, contract):
      enriched.append(merged)
      continue

    detail = cache.get(url)
    if detail is None and fetched < max_new_fetches:
      if fetched > 0 and delay_sec > 0:
        time.sleep(delay_sec)
      logger.info("Fetching detail [%d/%d]: %s", fetched + 1, max_new_fetches, url)
      try:
        html = fetch_url(url)
        detail = parse_detail_html(html)
        detail["_cached_at"] = datetime.now(timezone.utc).isoformat()
        cache[url] = detail
        cache_dirty = True
        fetched += 1
      except (HTTPError, URLError, TimeoutError) as exc:
        logger.warning("Detail fetch failed for %s: %s", url, exc)
        fetched += 1

    if detail:
      for key, value in detail.items():
        if key.startswith("_"):
          continue
        if value is not None and value != "":
          if key == "property_type" and merged.get("property_type") == "townhome" and value == "house":
            # Keep townhome when title/attr explicitly marks it as townhome.
            continue
          merged[key] = value

    enriched.append(merged)

  if cache_dirty:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    logger.info("Updated detail cache (%d entries) at %s", len(cache), cache_path)

  return enriched


def scrape_from_contract(
    contract: dict[str, Any],
    delay_sec: float = 1.5,
    include_citywide: bool = True,
    enrich: bool = True,
    cache_path: Path = DEFAULT_CACHE_PATH,
    max_new_details: int = 30,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
  """Scrapes Craigslist Seattle search pages and optionally enriches details.

  Args:
    contract: Loaded contract dict.
    delay_sec: Delay between search page requests.
    include_citywide: Also run an unfiltered house/townhouse sweep for Seattle.
    enrich: Fetch/merge detail pages for candidate listings.
    cache_path: Path to detail cache JSON.
    max_new_details: Maximum new detail pages to fetch in one run.

  Returns:
    Tuple of (listings, stats) where stats tracks requests and failures.
  """
  queries: list[tuple[str, str]] = []
  if include_citywide:
    queries.append(("seattle_all", ""))
  for hood in contract["neighborhoods"]:
    query = hood["id"].replace("_qa_east", "").replace("_proper", "")
    queries.append((hood["id"], query.replace("_", " ")))

  results: list[dict[str, Any]] = []
  seen_urls: set[str] = set()
  stats = {"requests": 0, "failures": 0}

  for idx, (label, query) in enumerate(queries):
    url = build_craigslist_url(contract, query=query)
    stats["requests"] += 1
    logger.info("Fetching %s: %s", label, url)
    try:
      html = fetch_url(url)
    except (HTTPError, URLError, TimeoutError) as exc:
      stats["failures"] += 1
      logger.warning("Failed to fetch %s (%s): %s", label, url, exc)
      continue

    batch = parse_search_html(html, query_label=label)
    added = 0
    for item in batch:
      if item["url"] not in seen_urls:
        seen_urls.add(item["url"])
        results.append(item)
        added += 1
    logger.info("Parsed %d listings (%d new) for %s", len(batch), added, label)

    if idx < len(queries) - 1 and delay_sec > 0:
      time.sleep(delay_sec)

  if enrich and results:
    results = enrich_listings(
        results,
        contract=contract,
        cache_path=cache_path,
        delay_sec=min(delay_sec, 1.2),
        max_new_fetches=max_new_details,
    )

  return results, stats


def main() -> None:
  """CLI entrypoint for scraping Craigslist or parsing a saved HTML file."""
  parser = argparse.ArgumentParser(
      description="Craigslist Seattle rental scraper"
  )
  parser.add_argument(
      "--contract",
      type=Path,
      help="Optional path to contract JSON file.",
  )
  parser.add_argument(
      "--from-html",
      type=Path,
      help="Parse a saved Craigslist search HTML file instead of fetching live.",
  )
  parser.add_argument(
      "--no-enrich",
      action="store_true",
      help="Skip fetching individual listing detail pages.",
  )
  parser.add_argument(
      "--output",
      type=Path,
      default=DEFAULT_OUTPUT_PATH,
      help="Output JSON file path.",
  )
  parser.add_argument(
      "--delay",
      type=float,
      default=1.5,
      help="Delay in seconds between live requests.",
  )
  args = parser.parse_args()

  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  contract = load_contract(args.contract) if args.contract else load_contract()

  if args.from_html:
    html = args.from_html.read_text(encoding="utf-8", errors="replace")
    listings = parse_search_html(html, query_label="offline_html")
  else:
    listings, _ = scrape_from_contract(
        contract, delay_sec=args.delay, enrich=not args.no_enrich
    )

  args.output.parent.mkdir(parents=True, exist_ok=True)
  args.output.write_text(json.dumps(listings, indent=2), encoding="utf-8")
  logger.info("Saved %d listings to %s", len(listings), args.output)


if __name__ == "__main__":
  main()
