"""Auto-generates SVG trend plots and a concise timeless rental report."""

from __future__ import annotations

import argparse
from collections import Counter
import html as html_lib
import json
import logging
from pathlib import Path
from statistics import median
from typing import Any

from contract import load_contract
from scorer import render_shortlist_markdown

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PLOTS_DIR = DATA_DIR / "plots"

# Slate-blue palette aligned with the static dashboard.
COLOR_CARD = "#ffffff"
COLOR_PRIMARY = "#1e3a5f"
COLOR_PRIMARY_LIGHT = "#4a78a8"
COLOR_AMBER = "#c99714"
COLOR_GRID = "#e1e7f0"
COLOR_INK = "#111827"
COLOR_MUTED = "#525e70"


def _svg_wrapper(width: int, height: int, title: str, body: str) -> str:
  """Wraps SVG inner markup in a responsive standalone SVG document."""
  safe_title = html_lib.escape(title)
  return (
      f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
      f'role="img" aria-label="{safe_title}" '
      f'style="background:{COLOR_CARD};font-family:Arial,Helvetica,sans-serif;">'
      f"<title>{safe_title}</title>{body}</svg>"
  )


def render_run_history_svg(history: list[dict[str, Any]]) -> str:
  """Renders a bar chart of scanned, qualified, and new listings across runs."""
  width, height = 680, 240
  pad_l, pad_r, pad_t, pad_b = 48, 24, 38, 40
  plot_w = width - pad_l - pad_r
  plot_h = height - pad_t - pad_b

  recent = history[-24:]
  if not recent:
    body = (
        f'<text x="{width // 2}" y="{height // 2}" text-anchor="middle" '
        f'fill="{COLOR_MUTED}" font-size="13">No runs recorded yet.</text>'
    )
    return _svg_wrapper(width, height, "Screening Volume", body)

  max_val = max(
      max(int(r.get("raw_count", 0)), int(r.get("qualified_count", 0)), 1)
      for r in recent
  )
  parts = [
      f'<text x="{pad_l}" y="22" font-size="14" font-weight="bold" '
      f'fill="{COLOR_INK}">Screening Volume</text>',
      f'<rect x="{width - 230}" y="11" width="10" height="10" fill="{COLOR_GRID}"/>'
      f'<text x="{width - 216}" y="20" font-size="11" fill="{COLOR_MUTED}">Scanned</text>'
      f'<rect x="{width - 160}" y="11" width="10" height="10" fill="{COLOR_PRIMARY}"/>'
      f'<text x="{width - 146}" y="20" font-size="11" fill="{COLOR_MUTED}">Qualified</text>'
      f'<rect x="{width - 84}" y="11" width="10" height="10" fill="{COLOR_AMBER}"/>'
      f'<text x="{width - 70}" y="20" font-size="11" fill="{COLOR_MUTED}">New</text>',
  ]

  for step in range(5):
    val = round(max_val * step / 4)
    y = pad_t + plot_h - (plot_h * step / 4)
    parts.append(
        f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
        f'stroke="{COLOR_GRID}" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
        f'font-size="10" fill="{COLOR_MUTED}">{val}</text>'
    )

  slot_w = plot_w / len(recent)
  bar_w = max(8.0, min(28.0, slot_w * 0.65))
  for idx, row in enumerate(recent):
    cx = pad_l + slot_w * idx + slot_w / 2
    for val, color, scale in (
        (int(row.get("raw_count", 0)), COLOR_GRID, 1.0),
        (int(row.get("qualified_count", 0)), COLOR_PRIMARY, 0.72),
        (int(row.get("new_qualified_count", 0)), COLOR_AMBER, 0.42),
    ):
      bh = (val / max_val) * plot_h
      bw = bar_w * scale
      parts.append(
          f'<rect x="{cx - bw / 2:.1f}" y="{pad_t + plot_h - bh:.1f}" '
          f'width="{bw:.1f}" height="{bh:.1f}" rx="2" fill="{color}"/>'
      )

    label = str(row.get("date", ""))[-5:]
    if len(recent) <= 10 or idx % 2 == 0 or idx == len(recent) - 1:
      parts.append(
          f'<text x="{cx:.1f}" y="{height - 14}" text-anchor="middle" '
          f'font-size="10" fill="{COLOR_MUTED}">{html_lib.escape(label)}</text>'
      )

  return _svg_wrapper(width, height, "Screening Volume", "".join(parts))


def render_price_vs_score_svg(
    ranked: list[dict[str, Any]], contract: dict[str, Any]
) -> str:
  """Renders a scatter plot of estimated all-in monthly cost versus score."""
  width, height = 680, 240
  pad_l, pad_r, pad_t, pad_b = 56, 28, 38, 40
  plot_w = width - pad_l - pad_r
  plot_h = height - pad_t - pad_b

  points = [i for i in ranked if i.get("effective_monthly") is not None]
  if not points:
    body = (
        f'<text x="{width // 2}" y="{height // 2}" text-anchor="middle" '
        f'fill="{COLOR_MUTED}" font-size="13">No qualified listings to plot.</text>'
    )
    return _svg_wrapper(width, height, "Cost Versus Score", body)

  budget = contract["budget"]
  t_min = int(budget["target_total_monthly_min"])
  t_max = int(budget["target_total_monthly_max"])
  s_max = int(budget.get("stretch_total_monthly_max", t_max))
  xs = [int(p["effective_monthly"]) for p in points] + [t_min, s_max]
  x_min = max(1800, min(xs) - 150)
  x_max = max(xs) + 150
  y_min, y_max = 0, 100

  def sx(val: float) -> float:
    return pad_l + ((val - x_min) / max(1, x_max - x_min)) * plot_w

  def sy(val: float) -> float:
    return pad_t + plot_h - ((val - y_min) / max(1, y_max - y_min)) * plot_h

  parts = [
      f'<text x="{pad_l}" y="22" font-size="14" font-weight="bold" '
      f'fill="{COLOR_INK}">All-In Cost Versus Score (0-100)</text>',
      f'<rect x="{sx(t_min):.1f}" y="{pad_t}" '
      f'width="{max(2.0, sx(t_max) - sx(t_min)):.1f}" height="{plot_h}" '
      f'fill="#e6eef7"/>',
      f'<rect x="{sx(t_max):.1f}" y="{pad_t}" '
      f'width="{max(2.0, sx(s_max) - sx(t_max)):.1f}" height="{plot_h}" '
      f'fill="#fbf2d4"/>',
      f'<text x="{(sx(t_min) + sx(t_max)) / 2:.1f}" y="{pad_t + 14}" '
      f'text-anchor="middle" font-size="10" fill="{COLOR_PRIMARY}">Target</text>',
      f'<text x="{(sx(t_max) + sx(s_max)) / 2:.1f}" y="{pad_t + 14}" '
      f'text-anchor="middle" font-size="10" fill="{COLOR_AMBER}">Stretch</text>',
  ]

  for yv in (0, 25, 50, 75, 100):
    y = sy(yv)
    parts.append(
        f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
        f'stroke="{COLOR_GRID}" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
        f'font-size="10" fill="{COLOR_MUTED}">{yv}</text>'
    )

  for step in range(5):
    xv = round((x_min + (x_max - x_min) * step / 4) / 100) * 100
    parts.append(
        f'<text x="{sx(xv):.1f}" y="{height - 14}" text-anchor="middle" '
        f'font-size="10" fill="{COLOR_MUTED}">{xv:,}</text>'
    )

  for item in points:
    cx = sx(item["effective_monthly"])
    cy = sy(item["score"])
    tier = item.get("neighborhood_tier")
    fill = (
        COLOR_PRIMARY
        if tier == 1
        else (COLOR_PRIMARY_LIGHT if tier == 2 else COLOR_AMBER)
    )
    parts.append(
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{fill}" '
        f'stroke="#ffffff" stroke-width="1.5"/>'
    )
    label = html_lib.escape(str(item.get("neighborhood", ""))[:12])
    parts.append(
        f'<text x="{cx + 8:.1f}" y="{cy + 3:.1f}" font-size="9" '
        f'fill="{COLOR_INK}">{label}</text>'
    )

  return _svg_wrapper(width, height, "Cost Versus Score", "".join(parts))


def render_neighborhood_svg(ranked: list[dict[str, Any]]) -> str:
  """Renders a horizontal bar chart of active qualified listings by area."""
  width, height = 680, 200
  pad_l, pad_r, pad_t, pad_b = 185, 36, 36, 20
  counts = Counter(item.get("neighborhood", "Unknown") for item in ranked)
  if not counts:
    body = (
        f'<text x="{width // 2}" y="{height // 2}" text-anchor="middle" '
        f'fill="{COLOR_MUTED}" font-size="13">No qualified listings by area.</text>'
    )
    return _svg_wrapper(width, height, "Inventory by Area", body)

  rows = counts.most_common(8)
  max_c = max(c for _, c in rows)
  plot_w = width - pad_l - pad_r
  row_h = (height - pad_t - pad_b) / max(1, len(rows))

  parts = [
      f'<text x="16" y="22" font-size="14" font-weight="bold" '
      f'fill="{COLOR_INK}">Active Listings by Area</text>'
  ]
  for idx, (name, count) in enumerate(rows):
    y = pad_t + idx * row_h + 4
    bh = max(12.0, min(22.0, row_h - 8))
    bw = (count / max_c) * plot_w
    parts.append(
        f'<text x="{pad_l - 10}" y="{y + bh * 0.72:.1f}" text-anchor="end" '
        f'font-size="11" fill="{COLOR_INK}">{html_lib.escape(name[:26])}</text>'
    )
    parts.append(
        f'<rect x="{pad_l}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
        f'rx="3" fill="{COLOR_PRIMARY}"/>'
    )
    parts.append(
        f'<text x="{pad_l + bw + 6:.1f}" y="{y + bh * 0.72:.1f}" '
        f'font-size="11" font-weight="bold" fill="{COLOR_INK}">{count}</text>'
    )

  return _svg_wrapper(width, height, "Inventory by Area", "".join(parts))


def generate_plots(
    ranked: list[dict[str, Any]],
    history: list[dict[str, Any]],
    contract: dict[str, Any],
    plots_dir: Path = PLOTS_DIR,
) -> list[str]:
  """Writes standalone SVG plots and returns their filenames."""
  plots_dir.mkdir(parents=True, exist_ok=True)
  outputs = {
      "run_history.svg": render_run_history_svg(history),
      "price_vs_score.svg": render_price_vs_score_svg(ranked, contract),
      "neighborhood_counts.svg": render_neighborhood_svg(ranked),
  }
  for filename, svg_text in outputs.items():
    (plots_dir / filename).write_text(svg_text, encoding="utf-8")
  return list(outputs.keys())


def build_report_markdown(
    contract: dict[str, Any],
    ranked: list[dict[str, Any]],
    all_scored: list[dict[str, Any]],
    history: list[dict[str, Any]],
    run_date: str,
    archive_count: int = 0,
    plot_prefix: str = "data/plots",
) -> str:
  """Builds a concise, timeless Markdown report from active rental runs."""
  budget = contract["budget"]
  prices = [int(i["price"]) for i in ranked if i.get("price") is not None]
  effs = [
      int(i["effective_monthly"])
      for i in ranked
      if i.get("effective_monthly") is not None
  ]
  med_rent = f"{int(median(prices)):,}" if prices else "n/a"
  med_eff = f"{int(median(effs)):,}" if effs else "n/a"
  top_score = f"{ranked[0]['score']}/100" if ranked else "n/a"
  by_source = Counter(i.get("source", "unknown") for i in ranked)
  source_str = (
      ", ".join(f"{src}: {cnt}" for src, cnt in by_source.most_common())
      if by_source
      else "none"
  )
  stretch_val = (
      f"{int(budget['stretch_total_monthly_max']):,}"
      if budget.get("stretch_total_monthly_max") is not None
      else "n/a"
  )

  lines = [
      "# Rental Market Report",
      "",
      f"> **Updated Date:** `{run_date}`",
      "> **Source:** `auto-generated`",
      "> **Tags:** #type/report_analysis #topic/home_living #seattle #rentals",
      "",
      "Auto-generated snapshot of active rental screenings and cumulative",
      "history from launch forward. Trend depth grows automatically with each",
      "scheduled run.",
      "",
      "## Snapshot Metrics",
      "",
      "| Metric | Value |",
      "| :--- | :---: |",
      f"| Active qualified listings | `{len(ranked)}` |",
      f"| Qualified by source | `{source_str}` |",
      f"| Scanned this run | `{len(all_scored)}` |",
      f"| Unique listings archived | `{archive_count}` |",
      f"| Recorded runs | `{len(history)}` |",
      f"| Top listing score | `{top_score}` |",
      f"| Median base rent (USD) | `{med_rent}` |",
      f"| Median all-in estimate (USD) | `{med_eff}` |",
      (
          f"| Target all-in band (USD) | "
          f"`{budget['target_total_monthly_min']:,} to "
          f"{budget['target_total_monthly_max']:,}` |"
      ),
      f"| Stretch ceiling (USD) | `{stretch_val}` |",
      "",
      "## Trend Plots",
      "",
      f"![Screening Volume]({plot_prefix}/run_history.svg)",
      "",
      f"![All-In Cost Versus Score]({plot_prefix}/price_vs_score.svg)",
      "",
      f"![Active Listings by Area]({plot_prefix}/neighborhood_counts.svg)",
      "",
      "## Active Shortlist",
      "",
  ]

  if ranked:
    lines.append(render_shortlist_markdown(ranked[:15]))
  else:
    lines.append("No active qualified listings in the latest dataset.\n")

  lines.extend([
      "## Neighborhood Benchmarks",
      "",
      "| Tier | Neighborhood | Bike Min | Bus Min | Routes | Light Rail |",
      "| :---: | :--- | :---: | :---: | :--- | :---: |",
  ])
  for hood in contract["neighborhoods"]:
    routes = ", ".join(hood.get("bus_routes", []))
    rail = "Yes" if hood.get("light_rail_access") else "No"
    lines.append(
        f"| `{hood['tier']}` | {hood['name']} | `{hood['ebike_min']}` | "
        f"`{hood['bus_min']}` | `{routes}` | {rail} |"
    )

  lines.extend([
      "",
      "## Scoring Summary",
      "",
      "* **Scale:** Normalized 0 to 100 across Quiet (25), Commute (20), Budget (20), Outdoor (15), Space (10), and Practical (10).",
      "* **Tiers:** A (72+ top pick), B (58 to 71 worth a tour), C (below 58 borderline).",
      f"* **Utilities:** `{budget['estimated_utilities_if_excluded']}` USD/mo added when utilities are excluded.",
      "* **Sources:** Craigslist direct scrape plus optional Gmail IMAP alerts for Zillow, Redfin, Rent.com, HotPads, and Trulia.",
      "",
  ])
  return "\n".join(lines)


def main() -> None:
  """CLI entrypoint to regenerate SVG plots and root REPORT.md."""
  parser = argparse.ArgumentParser(description="Generate rental market report")
  parser.add_argument("--contract", type=Path, help="Path to contract JSON.")
  parser.add_argument(
      "--data-dir", type=Path, default=DATA_DIR, help="Data directory."
  )
  args = parser.parse_args()

  logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
  contract = load_contract(args.contract) if args.contract else load_contract()
  shortlist_path = args.data_dir / "shortlist.json"
  ranked = (
      json.loads(shortlist_path.read_text(encoding="utf-8"))
      if shortlist_path.exists()
      else []
  )
  all_path = args.data_dir / "all_scored.json"
  all_scored = (
      json.loads(all_path.read_text(encoding="utf-8"))
      if all_path.exists()
      else ranked
  )
  seen_path = args.data_dir / "seen_listings.json"
  seen_count = (
      len(json.loads(seen_path.read_text(encoding="utf-8")))
      if seen_path.exists()
      else len(all_scored)
  )
  history_path = args.data_dir / "run_history.jsonl"
  history = []
  if history_path.exists():
    for line in history_path.read_text(encoding="utf-8").splitlines():
      if line.strip():
        history.append(json.loads(line))
  run_date = history[-1]["date"] if history else "unknown"

  generate_plots(ranked, history, contract, args.data_dir / "plots")
  report_md = build_report_markdown(
      contract,
      ranked,
      all_scored,
      history,
      run_date,
      archive_count=seen_count,
  )
  out_path = BASE_DIR / "REPORT.md"
  out_path.write_text(report_md, encoding="utf-8")
  logger.info("Wrote %s", out_path)


if __name__ == "__main__":
  main()
