"""Rental search contract loader and validator."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONTRACT_PATH = Path(__file__).with_name("contract.json")

REQUIRED_TOP_LEVEL_KEYS = (
    "schema_version",
    "profile_name",
    "destination",
    "budget",
    "property",
    "features",
    "commute",
    "neighborhoods",
    "sources",
)


def load_contract(path: Path | str = DEFAULT_CONTRACT_PATH) -> dict[str, Any]:
  """Loads and validates a rental search contract JSON file.

  Args:
    path: Path to the contract JSON file.

  Returns:
    Parsed contract dictionary.

  Raises:
    FileNotFoundError: If the contract file does not exist.
    ValueError: If required top-level fields or invariants are missing.
  """
  contract_path = Path(path)
  if not contract_path.exists():
    raise FileNotFoundError(f"Contract file not found: {contract_path}")

  with contract_path.open("r", encoding="utf-8") as handle:
    contract: dict[str, Any] = json.load(handle)

  validate_contract(contract)
  return contract


def validate_contract(contract: dict[str, Any]) -> None:
  """Validates required keys and basic value invariants on a contract.

  Args:
    contract: Contract dictionary to validate.

  Raises:
    ValueError: If validation fails.
  """
  missing = [key for key in REQUIRED_TOP_LEVEL_KEYS if key not in contract]
  if missing:
    raise ValueError(f"Contract missing required keys: {missing}")

  budget = contract["budget"]
  if budget["hard_rent_min"] > budget["hard_rent_max"]:
    raise ValueError("budget.hard_rent_min must be <= budget.hard_rent_max")

  if budget["target_total_monthly_min"] > budget["target_total_monthly_max"]:
    raise ValueError(
        "budget.target_total_monthly_min must be <= target_total_monthly_max"
    )

  if not contract["neighborhoods"]:
    raise ValueError("Contract must define at least one neighborhood.")

  for hood in contract["neighborhoods"]:
    bounds = hood["bounds"]
    if bounds["south"] >= bounds["north"]:
      raise ValueError(f"Invalid lat bounds for {hood['id']}: {bounds}")
    if bounds["west"] >= bounds["east"]:
      raise ValueError(f"Invalid lon bounds for {hood['id']}: {bounds}")


def combined_bounds(
    contract: dict[str, Any],
    max_tier: int = 2,
) -> dict[str, float]:
  """Computes a union bounding box across neighborhoods up to ``max_tier``.

  Args:
    contract: Loaded contract dictionary.
    max_tier: Maximum neighborhood tier to include (1=top, 2=secondary, 3=all).

  Returns:
    Dictionary with north, south, west, east coordinates.

  Raises:
    ValueError: If no neighborhoods match ``max_tier``.
  """
  selected = [h for h in contract["neighborhoods"] if h["tier"] <= max_tier]
  if not selected:
    raise ValueError(f"No neighborhoods found with tier <= {max_tier}")

  return {
      "north": max(h["bounds"]["north"] for h in selected),
      "south": min(h["bounds"]["south"] for h in selected),
      "west": min(h["bounds"]["west"] for h in selected),
      "east": max(h["bounds"]["east"] for h in selected),
  }


def haversine_miles(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
  """Returns great-circle distance in miles between two lat/lon points."""
  r = 3958.7613
  phi1, phi2 = math.radians(lat1), math.radians(lat2)
  dphi = math.radians(lat2 - lat1)
  dlambda = math.radians(lon2 - lon1)
  a = (
      math.sin(dphi / 2) ** 2
      + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
  )
  return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def match_neighborhood(
    contract: dict[str, Any],
    lat: float | None = None,
    lon: float | None = None,
    text: str = "",
) -> dict[str, Any] | None:
  """Matches a listing to a configured neighborhood by coords or text.

  Args:
    contract: Loaded contract dictionary.
    lat: Optional latitude.
    lon: Optional longitude.
    text: Optional listing title/address/neighborhood text.

  Returns:
    Matching neighborhood dict, or None if no match.
  """
  if lat is not None and lon is not None:
    for hood in contract["neighborhoods"]:
      b = hood["bounds"]
      if b["south"] <= lat <= b["north"] and b["west"] <= lon <= b["east"]:
        return hood

  lowered = text.lower()
  text_aliases = {
      "eastlake": ("eastlake",),
      "westlake_qa_east": ("westlake", "east queen anne"),
      "fremont": ("fremont",),
      "volunteer_park": ("volunteer park", "north capitol hill"),
      "wallingford": ("wallingford",),
      "queen_anne_proper": ("queen anne", "upper queen anne", "lower queen anne"),
  }
  for hood in contract["neighborhoods"]:
    aliases = text_aliases.get(hood["id"], (hood["id"],))
    if any(alias in lowered for alias in aliases):
      return hood

  return None
