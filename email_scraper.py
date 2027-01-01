"""Standalone Gmail IMAP parser for Zillow, Redfin, and Rent.com alerts."""

from __future__ import annotations

import argparse
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import email
from email.header import decode_header
from email.message import Message
import imaplib
import json
import logging
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs
from urllib.parse import unquote
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from contract import load_contract

logger = logging.getLogger(__name__)

IMAP_SERVER = "imap.gmail.com"
CACHE_VERSION = 2
ALLOWED_SENDER_DOMAINS = (
    "zillow.com",
    "redfin.com",
    "rent.com",
    "hotpads.com",
    "trulia.com",
)

PRICE_RE = re.compile(r"\$\s*([\d,]+)(?:\s*/\s*mo|\+)?", re.IGNORECASE)
BEDS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:bd|br|bed|beds|bedroom|bedrooms)\b", re.IGNORECASE
)
BATHS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:ba|bath|baths|bathroom|bathrooms)\b", re.IGNORECASE
)
SQFT_RE = re.compile(r"([\d,]+)\s*(?:sq\.?\s*ft\.?|sqft|ft2)", re.IGNORECASE)
ZIP_RE = re.compile(r"\b(98\d{3})\b")
_NON_STREET_WORD = (
    r"(?!sqft\b|sq\.?\s*ft|ft2\b|bd\b|br\b|ba\b|beds?\b|baths?\b|mo\b|\d{2,}\b)"
)
ADDRESS_RE = re.compile(
    r"(?<![,\d])\b(\d{2,5}[A-Za-z]?\s+"
    r"(?:(?:N|S|E|W|NE|NW|SE|SW)\s+)?"
    rf"{_NON_STREET_WORD}[A-Za-z0-9]+(?:\s+"
    rf"{_NON_STREET_WORD}[A-Za-z0-9]+){{0,3}}\s+"
    r"(?:St|Street|Ave|Avenue|Way|Rd|Road|Blvd|Boulevard|Dr|Drive|"
    r"Pl|Place|Ln|Lane|Ct|Court|Ter|Terrace|Pkwy|Parkway)\b"
    r"(?:\s+(?:N|S|E|W|NE|NW|SE|SW)\b)?)",
    re.IGNORECASE,
)
ZPID_TARGET_RE = re.compile(r"zpid_target/(\d+)_zpid", re.IGNORECASE)
HOTPADS_LISTING_RE = re.compile(r"/(?:pad|building)(?:/|$|\?)", re.IGNORECASE)
REDFIN_TRACK_RE = re.compile(r"^redmail\d*\.redfin\.com$", re.IGNORECASE)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE_PATH = BASE_DIR / "data" / "email_cache.json"


def _decode_mime_header(raw: str | None) -> str:
  """Decodes an RFC 2047 MIME header string cleanly."""
  if not raw:
    return ""
  parts = []
  for chunk, charset in decode_header(raw):
    if isinstance(chunk, bytes):
      parts.append(chunk.decode(charset or "utf-8", errors="replace"))
    else:
      parts.append(chunk)
  return "".join(parts).strip()


def _detect_source(sender: str, url: str = "") -> str:
  """Maps a sender address or listing URL to a normalized source slug."""
  blob = f"{sender} {url}".lower()
  if "zillow" in blob:
    return "zillow"
  if "redfin" in blob:
    return "redfin"
  if "rent.com" in blob:
    return "rent_com"
  if "hotpads" in blob:
    return "hotpads"
  if "trulia" in blob:
    return "trulia"
  return "email"


def _unwrap_url(href: str) -> str:
  """Unwraps Zillow/Redfin click-tracking redirects and strips UTM noise."""
  cleaned = href.strip()
  if "target=" in cleaned:
    parsed = urlparse(cleaned)
    targets = parse_qs(parsed.query).get("target")
    if targets:
      cleaned = unquote(targets[0])
  parsed = urlparse(cleaned)
  host = parsed.netloc.lower()
  if "zillow.com" in host:
    zpid_match = ZPID_TARGET_RE.search(cleaned)
    if zpid_match:
      return f"https://www.zillow.com/homedetails/{zpid_match.group(1)}_zpid/"
  if "hotpads.com" in host and HOTPADS_LISTING_RE.search(parsed.path):
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
  if "zpid" in cleaned or "redfin.com/WA/" in cleaned:
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
  return cleaned


def _is_listing_url(url: str) -> bool:
  """Returns True when a URL points to an individual rental property page."""
  low = url.lower()
  if any(
      skip in low
      for skip in (
          "unsubscribe",
          "privacy",
          "settings",
          "preferences",
          "help.",
          "support.",
          "facebook.com",
          "instagram.com",
          "twitter.com",
          "x.com",
          "apple.com",
          "play.google.com",
          "saved-search",
          "savedsearches",
          "/user/searches",
          "/edit-search-frequency",
          "/mobile-apps/",
          "/mobile/app",
          "hotpads.com/r/",
      )
  ):
    return False
  if "hotpads.com" in low:
    return bool(HOTPADS_LISTING_RE.search(low))
  return any(
      token in low
      for token in (
          "zillow.com/homedetails",
          "zillow.com/b/",
          "zillow.com/routing/email/property-notifications",
          "zillow.com/attr/email/property-notifications/zpid_target",
          "zillow.com/apartments",
          "redfin.com/wa/",
          "redfin.com/city/",
          "rent.com/washington/",
          "trulia.com/home/",
          "trulia.com/p/",
      )
  )


def _is_tracking_listing_anchor(url: str, anchor_text: str) -> bool:
  """Returns True for Redfin/Rent.com click-tracking links on street text."""
  if not anchor_text or len(anchor_text) > 160:
    return False
  parsed = urlparse(url)
  host = parsed.netloc.lower()
  if "/click" not in parsed.path.lower():
    return False
  if not (host == "links.rent.com" or REDFIN_TRACK_RE.match(host)):
    return False
  return bool(ADDRESS_RE.search(anchor_text))


def _extract_card_images(container: Any) -> list[str]:
  """Extracts non-decorative listing image URLs from a card container."""
  images: list[str] = []
  for img in container.find_all("img", src=True):
    src = str(img["src"]).strip()
    if not src.startswith("http"):
      continue
    if any(
        skip in src.lower()
        for skip in (
            "pixel",
            "track",
            "logo",
            "icon",
            "1x1",
            "spacer",
            "maps.googleapis.com",
            "key=aiza",
            "email-statics",
            "email/savedsearch",
            "email/rentals/icons",
            "email/banner",
            "download-badge",
            "eho_light_gray",
            "bookmark",
            "pencil-edit",
            "redfin.com/rift",
            "click.mail.zillow.com/q/",
        )
    ):
      continue
    if src not in images:
      images.append(src)
    if len(images) >= 4:
      break
  return images


def _infer_type(text: str) -> str:
  """Infers property type from alert snippet text."""
  low = text.lower()
  if re.search(r"\btown\s*home\b|\btown\s*house\b", low):
    return "townhome"
  if re.search(r"\bsingle[\s-]family\b|\bhouse\b|\bcottage\b|\bdadu\b", low):
    return "house"
  if re.search(r"\bcondo\b", low):
    return "condo"
  if re.search(r"\bapartment\b|\bapt\b", low):
    return "apartment"
  return "unknown"


def _extract_html_body(msg: Message) -> str:
  """Extracts the HTML (or plain-text fallback) body from an email message."""
  if msg.is_multipart():
    for part in msg.walk():
      ctype = part.get_content_type()
      if ctype == "text/html":
        payload = part.get_payload(decode=True)
        if payload:
          charset = part.get_content_charset() or "utf-8"
          return payload.decode(charset, errors="replace")
  payload = msg.get_payload(decode=True)
  if isinstance(payload, bytes):
    charset = msg.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace")
  return ""


def _parse_int(pattern: re.Pattern[str], text: str) -> int | None:
  match = pattern.search(text)
  if not match:
    return None
  try:
    return int(match.group(1).replace(",", ""))
  except ValueError:
    return None


def _parse_float(pattern: re.Pattern[str], text: str) -> float | None:
  match = pattern.search(text)
  if not match:
    return None
  try:
    return float(match.group(1).replace(",", ""))
  except ValueError:
    return None


def parse_alert_email_html(
    html: str,
    sender: str = "",
    subject: str = "",
    min_rent: int = 1000,
    max_rent: int = 6000,
) -> list[dict[str, Any]]:
  """Parses rental listing cards from a Zillow, Redfin, or Rent.com email HTML.

  Strictly filters to monthly rent amounts within ``[min_rent, max_rent]`` so
  for-sale alerts (for example 800,000 USD) are ignored automatically.

  Args:
    html: Raw email HTML body.
    sender: Email From header.
    subject: Email Subject header.
    min_rent: Minimum plausible monthly rent.
    max_rent: Maximum plausible monthly rent.

  Returns:
    List of normalized listing dictionaries.
  """
  if not html:
    return []
  soup = BeautifulSoup(html, "html.parser")
  for junk in soup(["script", "style"]):
    junk.decompose()

  listings: list[dict[str, Any]] = []
  seen_urls: set[str] = set()
  seen_keys: set[tuple[str, int]] = set()
  base_source = _detect_source(sender)

  for anchor in soup.find_all("a", href=True):
    raw_href = str(anchor["href"])
    url = _unwrap_url(raw_href)
    anchor_text = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True))
    is_direct = _is_listing_url(url)
    is_tracking = not is_direct and _is_tracking_listing_anchor(
        url, anchor_text
    )
    if (not is_direct and not is_tracking) or url in seen_urls:
      continue

    # Walk up parent blocks until we hit the tightest card containing a price
    # (and optionally one listing photo) without absorbing a second address.
    container = anchor
    card_text = ""
    images: list[str] = []
    for _ in range(6):
      parent = container.parent
      if parent is None:
        break
      candidate = re.sub(r"\s+", " ", parent.get_text(" ", strip=True))
      if len(candidate) > 650:
        break
      if (
          card_text
          and PRICE_RE.search(card_text)
          and len(ADDRESS_RE.findall(candidate))
          > len(ADDRESS_RE.findall(card_text))
      ):
        break
      container = parent
      card_text = candidate
      if PRICE_RE.search(candidate):
        images = _extract_card_images(container)
        if images:
          break

    if not card_text:
      card_text = anchor_text

    # Extract plausible monthly rents, preferring the anchor text itself when
    # it already carries a rent (avoids picking up saved-search header ranges).
    def _valid_prices(text: str) -> list[int]:
      found: list[int] = []
      for match in PRICE_RE.finditer(text):
        try:
          val = int(match.group(1).replace(",", ""))
          if min_rent <= val <= max_rent:
            found.append(val)
        except ValueError:
          continue
      return found

    prices = _valid_prices(anchor_text) or _valid_prices(card_text)
    if not prices:
      continue
    price = prices[0]

    addr_match = ADDRESS_RE.search(anchor_text) or ADDRESS_RE.search(card_text)
    address = addr_match.group(1).strip() if addr_match else ""
    norm_addr = re.sub(r"[^a-z0-9]", "", address.lower())
    if norm_addr and (norm_addr, price) in seen_keys:
      continue

    seen_urls.add(url)
    if norm_addr:
      seen_keys.add((norm_addr, price))
    postal = _parse_int(ZIP_RE, card_text)
    zip_str = str(postal) if postal else ""
    beds = _parse_float(BEDS_RE, card_text)
    baths = _parse_float(BATHS_RE, card_text)
    sqft = _parse_int(SQFT_RE, card_text)
    if not images:
      images = _extract_card_images(container)

    source = _detect_source(sender, url) or base_source
    title = address or subject or f"{source.title()} rental listing"
    listings.append({
        "source": source,
        "url": url,
        "title": title,
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "address": address,
        "zip": zip_str,
        "location": f"Seattle {zip_str}".strip(),
        "property_type": _infer_type(f"{subject} {card_text}"),
        "description": card_text[:2000],
        "images": images,
        "query_label": f"email_{source}",
    })

  return listings


def fetch_rental_emails(
    contract: dict[str, Any],
    since_days: int = 14,
    cache_path: Path = DEFAULT_CACHE_PATH,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
  """Fetches rental alert listings via Gmail IMAP when credentials are set.

  Environment variables:
    GMAIL_ADDRESS: Gmail address.
    GMAIL_APP_PASSWORD: Gmail App Password.
    GMAIL_MAILBOX: Optional mailbox/label name (default ``inbox``).

  Returns:
    Tuple of (listings, stats).
  """
  address = os.environ.get("GMAIL_ADDRESS", "").strip()
  password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
  mailbox = os.environ.get("GMAIL_MAILBOX", "inbox").strip() or "inbox"

  if not address or not password:
    return [], {
        "enabled": False,
        "mailbox": mailbox,
        "emails_scanned": 0,
        "listings_found": 0,
        "error": None,
    }

  cache: dict[str, Any] = {
      "version": CACHE_VERSION,
      "mailbox": mailbox,
      "uids": {},
  }
  if cache_path.exists():
    try:
      loaded = json.loads(cache_path.read_text(encoding="utf-8"))
      if (
          loaded.get("version") == CACHE_VERSION
          and loaded.get("mailbox") == mailbox
          and isinstance(loaded.get("uids"), dict)
      ):
        cache = loaded
    except json.JSONDecodeError:
      pass

  budget = contract["budget"]
  min_rent = max(800, int(budget["hard_rent_min"]) - 200)
  max_rent = int(budget["hard_rent_max"]) + 400
  since_str = (
      datetime.now(timezone.utc) - timedelta(days=since_days)
  ).strftime("%d-%b-%Y")

  stats: dict[str, Any] = {
      "enabled": True,
      "mailbox": mailbox,
      "emails_scanned": 0,
      "listings_found": 0,
      "error": None,
  }
  results: list[dict[str, Any]] = []
  seen_urls: set[str] = set()

  try:
    with imaplib.IMAP4_SSL(IMAP_SERVER) as conn:
      conn.login(address, password)
      imap_box = f'"{mailbox}"' if " " in mailbox and not mailbox.startswith('"') else mailbox
      status, _ = conn.select(imap_box, readonly=True)
      if status != "OK":
        raise RuntimeError(f"Could not select mailbox {mailbox}")

      status, data = conn.uid("search", None, f'(SINCE "{since_str}")')
      if status != "OK" or not data or not data[0]:
        return [], stats

      uids = data[0].decode("ascii", errors="ignore").split()
      for uid in reversed(uids[-200:]):
        if uid in cache["uids"]:
          for cached_item in cache["uids"][uid]:
            if cached_item["url"] not in seen_urls:
              seen_urls.add(cached_item["url"])
              results.append(cached_item)
          continue

        f_status, msg_data = conn.uid(
            "fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
        )
        if f_status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
          continue
        hdr = email.message_from_bytes(msg_data[0][1])
        sender = _decode_mime_header(hdr.get("From"))
        subject = _decode_mime_header(hdr.get("Subject"))
        if not any(dom in sender.lower() for dom in ALLOWED_SENDER_DOMAINS):
          cache["uids"][uid] = []
          continue

        b_status, full_data = conn.uid("fetch", uid, "(RFC822)")
        if b_status != "OK" or not full_data or not isinstance(full_data[0], tuple):
          continue
        msg = email.message_from_bytes(full_data[0][1])
        html = _extract_html_body(msg)
        stats["emails_scanned"] += 1
        parsed = parse_alert_email_html(
            html,
            sender=sender,
            subject=subject,
            min_rent=min_rent,
            max_rent=max_rent,
        )
        cache["uids"][uid] = parsed
        for item in parsed:
          if item["url"] not in seen_urls:
            seen_urls.add(item["url"])
            results.append(item)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
  except (imaplib.IMAP4.error, OSError, RuntimeError) as exc:
    logger.warning("IMAP email scrape failed: %s", exc)
    stats["error"] = str(exc)

  stats["listings_found"] = len(results)
  logger.info(
      "Email scrape: scanned %d new alert emails, %d rental listings",
      stats["emails_scanned"],
      stats["listings_found"],
  )
  return results, stats


def main() -> None:
  """CLI entrypoint to fetch Zillow/Redfin/Rent.com alert emails."""
  parser = argparse.ArgumentParser(description="Fetch rental alert emails")
  parser.add_argument("--contract", type=Path, help="Path to contract JSON.")
  parser.add_argument("--since-days", type=int, default=14, help="Lookback days.")
  args = parser.parse_args()

  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  contract = load_contract(args.contract) if args.contract else load_contract()
  items, stats = fetch_rental_emails(contract, since_days=args.since_days)
  logger.info("Stats: %s", stats)
  logger.info("Found %d listings", len(items))


if __name__ == "__main__":
  main()
