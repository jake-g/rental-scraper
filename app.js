/* Static dashboard controller for rental-scraper. */
(function () {
  "use strict";

  const STORAGE_STARRED = "rental_scraper_starred_v1";
  const STORAGE_HIDDEN = "rental_scraper_hidden_v1";
  const STORAGE_THEME = "rental_scraper_theme_v1";

  let dashboardData = null;

  function loadSet(key) {
    try {
      const raw = localStorage.getItem(key);
      return new Set(raw ? JSON.parse(raw) : []);
    } catch (_err) {
      return new Set();
    }
  }

  function saveSet(key, setObj) {
    try {
      localStorage.setItem(key, JSON.stringify(Array.from(setObj)));
    } catch (_err) {
      // Ignore storage quota errors.
    }
  }

  const starred = loadSet(STORAGE_STARRED);
  const hidden = loadSet(STORAGE_HIDDEN);

  function esc(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtMoney(num) {
    if (num === null || num === undefined || Number.isNaN(Number(num))) {
      return "n/a";
    }
    return "$" + Number(num).toLocaleString("en-US");
  }

  function scoreClass(score) {
    if (score >= 72) return "pill-good";
    if (score >= 58) return "pill-fair";
    return "pill-bad";
  }

  function subClass(score, max) {
    if (!max) return "";
    const ratio = score / max;
    if (ratio >= 0.72) return "s-good";
    if (ratio >= 0.42) return "s-fair";
    return "s-bad";
  }

  function noiseBadge(item) {
    const risk = item.noise_risk;
    if (!risk) return "";
    const hwy = item.nearest_highway;
    const hwyM = item.nearest_highway_m;
    const hwyTxt = hwy && hwyM !== null && hwyM !== undefined && hwyM < 500
      ? ` · ${hwy} ${hwyM}m`
      : "";
    const quietNotes = ((item.subscores || {}).quiet || {}).notes || [];
    const tip = quietNotes.join(" | ") || "Estimated ambient noise risk";
    if (risk === "low") {
      return `<span class="pill pill-good" title="${esc(tip)}">Quiet</span>`;
    }
    if (risk === "moderate") {
      return `<span class="pill pill-fair" title="${esc(tip)}">Mod noise${esc(hwyTxt)}</span>`;
    }
    return `<span class="pill pill-bad" title="${esc(tip)}">High noise${esc(hwyTxt)}</span>`;
  }

  function initTheme() {
    const saved = localStorage.getItem(STORAGE_THEME);
    const btn = document.getElementById("themeToggle");
    if (saved === "dark") {
      document.documentElement.setAttribute("data-theme", "dark");
      btn.textContent = "Light mode";
    }
    btn.addEventListener("click", () => {
      const isDark =
        document.documentElement.getAttribute("data-theme") === "dark";
      if (isDark) {
        document.documentElement.removeAttribute("data-theme");
        localStorage.setItem(STORAGE_THEME, "light");
        btn.textContent = "Dark mode";
      } else {
        document.documentElement.setAttribute("data-theme", "dark");
        localStorage.setItem(STORAGE_THEME, "dark");
        btn.textContent = "Light mode";
      }
    });
  }

  function initTabs() {
    const buttons = document.querySelectorAll("nav.tabs button");
    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        buttons.forEach((b) => b.classList.remove("active"));
        document
          .querySelectorAll(".panel")
          .forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        const target = document.getElementById("tab-" + btn.dataset.tab);
        if (target) target.classList.add("active");
      });
    });
  }

  function renderKpis(data) {
    const listings = data.listings || [];
    const newCount = listings.filter((i) => i.is_new).length;
    const topScore = listings.length ? listings[0].score : "n/a";
    const allIns = listings
      .map((i) => i.effective_monthly)
      .filter((v) => v !== null && v !== undefined)
      .sort((a, b) => a - b);
    const medAllIn = allIns.length
      ? fmtMoney(allIns[Math.floor(allIns.length / 2)])
      : "n/a";

    const moveDate = new Date("2027-03-01T00:00:00Z");
    const daysLeft = Math.max(
      0,
      Math.ceil((moveDate - Date.now()) / (1000 * 60 * 60 * 24))
    );
    const budget = data.budget || {};
    const stretch = budget.stretch_total_monthly_max
      ? fmtMoney(budget.stretch_total_monthly_max)
      : "n/a";

    const items = [
      {
        label: "Qualified",
        val: listings.length,
        sub: `${(data.excluded || []).length} excluded`,
      },
      {
        label: "New Today",
        val: newCount,
        sub: `Run ${data.run_date || "n/a"}`,
      },
      {
        label: "Top Score",
        val: topScore,
        sub: listings[0] ? listings[0].neighborhood : "No listings",
      },
      {
        label: "Median All-In",
        val: medAllIn,
        sub: `Target ${fmtMoney(budget.target_total_monthly_min)}-${fmtMoney(budget.target_total_monthly_max)}`,
      },
      {
        label: "Max Stretch",
        val: stretch,
        sub: "+15-20% vs baseline",
      },
      {
        label: "Days to Mar 1",
        val: daysLeft,
        sub: `${(data.history || []).length} runs · ${(data.archive || []).length} archived`,
      },
    ];

    const grid = document.getElementById("kpiGrid");
    grid.innerHTML = items
      .map(
        (k) => `
      <div class="kpi">
        <div class="kpi-label">${esc(k.label)}</div>
        <div class="kpi-val">${esc(k.val)}</div>
        <div class="kpi-sub">${esc(k.sub)}</div>
      </div>`
      )
      .join("");
  }

  function populateNeighborhoodFilter(data) {
    const sel = document.getElementById("filterHood");
    const seen = new Set();
    (data.neighborhoods || []).forEach((h) => {
      if (seen.has(h.name)) return;
      seen.add(h.name);
      const opt = document.createElement("option");
      opt.value = h.name;
      opt.textContent = `T${h.tier} - ${h.name}`;
      sel.appendChild(opt);
    });
  }

  function renderCard(item, idx) {
    const images = item.images || [];
    const isStarred = starred.has(item.url);
    const isHidden = hidden.has(item.url);
    const beds =
      item.beds !== null && item.beds !== undefined ? `${item.beds} bd` : "? bd";
    const baths =
      item.baths !== null && item.baths !== undefined
        ? `${item.baths} ba`
        : "? ba";
    const sqft = item.sqft ? `${Number(item.sqft).toLocaleString()} sqft` : "";
    const commute =
      item.ebike_min !== null && item.ebike_min !== undefined
        ? `${item.ebike_min}m bike / ${item.bus_min}m bus`
        : "";
    const dist =
      item.distance_miles !== null && item.distance_miles !== undefined
        ? `${item.distance_miles} mi to SLU`
        : "";

    const mediaHtml = images.length
      ? `
        <img src="${esc(images[0])}" alt="${esc(item.title)}" loading="lazy" data-idx="0" />
        ${
          images.length > 1
            ? `<button type="button" class="media-nav prev" data-dir="-1">&#8249;</button>
               <button type="button" class="media-nav next" data-dir="1">&#8250;</button>
               <span class="media-count">1 / ${images.length}</span>`
            : ""
        }`
      : `<div class="media-placeholder">No preview photos on listing</div>`;

    const subOrder = ["quiet", "commute", "budget", "outdoor", "space", "practical"];
    const subs = item.subscores || {};
    const subgridHtml = subOrder
      .filter((k) => subs[k])
      .map((k) => {
        const d = subs[k];
        const tip = `${d.label} (${d.score}/${d.max}): ${(d.notes || []).join(" · ")}`;
        return `<span class="subpill ${subClass(d.score, d.max)}" title="${esc(tip)}"><span>${esc(d.label)}</span><strong>${esc(d.score)}/${esc(d.max)}</strong></span>`;
      })
      .join("");

    const overallTip = (item.breakdown || []).slice(0, 8).join(" | ");
    const tierTxt = item.triage_tier ? ` · ${item.triage_tier}` : "";

    const links = item.links || {};
    const actionLinks = [
      `<a class="action-link" href="${esc(item.url)}" target="_blank" rel="noopener">Open listing</a>`,
      links.maps
        ? `<a class="action-link" href="${esc(links.maps)}" target="_blank" rel="noopener">Map</a>`
        : "",
      links.bike_to_dest
        ? `<a class="action-link" href="${esc(links.bike_to_dest)}" target="_blank" rel="noopener">Bike</a>`
        : "",
      links.transit_to_dest
        ? `<a class="action-link" href="${esc(links.transit_to_dest)}" target="_blank" rel="noopener">Bus</a>`
        : "",
      links.street_view
        ? `<a class="action-link" href="${esc(links.street_view)}" target="_blank" rel="noopener">Street View</a>`
        : "",
    ]
      .filter(Boolean)
      .join("");

    const cardClasses = [
      "card",
      item.is_new ? "is-new" : "",
      isStarred ? "is-starred" : "",
    ]
      .filter(Boolean)
      .join(" ");

    const addressLine = item.address
      ? `${item.address}${item.zip ? ", " + item.zip : ""}`
      : item.location || "";

    return `
      <article class="${cardClasses}" data-card-index="${idx}" data-url="${esc(item.url)}">
        <div class="media">
          ${mediaHtml}
          <div class="badges-top">
            <span class="pill ${scoreClass(item.score)}" title="${esc(overallTip)}">${esc(item.score)}/100${esc(tierTxt)}</span>
            ${noiseBadge(item)}
            <span class="pill pill-soft">${esc(String(item.source || "cl").replace("_", "."))}</span>
            ${item.is_new ? `<span class="pill pill-pine">NEW</span>` : ""}
            ${item.utilities_included ? `<span class="pill pill-good">UTILS INC</span>` : ""}
          </div>
        </div>
        <div class="card-body">
          <div class="price-row">
            <span class="price-main">${esc(fmtMoney(item.price))}<span style="font-size:12px;font-weight:normal;color:var(--muted)">/mo</span></span>
            <span class="price-allin">est. ${esc(fmtMoney(item.effective_monthly))} all-in</span>
          </div>
          <h3 class="card-title"><a href="${esc(item.url)}" target="_blank" rel="noopener">${esc(item.title)}</a></h3>
          <div class="card-meta">
            <span><strong>${esc(item.neighborhood)}</strong></span>
            <span>${esc([beds, baths, sqft, item.property_type].filter(Boolean).join(" · "))}</span>
            ${commute ? `<span>${esc(commute)}</span>` : ""}
            ${dist ? `<span>${esc(dist)}</span>` : ""}
            ${addressLine ? `<span>${esc(addressLine)}</span>` : ""}
            ${item.available_on ? `<span>Avail: ${esc(item.available_on)}</span>` : ""}
          </div>
          <div class="subgrid">${subgridHtml}</div>
          ${item.snippet ? `<div class="snippet">${esc(item.snippet)}</div>` : ""}
          <div class="card-actions">
            ${actionLinks}
            <div class="right">
              <button type="button" class="btn star-btn">${isStarred ? "Unstar" : "Star"}</button>
              <button type="button" class="btn hide-btn">${isHidden ? "Unhide" : "Hide"}</button>
            </div>
          </div>
        </div>
      </article>`;
  }

  function renderListings() {
    if (!dashboardData) return;
    const q = document.getElementById("filterSearch").value.trim().toLowerCase();
    const hood = document.getElementById("filterHood").value;
    const sourceFilter = document.getElementById("filterSource").value;
    const minBeds = Number(document.getElementById("filterBeds").value || 0);
    const maxAllInRaw = document.getElementById("filterMaxAllIn").value.trim();
    const maxAllIn = maxAllInRaw ? Number(maxAllInRaw) : Infinity;
    const sortBy = document.getElementById("sortBy").value;
    const onlyQuiet = document.getElementById("onlyQuiet").checked;
    const onlyNew = document.getElementById("onlyNew").checked;
    const onlyStarred = document.getElementById("onlyStarred").checked;
    const showHidden = document.getElementById("showHidden").checked;

    let items = (dashboardData.listings || []).filter((item) => {
      if (!showHidden && hidden.has(item.url)) return false;
      if (onlyQuiet && item.noise_risk === "high") return false;
      if (onlyNew && !item.is_new) return false;
      if (onlyStarred && !starred.has(item.url)) return false;
      if (hood && item.neighborhood !== hood) return false;
      if (sourceFilter && item.source !== sourceFilter) return false;
      if (minBeds > 0 && Number(item.beds || 0) < minBeds) return false;
      if (
        item.effective_monthly !== null &&
        item.effective_monthly !== undefined &&
        Number(item.effective_monthly) > maxAllIn
      ) {
        return false;
      }
      if (q) {
        const blob = [
          item.title,
          item.snippet,
          item.neighborhood,
          item.address,
          item.location,
          (item.breakdown || []).join(" "),
        ]
          .join(" ")
          .toLowerCase();
        if (!blob.includes(q)) return false;
      }
      return true;
    });

    items = items.slice().sort((a, b) => {
      if (sortBy === "quiet") {
        return (((b.subscores || {}).quiet || {}).score ?? -1) - (((a.subscores || {}).quiet || {}).score ?? -1);
      }
      if (sortBy === "commute") {
        return (((b.subscores || {}).commute || {}).score ?? -1) - (((a.subscores || {}).commute || {}).score ?? -1);
      }
      if (sortBy === "allin") {
        return (a.effective_monthly ?? 9e9) - (b.effective_monthly ?? 9e9);
      }
      if (sortBy === "price") {
        return (a.price ?? 9e9) - (b.price ?? 9e9);
      }
      if (sortBy === "beds") {
        return (b.beds ?? -1) - (a.beds ?? -1);
      }
      if (sortBy === "newest") {
        return String(b.first_seen || "").localeCompare(
          String(a.first_seen || "")
        );
      }
      return (b.score ?? -999) - (a.score ?? -999);
    });

    const container = document.getElementById("listingsContainer");
    if (!items.length) {
      container.innerHTML = `<div class="empty">No listings match the current filters.</div>`;
      return;
    }

    container.innerHTML = items.map(renderCard).join("");

    // Bind gallery carousel + star/hide controls.
    container.querySelectorAll("article.card").forEach((cardEl) => {
      const idx = Number(cardEl.dataset.cardIndex);
      const item = items[idx];
      const images = item.images || [];
      if (images.length > 1) {
        const imgEl = cardEl.querySelector(".media img");
        const countEl = cardEl.querySelector(".media-count");
        cardEl.querySelectorAll(".media-nav").forEach((btn) => {
          btn.addEventListener("click", () => {
            const dir = Number(btn.dataset.dir);
            const cur = Number(imgEl.dataset.idx || 0);
            const next = (cur + dir + images.length) % images.length;
            imgEl.dataset.idx = String(next);
            imgEl.src = images[next];
            countEl.textContent = `${next + 1} / ${images.length}`;
          });
        });
      }
      cardEl.querySelector(".star-btn").addEventListener("click", () => {
        if (starred.has(item.url)) starred.delete(item.url);
        else starred.add(item.url);
        saveSet(STORAGE_STARRED, starred);
        renderListings();
      });
      cardEl.querySelector(".hide-btn").addEventListener("click", () => {
        if (hidden.has(item.url)) hidden.delete(item.url);
        else hidden.add(item.url);
        saveSet(STORAGE_HIDDEN, hidden);
        renderListings();
      });
    });
  }

  function renderSimpleMarkdown(md) {
    // Minimal safe markdown renderer for report_markdown tables, headings, lists.
    const lines = String(md || "").split(/\r?\n/);
    let html = "";
    let inList = false;
    let inTable = false;

    function inline(text) {
      let out = esc(text);
      out = out.replace(
        /!\[([^\]]*)\]\(([^)]+)\)/g,
        '<img src="data/$2" alt="$1" style="max-width:100%;height:auto;" />'
      );
      out = out.replace(
        /\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener">$1</a>'
      );
      out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
      return out;
    }

    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (/^\|.*\|$/.test(line.trim())) {
        if (!inTable) {
          if (inList) {
            html += "</ul>";
            inList = false;
          }
          const cells = line
            .trim()
            .slice(1, -1)
            .split("|")
            .map((c) => `<th>${inline(c.trim())}</th>`)
            .join("");
          html += `<table><thead><tr>${cells}</tr></thead><tbody>`;
          inTable = true;
          if (i + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[i + 1].trim())) {
            i += 1;
          }
        } else {
          const cells = line
            .trim()
            .slice(1, -1)
            .split("|")
            .map((c) => `<td>${inline(c.trim())}</td>`)
            .join("");
          html += `<tr>${cells}</tr>`;
        }
        continue;
      }
      if (inTable) {
        html += "</tbody></table>";
        inTable = false;
      }
      if (/^\s*\*\s+/.test(line)) {
        if (!inList) {
          html += "<ul>";
          inList = true;
        }
        html += `<li>${inline(line.replace(/^\s*\*\s+/, ""))}</li>`;
        continue;
      }
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      if (line.startsWith("### ")) {
        html += `<h3>${inline(line.slice(4))}</h3>`;
      } else if (line.startsWith("## ")) {
        html += `<h2>${inline(line.slice(3))}</h2>`;
      } else if (line.startsWith("# ")) {
        html += `<h1>${inline(line.slice(2))}</h1>`;
      } else if (line.startsWith("> ")) {
        html += `<div style="color:var(--muted);font-size:12px;">${inline(line.slice(2))}</div>`;
      } else if (line.trim() === "") {
        html += "";
      } else if (!line.trim().startsWith("![")) {
        html += `<p>${inline(line)}</p>`;
      }
    }
    if (inList) html += "</ul>";
    if (inTable) html += "</tbody></table>";
    return html;
  }

  function renderReport(data) {
    const plotFiles = data.plots || [
      "run_history.svg",
      "price_vs_score.svg",
      "neighborhood_counts.svg",
    ];
    document.getElementById("plotsGrid").innerHTML = plotFiles
      .map(
        (file) =>
          `<div class="plot-card"><img src="data/plots/${esc(file)}?v=${encodeURIComponent(data.updated_at || "")}" alt="${esc(file)}" /></div>`
      )
      .join("");
    document.getElementById("reportContainer").innerHTML = renderSimpleMarkdown(
      data.report_markdown || ""
    );
  }

  function renderHistory(data) {
    const history = (data.history || []).slice().reverse();
    const archive = data.archive || [];

    const runRows = history.length
      ? history
          .map((r) => {
            const st = r.status || "ok";
            const pill = st === "ok" ? "pill-good" : "pill-fair";
            const srcs = r.sources
              ? Object.entries(r.sources)
                  .map(([k, v]) => `${k}:${v}`)
                  .join(", ")
              : "craigslist";
            const ts = r.timestamp
              ? new Date(r.timestamp).toLocaleString()
              : r.date || "";
            return `<tr>
              <td>${esc(ts)}</td>
              <td><span class="pill ${pill}">${esc(st)}</span></td>
              <td>${esc(r.raw_count ?? 0)}</td>
              <td>${esc(r.qualified_count ?? 0)}</td>
              <td>${esc(r.new_qualified_count ?? 0)}</td>
              <td>${esc(r.top_score ?? "n/a")}</td>
              <td><code>${esc(srcs)}</code></td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="7">No runs logged yet.</td></tr>`;

    const archRows = archive.length
      ? archive
          .map((a) => {
            const pill = a.active
              ? `<span class="pill pill-good">Active</span>`
              : `<span class="pill pill-soft">Gone</span>`;
            const delta =
              a.price_delta && a.price_delta !== 0
                ? ` (${a.price_delta > 0 ? "+" : ""}${fmtMoney(a.price_delta)})`
                : "";
            const specs = [
              a.beds !== null && a.beds !== undefined ? `${a.beds}bd` : "?",
              a.baths !== null && a.baths !== undefined ? `${a.baths}ba` : "?",
            ].join("/");
            return `<tr>
              <td>${pill}</td>
              <td><code>${esc(a.source)}</code></td>
              <td>${esc(a.score ?? "n/a")}</td>
              <td>${esc(fmtMoney(a.price))}${esc(delta)}</td>
              <td>${esc(specs)}</td>
              <td>${esc(a.neighborhood)}</td>
              <td><a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a></td>
              <td>${esc(a.first_seen || "")} &rarr; ${esc(a.last_seen || "")}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="8">No qualified listings archived yet.</td></tr>`;

    const emailNote = data.email_enabled
      ? `<span class="pill pill-good">Email alerts active</span>`
      : `<span class="pill pill-soft">Craigslist only (set GMAIL_* secrets to add Zillow/Redfin)</span>`;

    document.getElementById("historyContainer").innerHTML = `
      <div style="margin-bottom:10px;">${emailNote}</div>
      <h3>Recent Screenings</h3>
      <table class="clean">
        <thead><tr><th>Timestamp</th><th>Status</th><th>Scanned</th><th>Qualified</th><th>New</th><th>Top Score</th><th>Sources</th></tr></thead>
        <tbody>${runRows}</tbody>
      </table>
      <h3>Cumulative Qualified Archive</h3>
      <table class="clean">
        <thead><tr><th>State</th><th>Source</th><th>Score</th><th>Last Rent</th><th>Beds/Baths</th><th>Area</th><th>Title</th><th>Seen Window</th></tr></thead>
        <tbody>${archRows}</tbody>
      </table>`;
  }

  function renderUrls(data) {
    const bundle = data.search_urls || { combined: [], neighborhoods: [] };
    const combinedRows = bundle.combined
      .map(
        (r) =>
          `<tr><td><strong>${esc(r.source)}</strong></td><td>${esc(r.mode)}</td><td><a href="${esc(r.url)}" target="_blank" rel="noopener">Open search</a></td></tr>`
      )
      .join("");
    const hoodRows = bundle.neighborhoods
      .map(
        (h) =>
          `<tr><td>T${esc(h.tier)}</td><td><strong>${esc(h.name)}</strong></td>
          <td><a href="${esc(h.craigslist)}" target="_blank" rel="noopener">CL</a></td>
          <td><a href="${esc(h.zillow)}" target="_blank" rel="noopener">Zillow</a></td>
          <td><a href="${esc(h.redfin)}" target="_blank" rel="noopener">Redfin</a></td>
          <td><a href="${esc(h.hotpads)}" target="_blank" rel="noopener">HotPads</a></td></tr>`
      )
      .join("");
    document.getElementById("urlsContainer").innerHTML = `
      <h3>Combined Target Area</h3>
      <table class="clean"><thead><tr><th>Source</th><th>Mode</th><th>Link</th></tr></thead><tbody>${combinedRows}</tbody></table>
      <h3>Neighborhood Links</h3>
      <table class="clean"><thead><tr><th>Tier</th><th>Neighborhood</th><th>CL</th><th>Zillow</th><th>Redfin</th><th>HotPads</th></tr></thead><tbody>${hoodRows}</tbody></table>`;
  }

  function renderExcluded(data) {
    const items = data.excluded || [];
    if (!items.length) {
      document.getElementById("excludedContainer").innerHTML =
        `<div class="empty">No excluded listings recorded.</div>`;
      return;
    }
    const rows = items
      .map(
        (i) =>
          `<tr><td>${esc(i.score)}</td><td>${esc(fmtMoney(i.price))}</td><td>${esc(i.neighborhood)}</td><td><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a></td><td><code>${esc((i.exclude_reasons || []).join(", "))}</code></td></tr>`
      )
      .join("");
    document.getElementById("excludedContainer").innerHTML = `
      <table class="clean"><thead><tr><th>Score</th><th>Rent</th><th>Area</th><th>Title</th><th>Reasons</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  async function boot() {
    initTheme();
    initTabs();
    [
      "filterSearch",
      "filterHood",
      "filterSource",
      "filterBeds",
      "filterMaxAllIn",
      "sortBy",
      "onlyQuiet",
      "onlyNew",
      "onlyStarred",
      "showHidden",
    ].forEach((id) => {
      document.getElementById(id).addEventListener("input", renderListings);
      document.getElementById(id).addEventListener("change", renderListings);
    });

    try {
      const resp = await fetch("data/dashboard.json", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      dashboardData = await resp.json();
    } catch (err) {
      const banner = document.getElementById("statusBanner");
      banner.textContent = `Could not load data/dashboard.json (${err.message}). If opening locally, serve via: python3 -m http.server 8000 --bind 127.0.0.1`;
      banner.classList.add("show");
      return;
    }

    document.getElementById("subtitle").textContent =
      `${dashboardData.profile_name || "rental-scraper"} — target: ${(dashboardData.destination || {}).name || "Seattle"}`;
    const updated = dashboardData.updated_at
      ? new Date(dashboardData.updated_at).toLocaleString()
      : "unknown";
    document.getElementById("updatedLabel").textContent = `Updated ${updated}`;

    if (dashboardData.last_status && dashboardData.last_status !== "ok") {
      const banner = document.getElementById("statusBanner");
      banner.textContent = `Last scrape attempt (${dashboardData.last_attempted_at}) returned status: ${dashboardData.last_status}. Showing prior preserved listings.`;
      banner.classList.add("show");
    }

    renderKpis(dashboardData);
    populateNeighborhoodFilter(dashboardData);
    renderListings();
    renderReport(dashboardData);
    renderHistory(dashboardData);
    renderUrls(dashboardData);
    renderExcluded(dashboardData);
  }

  boot();
})();
