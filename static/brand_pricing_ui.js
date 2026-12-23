(() => {
  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const inr = (v) => {
    const n = Number(v);
    return Number.isFinite(n) ? `₹${Math.round(n).toLocaleString("en-IN")}` : "--";
  };

  const todayISO = () => {
    const now = new Date();
    const istOffsetMs = 5.5 * 60 * 60 * 1000;
    const ist = new Date(now.getTime() + now.getTimezoneOffset() * 60000 + istOffsetMs);
    return ist.toISOString().slice(0, 10);
  };

  const shiftDaysISO = (isoDate, deltaDays) => {
    const d = new Date(`${isoDate}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + deltaDays);
    return d.toISOString().slice(0, 10);
  };

  let repriceRows = [];
  let repriceFilter = "action";
  let brandRows = [];

  function injectStyles() {
    if (document.getElementById("bp-ui-styles")) return;
    const style = document.createElement("style");
    style.id = "bp-ui-styles";
    style.textContent = `
      .bp-card {
        background: #0f172a;
        border: 1px solid #1e293b;
        border-radius: 14px;
        padding: 14px;
        margin-bottom: 14px;
        color: #f8fafc;
      }
      .bp-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        margin-bottom: 10px;
      }
      .bp-title { font-size: 1rem; font-weight: 700; color: #f8fafc; margin: 0; }
      .bp-sub { font-size: 0.78rem; color: #94a3b8; margin: 2px 0 0; }
      .bp-btn-row { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
      .bp-btn {
        background: #1e293b;
        color: #e2e8f0;
        border: 1px solid #334155;
        border-radius: 8px;
        padding: 6px 10px;
        font-size: 0.78rem;
        font-weight: 600;
        cursor: pointer;
      }
      .bp-btn:disabled { opacity: 0.55; cursor: not-allowed; }
      .bp-btn-primary { background: #0284c7; border-color: #38bdf8; color: #fff; }
      .bp-btn-green { background: #15803d; border-color: #22c55e; color: #fff; }
      .bp-btn-amber { background: #b45309; border-color: #f59e0b; color: #fff; }
      .bp-btn-active { background: #38bdf8; border-color: #38bdf8; color: #0f172a; }
      .bp-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
      .bp-pill {
        font-size: 0.73rem;
        font-weight: 600;
        padding: 3px 8px;
        border-radius: 999px;
        background: #1e293b;
        color: #cbd5e1;
        border: 1px solid #334155;
      }
      .bp-pill-green { background: rgba(34,197,94,0.16); color: #4ade80; border-color: rgba(34,197,94,0.4); }
      .bp-pill-amber { background: rgba(245,158,11,0.16); color: #fbbf24; border-color: rgba(245,158,11,0.4); }
      .bp-pill-cyan { background: rgba(56,189,248,0.16); color: #38bdf8; border-color: rgba(56,189,248,0.4); }
      .bp-pill-red { background: rgba(239,68,68,0.16); color: #f87171; border-color: rgba(239,68,68,0.4); }
      .bp-list { display: grid; gap: 8px; max-height: 440px; overflow-y: auto; }
      .bp-item {
        background: #111c33;
        border: 1px solid #1e293b;
        border-radius: 10px;
        padding: 10px 12px;
      }
      .bp-item-top {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        align-items: center;
        gap: 6px;
      }
      .bp-item-name { font-weight: 700; font-size: 0.88rem; color: #f8fafc; }
      .bp-item-meta {
        font-size: 0.75rem;
        color: #94a3b8;
        margin-top: 4px;
        display: flex;
        flex-wrap: wrap;
        gap: 10px;
      }
      .bp-item-reason { font-size: 0.76rem; color: #cbd5e1; margin-top: 5px; line-height: 1.35; }
      .bp-item-actions { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
      .bp-form-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
        gap: 8px;
        margin-bottom: 10px;
      }
      .bp-input {
        background: #111c33;
        border: 1px solid #334155;
        border-radius: 8px;
        padding: 7px 9px;
        color: #f8fafc;
        font-size: 0.82rem;
        width: 100%;
        box-sizing: border-box;
      }
      .bp-status { font-size: 0.78rem; color: #38bdf8; margin-bottom: 8px; min-height: 16px; }
      .bp-table-wrap {
        overflow-x: auto;
        max-height: 380px;
        overflow-y: auto;
        border: 1px solid #1e293b;
        border-radius: 10px;
      }
      .bp-table { width: 100%; border-collapse: collapse; font-size: 0.78rem; }
      .bp-table th, .bp-table td {
        padding: 8px 10px;
        border-bottom: 1px solid #1e293b;
        text-align: left;
        white-space: nowrap;
      }
      .bp-table th { background: #111c33; color: #94a3b8; position: sticky; top: 0; }
      .bp-up { color: #4ade80; font-weight: 700; }
      .bp-down { color: #fbbf24; font-weight: 700; }
      .bp-flat { color: #94a3b8; }
    `;
    document.head.appendChild(style);
  }

  function badgeClassForAction(action) {
    if (action === "RAISE") return "bp-pill bp-pill-green";
    if (action === "DROP") return "bp-pill bp-pill-amber";
    if (action === "REVIEW") return "bp-pill bp-pill-cyan";
    if (action === "EXPIRED") return "bp-pill bp-pill-red";
    return "bp-pill";
  }

  function renderSmartRepriceSkeleton() {
    const host = document.getElementById("smartRepriceSection");
    if (!host || host.dataset.ready === "1") return;
    host.dataset.ready = "1";
    host.innerHTML = `
      <div class="bp-card">
        <div class="bp-header">
          <div>
            <h3 class="bp-title">Smart Counter Repricing Advisor</h3>
            <p class="bp-sub">DOT-tiered margin floors (6% Fresh · 4% FIFO · 2% Aging · 0% Clearance) — never auto-overwrites your counter price.</p>
          </div>
          <div class="bp-btn-row">
            <button type="button" class="bp-btn bp-btn-primary" id="bpBtnSyncInvBrands">Sync Brand Prices</button>
            <button type="button" class="bp-btn" id="bpBtnReloadAdvice">Refresh Advice</button>
          </div>
        </div>
        <div id="bpRepriceStatus" class="bp-status"></div>
        <div class="bp-btn-row" style="justify-content:space-between;margin-bottom:8px;">
          <div id="bpRepriceSummary" class="bp-pills" style="margin-bottom:0;"></div>
          <div class="bp-btn-row">
            <button type="button" class="bp-btn bp-btn-active" id="bpFilterAction">Action Needed</button>
            <button type="button" class="bp-btn" id="bpFilterAll">All Stocked SKUs</button>
          </div>
        </div>
        <div id="bpRepriceList" class="bp-list"></div>
      </div>
    `;

    document.getElementById("bpBtnReloadAdvice").addEventListener("click", () => loadRepriceAdvice());
    document.getElementById("bpBtnSyncInvBrands").addEventListener("click", () => runBrandSync("bpRepriceStatus", "bpBtnSyncInvBrands"));
    document.getElementById("bpFilterAction").addEventListener("click", () => {
      repriceFilter = "action";
      document.getElementById("bpFilterAction").classList.add("bp-btn-active");
      document.getElementById("bpFilterAll").classList.remove("bp-btn-active");
      renderRepriceCards();
    });
    document.getElementById("bpFilterAll").addEventListener("click", () => {
      repriceFilter = "all";
      document.getElementById("bpFilterAll").classList.add("bp-btn-active");
      document.getElementById("bpFilterAction").classList.remove("bp-btn-active");
      renderRepriceCards();
    });
  }

  async function loadRepriceAdvice() {
    renderSmartRepriceSkeleton();
    const statusEl = document.getElementById("bpRepriceStatus");
    if (!statusEl) return;
    try {
      const res = await fetch("/api/inventory/new");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const rows = Array.isArray(data) ? data : (data.rows || data.items || []);
      repriceRows = rows.filter((r) => Number(r.qty_in_stock || 0) > 0);
      renderRepriceCards();
    } catch (err) {
      statusEl.textContent = `Could not load repricing advice: ${err.message}`;
    }
  }

  function renderRepriceCards() {
    const summaryEl = document.getElementById("bpRepriceSummary");
    const listEl = document.getElementById("bpRepriceList");
    if (!summaryEl || !listEl) return;

    const counts = { RAISE: 0, DROP: 0, REVIEW: 0, HOLD: 0, LOCKED: 0, EXPIRED: 0 };
    repriceRows.forEach((r) => {
      const act = (r.reprice_advice && r.reprice_advice.action) || "HOLD";
      counts[act] = (counts[act] || 0) + 1;
    });

    summaryEl.innerHTML = `
      <span class="bp-pill bp-pill-green">▲ Raise: ${counts.RAISE}</span>
      <span class="bp-pill bp-pill-amber">▼ Drop: ${counts.DROP}</span>
      <span class="bp-pill bp-pill-cyan">Check Est: ${counts.REVIEW}</span>
      <span class="bp-pill">Hold: ${counts.HOLD}</span>
      <span class="bp-pill">🔒 Locked: ${counts.LOCKED}</span>
      ${counts.EXPIRED ? `<span class="bp-pill bp-pill-red">EXPIRED: ${counts.EXPIRED}</span>` : ""}
    `;

    const visible =
      repriceFilter === "action"
        ? repriceRows.filter((r) => {
            const act = (r.reprice_advice && r.reprice_advice.action) || "HOLD";
            return act === "RAISE" || act === "DROP" || act === "REVIEW" || act === "EXPIRED";
          })
        : repriceRows;

    if (!visible.length) {
      listEl.innerHTML = `<div class="bp-item"><div class="bp-item-reason">${
        repriceFilter === "action"
          ? "All stocked SKUs are aligned or locked. Switch to 'All Stocked SKUs' or tap 'Sync Brand Prices' to check live brand MRPs."
          : "No stocked new tyres found yet."
      }</div></div>`;
      return;
    }

    listEl.innerHTML = visible
      .map((r) => {
        const adv = r.reprice_advice || {};
        const act = adv.action || "HOLD";
        const locked = Boolean(r.price_locked || adv.price_locked);
        const canApply = (act === "RAISE" || act === "DROP" || act === "REVIEW") && Number(adv.recommended_price_inr) > 0;
        const applyBtnClass = act === "RAISE" ? "bp-btn bp-btn-green" : (act === "DROP" ? "bp-btn bp-btn-amber" : "bp-btn bp-btn-primary");
        const dotLabel = r.dot_year ? `DOT ${r.dot_week ? `W${r.dot_week}/` : ""}${r.dot_year} (${adv.shelf_age_years ?? "--"}y)` : "DOT --";
        const srcTag = adv.market_source ? (adv.market_source.toLowerCase().includes("web") ? "Web" : adv.market_source) : "No Snap";

        return `
          <div class="bp-item">
            <div class="bp-item-top">
              <div class="bp-item-name">${esc(r.size)} · ${esc(r.brand || "Unknown")} ${esc(r.model || "")}</div>
              <span class="${badgeClassForAction(act)}">${esc(adv.badge || act)}</span>
            </div>
            <div class="bp-item-meta">
              <span>Qty: <b>${esc(r.qty_in_stock)}</b></span>
              <span>${esc(dotLabel)}</span>
              <span>Cost: <b>${inr(r.dealer_cost_inr)}</b></span>
              <span>Counter: <b>${inr(r.selling_price_inr)}</b></span>
              <span>Brand MRP: <b>${inr(adv.market_mrp)}</b> (${esc(srcTag)})</span>
              <span>Floor (${esc(adv.floor_margin_pct ?? 0)}%): <b>${inr(adv.floor_price_inr)}</b></span>
            </div>
            <div class="bp-item-reason">${esc(adv.reason || "")}</div>
            <div class="bp-item-actions">
              ${
                canApply
                  ? `<button type="button" class="${applyBtnClass}" data-bp-apply="${esc(r.id)}" data-bp-price="${esc(adv.recommended_price_inr)}">Apply ${inr(adv.recommended_price_inr)}</button>`
                  : ""
              }
              <button type="button" class="bp-btn" data-bp-lock="${esc(r.id)}" data-bp-locked="${locked ? "1" : "0"}">
                ${locked ? "🔓 Unlock Price" : "🔒 Lock Price"}
              </button>
            </div>
          </div>
        `;
      })
      .join("");

    listEl.querySelectorAll("[data-bp-apply]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const itemId = Number(btn.getAttribute("data-bp-apply"));
        const newPrice = Number(btn.getAttribute("data-bp-price"));
        btn.disabled = true;
        const oldTxt = btn.textContent;
        btn.textContent = "Saving...";
        try {
          const res = await fetch("/api/inventory/new/reprice", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ item_id: itemId, selling_price_inr: newPrice }),
          });
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
          }
          document.getElementById("bpRepriceStatus").textContent = `Updated counter price to ${inr(newPrice)}.`;
          await loadRepriceAdvice();
          const mainRefresh = document.getElementById("btnRefresh");
          if (mainRefresh) mainRefresh.click();
        } catch (err) {
          document.getElementById("bpRepriceStatus").textContent = `Failed to apply price: ${err.message}`;
          btn.disabled = false;
          btn.textContent = oldTxt;
        }
      });
    });

    listEl.querySelectorAll("[data-bp-lock]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const itemId = Number(btn.getAttribute("data-bp-lock"));
        const currentlyLocked = btn.getAttribute("data-bp-locked") === "1";
        btn.disabled = true;
        try {
          const res = await fetch("/api/inventory/new/lock", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ item_id: itemId, locked: !currentlyLocked }),
          });
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${res.status}`);
          }
          document.getElementById("bpRepriceStatus").textContent = !currentlyLocked
            ? "Price locked — automated repricing paused for this batch."
            : "Price unlocked — Smart Repricing resumed.";
          await loadRepriceAdvice();
        } catch (err) {
          document.getElementById("bpRepriceStatus").textContent = `Lock update failed: ${err.message}`;
          btn.disabled = false;
        }
      });
    });
  }

  function renderBrandMarketSkeleton() {
    const host = document.getElementById("brandMarketSection");
    if (!host || host.dataset.ready === "1") return;
    host.dataset.ready = "1";

    const tIso = todayISO();
    const prevIso = shiftDaysISO(tIso, -7);

    host.innerHTML = `
      <div class="bp-card">
        <div class="bp-header">
          <div>
            <h3 class="bp-title">Brand-Wise Live Market Tracker</h3>
            <p class="bp-sub">Compare real retail MRPs across brands for the same size &amp; auto-learn new brands on demand.</p>
          </div>
          <button type="button" class="bp-btn bp-btn-primary" id="bpBtnSyncMktBrands">Sync Stocked Brands</button>
        </div>

        <div id="bpMarketStatus" class="bp-status"></div>

        <div class="bp-form-grid">
          <input id="bpLookupSize" class="bp-input" placeholder="Size (e.g. 185/65 R15)" />
          <input id="bpLookupBrand" class="bp-input" placeholder="Brand (e.g. MRF, Michelin)" />
          <input id="bpLookupModel" class="bp-input" placeholder="Model (optional, e.g. ZVTV)" />
          <button type="button" class="bp-btn bp-btn-green" id="bpBtnLookupBrand">Scan Live Brand MRP</button>
        </div>

        <div class="bp-form-grid">
          <input id="bpDateA" type="date" class="bp-input" value="${prevIso}" />
          <input id="bpDateB" type="date" class="bp-input" value="${tIso}" />
          <input id="bpFilterSize" class="bp-input" placeholder="Filter by size (optional)" />
          <button type="button" class="bp-btn" id="bpBtnCompareBrands">Compare Brands</button>
        </div>

        <div class="bp-table-wrap">
          <table class="bp-table">
            <thead>
              <tr>
                <th>Size</th>
                <th>Brand / Model</th>
                <th id="bpColDateA">Date A</th>
                <th id="bpColDateB">Date B</th>
                <th>Change</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody id="bpBrandTableBody">
              <tr><td colspan="6" class="bp-flat">Loading brand-wise prices...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    `;

    document.getElementById("bpBtnSyncMktBrands").addEventListener("click", () => runBrandSync("bpMarketStatus", "bpBtnSyncMktBrands"));
    document.getElementById("bpBtnCompareBrands").addEventListener("click", () => loadBrandComparison());
    document.getElementById("bpBtnLookupBrand").addEventListener("click", () => runSingleBrandLookup());
  }

  async function runBrandSync(statusId, btnId) {
    const statusEl = document.getElementById(statusId);
    const btn = document.getElementById(btnId);
    if (btn) btn.disabled = true;
    const oldTxt = btn ? btn.textContent : "";
    if (btn) btn.textContent = "Syncing...";
    if (statusEl) statusEl.textContent = "Checking live web MRPs for stocked brands (may take 15–30s)...";

    try {
      const res = await fetch("/api/market/brands/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_items: 15, force: false }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      if (statusEl) {
        statusEl.textContent = `Synced ${data.synced || 0} brand prices (${data.skipped_fresh || 0} already fresh today, ${data.remaining_in_queue || 0} queued).`;
      }
      await Promise.all([loadRepriceAdvice(), loadBrandComparison()]);
    } catch (err) {
      if (statusEl) statusEl.textContent = `Brand sync error: ${err.message}`;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = oldTxt;
      }
    }
  }

  async function runSingleBrandLookup() {
    const sz = (document.getElementById("bpLookupSize")?.value || "").trim();
    const br = (document.getElementById("bpLookupBrand")?.value || "").trim();
    const md = (document.getElementById("bpLookupModel")?.value || "").trim();
    const statusEl = document.getElementById("bpMarketStatus");
    const btn = document.getElementById("bpBtnLookupBrand");

    if (!sz || !br) {
      if (statusEl) statusEl.textContent = "Enter both Size and Brand to scan a live MRP.";
      return;
    }

    btn.disabled = true;
    btn.textContent = "Scanning...";
    statusEl.textContent = `Looking up live Indian MRP for ${br} ${md} ${sz}...`;
    try {
      const res = await fetch("/api/market/brands/lookup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ size: sz, brand: br, model: md }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      const snap = data.snapshot || {};
      statusEl.textContent = `Saved ${snap.brand} ${snap.model || ""} ${snap.size}: ${inr(snap.daily_mrp)} (${snap.price_source || "Verified"}).`;
      await Promise.all([loadBrandComparison(), loadRepriceAdvice()]);
    } catch (err) {
      statusEl.textContent = `Lookup failed: ${err.message}`;
    } finally {
      btn.disabled = false;
      btn.textContent = "Scan Live Brand MRP";
    }
  }

  async function loadBrandComparison() {
    renderBrandMarketSkeleton();
    const tbody = document.getElementById("bpBrandTableBody");
    if (!tbody) return;

    const dA = document.getElementById("bpDateA")?.value || shiftDaysISO(todayISO(), -7);
    const dB = document.getElementById("bpDateB")?.value || todayISO();
    const sz = (document.getElementById("bpFilterSize")?.value || "").trim();

    const colA = document.getElementById("bpColDateA");
    const colB = document.getElementById("bpColDateB");
    if (colA) colA.textContent = `MRP (${dA})`;
    if (colB) colB.textContent = `MRP (${dB})`;

    try {
      const qs = new URLSearchParams({ date_a: dA, date_b: dB });
      if (sz) qs.set("size", sz);
      const res = await fetch(`/api/market/brands/compare?${qs.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      brandRows = data.rows || [];

      if (!brandRows.length) {
        tbody.innerHTML = `<tr><td colspan="6" class="bp-flat">No brand-wise snapshots saved yet. Tap "Sync Stocked Brands" or scan a brand above.</td></tr>`;
        return;
      }

      tbody.innerHTML = brandRows
        .map((r) => {
          const diff = r.diff_inr;
          const pct = r.pct_change;
          let chgHtml = `<span class="bp-flat">--</span>`;
          if (diff !== null && diff !== undefined) {
            const cls = diff > 0 ? "bp-up" : diff < 0 ? "bp-down" : "bp-flat";
            const sign = diff > 0 ? "+" : "";
            chgHtml = `<span class="${cls}">${sign}${inr(diff)} (${sign}${pct ?? 0}%)</span>`;
          }
          const srcShort = (r.price_source || "").toLowerCase().includes("web") ? "Web" : (r.price_source || "Est");
          return `
            <tr>
              <td><b>${esc(r.size)}</b></td>
              <td>${esc(r.brand)} ${esc(r.model || "")}</td>
              <td>${inr(r.price_a)}</td>
              <td><b>${inr(r.price_b)}</b></td>
              <td>${chgHtml}</td>
              <td><span class="bp-pill ${srcShort === "Web" ? "bp-pill-green" : "bp-pill-cyan"}">${esc(srcShort)}</span></td>
            </tr>
          `;
        })
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="bp-flat">Failed to load brand comparison: ${esc(err.message)}</td></tr>`;
    }
  }

  function initBrandPricingUI() {
    injectStyles();
    renderSmartRepriceSkeleton();
    renderBrandMarketSkeleton();
    loadRepriceAdvice();
    loadBrandComparison();

    const mainRefresh = document.getElementById("btnRefresh");
    if (mainRefresh) {
      mainRefresh.addEventListener("click", () => {
        setTimeout(() => {
          loadRepriceAdvice();
          loadBrandComparison();
        }, 400);
      });
    }

    document.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-tab]");
      if (!btn) return;
      const t = btn.getAttribute("data-tab");
      if (t === "inventory") loadRepriceAdvice();
      if (t === "market") loadBrandComparison();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initBrandPricingUI);
  } else {
    initBrandPricingUI();
  }
})();
