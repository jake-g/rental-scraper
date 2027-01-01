"""Synthetic unit tests for the rental_scraper pipeline."""

from __future__ import annotations

from pathlib import Path
import re

import contract as contract_mod
import craigslist_scraper
import email_scraper
import import_html
import report_generator
import scorer
import url_generator


def test_load_and_validate_contract() -> None:
  cfg = contract_mod.load_contract()
  assert cfg["profile_name"] == "seattle_slu_2027_move"
  assert cfg["budget"]["target_total_monthly_min"] == 2800
  assert cfg["budget"]["target_total_monthly_max"] == 3500
  assert cfg["budget"]["stretch_total_monthly_max"] == 3800
  assert len(cfg["neighborhoods"]) >= 5


def test_combined_bounds_tier_filter() -> None:
  cfg = contract_mod.load_contract()
  tier1 = contract_mod.combined_bounds(cfg, max_tier=1)
  tier2 = contract_mod.combined_bounds(cfg, max_tier=2)
  assert tier2["north"] >= tier1["north"]
  assert tier2["east"] >= tier1["east"]


def test_url_bundle_and_tracker_section() -> None:
  cfg = contract_mod.load_contract()
  bundle = url_generator.build_url_bundle(cfg)
  sources = {row["source"] for row in bundle["combined"]}
  assert {"Craigslist", "Zillow", "Redfin", "HotPads", "Trulia"} <= sources
  md = url_generator.render_tracker_section(cfg)
  assert "housing_type=6" in md
  assert "housing_type=9" in md


def test_craigslist_parser_modern_html() -> None:
  sample_html = """
  <ul>
    <li class="cl-static-search-result" title="2br Eastlake Townhome">
      <a href="https://seattle.craigslist.org/see/apa/101.html">
        <div class="title">2br 1.5ba Eastlake Townhome with Rooftop Deck</div>
        <div class="details">
          <div class="price">$3,150</div>
          <div class="location">Eastlake</div>
        </div>
      </a>
    </li>
    <li class="cl-static-search-result" title="Condo">
      <a href="https://seattle.craigslist.org/see/apa/102.html">
        <div class="title">1br 1ba Queen Anne Condo with Elevator</div>
        <div class="details">
          <div class="price">$2,900</div>
          <div class="location">Queen Anne</div>
        </div>
      </a>
    </li>
  </ul>
  """
  items = craigslist_scraper.parse_search_html(sample_html, query_label="test")
  assert len(items) == 2
  assert items[0]["price"] == 3150
  assert items[0]["beds"] == 2.0
  assert items[0]["baths"] == 1.5
  assert items[0]["property_type"] == "townhome"
  assert items[1]["property_type"] == "condo"


def test_craigslist_detail_parser_extracts_specs_and_images() -> None:
  detail_html = """
  <html>
    <head>
      <meta property="og:image" content="https://images.craigslist.org/abc_600x450.jpg">
      <script type="application/ld+json">
        {"@type":"House","numberOfBedrooms":"2","numberOfBathroomsTotal":2,
         "latitude":"47.6420","longitude":"-122.3260",
         "address":{"streetAddress":"100 Sample St","postalCode":"98102"}}
      </script>
    </head>
    <body>
      <span class="housing">/ 2br - 1250ft2 -</span>
      <p class="attrgroup">
        <span>2BR / 1.5Ba</span>
        <span>1250ft2</span>
        <span class="housing_movein_now">available Mar 1</span>
      </p>
      <p class="attrgroup"><span>townhouse</span><span>w/d in unit</span></p>
      <section id="postingbody">
        <div class="print-information">QR Code Link to This Post</div>
        Bright unit with rooftop deck, fenced patio, and Quantum Fiber.
      </section>
      <time class="date timeago" datetime="2026-12-30T10:00:00-0800"></time>
      <script>
        var imgList = [
          {"url":"https://images.craigslist.org/abc_600x450.jpg"},
          {"url":"https://images.craigslist.org/def_600x450.jpg"}
        ];
      </script>
    </body>
  </html>
  """
  detail = craigslist_scraper.parse_detail_html(detail_html)
  assert detail["beds"] == 2.0
  assert detail["baths"] == 1.5
  assert detail["sqft"] == 1250
  assert detail["property_type"] == "townhome"
  assert detail["address"] == "100 Sample St"
  assert detail["zip"] == "98102"
  assert detail["lat"] == 47.642
  assert detail["available_on"] == "available Mar 1"
  assert len(detail["images"]) == 2
  assert "QR Code" not in detail["description"]
  assert "Quantum Fiber" in detail["description"]


def test_scorer_ranking_stretch_and_exclusions() -> None:
  cfg = contract_mod.load_contract()
  listings = [
      {
          "title": "2br 1.5ba Eastlake Townhome with Rooftop Deck",
          "price": 3200,
          "beds": 2,
          "baths": 1.5,
          "property_type": "townhome",
          "location": "Eastlake",
          "lat": 47.641,
          "lon": -122.327,
          "description": "End unit, fenced patio, Quantum Fiber.",
      },
      {
          "title": "3br Eastlake Corner Home with Rooftop Deck",
          "price": 3495,
          "beds": 3,
          "baths": 2.5,
          "property_type": "house",
          "location": "Eastlake",
          "lat": 47.642,
          "lon": -122.326,
          "description": "Brand new rooftop deck and heat pump.",
      },
      {
          "title": "2br Townhouse in Northgate",
          "price": 3000,
          "beds": 2,
          "baths": 1.5,
          "property_type": "townhome",
          "location": "Northgate",
          "description": "Nice modern unit.",
      },
      {
          "title": "1br Condo with Elevator",
          "price": 2900,
          "beds": 1,
          "baths": 1,
          "property_type": "condo",
          "location": "Queen Anne",
          "description": "Mid-rise building with lobby.",
      },
  ]
  all_scored = scorer.rank_listings(listings, cfg, include_excluded=True)
  qualified = [i for i in all_scored if not i["excluded"]]
  excluded = [i for i in all_scored if i["excluded"]]
  assert len(qualified) == 2
  assert len(excluded) == 2
  assert 0 <= qualified[0]["score"] <= 100
  assert qualified[0]["triage_tier"] in ("A", "B", "C")
  assert set(qualified[0]["subscores"].keys()) == {
      "quiet",
      "commute",
      "budget",
      "outdoor",
      "space",
      "practical",
  }
  assert qualified[0]["distance_miles"] is not None
  assert "bike_to_dest" in qualified[0]["links"]
  stretch_item = next(i for i in qualified if i["price"] == 3495)
  assert any("stretch" in n.lower() for n in stretch_item["subscores"]["budget"]["notes"])


def test_scorer_noise_corridors_and_thick_walls() -> None:
  cfg = contract_mod.load_contract()
  near_i5 = scorer.score_listing(
      {
          "title": "2br Townhome in Eastlake",
          "price": 3100,
          "beds": 2,
          "baths": 1.5,
          "property_type": "townhome",
          "location": "Eastlake",
          "lat": 47.642,
          "lon": -122.323,
          "description": "Close to Eastlake Ave.",
      },
      cfg,
  )
  quiet_fremont = scorer.score_listing(
      {
          "title": "2br Townhome in Fremont",
          "price": 3100,
          "beds": 2,
          "baths": 1.5,
          "property_type": "townhome",
          "location": "Fremont",
          "lat": 47.656,
          "lon": -122.356,
          "description": "Quiet tree-lined residential street, thick walls, triple-pane windows.",
      },
      cfg,
  )
  assert near_i5["nearest_highway"] == "I-5"
  assert near_i5["nearest_highway_m"] < 200
  assert quiet_fremont["subscores"]["quiet"]["score"] > near_i5["subscores"]["quiet"]["score"]
  assert quiet_fremont["noise_risk"] == "low"
  assert not near_i5["excluded"]


def test_email_scraper_parses_rentals_and_skips_for_sale() -> None:
  email_html = """
  <table>
    <tr>
      <td>
        <img src="https://photos.zillowstatic.com/fp/sample.jpg" />
        <a href="https://click.mail.zillow.com/f/a/abc?target=https%3A%2F%2Fwww.zillow.com%2Fhomedetails%2F123-Sample-St%2F999_zpid%2F%3Futm_source%3Demail">
          123 Sample St, Seattle, WA 98102
        </a>
        <span>$3,250/mo | 2 bd | 2 ba | 1,100 sqft | Townhome</span>
      </td>
    </tr>
    <tr>
      <td>
        <a href="https://www.redfin.com/WA/Seattle/456-Other-Ave-98103/home/12345">
          456 Other Ave, Seattle, WA 98103
        </a>
        <span>$875,000 | 3 bd | 2 ba | 1,400 sqft</span>
      </td>
    </tr>
  </table>
  """
  items = email_scraper.parse_alert_email_html(
      email_html,
      sender='"Zillow" <daily-updates@mail.zillow.com>',
      subject="New rentals in Seattle",
      min_rent=2200,
      max_rent=4200,
  )
  assert len(items) == 1
  assert items[0]["source"] == "zillow"
  assert items[0]["price"] == 3250
  assert items[0]["beds"] == 2.0
  assert items[0]["zip"] == "98102"
  assert items[0]["property_type"] == "townhome"
  assert items[0]["url"].startswith("https://www.zillow.com/homedetails/")
  assert len(items[0]["images"]) == 1


def test_email_scraper_handles_zillow_digest_hotpads_and_tracking() -> None:
  zillow_digest = """
  <div>
    <a href="https://click.mail.zillow.com/f/a/x?target=https%3A%2F%2Fwww.zillow.com%2Fattr%2Femail%2Fproperty-notifications%2Fview-all_target%2Fabc">
      See all matching results
    </a>
    <a href="https://click.mail.zillow.com/f/a/y?target=https%3A%2F%2Fwww.zillow.com%2Fattr%2Femail%2Fproperty-notifications%2Fzpid_target%2F123456789_zpid%2Fabc">
      $3,400/mo 2 bd | 2 ba | 1,075 sqft 100 Pine St, Seattle, WA
    </a>
  </div>
  """
  z_items = email_scraper.parse_alert_email_html(
      zillow_digest,
      sender='"Zillow" <instant-updates@mail.zillow.com>',
      min_rent=1800,
      max_rent=4200,
  )
  assert len(z_items) == 1
  assert z_items[0]["address"] == "100 Pine St"
  assert (
      z_items[0]["url"]
      == "https://www.zillow.com/homedetails/123456789_zpid/"
  )

  hotpads_html = """
  <div>
    <a href="https://hotpads.com/user/searches?nid=1">saved search</a>
    <span>$2000-$3800 1 Bed+</span>
    <a href="https://hotpads.com/200-oak-ave-seattle-wa-98103-abc/b/pad?nid=1">
      $3,200/mo 2 beds 200 Oak Ave, Seattle, WA 98103
    </a>
    <a href="https://hotpads.com/200-oak-ave-seattle-wa-98103-abc/b/pad?nid=2">
      View listing
    </a>
    <a href="https://hotpads.com/mobile-apps/ios?nid=1">iPhone</a>
  </div>
  """
  h_items = email_scraper.parse_alert_email_html(
      hotpads_html,
      sender='"HotPads" <searches@alerts.hotpads.com>',
      min_rent=1800,
      max_rent=4200,
  )
  assert len(h_items) == 1
  assert h_items[0]["price"] == 3200
  assert h_items[0]["url"] == (
      "https://hotpads.com/200-oak-ave-seattle-wa-98103-abc/b/pad"
  )

  redfin_html = """
  <table><tr><td>
    <img src="https://ssl.cdn-redfin.com/photo/rent/sample/genRu.0_2.jpg" />
    <table>
      <tr><td>$3,100/mo 3 Beds 2 Baths 1,200 Sq. Ft. Townhouse</td></tr>
      <tr><td>
        <a href="https://redmail3.redfin.com/a/click?_t=1&_e=abc">
          300 Cedar Way N, Seattle, WA 98103
        </a>
        <a href="https://redmail3.redfin.com/a/click?_t=1&_e=def">
          View Details
        </a>
      </td></tr>
    </table>
  </td></tr></table>
  """
  r_items = email_scraper.parse_alert_email_html(
      redfin_html,
      sender="Redfin <listings@rentals.redfin.com>",
      min_rent=1800,
      max_rent=4200,
  )
  assert len(r_items) == 1
  assert r_items[0]["source"] == "redfin"
  assert r_items[0]["price"] == 3100
  assert r_items[0]["address"] == "300 Cedar Way N"
  assert r_items[0]["property_type"] == "townhome"
  assert len(r_items[0]["images"]) == 1


def test_import_html_zillow_and_redfin_parsers() -> None:
  z_html = """
  <html><script id="__NEXT_DATA__">
  {"props":{"pageProps":{"searchPageState":{"cat1":{"searchResults":{"listResults":[{
    "detailUrl":"/homedetails/100-Sample-St/1_zpid/",
    "unformattedPrice":3200,"beds":2,"baths":2,"area":1200,
    "addressStreet":"100 Sample St","addressZipcode":"98103",
    "latLong":{"latitude":47.656,"longitude":-122.356},
    "hdpData":{"homeInfo":{"homeType":"TOWNHOUSE"}},
    "carouselPhotosComposable":{"baseUrl":"https://photos.zillowstatic.com/fp/{photoKey}-p_e.jpg",
      "photoData":[{"photoKey":"abc"},{"photoKey":"def"}]}
  }]}}}}}}
  </script></html>
  """
  z_items = import_html.parse_zillow_html(z_html, imported_at="2026-12-30T00:00:00Z")
  assert len(z_items) == 1
  assert z_items[0]["property_type"] == "townhome"
  assert len(z_items[0]["images"]) == 2

  r_html = """
  <html><script type="application/ld+json">
  [{"@type":"SingleFamilyResidence","url":"https://www.redfin.com/WA/Seattle/100-Sample-St/home/1",
    "address":{"streetAddress":"100 Sample St","postalCode":"98103"},
    "geo":{"latitude":47.656,"longitude":-122.356},
    "numberOfRooms":"2","floorSize":{"value":"1200"}},
   {"@type":"Product","offers":{"price":"3200"},
    "url":"https://www.redfin.com/WA/Seattle/100-Sample-St/home/1"}]
  </script></html>
  """
  r_items = import_html.parse_redfin_html(r_html, imported_at="2026-12-30T00:00:00Z")
  assert len(r_items) == 1
  assert r_items[0]["price"] == 3200
  assert r_items[0]["source"] == "redfin"


def test_report_generator_timeless_and_svg_outputs(tmp_path: Path) -> None:
  cfg = contract_mod.load_contract()
  ranked = [
      {
          "title": "Sample Eastlake Townhome",
          "url": "https://example.com/1",
          "price": 3100,
          "effective_monthly": 3350,
          "beds": 2,
          "baths": 1.5,
          "sqft": 1200,
          "property_type": "townhome",
          "neighborhood": "Eastlake (West of I-5)",
          "neighborhood_tier": 1,
          "score": 52,
          "breakdown": ["+25 rooftop_deck"],
      }
  ]
  history = [{"date": "2026-12-30", "raw_count": 5, "qualified_count": 1, "new_qualified_count": 1}]
  files = report_generator.generate_plots(ranked, history, cfg, tmp_path / "plots")
  assert len(files) == 3
  for fname in files:
    assert (tmp_path / "plots" / fname).read_text(encoding="utf-8").startswith("<svg")

  md = report_generator.build_report_markdown(cfg, ranked, ranked, history, "2026-12-30")
  headings = [line for line in md.splitlines() if line.startswith("#")]
  for heading in headings:
    assert "&" not in heading
    assert not re.search(r"\band\b", heading, re.IGNORECASE)
    assert not re.match(r"^#+\s*\d+[\.\)]", heading)
  assert "TODO" not in md
  assert "Next Steps" not in md
