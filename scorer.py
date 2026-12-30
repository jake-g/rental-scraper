"""Scores and ranks rental listings across six transparent dimensions (0-100)."""

from __future__ import annotations

import argparse
import json
import logging
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote_plus

from contract import haversine_miles
from contract import load_contract
from contract import match_neighborhood

logger = logging.getLogger(__name__)

# Approximate Seattle highway and major arterial polylines (lat, lon) used to
# estimate ambient traffic, siren, and morning delivery-truck noise risk.
HIGHWAY_CORRIDORS: dict[str, list[tuple[float, float]]] = {
    "I-5": [
        (47.6240, -122.3265),
        (47.6305, -122.3235),
        (47.6380, -122.3220),
        (47.6455, -122.3222),
        (47.6535, -122.3225),
        (47.6680, -122.3228),
    ],
    "SR-99": [
        (47.6250, -122.3435),
        (47.6340, -122.3450),
        (47.6435, -122.3472),
        (47.6480, -122.3474),
        (47.6660, -122.3475),
    ],
}

ARTERIAL_CORRIDORS: dict[str, list[tuple[float, float]]] = {
    "Eastlake Ave": [
        (47.6290, -122.3285),
        (47.6375, -122.3260),
        (47.6460, -122.3255),
        (47.6530, -122.3250),
    ],
    "Stone Way N": [
        (47.6495, -122.3422),
        (47.6655, -122.3422),
    ],
    "N 36th St": [
        (47.6505, -122.3560),
        (47.6515, -122.3498),
        (47.6502, -122.3422),
    ],
    "Mercer St": [
        (47.6245, -122.3600),
        (47.6245, -122.3300),
    ],
    "Westlake Ave N": [
        (47.6260, -122.3385),
        (47.6370, -122.3415),
        (47.6470, -122.3470),
    ],
}

METERS_PER_DEG_LAT = 111_132.0


def _clamp(value: float, low: int, high: int) -> int:
  """Clamps a numeric value to the inclusive integer range [low, high]."""
  return max(low, min(high, int(round(value))))


def _point_to_segment_meters(
    lat: float,
    lon: float,
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
  """Computes approximate Euclidean distance in meters to a lat/lon segment."""
  cos_lat = math.cos(math.radians((lat1 + lat2) / 2.0))
  m_lon = METERS_PER_DEG_LAT * cos_lat
  px, py = (lon - lon1) * m_lon, (lat - lat1) * METERS_PER_DEG_LAT
  dx, dy = (lon2 - lon1) * m_lon, (lat2 - lat1) * METERS_PER_DEG_LAT
  seg_len_sq = dx * dx + dy * dy
  if seg_len_sq == 0.0:
    return math.hypot(px, py)
  t = max(0.0, min(1.0, (px * dx + py * dy) / seg_len_sq))
  return math.hypot(px - t * dx, py - t * dy)


def _nearest_corridor(
    lat: float,
    lon: float,
    corridors: dict[str, list[tuple[float, float]]],
) -> tuple[str | None, int | None]:
  """Returns (corridor_name, distance_meters) for the closest polyline."""
  best_name: str | None = None
  best_dist = float("inf")
  for name, pts in corridors.items():
    for idx in range(len(pts) - 1):
      dist = _point_to_segment_meters(
          lat, lon, pts[idx][0], pts[idx][1], pts[idx + 1][0], pts[idx + 1][1]
      )
      if dist < best_dist:
        best_dist = dist
        best_name = name
  if best_name is None:
    return None, None
  return best_name, int(round(best_dist))


def _estimate_total_monthly(
    listing: dict[str, Any],
    contract: dict[str, Any],
    combined_text: str,
) -> tuple[int | None, bool, bool]:
  """Estimates all-in monthly cost (rent plus utilities) for a listing."""
  price = listing.get("price")
  if price is None:
    return None, False, False

  budget = contract["budget"]
  lowered = combined_text.lower()
  utils_included = bool(
      re.search(r"utilities included|all utilities|w/s/g included", lowered)
  )
  internet_included = bool(
      re.search(r"internet included|wi-?fi included|fiber included", lowered)
  )

  total = int(price)
  if not utils_included:
    total += int(budget["estimated_utilities_if_excluded"])
  return total, utils_included, internet_included


def _build_map_links(
    listing: dict[str, Any], contract: dict[str, Any]
) -> dict[str, str]:
  """Builds Google Maps, bike, transit, and Street View links."""
  dest = contract["destination"]
  dest_q = quote_plus(f"{dest['lat']},{dest['lon']}")
  lat = listing.get("lat")
  lon = listing.get("lon")
  address = str(listing.get("address", "")).strip()
  postal = str(listing.get("zip", "")).strip()

  if address:
    origin_q = quote_plus(f"{address}, Seattle, WA {postal}".strip())
  elif lat is not None and lon is not None:
    origin_q = quote_plus(f"{lat},{lon}")
  else:
    loc = str(listing.get("location", "")).strip()
    if not loc or loc == "seattle_all":
      return {}
    origin_q = quote_plus(f"{loc}, Seattle, WA")

  links = {
      "maps": f"https://www.google.com/maps/search/?api=1&query={origin_q}",
      "bike_to_dest": (
          "https://www.google.com/maps/dir/?api=1"
          f"&origin={origin_q}&destination={dest_q}&travelmode=bicycling"
      ),
      "transit_to_dest": (
          "https://www.google.com/maps/dir/?api=1"
          f"&origin={origin_q}&destination={dest_q}&travelmode=transit"
      ),
  }
  if lat is not None and lon is not None:
    links["street_view"] = (
        "https://www.google.com/maps/@?api=1&map_action=pano"
        f"&viewpoint={lat},{lon}"
    )
  return links


def _score_quiet(
    lowered: str,
    prop_type: str,
    lat: float | None,
    lon: float | None,
) -> tuple[int, list[str], str, str | None, int | None]:
  """Computes Quiet and Privacy dimension (0 to 25) plus noise risk label."""
  pts = 15
  notes: list[str] = []
  hwy_name: str | None = None
  hwy_m: int | None = None
  art_name: str | None = None
  art_m: int | None = None

  # Wall / structure separation.
  is_detached = bool(
      re.search(
          r"detached|standalone|stand-alone|no shared wall|"
          r"carriage house|backyard cottage|\bdadu\b",
          lowered,
      )
  ) or prop_type in ("single_family", "cottage", "dadus_detached")
  is_end_unit = bool(re.search(r"end unit|end-unit|corner unit|corner home", lowered))

  if is_detached:
    pts += 8
    notes.append("Detached / no shared walls (+8)")
  elif prop_type == "house" and not re.search(r"town\s*home|town\s*house", lowered):
    pts += 5
    notes.append("Listed as house (+5)")
  elif is_end_unit:
    pts += 5
    notes.append("Corner or end unit (+5)")
  elif prop_type in ("townhome", "townhouse"):
    pts -= 2
    notes.append("Interior townhome (-2)")

  # Highway proximity (I-5 / SR-99 continuous hum).
  if lat is not None and lon is not None:
    hwy_name, hwy_m = _nearest_corridor(float(lat), float(lon), HIGHWAY_CORRIDORS)
    if hwy_name and hwy_m is not None:
      if hwy_m < 120:
        pts -= 13
        notes.append(f"{hwy_m}m from {hwy_name} (-13)")
      elif hwy_m < 250:
        pts -= 9
        notes.append(f"{hwy_m}m from {hwy_name} (-9)")
      elif hwy_m < 420:
        pts -= 4
        notes.append(f"{hwy_m}m from {hwy_name} (-4)")
      elif hwy_m >= 650:
        pts += 2
        notes.append(f"{hwy_m}m from {hwy_name} (+2)")

    art_name, art_m = _nearest_corridor(float(lat), float(lon), ARTERIAL_CORRIDORS)
    if art_name and art_m is not None:
      if art_m < 45:
        pts -= 5
        notes.append(f"On/near {art_name} {art_m}m (-5)")
      elif art_m < 110:
        pts -= 2
        notes.append(f"Close to {art_name} {art_m}m (-2)")
  else:
    notes.append("Coordinates missing (distance not checked)")

  # Quiet and noisy text signals.
  if re.search(
      r"quiet street|dead-end|dead end|cul-de-sac|tucked away|"
      r"tree-lined|residential street",
      lowered,
  ):
    pts += 4
    notes.append("Quiet or residential street (+4)")
  if re.search(
      r"thick wall|soundproof|sound-insulated|sound insulated|acoustic|"
      r"double[\s-]wall|air gap|triple[\s-]pane|double[\s-]pane|concrete|"
      r"built green|brand[\s-]new|new construction",
      lowered,
  ):
    pts += 3
    notes.append("Modern or sound-insulated build (+3)")
  if re.search(
      r"i-5 noise|highway noise|freeway noise|next to i-5|above retail|"
      r"above restaurant|above bar|mixed-use|loading dock|dumpster|"
      r"nightlife|busy street|arterial",
      lowered,
  ):
    pts -= 6
    notes.append("Noisy corridor or commercial text (-6)")
  if re.search(r"\balley\b|trash pickup|commercial corridor", lowered):
    pts -= 3
    notes.append("Alley or service-truck beep risk (-3)")
  if re.search(r"shared wall|party wall", lowered):
    pts -= 4
    notes.append("Mentions shared wall (-4)")
  if re.search(r"\belevator\b|\blobby\b", lowered):
    pts -= 8
    notes.append("Elevator or shared lobby (-8)")

  score = _clamp(pts, 0, 25)
  if score >= 17 and (hwy_m is None or hwy_m >= 300):
    risk = "low"
  elif score >= 10:
    risk = "moderate"
  else:
    risk = "high"
  return score, notes, risk, hwy_name, hwy_m


def _score_commute(hood: dict[str, Any] | None, contract: dict[str, Any]) -> tuple[int, list[str]]:
  """Computes Commute dimension (0 to 20)."""
  if hood is None:
    return 0, ["Outside target neighborhoods (0)"]
  notes: list[str] = []
  pref = int(hood.get("preference_score", 10))
  pts = min(14, round(pref * 0.7))
  notes.append(f"{hood['name']} tier {hood['tier']} (+{pts})")

  max_bike = contract["commute"]["max_ebike_min"]
  max_bus = contract["commute"]["max_bus_min"]
  if hood["ebike_min"] <= max_bike:
    bonus = 3 if hood["ebike_min"] <= 12 else 2
    pts += bonus
    notes.append(f"{hood['ebike_min']}m bike to SLU (+{bonus})")
  if hood["bus_min"] <= max_bus:
    bonus = 3 if hood["bus_min"] <= 18 else 2
    pts += bonus
    notes.append(f"{hood['bus_min']}m bus to SLU (+{bonus})")
  if hood.get("light_rail_access"):
    pts += 1
    notes.append("Light rail nearby (+1)")
  return _clamp(pts, 0, 20), notes


def _score_budget(
    effective_monthly: int | None,
    utils_inc: bool,
    lowered: str,
    contract: dict[str, Any],
) -> tuple[int, list[str]]:
  """Computes Budget dimension (0 to 20)."""
  if effective_monthly is None:
    return 10, ["Price missing (neutral 10)"]
  budget = contract["budget"]
  t_min = int(budget["target_total_monthly_min"])
  t_max = int(budget["target_total_monthly_max"])
  s_max = int(budget.get("stretch_total_monthly_max", t_max))
  notes: list[str] = []

  if effective_monthly < t_min:
    pts = 20
    notes.append(f"${effective_monthly:,} below target band (+20)")
  elif effective_monthly <= t_max:
    # Linear 20 at t_min down to 16 at t_max.
    frac = (effective_monthly - t_min) / max(1, t_max - t_min)
    pts = round(20 - frac * 4)
    notes.append(f"${effective_monthly:,} inside target band (+{pts})")
  elif effective_monthly <= s_max:
    # Stretch 15-20% band: 14 down to 9.
    frac = (effective_monthly - t_max) / max(1, s_max - t_max)
    pts = round(14 - frac * 5)
    notes.append(f"${effective_monthly:,} in +15-20% stretch band (+{pts})")
  else:
    over = effective_monthly - s_max
    pts = max(0, 7 - over // 60)
    notes.append(f"${effective_monthly:,} above stretch cap ({pts})")

  if utils_inc:
    pts += 1
    notes.append("Utilities included (+1)")
  if re.search(r"\bhoa\b|hoa fee|hoa rules|cc&r", lowered):
    pts -= 5
    notes.append("HOA mention or rules (-5)")
  return _clamp(pts, 0, 20), notes


def _score_outdoor(lowered: str) -> tuple[int, list[str]]:
  """Computes Outdoor and Rooftop dimension (0 to 15)."""
  pts = 0
  notes: list[str] = []
  has_rooftop = bool(
      re.search(r"rooftop|roof deck|roof top|roof-top", lowered)
  )
  has_other = bool(
      re.search(r"\byard\b|\bpatio\b|\bdeck\b|\bbalcony\b|\bterrace\b", lowered)
  )
  if has_rooftop:
    pts += 13
    notes.append("Rooftop deck or patio (+13)")
  if has_other:
    add = 2 if has_rooftop else 6
    pts += add
    notes.append(f"Yard, patio, or deck (+{add})")
  if not notes:
    notes.append("No outdoor space mentioned (0)")
  return _clamp(pts, 0, 15), notes


def _score_space(
    beds: float | None,
    baths: float | None,
    sqft: int | None,
    lowered: str,
) -> tuple[int, list[str]]:
  """Computes Space and Layout dimension (0 to 10)."""
  pts = 0
  notes: list[str] = []
  if beds is not None:
    if beds >= 2:
      pts += 5
      notes.append(f"{beds:g} beds (2+ preferred, +5)")
    else:
      pts += 2
      notes.append(f"{beds:g} bed minimum (+2)")
  if baths is not None:
    if baths >= 1.5:
      pts += 3
      notes.append(f"{baths:g} baths (1.5+ preferred, +3)")
    else:
      pts += 1
      notes.append(f"{baths:g} bath (+1)")
  if sqft is not None:
    if sqft >= 1000:
      pts += 2
      notes.append(f"{sqft:,} sqft (+2)")
    elif sqft >= 750:
      pts += 1
      notes.append(f"{sqft:,} sqft (+1)")
  if re.search(r"utility room|storage room|flex space|bonus room|office|den", lowered):
    pts += 1
    notes.append("Bonus or utility room (+1)")
  if not notes:
    notes.append("Specs not parsed yet (0)")
  return _clamp(pts, 0, 10), notes


def _score_practical(lowered: str, inet_inc: bool) -> tuple[int, list[str]]:
  """Computes Practicality dimension (0 to 10): packages, fiber, HVAC, W/D."""
  pts = 0
  notes: list[str] = []
  if re.search(
      r"fenced|fence|gated|locked gate|parcel box|package locker|"
      r"covered porch|secure entry",
      lowered,
  ):
    pts += 4
    notes.append("Package-safe entry or fence (+4)")
  if re.search(r"quantum fiber|fiber internet|centurylink fiber|high-speed fiber", lowered):
    pts += 2
    notes.append("Fiber internet available (+2)")
  elif inet_inc:
    pts += 1
    notes.append("Internet included (+1)")
  if re.search(r"heat pump|mini split|mini-split|\ba/c\b|air conditioning", lowered):
    pts += 2
    notes.append("Heat pump or A/C (+2)")
  if re.search(r"washer|dryer|w/d|in-unit laundry", lowered):
    pts += 1
    notes.append("In-unit laundry (+1)")
  if re.search(r"bike storage|e-bike|bike room|garage|shed", lowered):
    pts += 1
    notes.append("Bike storage or garage (+1)")
  if re.search(r"private landlord|owner managed|by owner", lowered):
    pts += 1
    notes.append("Private landlord (+1)")
  if re.search(r"heating oil|oil furnace|oil tank", lowered):
    pts -= 5
    notes.append("Heating oil furnace (-5)")
  if not notes:
    notes.append("Verify packages, fiber, and HVAC (0)")
  return _clamp(pts, 0, 10), notes


def score_listing(
    listing: dict[str, Any],
    contract: dict[str, Any],
) -> dict[str, Any]:
  """Scores a single listing dictionary from 0 to 100 across six dimensions."""
  budget = contract["budget"]
  prop = contract["property"]
  features = contract["features"]

  title = str(listing.get("title", ""))
  description = str(listing.get("description", ""))
  location = str(listing.get("location", ""))
  address = str(listing.get("address", ""))
  prop_type = str(listing.get("property_type", "unknown")).lower()
  attrs = " ".join(str(a) for a in listing.get("attributes", []))
  combined_text = f"{title} {description} {attrs} {location} {address}".strip()
  lowered = combined_text.lower()

  exclude_reasons: list[str] = []
  outside_target = False

  if prop_type in set(prop.get("excluded_types", [])):
    exclude_reasons.append(f"excluded_type:{prop_type}")

  # Multi-story apartment/condo unit numbers (e.g. Unit 104, #301, APT 5).
  # Skip when the unit digits match the leading street number (e.g. 4848 ... #4848).
  addr_title = f"{address} {title}"
  street_num_m = re.match(r"^\s*(\d+)", address)
  street_num = street_num_m.group(1) if street_num_m else ""
  if re.search(r"\bapt\.?\s+\w+\b", addr_title, re.IGNORECASE):
    exclude_reasons.append("likely_apartment_unit")
  else:
    unit_m = re.search(r"(?:\bunit\s*|#)\s*([1-9]\d{2,})\b", addr_title, re.IGNORECASE)
    if unit_m and unit_m.group(1) != street_num:
      exclude_reasons.append("likely_apartment_unit")

  for phrase in features.get("hard_exclude_keywords", []):
    if phrase.lower() in lowered:
      exclude_reasons.append(f"excluded_keyword:{phrase}")

  lat = listing.get("lat")
  lon = listing.get("lon")
  distance_miles: float | None = None
  if lat is not None and lon is not None:
    dest = contract["destination"]
    distance_miles = round(
        haversine_miles(float(lat), float(lon), dest["lat"], dest["lon"]), 2
    )

  hood = match_neighborhood(
      contract,
      lat=lat,
      lon=lon,
      text=f"{location} {title} {address}",
  )
  hood_name = "Outside Target" if hood is None else hood["name"]
  hood_id = None if hood is None else hood["id"]
  hood_tier = None if hood is None else hood["tier"]

  if hood is None:
    loc_title = f"{location} {title}".lower()
    for area in features.get("hard_exclude_neighborhoods", []):
      if re.search(rf"\b{re.escape(area.lower())}\b", loc_title):
        exclude_reasons.append(f"excluded_neighborhood:{area}")
        outside_target = True
        break
    if not outside_target:
      if distance_miles is not None and distance_miles > 3.5:
        exclude_reasons.append(f"too_far:{distance_miles}mi")
        outside_target = True
      elif not address and location in ("", "seattle_all"):
        outside_target = True
      else:
        outside_target = True
        exclude_reasons.append("outside_target_bounds")

  price = listing.get("price")
  effective_monthly, utils_inc, inet_inc = _estimate_total_monthly(
      listing, contract, combined_text
  )
  if price is not None:
    if price < budget["hard_rent_min"] or price > budget["hard_rent_max"]:
      exclude_reasons.append(f"price_out_of_range:{price}")

  beds = listing.get("beds")
  if beds is not None and beds < prop["min_beds"]:
    exclude_reasons.append(f"too_few_beds:{beds}")
  baths = listing.get("baths")
  if baths is not None and baths < prop["min_baths"]:
    exclude_reasons.append(f"too_few_baths:{baths}")

  has_full_desc = len(description.strip()) >= 180 or bool(attrs.strip())
  q_score, q_notes, noise_risk, hwy_name, hwy_m = _score_quiet(
      lowered, prop_type, lat, lon
  )
  c_score, c_notes = _score_commute(hood, contract)
  b_score, b_notes = _score_budget(effective_monthly, utils_inc, lowered, contract)
  o_score, o_notes = _score_outdoor(lowered)
  if o_score == 0 and not has_full_desc:
    o_score = 5
    o_notes = ["Summary-only card (neutral +5; open listing to check rooftop)"]
  s_score, s_notes = _score_space(beds, baths, listing.get("sqft"), lowered)
  p_score, p_notes = _score_practical(lowered, inet_inc)
  if p_score == 0 and not has_full_desc:
    p_score = 4
    p_notes = ["Summary-only card (neutral +4; check packages, fiber, HVAC)"]

  total_score = _clamp(
      q_score + c_score + b_score + o_score + s_score + p_score, 0, 100
  )

  if total_score >= 72:
    triage_tier = "A"
  elif total_score >= 58:
    triage_tier = "B"
  else:
    triage_tier = "C"

  subscores = {
      "quiet": {"score": q_score, "max": 25, "label": "Quiet", "notes": q_notes},
      "commute": {"score": c_score, "max": 20, "label": "Commute", "notes": c_notes},
      "budget": {"score": b_score, "max": 20, "label": "Budget", "notes": b_notes},
      "outdoor": {"score": o_score, "max": 15, "label": "Outdoor", "notes": o_notes},
      "space": {"score": s_score, "max": 10, "label": "Space", "notes": s_notes},
      "practical": {
          "score": p_score,
          "max": 10,
          "label": "Practical",
          "notes": p_notes,
      },
  }

  # Compact flat highlight tags for markdown tables and quick search.
  breakdown = []
  for dim in subscores.values():
    for note in dim["notes"]:
      if "(0)" not in note:
        breakdown.append(note)

  return {
      **listing,
      "score": total_score,
      "triage_tier": triage_tier,
      "subscores": subscores,
      "noise_risk": noise_risk,
      "nearest_highway": hwy_name,
      "nearest_highway_m": hwy_m,
      "excluded": bool(exclude_reasons),
      "outside_target": outside_target,
      "exclude_reasons": exclude_reasons,
      "effective_monthly": effective_monthly,
      "utilities_included": utils_inc,
      "internet_included": inet_inc,
      "neighborhood": hood_name,
      "neighborhood_id": hood_id,
      "neighborhood_tier": hood_tier,
      "ebike_min": hood["ebike_min"] if hood else None,
      "bus_min": hood["bus_min"] if hood else None,
      "bus_routes": hood["bus_routes"] if hood else [],
      "distance_miles": distance_miles,
      "links": _build_map_links(listing, contract),
      "breakdown": breakdown,
  }


def rank_listings(
    listings: list[dict[str, Any]],
    contract: dict[str, Any],
    include_excluded: bool = False,
) -> list[dict[str, Any]]:
  """Scores and sorts listings descending by overall score, then quiet score."""
  scored = [score_listing(item, contract) for item in listings]
  if not include_excluded:
    scored = [item for item in scored if not item["excluded"]]
  return sorted(
      scored,
      key=lambda x: (
          x["score"],
          x.get("subscores", {}).get("quiet", {}).get("score", 0),
      ),
      reverse=True,
  )


def render_shortlist_markdown(ranked: list[dict[str, Any]]) -> str:
  """Formats ranked listings into a clean Markdown table without math triggers."""
  lines = [
      "| Score | Tier | Noise | Rent USD | All-In USD | Beds/Baths | Sqft | "
      "Neighborhood | Title |",
      "| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :--- |",
  ]
  for item in ranked:
    price = f"{item['price']:,}" if item.get("price") else "n/a"
    eff = (
        f"{item['effective_monthly']:,}"
        if item.get("effective_monthly")
        else "n/a"
    )
    beds = f"{item['beds']:g}" if item.get("beds") is not None else "?"
    baths = f"{item['baths']:g}" if item.get("baths") is not None else "?"
    sqft = f"{item['sqft']:,}" if item.get("sqft") else "n/a"
    noise = str(item.get("noise_risk", "n/a"))
    hwy = item.get("nearest_highway")
    hwy_m = item.get("nearest_highway_m")
    if hwy and hwy_m is not None and hwy_m < 450:
      noise = f"{noise} ({hwy} {hwy_m}m)"
    title = str(item.get("title", "")).replace("|", "/")
    url = item.get("url", "")
    title_cell = f"[{title}]({url})" if url else title
    lines.append(
        f"| `{item['score']}/100` | `{item.get('triage_tier', '-')}` | "
        f"`{noise}` | {price} | {eff} | {beds}/{baths} | {sqft} | "
        f"{item['neighborhood']} | {title_cell} |"
    )
  lines.append("")
  return "\n".join(lines)


def main() -> None:
  """CLI entrypoint to score a JSON array of listings against a contract."""
  parser = argparse.ArgumentParser(description="Score rental listings")
  parser.add_argument("input_json", type=Path, help="Input JSON listings file.")
  parser.add_argument("--contract", type=Path, help="Path to contract JSON.")
  parser.add_argument("--output-json", type=Path, help="Scored JSON path.")
  parser.add_argument("--output-md", type=Path, help="Markdown table path.")
  parser.add_argument(
      "--include-excluded",
      action="store_true",
      help="Keep excluded listings in output.",
  )
  args = parser.parse_args()

  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  contract = load_contract(args.contract) if args.contract else load_contract()
  raw_listings: list[dict[str, Any]] = json.loads(
      args.input_json.read_text(encoding="utf-8")
  )
  ranked = rank_listings(
      raw_listings, contract, include_excluded=args.include_excluded
  )
  logger.info("Ranked %d of %d listings", len(ranked), len(raw_listings))

  if args.output_json:
    args.output_json.write_text(json.dumps(ranked, indent=2), encoding="utf-8")
  if args.output_md:
    args.output_md.write_text(
        render_shortlist_markdown(ranked), encoding="utf-8"
    )
  if not args.output_json and not args.output_md:
    logger.info("\n%s", render_shortlist_markdown(ranked))


if __name__ == "__main__":
  main()
