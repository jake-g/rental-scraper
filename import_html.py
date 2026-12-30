"""Offline parser for saved Zillow and Redfin search-result HTML pages."""

from __future__ import annotations

import argparse
from datetime import datetime
from datetime import timezone
import json
import logging
from pathlib import Path
import re
from typing import Any

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_IMPORTS_DIR = BASE_DIR / "data" / "imports"
DEFAULT_OUTPUT_PATH = BASE_DIR / "data" / "imported_listings.json"

BATHS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:ba|bath|baths)\b", re.IGNORECASE)
BEDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:bd|bed|beds|br)\b", re.IGNORECASE)
SQFT_RE = re.compile(r"([\d,]+)\s*(?:sq\.?\s*ft\.?|sqft)", re.IGNORECASE)
PRICE_RE = re.compile(r"\$\s*([\d,]+)")
REDFIN_IMG_RE = re.compile(
    r"https://ssl\.cdn-redfin\.com/photo/[^\s\"'<>]+\.(?:jpg|jpeg|webp)",
    re.IGNORECASE,
)


def _norm_type(raw: str | None, text: str = "") -> str:
  """Normalizes Zillow/Redfin property type strings."""
  blob = f"{raw or ''} {text}".lower()
  if "townhouse" in blob or "townhome" in blob:
    return "townhome"
  if "single_family" in blob or "singlefamily" in blob or "house" in blob:
    return "house"
  if "condo" in blob:
    return "condo"
  if "apartment" in blob or "multi_family" in blob:
    return "apartment"
  if "duplex" in blob:
    return "duplex"
  return "unknown"


def _is_safe_photo_url(url: str) -> bool:
  """Returns True for normal HTTPS property photos without embedded API keys."""
  low = url.lower()
  if not low.startswith("http"):
    return False
  return "maps.googleapis.com" not in low and "key=aiza" not in low


def _to_float(val: Any) -> float | None:
  if val is None or val == "":
    return None
  try:
    return float(str(val).replace(",", ""))
  except (TypeError, ValueError):
    return None


def _to_int(val: Any) -> int | None:
  f = _to_float(val)
  return int(round(f)) if f is not None else None


def parse_zillow_html(html: str, imported_at: str = "") -> list[dict[str, Any]]:
  """Parses Zillow rental listings from embedded __NEXT_DATA__ JSON."""
  soup = BeautifulSoup(html, "html.parser")
  script = soup.find("script", id="__NEXT_DATA__")
  if not script or not (script.string or script.get_text()):
    return []
  try:
    payload = json.loads(script.string or script.get_text())
  except json.JSONDecodeError:
    return []

  sr = (
      payload.get("props", {})
      .get("pageProps", {})
      .get("searchPageState", {})
      .get("cat1", {})
      .get("searchResults", {})
  )
  raw_items = sr.get("listResults", []) or sr.get("mapResults", [])
  results: list[dict[str, Any]] = []
  seen: set[str] = set()

  for entry in raw_items:
    if not isinstance(entry, dict):
      continue
    url = str(entry.get("detailUrl", "")).strip()
    if not url:
      continue
    if url.startswith("/"):
      url = f"https://www.zillow.com{url}"
    url = url.split("?")[0]
    if url in seen:
      continue
    seen.add(url)

    hdp = entry.get("hdpData", {}).get("homeInfo", {}) if isinstance(
        entry.get("hdpData"), dict
    ) else {}
    price = _to_int(entry.get("unformattedPrice") or hdp.get("price"))
    if price is None and entry.get("price"):
      m = PRICE_RE.search(str(entry["price"]))
      price = int(m.group(1).replace(",", "")) if m else None
    if price is None or price > 15000:
      continue

    beds = _to_float(entry.get("beds") or hdp.get("bedrooms"))
    baths = _to_float(entry.get("baths") or hdp.get("bathrooms"))
    sqft = _to_int(entry.get("area") or hdp.get("livingArea"))
    lat_long = entry.get("latLong") or {}
    lat = _to_float(lat_long.get("latitude") or hdp.get("latitude"))
    lon = _to_float(lat_long.get("longitude") or hdp.get("longitude"))

    street = str(entry.get("addressStreet") or hdp.get("streetAddress") or "").strip()
    full_addr = str(entry.get("address") or street).strip()
    postal = str(entry.get("addressZipcode") or hdp.get("zipcode") or "").strip()

    # Build full HTTPS photo gallery from carouselPhotosComposable.
    images: list[str] = []
    carousel = entry.get("carouselPhotosComposable")
    if isinstance(carousel, dict):
      base_url = str(carousel.get("baseUrl") or "")
      for photo in carousel.get("photoData") or []:
        if isinstance(photo, dict) and photo.get("photoKey") and "{photoKey}" in base_url:
          img_url = base_url.replace("{photoKey}", str(photo["photoKey"]))
          if img_url not in images:
            images.append(img_url)
    if not images:
      img_src = str(entry.get("imgSrc") or "").strip()
      if img_src.startswith("http"):
        images.append(img_src)

    raw_type = hdp.get("homeType") or entry.get("homeType")
    status_text = str(entry.get("statusText") or "")
    prop_type = _norm_type(str(raw_type or ""), status_text)

    facts = []
    for key in ("statusText", "badgeInfo", "flexFieldText", "availabilityDate"):
      val = entry.get(key)
      if val and not isinstance(val, (dict, list)):
        facts.append(str(val))
    desc = " | ".join(f for f in [full_addr, status_text, " ".join(facts)] if f)

    results.append({
        "source": "zillow",
        "url": url,
        "title": street or full_addr,
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "address": street,
        "zip": postal,
        "location": f"Seattle {postal}".strip(),
        "lat": lat,
        "lon": lon,
        "property_type": prop_type,
        "description": desc,
        "images": images[:10],
        "imported_at": imported_at,
        "query_label": "import_zillow",
    })

  return results


def parse_redfin_html(html: str, imported_at: str = "") -> list[dict[str, Any]]:
  """Parses Redfin rental listings from JSON-LD plus HomeCard DOM text."""
  soup = BeautifulSoup(html, "html.parser")

  # Map normalized property URL -> card text (ABOUT THIS HOME + baths + price).
  card_text_by_url: dict[str, str] = {}
  card_img_by_url: dict[str, list[str]] = {}
  for card in soup.select('.HomeCardContainer, [data-rf-test-name="mapHomeCard"]'):
    link = card.find("a", href=True)
    if not link:
      continue
    href = str(link["href"]).strip().split("?")[0]
    if href.startswith("/"):
      href = f"https://www.redfin.com{href}"
    if "redfin.com" not in href:
      continue
    text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
    if len(text) > len(card_text_by_url.get(href, "")):
      card_text_by_url[href] = text
    imgs = card_img_by_url.setdefault(href, [])
    for img in card.find_all("img", src=True):
      src = str(img["src"]).strip()
      if src.startswith("http") and "redfin.com" in src and src not in imgs:
        imgs.append(src)

  # Also index any HTTPS Redfin photo URLs appearing near property IDs in HTML.
  all_https_imgs = list(dict.fromkeys(REDFIN_IMG_RE.findall(html)))

  results: list[dict[str, Any]] = []
  seen: set[str] = set()

  for script in soup.find_all("script", type="application/ld+json"):
    raw = (script.string or script.get_text() or "").strip()
    if not raw:
      continue
    try:
      payload = json.loads(raw)
    except json.JSONDecodeError:
      continue
    entries = payload if isinstance(payload, list) else [payload]

    res_obj: dict[str, Any] = {}
    prod_obj: dict[str, Any] = {}
    for entry in entries:
      if not isinstance(entry, dict):
        continue
      et = str(entry.get("@type", "")).lower()
      if et in (
          "singlefamilyresidence",
          "residence",
          "house",
          "apartment",
          "accommodation",
          "apartmentcomplex",
      ):
        res_obj = entry
      elif et == "product":
        prod_obj = entry

    url = str(res_obj.get("url") or prod_obj.get("url") or "").strip().split("?")[0]
    if not url or "redfin.com" not in url or url in seen:
      continue

    offers = prod_obj.get("offers") if isinstance(prod_obj.get("offers"), dict) else {}
    price = _to_int(offers.get("price"))
    card_text = card_text_by_url.get(url, "")
    if price is None and card_text:
      m = PRICE_RE.search(card_text)
      price = int(m.group(1).replace(",", "")) if m else None
    if price is None or price > 15000:
      continue

    seen.add(url)
    addr = res_obj.get("address") if isinstance(res_obj.get("address"), dict) else {}
    street = str(addr.get("streetAddress") or "").strip()
    postal = str(addr.get("postalCode") or "").strip()
    geo = res_obj.get("geo") if isinstance(res_obj.get("geo"), dict) else {}
    lat = _to_float(geo.get("latitude"))
    lon = _to_float(geo.get("longitude"))

    beds = _to_float(res_obj.get("numberOfRooms"))
    if beds is None and card_text:
      bm = BEDS_RE.search(card_text)
      beds = float(bm.group(1)) if bm else None
    baths = None
    if card_text:
      bam = BATHS_RE.search(card_text)
      baths = float(bam.group(1)) if bam else None
    floor_size = res_obj.get("floorSize")
    sqft = (
        _to_int(floor_size.get("value"))
        if isinstance(floor_size, dict)
        else None
    )
    if sqft is None and card_text:
      sm = SQFT_RE.search(card_text)
      sqft = int(sm.group(1).replace(",", "")) if sm else None

    prop_type = _norm_type(str(res_obj.get("@type", "")), card_text)
    images = list(card_img_by_url.get(url, []))
    if not images:
      for candidate_img in all_https_imgs:
        if street and street.split()[0] in candidate_img:
          images.append(candidate_img)
          break

    results.append({
        "source": "redfin",
        "url": url,
        "title": street or str(res_obj.get("name", "Redfin Rental")),
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "address": street,
        "zip": postal,
        "location": f"Seattle {postal}".strip(),
        "lat": lat,
        "lon": lon,
        "property_type": prop_type,
        "description": card_text[:2500] or street,
        "images": images[:10],
        "imported_at": imported_at,
        "query_label": "import_redfin",
    })

  return results


def parse_hotpads_html(html: str, imported_at: str = "") -> list[dict[str, Any]]:
  """Parses HotPads rental listings from JSON-LD ItemList plus DOM cards."""
  soup = BeautifulSoup(html, "html.parser")

  # Map listing URL -> DOM card text (has exact baths, sqft, and Condo/Townhouse label).
  card_text_by_url: dict[str, str] = {}
  card_imgs_by_url: dict[str, list[str]] = {}
  for anchor in soup.select('a[href*="/pad"]'):
    href = str(anchor["href"]).strip().split("?")[0]
    if href.startswith("/"):
      href = f"https://hotpads.com{href}"
    if "hotpads.com" not in href:
      continue
    parent = anchor.parent
    if parent and parent.parent:
      parent = parent.parent
    text = re.sub(r"\s+", " ", parent.get_text(" ", strip=True)) if parent else ""
    if len(text) > len(card_text_by_url.get(href, "")):
      card_text_by_url[href] = text
    imgs = card_imgs_by_url.setdefault(href, [])
    if parent:
      for img in parent.find_all("img", src=True):
        src = str(img["src"]).strip()
        if src.startswith("http") and "zillowstatic" in src and src not in imgs:
          imgs.append(src)

  # Also extract lat/lon coordinates from Next.js flight payload when present.
  coords_by_street: dict[str, tuple[float, float]] = {}
  for m in re.finditer(
      r'\\"street\\":\\"([^\\"]+)\\"[^\}]{0,250}?\\"lat\\":([0-9.-]+),\\"lon\\":([0-9.-]+)',
      html,
  ):
    st, la, lo = m.group(1).strip().lower(), _to_float(m.group(2)), _to_float(m.group(3))
    if st and la is not None and lo is not None:
      coords_by_street[st] = (la, lo)

  results: list[dict[str, Any]] = []
  seen: set[str] = set()

  for script in soup.find_all("script", type="application/ld+json"):
    raw = (script.string or script.get_text() or "").strip()
    if not raw:
      continue
    try:
      payload = json.loads(raw)
    except json.JSONDecodeError:
      continue
    graph = payload.get("@graph", [payload]) if isinstance(payload, dict) else []
    for node in graph:
      if not isinstance(node, dict) or node.get("@type") != "ItemList":
        continue
      for li in node.get("itemListElement", []):
        item = li.get("item") if isinstance(li, dict) else None
        if not isinstance(item, dict):
          continue
        url = str(item.get("url", "")).strip().split("?")[0]
        if not url or url in seen:
          continue
        offers = item.get("offers") if isinstance(item.get("offers"), dict) else {}
        price = _to_int(offers.get("lowPrice") or offers.get("price"))
        card_text = card_text_by_url.get(url, "")
        if price is None and card_text:
          pm = PRICE_RE.search(card_text)
          price = int(pm.group(1).replace(",", "")) if pm else None
        if price is None or price > 15000:
          continue
        seen.add(url)

        addr = item.get("address") if isinstance(item.get("address"), dict) else {}
        street = str(addr.get("streetAddress") or item.get("name") or "").strip()
        postal = str(addr.get("postalCode") or "").strip()
        beds = _to_float(item.get("numberOfBedrooms"))
        baths = None
        sqft = None
        if card_text:
          bm = BATHS_RE.search(card_text)
          baths = float(bm.group(1)) if bm else None
          sm = SQFT_RE.search(card_text)
          sqft = int(sm.group(1).replace(",", "")) if sm else None
          if beds is None:
            bdm = BEDS_RE.search(card_text)
            beds = float(bdm.group(1)) if bdm else None

        # HotPads labels many Seattle townhomes as "Condo" in DOM cards; prefer
        # explicit JSON-LD @type (e.g. House) unless DOM says townhouse/apartment.
        prop_type = _norm_type(str(item.get("@type", "")), "")
        if prop_type == "unknown":
          prop_type = _norm_type(None, card_text)
        elif re.search(r"\btown\s*house\b|\btown\s*home\b", card_text, re.I):
          prop_type = "townhome"
        elif re.search(r"\bapartment\b", card_text, re.I):
          prop_type = "apartment"

        lat, lon = coords_by_street.get(street.lower(), (None, None))
        images = list(card_imgs_by_url.get(url, []))
        ld_img = str(item.get("image") or "").strip()
        if ld_img.startswith("http") and ld_img not in images:
          images.insert(0, ld_img)

        results.append({
            "source": "hotpads",
            "url": url,
            "title": street,
            "price": price,
            "beds": beds,
            "baths": baths,
            "sqft": sqft,
            "address": street,
            "zip": postal,
            "location": f"Seattle {postal}".strip(),
            "lat": lat,
            "lon": lon,
            "property_type": prop_type,
            "description": card_text[:2000] or street,
            "images": images[:10],
            "imported_at": imported_at,
            "query_label": "import_hotpads",
        })

  return results


def parse_trulia_html(html: str, imported_at: str = "") -> list[dict[str, Any]]:
  """Parses Trulia rental listings from embedded __NEXT_DATA__ JSON."""
  soup = BeautifulSoup(html, "html.parser")
  script = soup.find("script", id="__NEXT_DATA__")
  if not script or not (script.string or script.get_text()):
    return []
  try:
    payload = json.loads(script.string or script.get_text())
  except json.JSONDecodeError:
    return []

  def _find_homes(obj: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    if depth > 6:
      return None
    if (
        isinstance(obj, list)
        and len(obj) >= 1
        and isinstance(obj[0], dict)
        and "price" in obj[0]
        and "location" in obj[0]
    ):
      return obj
    if isinstance(obj, dict):
      for val in obj.values():
        found = _find_homes(val, depth + 1)
        if found:
          return found
    return None

  homes = _find_homes(payload.get("props", {})) or []
  results: list[dict[str, Any]] = []
  seen: set[str] = set()

  for home in homes:
    if not isinstance(home, dict):
      continue
    url = str(home.get("url") or home.get("homeUrl") or "").strip().split("?")[0]
    if not url:
      continue
    if url.startswith("/"):
      url = f"https://www.trulia.com{url}"
    if url in seen:
      continue

    price_obj = home.get("price") or {}
    price = (
        _to_int(price_obj.get("price"))
        if isinstance(price_obj, dict)
        else _to_int(price_obj)
    )
    if price is None or price > 15000:
      continue
    seen.add(url)

    beds_obj = home.get("bedrooms") or {}
    beds = (
        _to_float(beds_obj.get("value"))
        if isinstance(beds_obj, dict)
        else _to_float(beds_obj)
    )
    baths_obj = home.get("bathrooms") or {}
    baths = (
        _to_float(baths_obj.get("value"))
        if isinstance(baths_obj, dict)
        else _to_float(baths_obj)
    )
    fs_obj = home.get("floorSpace") or {}
    sqft = None
    if isinstance(fs_obj, dict):
      sqft = _to_int(fs_obj.get("value"))
      if sqft is None and fs_obj.get("formattedDimension"):
        sm = SQFT_RE.search(str(fs_obj["formattedDimension"]))
        sqft = int(sm.group(1).replace(",", "")) if sm else None

    loc = home.get("location") or {}
    street = str(loc.get("streetAddress") or "").strip() if isinstance(loc, dict) else ""
    postal = str(loc.get("zipCode") or "").strip() if isinstance(loc, dict) else ""
    coords = loc.get("coordinates") if isinstance(loc, dict) else {}
    lat = _to_float(coords.get("latitude")) if isinstance(coords, dict) else None
    lon = _to_float(coords.get("longitude")) if isinstance(coords, dict) else None

    pt_obj = home.get("propertyType") or {}
    pt_raw = str(pt_obj.get("value") or "") if isinstance(pt_obj, dict) else str(pt_obj)
    desc_obj = home.get("description") or {}
    desc_val = str(desc_obj.get("value") or "") if isinstance(desc_obj, dict) else ""
    tags = [
        str(t.get("formattedName", ""))
        for t in (home.get("fullTags") or [])
        if isinstance(t, dict)
    ]
    desc = " | ".join(p for p in [desc_val, ", ".join(t for t in tags if t)] if p)
    prop_type = _norm_type(pt_raw, desc)

    images: list[str] = []
    media = home.get("media") or {}
    if isinstance(media, dict):
      hero = media.get("heroImage") or {}
      hero_urls = hero.get("url") if isinstance(hero, dict) else {}
      if isinstance(hero_urls, dict):
        u_img = hero_urls.get("medium") or hero_urls.get("small")
        if u_img and _is_safe_photo_url(str(u_img)):
          images.append(str(u_img))
      for photo in media.get("photos") or []:
        p_urls = photo.get("url") if isinstance(photo, dict) else {}
        if isinstance(p_urls, dict):
          u_img = p_urls.get("medium") or p_urls.get("small")
          if u_img and _is_safe_photo_url(str(u_img)) and str(u_img) not in images:
            images.append(str(u_img))

    results.append({
        "source": "trulia",
        "url": url,
        "title": street or f"Trulia {postal}".strip(),
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "address": street,
        "zip": postal,
        "location": f"Seattle {postal}".strip(),
        "lat": lat,
        "lon": lon,
        "property_type": prop_type,
        "description": desc[:2500] or street,
        "images": images[:10],
        "imported_at": imported_at,
        "query_label": "import_trulia",
    })

  return results


def parse_rent_com_html(html: str, imported_at: str = "") -> list[dict[str, Any]]:
  """Parses Rent.com rental listings from embedded __NEXT_DATA__ JSON."""
  soup = BeautifulSoup(html, "html.parser")
  script = soup.find("script", id="__NEXT_DATA__")
  if not script or not (script.string or script.get_text()):
    return []
  try:
    payload = json.loads(script.string or script.get_text())
  except json.JSONDecodeError:
    return []

  page_data = payload.get("props", {}).get("pageProps", {}).get("pageData", {})

  def _find_listings(obj: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    if depth > 5:
      return None
    if (
        isinstance(obj, list)
        and len(obj) >= 1
        and isinstance(obj[0], dict)
        and "address" in obj[0]
        and "photos" in obj[0]
    ):
      return obj
    if isinstance(obj, dict):
      for val in obj.values():
        found = _find_listings(val, depth + 1)
        if found:
          return found
    return None

  items = _find_listings(page_data) or []
  results: list[dict[str, Any]] = []
  seen: set[str] = set()

  for entry in items:
    if not isinstance(entry, dict) or entry.get("offMarket"):
      continue
    pathname = str(entry.get("urlPathname") or "").strip()
    if not pathname:
      continue
    url = (
        pathname
        if pathname.startswith("http")
        else f"https://www.rent.com{pathname}"
    ).split("?")[0]
    if url in seen:
      continue

    price_range = entry.get("priceRange") or {}
    price = (
        _to_int(price_range.get("min"))
        if isinstance(price_range, dict)
        else None
    )
    if price is None and entry.get("priceText"):
      pm = PRICE_RE.search(str(entry["priceText"]))
      price = int(pm.group(1).replace(",", "")) if pm else None
    if price is None:
      bcd = entry.get("bedCountData") or []
      lows = [
          _to_int((b.get("prices") or {}).get("low"))
          for b in bcd
          if isinstance(b, dict)
      ]
      lows = [x for x in lows if x is not None]
      price = min(lows) if lows else None
    if price is None or price > 15000:
      continue
    seen.add(url)

    bed_range = entry.get("bedRange") or {}
    beds = (
        _to_float(bed_range.get("min"))
        if isinstance(bed_range, dict)
        else None
    )
    if beds is None and entry.get("bedText"):
      bm = BEDS_RE.search(str(entry["bedText"]))
      beds = float(bm.group(1)) if bm else None

    baths = None
    if entry.get("bathText"):
      bam = BATHS_RE.search(str(entry["bathText"]))
      baths = float(bam.group(1)) if bam else None

    sqft_range = entry.get("sqFtRange") or entry.get("sqftRange") or {}
    sqft = (
        _to_int(sqft_range.get("min"))
        if isinstance(sqft_range, dict)
        else None
    )

    loc = entry.get("location") or {}
    lat = _to_float(loc.get("lat")) if isinstance(loc, dict) else None
    lon = _to_float(loc.get("lng") or loc.get("lon")) if isinstance(loc, dict) else None
    postal = str(loc.get("zip") or "").strip() if isinstance(loc, dict) else ""

    raw_addr = entry.get("address")
    if isinstance(raw_addr, dict):
      street = str(raw_addr.get("address1") or raw_addr.get("street") or "").strip()
    else:
      street = str(raw_addr or "").strip()
    name = str(entry.get("name") or street).strip()
    if not street:
      street = name

    amenities = [str(a) for a in (entry.get("amenitiesHighlighted") or []) if a]
    desc = " | ".join(p for p in [name, street, ", ".join(amenities)] if p)
    prop_type = _norm_type(str(entry.get("propertyType") or ""), desc)

    images: list[str] = []
    for photo in (entry.get("photos") or [])[:10]:
      if isinstance(photo, dict) and photo.get("id"):
        images.append(
            f"https://i.rent.com/t_3x2_fixed_webp_md/{photo['id']}"
        )

    results.append({
        "source": "rent_com",
        "url": url,
        "title": name,
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "address": street,
        "zip": postal,
        "location": f"Seattle {postal}".strip(),
        "lat": lat,
        "lon": lon,
        "property_type": prop_type,
        "description": desc,
        "images": images,
        "imported_at": imported_at,
        "query_label": "import_rent_com",
    })

  return results


def _source_priority(path: Path) -> tuple[int, str]:
  """Orders saved HTML files so Zillow and Redfin take precedence over HotPads."""
  name = path.name.lower()
  if "zillow" in name:
    return (0, name)
  if "redfin" in name:
    return (1, name)
  if "trulia" in name:
    return (2, name)
  if "rent_" in name or "rent.com" in name:
    return (3, name)
  if "hotpads" in name:
    return (4, name)
  return (5, name)


def import_directory(
    imports_dir: Path = DEFAULT_IMPORTS_DIR,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> list[dict[str, Any]]:
  """Parses all .html files in ``imports_dir`` and writes deduplicated JSON."""
  now_iso = datetime.now(timezone.utc).isoformat()
  combined: list[dict[str, Any]] = []
  if imports_dir.exists():
    for html_file in sorted(imports_dir.glob("*.htm*"), key=_source_priority):
      raw = html_file.read_text(encoding="utf-8", errors="replace")
      name = html_file.name.lower()
      if "zillow" in name or "__NEXT_DATA__" in raw[:500000] and "zillow" in raw[:500000].lower():
        batch = parse_zillow_html(raw, imported_at=now_iso)
      elif "redfin" in name or "redfin.com" in raw[:200000].lower():
        batch = parse_redfin_html(raw, imported_at=now_iso)
      elif "hotpads" in name or "hotpads.com" in raw[:200000].lower():
        batch = parse_hotpads_html(raw, imported_at=now_iso)
      elif "rent_" in name or "rent.com" in raw[:200000].lower():
        batch = parse_rent_com_html(raw, imported_at=now_iso)
      elif "trulia" in name or "trulia.com" in raw[:200000].lower():
        batch = parse_trulia_html(raw, imported_at=now_iso)
      else:
        logger.warning("Skipping unrecognized HTML file: %s", html_file.name)
        continue
      logger.info("Parsed %d listings from %s", len(batch), html_file.name)
      combined.extend(batch)

  deduped: list[dict[str, Any]] = []
  seen_urls: set[str] = set()
  for item in combined:
    u = str(item.get("url", ""))
    if u and u not in seen_urls:
      seen_urls.add(u)
      deduped.append(item)

  output_path.parent.mkdir(parents=True, exist_ok=True)
  output_path.write_text(json.dumps(deduped, indent=2), encoding="utf-8")
  logger.info("Wrote %d imported listings to %s", len(deduped), output_path)
  return deduped


def main() -> None:
  """CLI entrypoint to import saved Zillow/Redfin HTML files."""
  parser = argparse.ArgumentParser(
      description="Import saved Zillow and Redfin HTML search pages"
  )
  parser.add_argument(
      "--imports-dir",
      type=Path,
      default=DEFAULT_IMPORTS_DIR,
      help="Directory containing saved .html files.",
  )
  parser.add_argument(
      "--output",
      type=Path,
      default=DEFAULT_OUTPUT_PATH,
      help="Output JSON path (default: data/imported_listings.json).",
  )
  args = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  import_directory(args.imports_dir, args.output)


if __name__ == "__main__":
  main()
