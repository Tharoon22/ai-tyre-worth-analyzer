(() => {
  const state = {
    bootstrap: null,
    marketRows: [],
    marketCompare: {
      dateA: "",
      dateB: "",
      todayIso: "",
      draftA: "",
      draftB: "",
      activeSlot: "A",
      calYear: new Date().getFullYear(),
      calMonth: new Date().getMonth(),
      availableSet: new Set(),
      moversOnly: false,
      sortMode: "ABS_DESC",
      summary: { total: 0, increased: 0, decreased: 0, unchanged: 0, new_sizes: 0 }
    },
    vehicleGroup: "4W",
    includeSpare: false,
    multiConfig: { frontAxles: 1, rearAxles: ["dual"] },
    looseSlots: ["LOOSE-1"],
    defaultIntent: "NEW",
    activeWheelPos: null,
    wheels: {},
    finalizedBill: null,
    billLocked: false,
    billSubmitting: false,
    printTargetBill: null,
    printFromHistory: false,
    awaitingPostPrintPrompt: false,
    invSubTab: "NEW",
    newStockRows: [],
    usedStockCache: { rows: [], counts: {} },
    recentBills: [],
    stream: null,
    videoTrack: null,
    torchOn: false,
    scanning: false,
    scanPass: "tread",
    prevFrameData: null,
    steadyFrames: 0,
    gateInFlight: false,
    lastGateTs: 0,
    treadBlob: null,
    sidewallBlob: null,
    scanLoopId: null
  };

  let historySeeded = false;
  let ignorePopOnce = false;
  let exitApprovedNextBack = false;

  function seedBackGuardHistory() {
    if (historySeeded) return;
    historySeeded = true;
    try {
      window.history.replaceState({ atwTrap: 0 }, "", window.location.href);
      window.history.pushState({ atwTrap: 1 }, "", window.location.href);
    } catch (_) {}
  }

  function hasUnsavedWheelProgress() {
    return Object.keys(state.wheels).length > 0 && !state.billLocked;
  }

  function openExitConfirmModal(isUnsaved) {
    exitApprovedNextBack = false;
    $("exitModalTitle").textContent = isUnsaved
      ? "Unsaved Wheel Scans in Progress"
      : "Exit TyreWorth OS?";
    $("exitModalText").textContent = isUnsaved
      ? "Pressing Back now will leave the screen and discard unfinalized wheel progress. Stay here, or confirm to exit."
      : "Do you want to exit TyreWorth OS?";
    $("exitAppModal").classList.remove("hidden");
  }

  function handleAndroidBackPress() {
    if (ignorePopOnce) {
      ignorePopOnce = false;
      return;
    }

    // Re-push trap state so the OS Back button stays inside the app unless confirmed
    ignorePopOnce = true;
    try {
      window.history.pushState({ atwTrap: 1 }, "", window.location.href);
    } catch (_) {}

    if (exitApprovedNextBack) {
      exitApprovedNextBack = false;
      ignorePopOnce = false;
      try { window.history.go(-2); } catch (_) {}
      return;
    }

    if (!$("exitAppModal").classList.contains("hidden")) {
      $("exitAppModal").classList.add("hidden");
      return;
    }
    if (!$("printModal").classList.contains("hidden")) {
      $("printModal").classList.add("hidden");
      return;
    }
    if (!$("nextJobModal").classList.contains("hidden")) {
      $("nextJobModal").classList.add("hidden");
      return;
    }
    if (!$("marketDateMenu").classList.contains("hidden")) {
      $("marketDateMenu").classList.add("hidden");
      return;
    }
    if (state.scanning) {
      stopCamera();
      $("hudMessage").textContent = "Camera stopped via Back button. Tap Start Camera or tap another wheel.";
      return;
    }

    openExitConfirmModal(hasUnsavedWheelProgress());
  }
  
  const $ = (id) => document.getElementById(id);
  const fmtINR = (n) => "₹" + Math.round(Number(n || 0)).toLocaleString("en-IN");
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

  function isoToParts(iso) {
    if (!iso || iso.length < 10) return null;
    const p = iso.slice(0, 10).split("-").map((x) => parseInt(x, 10));
    if (p.length !== 3 || p.some(isNaN)) return null;
    return { y: p[0], m: p[1] - 1, d: p[2] };
  }

  function partsToIso(y, mZero, d) {
    const dt = new Date(Date.UTC(y, mZero, d));
    const yy = dt.getUTCFullYear();
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    return `${yy}-${mm}-${dd}`;
  }

  function shiftIsoDays(iso, deltaDays) {
    const pt = isoToParts(iso);
    if (!pt) return iso;
    return partsToIso(pt.y, pt.m, pt.d + deltaDays);
  }

  function fmtShortDate(iso, todayIso) {
    if (!iso) return "--";
    if (todayIso && iso === todayIso) return "Today";
    if (todayIso && iso === shiftIsoDays(todayIso, -1)) return "Yesterday";
    const pt = isoToParts(iso);
    if (!pt) return iso;
    const curY = todayIso ? parseInt(todayIso.slice(0, 4), 10) : new Date().getFullYear();
    return pt.y === curY
      ? `${pt.d} ${MONTHS_SHORT[pt.m]}`
      : `${pt.d} ${MONTHS_SHORT[pt.m]} ${String(pt.y).slice(-2)}`;
  }

  function fmtTinyDate(iso) {
    const pt = isoToParts(iso);
    return pt ? `${pt.d} ${MONTHS_SHORT[pt.m]}` : "";
  }

  function setAreaLoading(overlayId, show, title, sub) {
    const el = $(overlayId);
    if (!el) return;
    el.classList.toggle("hidden", !show);
    if (show && title) {
      const t = el.querySelector(".lo-title");
      if (t) t.textContent = title;
    }
    if (show && sub) {
      const s = el.querySelector(".lo-sub");
      if (s) s.textContent = sub;
    }
  }

  function bindAutoUppercase() {
    document.querySelectorAll('input[data-caps="upper"]').forEach((inp) => {
      inp.addEventListener("input", () => {
        const start = inp.selectionStart;
        const end = inp.selectionEnd;
        const up = inp.value.toUpperCase();
        if (inp.value !== up) {
          inp.value = up;
          if (typeof start === "number" && typeof end === "number") {
            try { inp.setSelectionRange(start, end); } catch (_) {}
          }
        }
      });
    });
  }

  function populateSelect(el, items) {
    el.innerHTML = "";
    (items || []).forEach((txt) => {
      const opt = document.createElement("option");
      opt.value = txt;
      opt.textContent = txt;
      el.appendChild(opt);
    });
  }

  function agingPillClass(tier) {
    if (tier === "EXPIRED") return "bad";
    if (tier === "CLEARANCE" || tier === "OLD_STOCK") return "warn";
    if (tier === "SLIGHT_AGE") return "info";
    return "ok";
  }

  function agingShortLabel(r) {
    const yr = r.dot_year || "-";
    const wk = r.dot_week ? `W${r.dot_week}/` : "";
    const tier = r.aging_tier || "FRESH";
    if (tier === "EXPIRED") return `${wk}${yr} • EXPIRED`;
    if (tier === "CLEARANCE") return `${wk}${yr} • -30% Sug`;
    if (tier === "OLD_STOCK") return `${wk}${yr} • -15% Sug`;
    if (tier === "SLIGHT_AGE") return `${wk}${yr} • FIFO`;
    return `${wk}${yr} • Fresh`;
  }

  function formatSkuLabel(s) {
    const yrTag = s.dot_year ? ` [DOT ${s.dot_year}]` : "";
    return `${s.brand} ${s.model || ""} (${s.size})${yrTag}`.replace(/\s+/g, " ").trim().toUpperCase();
  }

  function updateMlHeaderPill(ml) {
    const minN = ml.min_samples || 12;
    if (ml.active) {
      $("mlStatusPill").className = "pill ok";
      $("mlStatusPill").textContent = `5-Fold CV ML Active (${ml.samples} quotes | MAE ₹${ml.mae})`;
    } else if (ml.samples >= minN && ml.cv_ml_mae != null) {
      $("mlStatusPill").className = "pill warn";
      $("mlStatusPill").textContent = `CV Gate: Base Formula (${ml.samples} quotes | MAE ₹${ml.base_mae})`;
    } else {
      $("mlStatusPill").className = "pill info";
      $("mlStatusPill").textContent = `CV ML Learning (${ml.samples}/${minN} quotes)`;
    }
  }

  function resetFinalizeButtonUI() {
    const btn = $("btnFinalizeBill");
    if (state.billLocked && state.finalizedBill) {
      btn.disabled = true;
      btn.className = "btn btn-locked";
      btn.textContent = `Locked: ${state.finalizedBill.bill_code} Saved`;
      $("btnStartNextJob").classList.remove("hidden");
    } else {
      btn.disabled = false;
      btn.className = "btn btn-green";
      btn.textContent = "Finalize Bill & Update Inventory";
      $("btnStartNextJob").classList.add("hidden");
    }
  }

  function resetJobForNextVehicle() {
    stopCamera();
    state.wheels = {};
    state.activeWheelPos = null;
    state.finalizedBill = null;
    state.billLocked = false;
    state.billSubmitting = false;
    state.treadBlob = null;
    state.sidewallBlob = null;
    state.looseSlots = ["LOOSE-1"];

    $("vehicleRegInput").value = "";
    $("custNameInput").value = "";
    $("custPhoneInput").value = "";
    $("billSavedBanner").classList.add("hidden");
    $("billStatusPill").className = "pill info";
    $("billStatusPill").textContent = "Draft Estimate";
    $("scannerCard").classList.add("hidden");
    $("postScanPrompt").classList.add("hidden");
    $("aiInspectionBox").classList.add("hidden");
    $("treadPreview").style.display = "none";
    $("sidewallPreview").style.display = "none";

    resetFinalizeButtonUI();
    renderVehicleMap();
    renderWheelTabs();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function defaultSizeForVehicle(vg, pos) {
    if (vg === "2W") return String(pos).includes("FRONT") ? "90/90-17" : "100/90-17";
    if (vg === "3W") return "4.00-8";
    if (vg === "MULTI") return "295/80 R22.5";
    return "185/65 R15";
  }

  function safetyColorClass(wheel) {
    if (!wheel || !wheel.evaluation) return "";
    const st = (wheel.evaluation.diagnostics || {}).safety_status || "";
    if (st === "Good") return "good";
    if (st === "Monitor" || st.startsWith("Caution")) return "warn";
    return "bad";
  }

  function safetySvgStroke(wheel, isSelected) {
    if (isSelected) return "#38bdf8";
    const cls = safetyColorClass(wheel);
    if (cls === "good") return "#22c55e";
    if (cls === "warn") return "#f59e0b";
    if (cls === "bad") return "#ef4444";
    return "#64748b";
  }

  function safetySvgFill(wheel, isSelected) {
    const cls = safetyColorClass(wheel);
    if (cls === "good") return "rgba(34,197,94,0.28)";
    if (cls === "warn") return "rgba(245,158,11,0.28)";
    if (cls === "bad") return "rgba(239,68,68,0.28)";
    return isSelected ? "rgba(56,189,248,0.22)" : "#1e293b";
  }

  // ==================== 1. 2D HORIZONTAL TOP-VIEW VEHICLE MAP (FRONT = LEFT) ====================
  function renderVehicleMap() {
    const vg = state.vehicleGroup;
    $("multiAxleControls").classList.toggle("hidden", vg !== "MULTI");
    $("spareToggleRow").classList.toggle("hidden", vg !== "4W");
    $("vehicleMapBox").classList.toggle("hidden", vg === "LOOSE");
    $("looseWheelBox").classList.toggle("hidden", vg !== "LOOSE");

    if (vg === "LOOSE") {
      renderLooseTray();
      return;
    }

    const wrap = $("vehicleSvgWrap");
    let svg = "";
    const tireBox = (pos, x, y, w, h, label) => {
      const wh = state.wheels[pos];
      const sel = state.activeWheelPos === pos;
      const stroke = safetySvgStroke(wh, sel);
      const fill = safetySvgFill(wh, sel);
      const mmTxt = wh && wh.evaluation ? `${wh.evaluation.min_mm}mm` : "Scan";
      return `
        <g class="svg-wheel" data-pos="${esc(pos)}" style="cursor:pointer;">
          <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="7" fill="${fill}" stroke="${stroke}" stroke-width="${sel ? 3 : 2}" />
          <text x="${x + w / 2}" y="${y + h / 2 - 2}" text-anchor="middle" fill="#f8fafc" font-size="10" font-weight="700">${esc(label || pos)}</text>
          <text x="${x + w / 2}" y="${y + h / 2 + 10}" text-anchor="middle" fill="#cbd5e1" font-size="8.5">${esc(mmTxt)}</text>
        </g>`;
    };

    if (vg === "2W") {
      $("vehicleLayoutSummary").textContent = "2-Wheeler (Front + Rear)";
      svg = `
        <svg viewBox="0 0 460 130" style="width:100%;max-height:145px;display:block;">
          <polygon points="18,65 34,55 34,75" fill="#38bdf8" />
          <text x="26" y="92" text-anchor="middle" fill="#38bdf8" font-size="9" font-weight="700">FRONT</text>
          <line x1="125" y1="65" x2="335" y2="65" stroke="#475569" stroke-width="5" stroke-linecap="round" />
          <line x1="150" y1="28" x2="150" y2="102" stroke="#64748b" stroke-width="4" stroke-linecap="round" />
          <rect x="200" y="47" width="90" height="36" rx="14" fill="#0f172a" stroke="#475569" stroke-width="1.5" />
          <text x="245" y="69" text-anchor="middle" fill="#94a3b8" font-size="9">2-WHEELER</text>
          ${tireBox("FRONT", 68, 43, 76, 44, "FRONT")}
          ${tireBox("REAR", 316, 43, 82, 44, "REAR")}
        </svg>`;
    } else if (vg === "3W") {
      $("vehicleLayoutSummary").textContent = "3-Wheeler Auto (1 Front + 2 Rear)";
      svg = `
        <svg viewBox="0 0 480 185" style="width:100%;max-height:185px;display:block;">
          <polygon points="18,92 34,82 34,102" fill="#38bdf8" />
          <text x="26" y="118" text-anchor="middle" fill="#38bdf8" font-size="9" font-weight="700">FRONT</text>
          <path d="M 120 92 Q 150 40 220 40 L 395 40 Q 415 40 415 60 L 415 124 Q 415 144 395 144 L 220 144 Q 150 144 120 92 Z" fill="#0f172a" stroke="#475569" stroke-width="2" />
          <line x1="345" y1="40" x2="345" y2="144" stroke="#475569" stroke-width="2" />
          <text x="270" y="96" text-anchor="middle" fill="#94a3b8" font-size="10">3-WHEELER (AUTO)</text>
          ${tireBox("FRONT", 62, 72, 72, 40, "FRONT")}
          ${tireBox("RR", 310, 10, 74, 38, "RR (Right)")}
          ${tireBox("RL", 310, 137, 74, 38, "RL (Left)")}
        </svg>`;
    } else if (vg === "4W") {
      const sp = state.includeSpare;
      $("vehicleLayoutSummary").textContent = sp ? "4-Wheeler + Spare (5 Wheels)" : "4-Wheeler (4 Wheels, RHD)";
      svg = `
        <svg viewBox="0 0 540 200" style="width:100%;max-height:200px;display:block;">
          <polygon points="16,100 32,90 32,110" fill="#38bdf8" />
          <text x="24" y="126" text-anchor="middle" fill="#38bdf8" font-size="9" font-weight="700">FRONT</text>
          <rect x="65" y="42" width="380" height="116" rx="34" fill="#0f172a" stroke="#475569" stroke-width="2" />
          <rect x="145" y="54" width="60" height="92" rx="10" fill="#1e293b" stroke="#334155" stroke-width="1.5" />
          <circle cx="172" cy="72" r="9" fill="none" stroke="#38bdf8" stroke-width="2" />
          <line x1="172" y1="72" x2="172" y2="81" stroke="#38bdf8" stroke-width="1.5" />
          <text x="175" y="140" text-anchor="middle" fill="#64748b" font-size="8">RHD DRIVER (TOP)</text>
          <line x1="138" y1="42" x2="138" y2="158" stroke="#334155" stroke-width="2" stroke-dasharray="4 3" />
          <line x1="365" y1="42" x2="365" y2="158" stroke="#334155" stroke-width="2" stroke-dasharray="4 3" />
          <text x="275" y="104" text-anchor="middle" fill="#94a3b8" font-size="11" font-weight="600">4-WHEELER</text>
          ${tireBox("FR", 102, 8, 76, 40, "FR (Right)")}
          ${tireBox("FL", 102, 152, 76, 40, "FL (Left)")}
          ${tireBox("RR", 328, 8, 76, 40, "RR (Right)")}
          ${tireBox("RL", 328, 152, 76, 40, "RL (Left)")}
          ${sp ? tireBox("SPARE", 456, 76, 72, 48, "SPARE") : ""}
        </svg>`;
    } else if (vg === "MULTI") {
      const fCnt = state.multiConfig.frontAxles;
      const rTypes = state.multiConfig.rearAxles;
      const totalWheels = fCnt * 2 + rTypes.reduce((a, t) => a + (t === "dual" ? 4 : 2), 0);
      $("vehicleLayoutSummary").textContent = `Multi-Axle: ${totalWheels} Wheels (${fCnt} Front + ${rTypes.length} Rear Axles)`;

      const axleGap = 86;
      const startX = 95;
      const frontXs = [];
      for (let i = 0; i < fCnt; i++) frontXs.push(startX + i * axleGap);
      const rearStart = startX + fCnt * axleGap + 52;
      const rearXs = rTypes.map((_, i) => rearStart + i * axleGap);
      const totalW = Math.max(520, (rearXs.length ? rearXs[rearXs.length - 1] : startX + 180) + 95);

      let axlesHtml = "";
      const chassisEnd = totalW - 35;
      axlesHtml += `<rect x="52" y="72" width="${chassisEnd - 52}" height="106" rx="14" fill="#0f172a" stroke="#475569" stroke-width="2" />`;
      axlesHtml += `<rect x="56" y="78" width="84" height="94" rx="10" fill="#1e293b" stroke="#334155" stroke-width="1.5" />`;
      axlesHtml += `<circle cx="94" cy="96" r="8" fill="none" stroke="#38bdf8" stroke-width="2" />`;
      axlesHtml += `<text x="98" y="130" text-anchor="middle" fill="#94a3b8" font-size="8.5" font-weight="600">CAB</text>`;

      frontXs.forEach((x, idx) => {
        const n = idx + 1;
        axlesHtml += `<line x1="${x + 30}" y1="44" x2="${x + 30}" y2="206" stroke="#475569" stroke-width="2" stroke-dasharray="3 3" />`;
        axlesHtml += tireBox(`S${n}R`, x, 28, 60, 36, `S${n}R`);
        axlesHtml += tireBox(`S${n}L`, x, 186, 60, 36, `S${n}L`);
      });

      rearXs.forEach((x, idx) => {
        const n = idx + 1;
        const isDual = rTypes[idx] === "dual";
        axlesHtml += `<line x1="${x + 30}" y1="16" x2="${x + 30}" y2="234" stroke="#475569" stroke-width="2" stroke-dasharray="3 3" />`;
        if (isDual) {
          axlesHtml += tireBox(`R${n}RO`, x, 6, 60, 30, `R${n}RO`);
          axlesHtml += tireBox(`R${n}RI`, x, 40, 60, 30, `R${n}RI`);
          axlesHtml += tireBox(`R${n}LI`, x, 180, 60, 30, `R${n}LI`);
          axlesHtml += tireBox(`R${n}LO`, x, 214, 60, 30, `R${n}LO`);
        } else {
          axlesHtml += tireBox(`R${n}R`, x, 28, 60, 36, `R${n}R`);
          axlesHtml += tireBox(`R${n}L`, x, 186, 60, 36, `R${n}L`);
        }
      });

      svg = `
        <svg viewBox="0 0 ${totalW} 250" style="min-width:${Math.min(totalW, 560)}px;width:100%;max-height:245px;display:block;">
          <polygon points="12,125 28,115 28,135" fill="#38bdf8" />
          <text x="20" y="150" text-anchor="middle" fill="#38bdf8" font-size="9" font-weight="700">FRONT</text>
          ${axlesHtml}
        </svg>`;
    }

    wrap.innerHTML = svg;
    wrap.querySelectorAll(".svg-wheel").forEach((g) => {
      g.addEventListener("click", () => selectWheelPosition(g.dataset.pos, true));
    });
  }

  function renderLooseTray() {
    const tray = $("looseTray");
    tray.innerHTML = state.looseSlots.map((pos) => {
      const wh = state.wheels[pos];
      const cls = [
        "loose-chip",
        state.activeWheelPos === pos ? "active" : "",
        safetyColorClass(wh)
      ].filter(Boolean).join(" ");
      const sub = wh && wh.evaluation ? ` (${wh.size} | ${wh.evaluation.min_mm}mm)` : " (Tap to Scan)";
      return `<button class="${cls}" data-pos="${esc(pos)}">${esc(pos)}${esc(sub)}</button>`;
    }).join("");
    tray.querySelectorAll(".loose-chip").forEach((b) => {
      b.addEventListener("click", () => selectWheelPosition(b.dataset.pos, true));
    });
  }

  function ensureWheelObject(pos) {
    if (!state.wheels[pos]) {
      const defSize = defaultSizeForVehicle(state.vehicleGroup, pos);
      const tiers = (state.bootstrap && state.bootstrap.brand_tiers) || [];
      state.wheels[pos] = {
        pos,
        size: defSize,
        brand: "",
        brand_model: "",
        brand_tier: tiers[1] || tiers[0] || "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)",
        inner_mm: 5.2,
        center_mm: 5.2,
        outer_mm: 5.2,
        dot_week: 26,
        dot_year: 2024,
        wear_class: "Even Wear",
        defect_class: "None",
        internal_check: "Clean / Visual Only",
        intent: state.defaultIntent,
        custom_credit_inr: null,
        new_sku_id: null,
        used_stock_id: null,
        used_min_tread_filter: 0,
        replacement_label: "",
        replacement_price_inr: 0,
        replacement_cost_inr: 0,
        ai_result: null,
        photo_metrics: null,
        evaluation: null,
        stock_match: null,
        scanned: false
      };
    }
    return state.wheels[pos];
  }

  async function selectWheelPosition(pos, openScanner) {
    if (state.billLocked && openScanner) {
      if (confirm(`Bill ${state.finalizedBill.bill_code} is already finalized & locked. Start a fresh scan for the next vehicle?`)) {
        resetJobForNextVehicle();
      } else {
        return;
      }
    }

    state.activeWheelPos = pos;
    const wh = ensureWheelObject(pos);

    renderVehicleMap();
    renderWheelTabs();

    $("scannerCard").classList.remove("hidden");
    $("scannerTitle").textContent = `Scanning Wheel: ${pos}`;
    $("postScanPrompt").classList.add("hidden");
    $("aiInspectionBox").classList.add("hidden");
    $("sizeInput").classList.remove("needs-check");

    if (openScanner) {
      $("scannerCard").scrollIntoView({ behavior: "smooth", block: "start" });
      if ($("modeLiveBtn").classList.contains("active")) {
        startCamera();
      }
    }

    loadWheelIntoEditor(wh);
    if (!wh.evaluation) {
      await evaluateWheel(pos);
    } else {
      renderActiveWheelOutputs(wh);
      renderBillingSummary();
    }
  }

  function renderWheelTabs() {
    const keys = Object.keys(state.wheels);
    $("scannedCountPill").textContent = `${keys.length} Wheel${keys.length === 1 ? "" : "s"} Active`;
    $("wheelTabsCard").classList.toggle("hidden", keys.length === 0);
    $("billingCard").classList.toggle("hidden", keys.length === 0);

    const bar = $("wheelTabsBar");
    bar.innerHTML = keys.map((pos) => {
      const wh = state.wheels[pos];
      const dotCls = safetyColorClass(wh);
      const act = state.activeWheelPos === pos ? "active" : "";
      const intentTag = wh.intent === "NEW" ? "NEW" : (wh.intent === "USED" ? "USED" : (wh.intent === "CASH_ONLY" ? "CASH" : "INFO"));
      return `<button class="wheel-tab ${act}" data-pos="${esc(pos)}">
        <span class="w-dot ${dotCls}"></span>
        <span>${esc(pos)}: ${esc(wh.size)} [${intentTag}]</span>
      </button>`;
    }).join("");

    bar.querySelectorAll(".wheel-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        stopCamera();
        selectWheelPosition(btn.dataset.pos, false);
      });
    });
  }

  function loadWheelIntoEditor(wh) {
    $("wheelIntentOverride").value = wh.intent;
    $("sizeInput").value = wh.size;
    $("brandModelInput").value = [wh.brand, wh.brand_model].filter(Boolean).join(" ").trim();
    $("brandTierInput").value = wh.brand_tier;
    $("innerMm").value = wh.inner_mm;
    $("centerMm").value = wh.center_mm;
    $("outerMm").value = wh.outer_mm;
    $("dotWeek").value = wh.dot_week;
    $("dotYear").value = wh.dot_year;
    $("wearInput").value = wh.wear_class;
    $("defectInput").value = wh.defect_class;
    $("internalInput").value = wh.internal_check;
    $("usedMinTreadFilter").value = String(wh.used_min_tread_filter || 0);
  }

  function syncEditorToWheel(wh) {
    wh.intent = $("wheelIntentOverride").value;
    wh.size = $("sizeInput").value.trim().toUpperCase() || wh.size;
    const bm = $("brandModelInput").value.trim().toUpperCase();
    const parts = bm.split(/\s+/);
    wh.brand = parts[0] || wh.brand || "";
    wh.brand_model = parts.slice(1).join(" ");
    wh.brand_tier = $("brandTierInput").value;
    wh.inner_mm = parseFloat($("innerMm").value) || 0;
    wh.center_mm = parseFloat($("centerMm").value) || 0;
    wh.outer_mm = parseFloat($("outerMm").value) || 0;
    wh.dot_week = parseInt($("dotWeek").value, 10) || 26;
    wh.dot_year = parseInt($("dotYear").value, 10) || 2024;
    wh.wear_class = $("wearInput").value;
    wh.defect_class = $("defectInput").value;
    wh.internal_check = $("internalInput").value;
  }

  // ==================== 2. EVALUATION, 3-GATE INTAKE & EXACT STOCK PICKER ====================
  async function evaluateWheel(pos) {
    const wh = state.wheels[pos];
    if (!wh) return;

    $("btnRecalcWheel").disabled = true;
    $("btnRecalcWheel").innerHTML = `<span class="spinner spinner-dark"></span> Calculating Valuation &amp; Stock...`;
    setAreaLoading("wheelLoadingOverlay", true, `Evaluating ${pos} (${wh.size})...`);

    try {
      const ai = wh.ai_result || {};
      const pm = wh.photo_metrics || null;
      const payload = {
        size: wh.size.toUpperCase(),
        brand_tier: wh.brand_tier,
        brand_model: [wh.brand, wh.brand_model].filter(Boolean).join(" ").trim().toUpperCase(),
        quantity: 1,
        inner_mm: wh.inner_mm,
        center_mm: wh.center_mm,
        outer_mm: wh.outer_mm,
        dot_week: wh.dot_week,
        dot_year: wh.dot_year,
        wear_class: wh.wear_class,
        defect_class: wh.defect_class,
        internal_check: wh.internal_check,
        hint_category: ai.vehicle_segment_hint || null,
        vehicle_group: state.vehicleGroup,
        wheel_position: pos,
        tread_type: ai.tread_type || "H/T",
        scale_calibrated: Boolean(pm && pm.scale_calibrated),
        ai_confidence: ai.confidence || "Medium",
        fraud_flags: ai.fraud_flags || [],
        photo_metrics: pm,
        include_stock_match: true
      };

      const res = await fetch("/api/evaluate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Evaluation error");

      wh.size = data.size;
      wh.evaluation = data;
      wh.stock_match = data.stock_match || { new_stock: [], used_stock: [], matched_pairs: [] };

      if (wh.intent === "NEW" && (!wh.replacement_price_inr || wh.replacement_price_inr <= 0)) {
        const skus = wh.stock_match.new_stock || [];
        const bestSku = skus.find((x) => !x.is_expired_new);
        if (bestSku) {
          wh.new_sku_id = bestSku.id;
          wh.replacement_label = formatSkuLabel(bestSku);
          wh.replacement_price_inr = Number(bestSku.selling_price_inr || data.live_mrp);
          wh.replacement_cost_inr = Number(bestSku.dealer_cost_inr || 0);
        } else {
          wh.new_sku_id = null;
          wh.replacement_label = `NEW TYRE ${data.size}`;
          wh.replacement_price_inr = Number(data.live_mrp || 0);
          wh.replacement_cost_inr = Math.round(Number(data.live_mrp || 0) * 0.84);
        }
      }

      if (state.activeWheelPos === pos) {
        $("sizeInput").value = wh.size;
        renderActiveWheelOutputs(wh);
      }
      renderVehicleMap();
      renderWheelTabs();
      renderBillingSummary();
    } catch (err) {
      alert("Valuation error: " + err.message);
    } finally {
      setAreaLoading("wheelLoadingOverlay", false);
      $("btnRecalcWheel").disabled = false;
      $("btnRecalcWheel").textContent = "Update Valuation & Stock Check for This Wheel";
    }
  }

  function getWheelEffectiveCredit(wh, pairCounts) {
    if (!wh || !wh.evaluation) return 0;
    if (wh.intent === "INSPECT_ONLY") return 0;
    if (wh.custom_credit_inr !== null && wh.custom_credit_inr !== "" && Number(wh.custom_credit_inr) >= 0) {
      return Math.round(Number(wh.custom_credit_inr));
    }
    const intake = wh.evaluation.intake || {};
    const base = wh.intent === "CASH_ONLY"
      ? Number(intake.cash_buyback_inr || wh.evaluation.tier3_scrap || 0)
      : Number(intake.exchange_credit_inr || wh.evaluation.final_predicted_quote || 0);

    const cnt = (pairCounts && pairCounts[wh.size]) || 1;
    let mult = 1.0;
    if (intake.status === "IN_STOCK" && Number(wh.evaluation.set_multiplier || 1.0) < 1.0) {
      if (cnt >= 4) mult = 1.12 / 0.88;
      else if (cnt >= 2) mult = 1.05 / 0.88;
    }
    return Math.round(base * mult);
  }

  function computePairCounts() {
    const counts = {};
    Object.values(state.wheels).forEach((w) => {
      if (w.intent === "INSPECT_ONLY" || !w.evaluation) return;
      const intake = w.evaluation.intake || {};
      if (intake.status === "IN_STOCK") {
        counts[w.size] = (counts[w.size] || 0) + 1;
      }
    });
    return counts;
  }

  function renderActiveWheelOutputs(wh) {
    const r = wh.evaluation;
    if (!r) return;
    const intake = r.intake || {};
    const d = r.diagnostics || {};
    const pairCounts = computePairCounts();

    const effCredit = getWheelEffectiveCredit(wh, pairCounts);
    $("customCreditInput").value = effCredit;

    const steerWarn = Boolean(d.steer_axle_warning && wh.intent === "USED");
    $("steerSafetyAlert").classList.toggle("hidden", !steerWarn);
    if (steerWarn) {
      $("steerSafetyAlert").innerHTML =
        `<strong>Commercial Steer Axle Advisory (${esc(wh.pos)}):</strong> Mounting a used or retreaded tyre on a front steer axle carries elevated blowout risk. Brand-new virgin tyres are strongly recommended.`;
    }

    const st = intake.status || "SCRAP_BIN";
    $("intakeStatusBanner").className =
      st === "IN_STOCK" ? "alert success" : (st === "RETREAD_QUEUE" ? "alert warn" : "alert danger");
    $("intakeStatusBanner").innerHTML =
      `<strong>Auto-Intake Gate → ${esc(st)} (Grade ${esc(intake.grade || "-")})</strong><br>` +
      `${esc(intake.status_reason || "")}<br>` +
      `<span style="font-size:0.77rem;">Axle Rule: ${esc(intake.axle_restriction || "-")} | Exchange: ${fmtINR(intake.exchange_credit_inr)} | Cash Buyback (85%): ${fmtINR(intake.cash_buyback_inr)} | Target Used Sell: ${fmtINR(intake.used_selling_price_inr)}</span>`;

    if (r.fraud_flags && r.fraud_flags.length) {
      $("fraudAlertBox").classList.remove("hidden");
      $("fraudAlertBox").innerHTML =
        `<strong>Anti-Fraud Alerts:</strong><ul class="diag-list">` +
        r.fraud_flags.map((f) => `<li>${esc(f)}</li>`).join("") + `</ul>`;
    } else {
      $("fraudAlertBox").classList.add("hidden");
    }

    const showRep = wh.intent === "NEW" || wh.intent === "USED";
    $("replacementBox").classList.toggle("hidden", !showRep);
    if (showRep) {
      $("newRepPane").classList.toggle("hidden", wh.intent !== "NEW");
      $("usedRepPane").classList.toggle("hidden", wh.intent !== "USED");
      $("replacementBoxTitle").textContent = wh.intent === "NEW"
        ? `New Tyre Replacement for ${wh.pos} (Exact Size: ${wh.size})`
        : `Exact-Size Used Stock for ${wh.pos} (${wh.size})`;
      renderWheelReplacementPicker(wh);
    }

    $("wKpiQuote").textContent = `${fmtINR(intake.exchange_credit_inr)} / ${fmtINR(intake.cash_buyback_inr)}`;
    $("wKpiRange").textContent = `Band: ${fmtINR(r.negotiation_range_single[0])}–${fmtINR(r.negotiation_range_single[1])}`;
    $("wKpiMrp").textContent = fmtINR(r.live_mrp);
    $("wKpiSource").textContent = `${r.price_source} (${r.category})`;
    $("wKpiLife").textContent = `${r.rem_life_pct}% (${r.min_mm}mm)`;
    $("wKpiSafety").textContent = `${d.safety_status || "-"} | ~${(d.estimated_safe_km || 0).toLocaleString("en-IN")} km`;

    $("wDiagList").innerHTML = (d.all_diagnoses || []).map((x) => `<li>${esc(x)}</li>`).join("");
    $("wWaterfallBody").innerHTML = (r.waterfall || []).map((w, idx) => {
      const cls = idx === 0 ? "" : (w.delta < 0 ? "neg" : (w.delta > 0 ? "pos" : ""));
      const sign = idx === 0 ? "" : (w.delta > 0 ? "+" : "");
      return `<tr><td>${esc(w.label)}</td><td class="num ${cls}">${sign}${fmtINR(w.delta)}</td><td class="num">${fmtINR(w.running)}</td></tr>`;
    }).join("");

    const e = r.epr || {};
    $("wEprBox").innerHTML =
      `<strong>CPCB Schedule IX EPR:</strong> ${esc(e.epr_channel || "-")} | Mass: ${e.total_mass_kg || 0} kg (Rubber: ${e.recoverable_rubber_kg || 0} kg, CO₂ saved: ${e.co2_saved_kg || 0} kg)`;
  }

  function renderNewSkuAgingBanner(wh) {
    const banner = $("newSkuAgingBanner");
    if (!wh || wh.intent !== "NEW" || !wh.new_sku_id) {
      banner.classList.add("hidden");
      return;
    }
    const skus = ((wh.stock_match || {}).new_stock) || [];
    const sku = skus.find((x) => x.id === wh.new_sku_id);
    if (!sku || sku.aging_tier === "FRESH") {
      banner.classList.add("hidden");
      return;
    }

    banner.classList.remove("hidden");
    if (sku.is_expired_new) {
      banner.className = "alert danger";
      banner.innerHTML =
        `<strong>${esc(sku.aging_badge)}</strong><br>` +
        `This unused batch is over 5 years old (${sku.shelf_age_years} yrs). Pick a fresher DOT batch above instead of billing as new.`;
    } else {
      const sug = Number(sku.suggested_price_inr || 0);
      const showApply = sug > 0 && Math.round(Number(wh.replacement_price_inr || 0)) !== Math.round(sug);
      banner.className = "alert warn";
      banner.innerHTML =
        `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">` +
        `<span><strong>${esc(sku.aging_badge)}</strong><br>Shelf Age: ${sku.shelf_age_years} yrs | Counter MRP: ${fmtINR(sku.selling_price_inr)} → Suggested: <strong>${fmtINR(sug)}</strong></span>` +
        (showApply ? `<button type="button" class="btn btn-sm btn-amber" id="btnApplySuggestedPrice">Apply ${fmtINR(sug)}</button>` : `<span class="pill ok">Discount Applied</span>`) +
        `</div>`;
      const applyBtn = $("btnApplySuggestedPrice");
      if (applyBtn) {
        applyBtn.addEventListener("click", () => {
          wh.replacement_price_inr = sug;
          $("newRepPrice").value = Math.round(sug);
          renderNewSkuAgingBanner(wh);
          renderBillingSummary();
        });
      }
    }
  }

  function renderWheelReplacementPicker(wh) {
    const sm = wh.stock_match || { new_stock: [], used_stock: [], matched_pairs: [] };

    if (wh.intent === "NEW") {
      const sel = $("newSkuSelect");
      const skus = sm.new_stock || [];
      sel.innerHTML = "";
      skus.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = String(s.id);
        const dotTag = agingShortLabel(s);
        const priceTxt = s.is_expired_new ? "DO NOT SELL AS NEW" : fmtINR(s.selling_price_inr);
        opt.textContent = `[${s.sku_code}] ${s.brand} ${s.model || ""} (${dotTag}) — Qty: ${s.qty_in_stock} | ${priceTxt}`;
        sel.appendChild(opt);
      });
      const customOpt = document.createElement("option");
      customOpt.value = "CUSTOM";
      customOpt.textContent = skus.length ? "Custom / Order-In Brand (Manual Price)" : "No Exact Stock — Custom / Order-In Brand";
      sel.appendChild(customOpt);

      sel.value = wh.new_sku_id && skus.some((x) => x.id === wh.new_sku_id) ? String(wh.new_sku_id) : "CUSTOM";
      $("newRepLabel").value = (wh.replacement_label || `NEW TYRE (${wh.size})`).toUpperCase();
      $("newRepPrice").value = Math.round(Number(wh.replacement_price_inr || (wh.evaluation ? wh.evaluation.live_mrp : 0)));
      renderNewSkuAgingBanner(wh);
    } else if (wh.intent === "USED") {
      $("newSkuAgingBanner").classList.add("hidden");
      const minPct = Number(wh.used_min_tread_filter || 0);
      const list = (sm.used_stock || []).filter((u) => Number(u.rem_life_pct || 0) >= minPct);
      const box = $("usedMatchList");

      if (!list.length) {
        box.innerHTML = `<div class="alert warn" style="margin-bottom:0;">No exact-size <strong>${esc(wh.size)}</strong> used tyres in stock with ≥${minPct}% tread. Lower the tread % filter or switch this wheel to New Tyre / Cash Buyback.</div>`;
        $("usedRepPrice").value = Math.round(Number(wh.replacement_price_inr || 0));
        return;
      }

      const pairHtml = (sm.matched_pairs && sm.matched_pairs.length)
        ? `<div style="font-size:0.75rem;color:#86efac;margin-bottom:6px;">Matched Axle Pairs Available (±1mm): ${sm.matched_pairs.map((p) => esc(p.join(" + "))).join(", ")}</div>`
        : "";

      box.innerHTML = pairHtml + list.map((u) => {
        const selected = wh.used_stock_id === u.id ? "selected" : "";
        return `
          <div class="stock-option ${selected}" data-uid="${u.id}">
            <div>
              <strong>${esc(u.stock_tag)}</strong> — ${esc(u.brand)} ${esc(u.brand_model || "")}
              <span class="pill ok" style="margin-left:4px;">Grade ${esc(u.grade)}</span><br>
              <span style="color:var(--muted);font-size:0.74rem;">Tread: ${u.rem_life_pct}% (${u.min_mm}mm min) | DOT W${u.dot_week}/${u.dot_year} | ${esc(u.axle_restriction)}</span>
            </div>
            <div style="text-align:right;">
              <strong>${fmtINR(u.selling_price_inr)}</strong><br>
              <span style="font-size:0.72rem;color:#7dd3fc;">${selected ? "Selected" : "Tap to Pick"}</span>
            </div>
          </div>`;
      }).join("");

      box.querySelectorAll(".stock-option").forEach((el) => {
        el.addEventListener("click", () => {
          const uid = parseInt(el.dataset.uid, 10);
          const item = list.find((x) => x.id === uid);
          if (!item) return;
          wh.used_stock_id = item.id;
          wh.replacement_label = `USED [${item.stock_tag}] ${item.brand} ${item.brand_model || ""} (GRADE ${item.grade}, ${item.rem_life_pct}% TREAD)`.trim().toUpperCase();
          wh.replacement_price_inr = Number(item.selling_price_inr || 0);
          wh.replacement_cost_inr = Number(item.buyback_cost_inr || 0);
          $("usedRepPrice").value = Math.round(wh.replacement_price_inr);
          renderWheelReplacementPicker(wh);
          renderBillingSummary();
        });
      });

      $("usedRepPrice").value = Math.round(Number(wh.replacement_price_inr || 0));
    }
  }

  // ==================== 3. CONSOLIDATED MULTI-WHEEL BILLING ====================
  function buildLiveBillPreview() {
    const pairCounts = computePairCounts();
    let totalRep = 0, totalCred = 0, totalProfit = 0, totalEpr = 0;
    const lines = [];

    Object.values(state.wheels).forEach((wh) => {
      if (!wh.evaluation) return;
      const ev = wh.evaluation;
      const intake = ev.intake || {};
      const credit = getWheelEffectiveCredit(wh, pairCounts);
      const repPrice = (wh.intent === "NEW" || wh.intent === "USED") ? Math.round(Number(wh.replacement_price_inr || 0)) : 0;
      const repCost = (wh.intent === "NEW" || wh.intent === "USED")
        ? Math.round(Number(wh.replacement_cost_inr || (wh.intent === "NEW" ? repPrice * 0.84 : repPrice * 0.74)))
        : 0;

      const repMargin = (wh.intent === "NEW" || wh.intent === "USED") ? (repPrice - repCost) : 0;
      const casingVal = wh.intent !== "INSPECT_ONLY" ? Number(intake.used_selling_price_inr || 0) : 0;
      const casingMargin = wh.intent !== "INSPECT_ONLY" ? (casingVal - credit) : 0;
      const lineProfit = Math.round(repMargin + casingMargin);
      const lineNet = repPrice - credit;

      totalRep += repPrice;
      totalCred += credit;
      totalProfit += lineProfit;
      totalEpr += Number((ev.epr || {}).recoverable_rubber_kg || 0);

      const repLabel = wh.intent === "CASH_ONLY"
        ? "CASH BUYBACK ONLY"
        : (wh.intent === "INSPECT_ONLY" ? "INSPECTION ONLY" : (wh.replacement_label || `${wh.intent} ${wh.size}`).toUpperCase());

      lines.push({
        wheel_position: wh.pos,
        size: wh.size,
        category: ev.category,
        brand: (wh.brand || "UNKNOWN").toUpperCase(),
        brand_model: (wh.brand_model || "").toUpperCase(),
        intent: wh.intent,
        inner_mm: wh.inner_mm,
        center_mm: wh.center_mm,
        outer_mm: wh.outer_mm,
        min_mm: ev.min_mm,
        rem_life_pct: ev.rem_life_pct,
        dot_week: wh.dot_week,
        dot_year: wh.dot_year,
        age_years: ev.age_years,
        safety_status: (ev.diagnostics || {}).safety_status || "-",
        primary_diagnosis: (ev.diagnostics || {}).primary_diagnosis || "-",
        all_diagnoses: (ev.diagnostics || {}).all_diagnoses || [],
        fraud_flags: ev.fraud_flags || [],
        recommended_route: ev.recommended_route || "",
        base_formula_quote: ev.base_formula_quote || 0,
        ml_residual: ev.ml_residual || 0,
        waterfall: ev.waterfall || [],
        epr: ev.epr || {},
        intake_status: wh.intent !== "INSPECT_ONLY" ? (intake.status || "SCRAP_BIN") : "NOT_TRADED",
        intake_grade: wh.intent !== "INSPECT_ONLY" ? (intake.grade || "-") : "-",
        intake_reason: intake.status_reason || "",
        incoming_stock_tag: "(Pending Finalize)",
        replacement_label: repLabel,
        outgoing_stock_ref: wh.used_stock_id ? `UT#${wh.used_stock_id}` : (wh.new_sku_id ? `SKU#${wh.new_sku_id}` : ""),
        replacement_price_inr: repPrice,
        replacement_cost_inr: repCost,
        trade_credit_inr: credit,
        expected_resale_inr: casingVal,
        line_net_inr: lineNet,
        est_line_profit_inr: lineProfit
      });
    });

    const net = totalRep - totalCred;
    return {
      bill_code: state.finalizedBill ? state.finalizedBill.bill_code : "DRAFT-ESTIMATE",
      created_at: state.finalizedBill ? state.finalizedBill.created_at : new Date().toISOString(),
      shop_name: $("shopNameInput").value.trim(),
      customer_name: $("custNameInput").value.trim(),
      customer_phone: $("custPhoneInput").value.trim(),
      vehicle_reg: $("vehicleRegInput").value.trim().toUpperCase(),
      vehicle_layout: $("vehicleLayoutSummary").textContent || state.vehicleGroup,
      total_replacement_inr: totalRep,
      total_trade_credit_inr: totalCred,
      net_settlement_inr: net,
      settlement_type: net > 0 ? "CUSTOMER_PAYS" : (net < 0 ? "SHOP_PAYOUT" : "EVEN_SWAP"),
      est_dealer_profit_inr: totalProfit,
      total_epr_kg: Number(totalEpr.toFixed(2)),
      line_items: lines,
      pairCounts
    };
  }

  function renderBillingSummary() {
    const b = buildLiveBillPreview();
    $("billSummaryBody").innerHTML = b.line_items.map((ln) => `
      <tr>
        <td><strong>${esc(ln.wheel_position)}</strong></td>
        <td>${esc(ln.size)}<br><span style="font-size:0.72rem;color:var(--muted);">${esc(ln.brand)} | ${ln.min_mm}mm → ${esc(ln.intake_status)}</span></td>
        <td>${esc(ln.replacement_label)}</td>
        <td class="num">${fmtINR(ln.replacement_price_inr)}</td>
        <td class="num pos">-${fmtINR(ln.trade_credit_inr)}</td>
        <td class="num"><strong>${fmtINR(ln.line_net_inr)}</strong></td>
      </tr>`).join("");

    $("billRepTotal").textContent = fmtINR(b.total_replacement_inr);
    $("billCreditTotal").textContent = fmtINR(b.total_trade_credit_inr);

    const bonusSizes = Object.entries(b.pairCounts).filter(([, c]) => c >= 2).map(([s, c]) => `${s} (×${c})`);
    $("billPairNote").textContent = bonusSizes.length
      ? `Matched Set Bonus Applied: ${bonusSizes.join(", ")}`
      : "Single / Mixed Sizes";

    if (b.net_settlement_inr > 0) {
      $("billNetLabel").textContent = "Net Payable by Customer";
      $("billNetTotal").textContent = fmtINR(b.net_settlement_inr);
    } else if (b.net_settlement_inr < 0) {
      $("billNetLabel").textContent = "Net Cash Payout to Customer";
      $("billNetTotal").textContent = fmtINR(Math.abs(b.net_settlement_inr));
    } else {
      $("billNetLabel").textContent = "Even Exchange";
      $("billNetTotal").textContent = "₹0";
    }
    $("billProfitSub").textContent = `Dealer Est. Margin: ${fmtINR(b.est_dealer_profit_inr)}`;
    resetFinalizeButtonUI();
  }

  async function finalizeBill() {
    if (state.billLocked || state.billSubmitting) return;

    const wheelsArr = Object.values(state.wheels).filter((w) => w.evaluation);
    if (!wheelsArr.length) {
      alert("Scan or add at least one wheel before finalizing.");
      return;
    }

    const expiredPick = wheelsArr.find((w) => {
      if (w.intent !== "NEW" || !w.new_sku_id) return false;
      const skus = ((w.stock_match || {}).new_stock) || [];
      const found = skus.find((x) => x.id === w.new_sku_id);
      return Boolean(found && found.is_expired_new);
    });
    if (expiredPick) {
      if (!confirm(`Warning: Wheel ${expiredPick.pos} has an EXPIRED (>5 yrs DOT) brand-new tyre batch selected. Proceed anyway?`)) {
        return;
      }
    }

    state.billSubmitting = true;
    const shopName = $("shopNameInput").value.trim();
    if (shopName) localStorage.setItem("atw_shop_name", shopName);

    $("btnFinalizeBill").disabled = true;
    $("btnFinalizeBill").innerHTML = `<span class="spinner spinner-dark"></span> Finalizing &amp; Updating...`;
    setAreaLoading("billLoadingOverlay", true);

    try {
      const payload = {
        shop_name: shopName,
        customer_name: $("custNameInput").value.trim(),
        customer_phone: $("custPhoneInput").value.trim(),
        vehicle_reg: $("vehicleRegInput").value.trim().toUpperCase(),
        vehicle_layout: $("vehicleLayoutSummary").textContent || state.vehicleGroup,
        default_intent: state.defaultIntent,
        wheels: wheelsArr.map((w) => ({
          wheel_position: w.pos,
          size: w.size.toUpperCase(),
          brand: (w.brand || "UNKNOWN").toUpperCase(),
          brand_model: (w.brand_model || "").toUpperCase(),
          inner_mm: w.inner_mm,
          center_mm: w.center_mm,
          outer_mm: w.outer_mm,
          dot_week: w.dot_week,
          dot_year: w.dot_year,
          wear_class: w.wear_class,
          defect_class: w.defect_class,
          internal_check: w.internal_check,
          intent: w.intent,
          custom_credit_inr: w.custom_credit_inr !== null && w.custom_credit_inr !== "" ? Number(w.custom_credit_inr) : null,
          new_sku_id: w.intent === "NEW" ? w.new_sku_id : null,
          used_stock_id: w.intent === "USED" ? w.used_stock_id : null,
          replacement_label: (w.replacement_label || "").toUpperCase(),
          replacement_price_inr: Number(w.replacement_price_inr || 0),
          replacement_cost_inr: Number(w.replacement_cost_inr || 0),
          scale_calibrated: Boolean(w.photo_metrics && w.photo_metrics.scale_calibrated),
          evaluation: w.evaluation
        }))
      };

      const res = await fetch("/api/bills/finalize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Bill finalization failed");

      data.bill.shop_name = shopName || data.bill.shop_name;
      data.bill.customer_name = $("custNameInput").value.trim() || data.bill.customer_name;

      state.finalizedBill = data.bill;
      state.billLocked = true;
      $("billStatusPill").className = "pill ok";
      $("billStatusPill").textContent = `Saved & Locked: ${data.bill.bill_code}`;

      const tags = (data.bill.line_items || [])
        .filter((l) => l.incoming_stock_tag)
        .map((l) => `${l.wheel_position}→${l.incoming_stock_tag} (${l.intake_status})`);
      $("billSavedBanner").classList.remove("hidden");
      $("billSavedBanner").innerHTML =
        `<strong>Bill ${esc(data.bill.bill_code)} Finalized &amp; Inventory Updated (Locked against duplicate updates)</strong><br>` +
        (tags.length ? `Incoming Stock Tagged: ${esc(tags.join(" | "))}` : "Inspection recorded.");
    } catch (err) {
      alert("Error finalizing bill: " + err.message);
    } finally {
      state.billSubmitting = false;
      setAreaLoading("billLoadingOverlay", false);
      resetFinalizeButtonUI();
    }
  }

  // ==================== 4. DUAL PLAIN B&W A4 PRINTOUT + POST-PRINT CONFIRM ====================
  function openPrintModal(billObj, fromHistory) {
    state.printFromHistory = Boolean(fromHistory);
    state.printTargetBill = billObj || state.finalizedBill || buildLiveBillPreview();
    $("printModal").classList.remove("hidden");
  }

  function showPostPrintPromptIfNeeded() {
    if (!state.awaitingPostPrintPrompt) return;
    state.awaitingPostPrintPrompt = false;
    if (state.printFromHistory) return;

    const code = state.finalizedBill ? state.finalizedBill.bill_code : "this draft";
    $("nextJobModalText").textContent = state.billLocked
      ? `Bill ${code} is saved and printed. Can we close this vehicle and clear the screen for the next one?`
      : "Printout finished (note: you have not clicked 'Finalize Bill & Update Inventory' yet). Do you want to close this screen and start the next vehicle?";
    $("nextJobModal").classList.remove("hidden");
  }

  function renderAndPrintA4(copyType) {
    const b = state.printTargetBill;
    if (!b) return;
    $("printModal").classList.add("hidden");

    const isDealer = copyType === "DEALER";
    const lines = b.line_items || [];
    const shop = b.shop_name || "Tyre Dealership & Inspection Center";
    const dt = new Date(b.created_at || Date.now()).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
    const netAbs = Math.abs(Number(b.net_settlement_inr || 0));
    const netHeading = b.settlement_type === "SHOP_PAYOUT"
      ? "NET CASH PAYOUT TO CUSTOMER"
      : (b.settlement_type === "EVEN_SWAP" ? "EVEN EXCHANGE SETTLEMENT" : "NET AMOUNT PAYABLE BY CUSTOMER");

    const itemsRowsHtml = lines.map((ln) => {
      if (isDealer) {
        return `
          <tr>
            <td><strong>${esc(ln.wheel_position)}</strong></td>
            <td>${esc(ln.size)} (${esc(ln.brand)})<br>I/C/O: ${ln.inner_mm}/${ln.center_mm}/${ln.outer_mm}mm | DOT W${ln.dot_week}/${ln.dot_year}</td>
            <td><strong>${esc(ln.incoming_stock_tag || "-")}</strong> → ${esc(ln.intake_status)} (${esc(ln.intake_grade)})<br>Resale Est: ${fmtINR(ln.expected_resale_inr)}</td>
            <td>${esc(ln.replacement_label)} ${ln.outgoing_stock_ref ? "[" + esc(ln.outgoing_stock_ref) + "]" : ""}<br>Cost: ${fmtINR(ln.replacement_cost_inr)}</td>
            <td class="num">${fmtINR(ln.replacement_price_inr)}</td>
            <td class="num">-${fmtINR(ln.trade_credit_inr)}</td>
            <td class="num"><strong>${fmtINR(ln.est_line_profit_inr)}</strong></td>
          </tr>`;
      }
      return `
        <tr>
          <td><strong>${esc(ln.wheel_position)}</strong></td>
          <td>${esc(ln.size)} (${esc(ln.brand)})</td>
          <td>${ln.min_mm} mm (${ln.rem_life_pct}% left)<br>${esc(ln.safety_status)}</td>
          <td>${esc(ln.replacement_label)}</td>
          <td class="num">${fmtINR(ln.replacement_price_inr)}</td>
          <td class="num">-${fmtINR(ln.trade_credit_inr)}</td>
          <td class="num"><strong>${fmtINR(ln.line_net_inr)}</strong></td>
        </tr>`;
    }).join("");

    const diagHtml = lines.map((ln) => {
      const fraudTxt = isDealer && ln.fraud_flags && ln.fraud_flags.length
        ? `<br><strong>Fraud/Tampering Flags:</strong> ${esc(ln.fraud_flags.join("; "))}`
        : "";
      const mlTxt = isDealer
        ? ` | Base: ${fmtINR(ln.base_formula_quote)} | CV ML Residual: ${fmtINR(ln.ml_residual)}`
        : "";
      return `<li><strong>${esc(ln.wheel_position)} (${esc(ln.size)}):</strong> ${esc(ln.primary_diagnosis)}${mlTxt}${fraudTxt}</li>`;
    }).join("");

    const dealerProfitBlock = isDealer
      ? `<div class="p-section">
          <div class="p-section-title">Dealer Internal Margin &amp; CPCB Schedule IX Audit</div>
          <div class="p-grid">
            <div class="p-box"><div class="p-lbl">Total Replacement Sales</div><div class="p-val">${fmtINR(b.total_replacement_inr)}</div></div>
            <div class="p-box"><div class="p-lbl">Total Trade Credit Out</div><div class="p-val">${fmtINR(b.total_trade_credit_inr)}</div></div>
            <div class="p-box"><div class="p-lbl">Est. Total Gross Profit</div><div class="p-val">${fmtINR(b.est_dealer_profit_inr)}</div></div>
            <div class="p-box"><div class="p-lbl">CPCB EPR Elastomer Mass</div><div class="p-val">${b.total_epr_kg || 0} kg</div></div>
          </div>
        </div>`
      : `<div class="p-section">
          <div class="p-section-title">Responsible Tyre Recycling &amp; CPCB EPR Notice</div>
          <div class="p-box" style="font-size:8.4pt;">
            All end-of-life tyres collected under this invoice are routed through CPCB Hazardous &amp; Other Wastes (Schedule IX) compliant reuse, retreading, or authorized recycling channels (${b.total_epr_kg || 0} kg recoverable rubber tracked).
          </div>
        </div>`;

    $("printSheet").innerHTML = `
      <div class="p-header">
        <div>
          <div class="p-copy-tag">${isDealer ? "DEALER COPY — INTERNAL AUDIT" : "CUSTOMER COPY — TRADE-IN INVOICE"}</div>
          <h1 class="p-title">${esc(shop)}</h1>
          <p class="p-sub">Tyre Inspection, Circular Trade-In Valuation &amp; Consolidated Settlement Bill</p>
        </div>
        <div class="p-meta">
          <div><strong>Bill No:</strong> ${esc(b.bill_code || "DRAFT")}</div>
          <div><strong>Date:</strong> ${esc(dt)}</div>
          <div><strong>Vehicle:</strong> ${esc(b.vehicle_layout || "-")} ${b.vehicle_reg ? "(" + esc(b.vehicle_reg) + ")" : ""}</div>
        </div>
      </div>

      <div class="p-grid" style="margin-bottom:8px;">
        <div class="p-box"><div class="p-lbl">Customer Name</div><div class="p-val">${esc(b.customer_name || "Walk-In Customer")}</div></div>
        <div class="p-box"><div class="p-lbl">Contact Phone</div><div class="p-val">${esc(b.customer_phone || "-")}</div></div>
        <div class="p-box"><div class="p-lbl">Wheels Inspected</div><div class="p-val">${lines.length} Position(s)</div></div>
        <div class="p-box"><div class="p-lbl">Vehicle Reg No.</div><div class="p-val">${esc(b.vehicle_reg || "-")}</div></div>
      </div>

      <div class="p-banner">
        <div>
          <div class="p-lbl">${netHeading}</div>
          <div class="p-big">${fmtINR(netAbs)}</div>
        </div>
        <div style="text-align:right;font-size:8.8pt;">
          <div>Replacement Subtotal: <strong>${fmtINR(b.total_replacement_inr)}</strong></div>
          <div>Old Tyre Trade-In Credit: <strong>-${fmtINR(b.total_trade_credit_inr)}</strong></div>
        </div>
      </div>

      <div class="p-section">
        <div class="p-section-title">${isDealer ? "1. Itemized Wheels, Stock Routing &amp; Margin Audit" : "1. Itemized Tyre Inspection &amp; Billing"}</div>
        <table class="p-table">
          <thead>
            ${isDealer
              ? '<tr><th>Pos</th><th>Old Tyre &amp; 3-Zone Depth</th><th>Incoming Stock Route</th><th>Outgoing Replacement</th><th class="num">Sell ₹</th><th class="num">Credit ₹</th><th class="num">Profit ₹</th></tr>'
              : '<tr><th>Pos</th><th>Inspected Tyre</th><th>Tread &amp; Safety</th><th>Selected Replacement</th><th class="num">Price ₹</th><th class="num">Credit ₹</th><th class="num">Net ₹</th></tr>'}
          </thead>
          <tbody>${itemsRowsHtml}</tbody>
        </table>
      </div>

      <div class="p-section">
        <div class="p-section-title">2. Mechanical Chassis &amp; Wear Inspection Notes</div>
        <ul style="margin:3px 0 0 16px;padding:0;font-size:8.5pt;">${diagHtml}</ul>
      </div>

      ${dealerProfitBlock}

      <div class="p-sign-grid">
        <div><div class="p-sign-line">${isDealer ? "Inspector / Technician Sign" : "Customer Signature"}</div></div>
        <div><div class="p-sign-line">Authorized Dealer Signature</div></div>
        <div><div class="p-sign-line">${isDealer ? "Payment Mode (Cash / UPI / Card)" : "Received / Settled Amount"}</div></div>
      </div>

      <div class="p-foot">
        <span>AI Tyre Worth Analyzer Dealer OS — ${isDealer ? "CONFIDENTIAL INTERNAL COPY" : "Thank you for choosing safe &amp; circular tyre care."}</span>
        <span>${esc(b.bill_code || "DRAFT")} | ${esc(dt)}</span>
      </div>
    `;

    state.awaitingPostPrintPrompt = !state.printFromHistory;
    window.print();
    setTimeout(() => {
      if (state.awaitingPostPrintPrompt && document.visibilityState === "visible") {
        showPostPrintPromptIfNeeded();
      }
    }, 1200);
  }

  window.addEventListener("afterprint", showPostPrintPromptIfNeeded);

  // ==================== 5. LIVE AI-GATED CAMERA & PHOTO UPLOAD ====================
  async function startCamera() {
    stopCamera();
    try {
      state.treadBlob = null;
      state.sidewallBlob = null;
      state.scanPass = "tread";
      state.steadyFrames = 0;
      state.prevFrameData = null;
      $("treadPreview").style.display = "none";
      $("sidewallPreview").style.display = "none";
      $("treadStatusText").textContent = "Tread Frame: Scanning...";
      $("sidewallStatusText").textContent = "Sidewall Frame: Waiting for Pass 1";

      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false
      });
      state.stream = stream;
      const video = $("videoEl");
      video.srcObject = stream;
      await video.play();

      const [track] = stream.getVideoTracks();
      state.videoTrack = track;
      const caps = track.getCapabilities ? track.getCapabilities() : {};
      if (caps.torch) {
        $("btnTorch").classList.remove("hidden");
        await setTorch(true);
      }

      state.scanning = true;
      $("btnStartScan").classList.add("hidden");
      $("btnManualSnap").classList.remove("hidden");
      $("btnStopScan").classList.remove("hidden");
      $("btnSkipSidewall").classList.add("hidden");
      $("passBadge").textContent = "Pass 1/2: Tread Grooves";
      $("scanStateBadge").textContent = "Scanning Live";
      $("hudMessage").textContent = `Aim at ${state.activeWheelPos} tread grooves — hold steady to auto-lock`;

      runLocalFrameLoop();
    } catch (_) {
      $("hudMessage").textContent = "Camera unavailable or denied. Tap Upload Photos or enter values manually.";
    }
  }

  async function setTorch(on) {
    if (!state.videoTrack) return;
    try {
      await state.videoTrack.applyConstraints({ advanced: [{ torch: on }] });
      state.torchOn = on;
      $("btnTorch").textContent = on ? "Torch: On" : "Torch: Off";
    } catch (_) {}
  }

  function stopCamera() {
    state.scanning = false;
    if (state.scanLoopId) { clearTimeout(state.scanLoopId); state.scanLoopId = null; }
    if (state.stream) {
      state.stream.getTracks().forEach((t) => t.stop());
      state.stream = null;
      state.videoTrack = null;
    }
    state.torchOn = false;
    $("btnStartScan").classList.remove("hidden");
    $("btnTorch").classList.add("hidden");
    $("btnManualSnap").classList.add("hidden");
    $("btnSkipSidewall").classList.add("hidden");
    $("btnStopScan").classList.add("hidden");
    $("reticleEl").className = "reticle";
  }

  function computeLocalQuality(video) {
    const canvas = $("workCanvas");
    const w = 160, h = 120;
    canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(video, 0, 0, w, h);
    const img = ctx.getImageData(0, 0, w, h).data;

    const gray = new Float32Array(w * h);
    let lumSum = 0;
    for (let i = 0, p = 0; i < gray.length; i++, p += 4) {
      const g = 0.299 * img[p] + 0.587 * img[p + 1] + 0.114 * img[p + 2];
      gray[i] = g;
      lumSum += g;
    }
    const brightness = lumSum / gray.length;

    let lapSum = 0, lapSq = 0, cnt = 0;
    for (let y = 12; y < h - 12; y++) {
      for (let x = 16; x < w - 16; x++) {
        const idx = y * w + x;
        const lap = (4 * gray[idx]) - gray[idx - 1] - gray[idx + 1] - gray[idx - w] - gray[idx + w];
        lapSum += lap; lapSq += lap * lap; cnt++;
      }
    }
    const meanLap = lapSum / cnt;
    const sharpness = (lapSq / cnt) - (meanLap * meanLap);

    let motion = 99;
    if (state.prevFrameData && state.prevFrameData.length === gray.length) {
      let diffSum = 0;
      for (let i = 0; i < gray.length; i += 4) diffSum += Math.abs(gray[i] - state.prevFrameData[i]);
      motion = diffSum / (gray.length / 4);
    }
    state.prevFrameData = gray;
    return { sharpness, brightness, motion };
  }

  function captureFullFrameBlob() {
    return new Promise((resolve) => {
      const video = $("videoEl");
      const canvas = document.createElement("canvas");
      const scale = Math.min(1, 1400 / Math.max(video.videoWidth || 1, video.videoHeight || 1));
      canvas.width = Math.round((video.videoWidth || 640) * scale);
      canvas.height = Math.round((video.videoHeight || 480) * scale);
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      canvas.toBlob((blob) => resolve(blob), "image/jpeg", 0.9);
    });
  }

  function runLocalFrameLoop() {
    if (!state.scanning) return;
    const video = $("videoEl");
    if (video.readyState >= 2) {
      const q = computeLocalQuality(video);
      $("fpsBadge").textContent = `Focus: ${Math.round(q.sharpness)} | Light: ${Math.round(q.brightness)}`;
      const isSharp = q.sharpness >= 38;
      const isLit = q.brightness >= 34 && q.brightness <= 238;
      const isSteady = q.motion <= 8.5;

      if (!isLit) {
        state.steadyFrames = 0; $("reticleEl").className = "reticle";
        if (!state.gateInFlight) $("hudMessage").textContent = q.brightness < 34 ? "Too dark — tap Torch or move to light" : "Glare — tilt phone slightly";
      } else if (!isSharp) {
        state.steadyFrames = 0; $("reticleEl").className = "reticle";
        if (!state.gateInFlight) $("hudMessage").textContent = "Focusing... pull back 5–10 cm";
      } else if (!isSteady) {
        state.steadyFrames = Math.max(0, state.steadyFrames - 1); $("reticleEl").className = "reticle amber";
        if (!state.gateInFlight) $("hudMessage").textContent = "Hold steady...";
      } else {
        state.steadyFrames++; $("reticleEl").className = "reticle amber";
        if (state.steadyFrames >= 5 && !state.gateInFlight && (Date.now() - state.lastGateTs) >= 1700) {
          triggerServerGate();
        }
      }
    }
    state.scanLoopId = setTimeout(runLocalFrameLoop, 70);
  }

  async function triggerServerGate() {
    state.gateInFlight = true;
    state.lastGateTs = Date.now();
    $("hudMessage").innerHTML = `<span class="spinner"></span> ${state.scanPass === "tread" ? "AI verifying tread grooves..." : "AI reading embossed sidewall size..."}`;

    try {
      const blob = await captureFullFrameBlob();
      if (!blob) return;
      const fd = new FormData();
      fd.append("file", blob, `${state.scanPass}.jpg`);
      fd.append("scan_pass", state.scanPass);
      fd.append("detect_coin", $("coinToggle").checked ? "true" : "false");

      const res = await fetch("/api/gate", { method: "POST", body: fd });
      const data = await res.json();
      if (!state.scanning) return;

      if (data.ok) {
        lockCurrentPass(blob, data.detected_size_preview || "");
      } else {
        state.steadyFrames = 0;
        $("reticleEl").className = "reticle";
        $("hudMessage").textContent = data.feedback || "Adjust angle slightly and hold steady";
      }
    } catch (_) {
      $("hudMessage").textContent = "Network check delayed — hold steady";
    } finally {
      state.gateInFlight = false;
    }
  }

  function showPreview(imgEl, blob) {
    imgEl.src = URL.createObjectURL(blob);
    imgEl.style.display = "block";
  }

  async function lockCurrentPass(blob, sizePreview) {
    if (navigator.vibrate) navigator.vibrate(120);
    $("reticleEl").className = "reticle green";

    if (state.scanPass === "tread") {
      state.treadBlob = blob;
      showPreview($("treadPreview"), blob);
      $("treadStatusText").textContent = "Tread Frame: Locked OK";
      state.scanPass = "sidewall";
      state.steadyFrames = 0;
      $("passBadge").textContent = "Pass 2/2: Sidewall Size & DOT";
      $("btnSkipSidewall").classList.remove("hidden");
      $("hudMessage").textContent = "Tread OK! Move close to SIDEWALL size numbers (or tap Skip Sidewall)";
    } else {
      state.sidewallBlob = blob;
      showPreview($("sidewallPreview"), blob);
      $("sidewallStatusText").textContent = sizePreview ? `Sidewall OK (${sizePreview})` : "Sidewall: Locked OK";
      $("hudMessage").innerHTML = `<span class="spinner"></span> Analyzing wheel with Gemini Vision...`;
      stopCamera();
      await runFullPhotoInspection(state.treadBlob, state.sidewallBlob);
    }
  }

  async function runFullPhotoInspection(treadBlob, sidewallBlob) {
    const pos = state.activeWheelPos;
    if (!pos) return;
    const wh = ensureWheelObject(pos);

    $("scanStateBadge").innerHTML = `<span class="spinner" style="width:11px;height:11px;border-width:2px;"></span> Analyzing`;
    $("aiInspectionBox").classList.remove("hidden");
    $("aiInspectionBox").className = "alert info";
    $("aiInspectionBox").innerHTML = `<span class="inline-loader"><span class="spinner"></span> Running OpenCV CLAHE sidewall enhancement &amp; Gemini Vision for ${esc(pos)}...</span>`;
    setAreaLoading(
      "scannerLoadingOverlay",
      true,
      `Analyzing ${pos} Tyre Photos...`,
      sidewallBlob
        ? "Boosting embossed sidewall contrast (CLAHE) + reading size, DOT & 3-zone tread depths"
        : "Measuring 3-zone tread groove depths & wear pattern"
    );

    try {
      const fd = new FormData();
      fd.append("tread_file", treadBlob, "tread.jpg");
      if (sidewallBlob) fd.append("sidewall_file", sidewallBlob, "sidewall.jpg");
      fd.append("coin_present", $("coinToggle").checked ? "true" : "false");
      fd.append("vehicle_group", state.vehicleGroup);
      fd.append("wheel_position", pos);

      const res = await fetch("/api/inspect", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Inspection failed");

      const ai = data.ai;
      const pm = data.photo_metrics;
      wh.ai_result = ai;
      wh.photo_metrics = pm;
      wh.scanned = true;

      const sizeReadOk = Boolean(ai.size && ai.size_confidence !== "Unreadable");
      if (sizeReadOk) {
        wh.size = String(ai.size).toUpperCase();
        $("sizeInput").classList.remove("needs-check");
      } else {
        $("sizeInput").classList.add("needs-check");
      }

      if (ai.brand_tier) wh.brand_tier = ai.brand_tier;
      if (ai.brand_name && ai.brand_name !== "UNKNOWN") wh.brand = String(ai.brand_name).toUpperCase();
      if (ai.brand_model) wh.brand_model = String(ai.brand_model).toUpperCase();
      if (typeof ai.inner_mm === "number") wh.inner_mm = Number(ai.inner_mm.toFixed(1));
      if (typeof ai.center_mm === "number") wh.center_mm = Number(ai.center_mm.toFixed(1));
      if (typeof ai.outer_mm === "number") wh.outer_mm = Number(ai.outer_mm.toFixed(1));
      if (ai.dot_week) wh.dot_week = ai.dot_week;
      if (ai.dot_year) wh.dot_year = ai.dot_year;
      if (ai.wear_class) wh.wear_class = ai.wear_class;
      if (ai.defect_class) wh.defect_class = ai.defect_class;

      loadWheelIntoEditor(wh);

      const coinTxt = pm.scale_calibrated ? ` | ₹5 Coin Calibrated (${pm.px_per_mm} px/mm)` : "";
      if (sizeReadOk) {
        $("aiInspectionBox").className = "alert success";
        $("aiInspectionBox").innerHTML =
          `<strong>${esc(pos)} Scanned (${esc(ai.confidence || "Medium")} via ${esc(ai.model_used || "Gemini")})</strong><br>` +
          `Sidewall Size Read: <strong>${esc(wh.size)}</strong> | Sharpness: ${pm.sharpness}${esc(coinTxt)}<br>` +
          `${esc(ai.inspection_notes || "")}`;
      } else {
        $("aiInspectionBox").className = "alert warn";
        $("aiInspectionBox").innerHTML =
          `<strong>Tread Measured — Please Verify Tyre Size Below</strong><br>` +
          `Sidewall numbers were too faint/dark to read with certainty (no size guessed). Enter or confirm the exact tyre size in Section 2 and tap <em>Update Valuation</em>.<br>` +
          `${esc(ai.inspection_notes || "")}`;
      }
      $("scanStateBadge").textContent = "Locked";

      setAreaLoading("scannerLoadingOverlay", false);
      await evaluateWheel(pos);

      $("postScanPromptText").textContent = sizeReadOk
        ? `${pos} (${wh.size}) locked! Scan another wheel or complete scan?`
        : `${pos} tread locked (verify size below). Scan another wheel or complete scan?`;
      $("postScanPrompt").classList.remove("hidden");
    } catch (err) {
      $("aiInspectionBox").className = "alert danger";
      $("aiInspectionBox").textContent = `AI Inspection Error: ${err.message}`;
      $("scanStateBadge").textContent = "Error";
    } finally {
      setAreaLoading("scannerLoadingOverlay", false);
    }
  }

  // ==================== 6. UNIFIED SHOP INVENTORY TAB ====================
  async function loadShopInventory() {
    setAreaLoading("invLoadingOverlay", true);
    try {
      const [newRes, usedRes, billsRes] = await Promise.all([
        fetch("/api/inventory/new"),
        fetch("/api/inventory/used"),
        fetch("/api/bills?limit=30")
      ]);
      const newData = await newRes.json();
      const usedData = await usedRes.json();
      const billsData = await billsRes.json();

      state.newStockRows = newData.rows || [];
      state.usedStockCache = usedData || { rows: [], counts: {}, sweep: {} };
      state.recentBills = billsData.rows || [];

      const c = state.usedStockCache.counts || {};
      $("cntNew").textContent = newData.total_units || 0;
      $("cntUsed").textContent = c.IN_STOCK || 0;
      $("cntRetread").textContent = c.RETREAD_QUEUE || 0;
      $("cntScrap").textContent = c.SCRAP_BIN || 0;

      const sw = state.usedStockCache.sweep || {};
      $("invSweepPill").textContent = sw.expired_moved > 0
        ? `Auto-Sweeper moved ${sw.expired_moved} expired to Scrap`
        : `Shelf-Life Sweeper OK (${sw.checked || 0} checked)`;

      renderInventorySubView();
    } catch (_) {
      $("newStockBody").innerHTML = '<tr><td colspan="8">Could not load inventory.</td></tr>';
    } finally {
      setAreaLoading("invLoadingOverlay", false);
    }
  }

  function renderInventorySubView() {
    const mode = state.invSubTab;
    $("invPaneNew").classList.toggle("hidden", mode !== "NEW");
    $("invPaneUsed").classList.toggle("hidden", !["IN_STOCK", "RETREAD_QUEUE", "SCRAP_BIN"].includes(mode));
    $("invPaneBills").classList.toggle("hidden", mode !== "BILLS");

    if (mode === "NEW") {
      const rows = state.newStockRows;
      $("newStockBody").innerHTML = rows.length
        ? rows.map((r) => {
            const low = Number(r.qty_in_stock) <= Number(r.min_stock_alert || 2);
            const pCls = agingPillClass(r.aging_tier);
            const dotLabel = agingShortLabel(r);
            const sugPrice = Number(r.suggested_price_inr || 0);
            const curSell = Number(r.selling_price_inr || 0);
            const showSug = !r.is_expired_new && Number(r.suggested_discount_pct || 0) > 0 && sugPrice > 0 && sugPrice < curSell;
            const sugHtml = r.is_expired_new
              ? `<div style="font-size:0.7rem;color:#fca5a5;">Do not sell</div>`
              : (showSug
                ? `<div style="margin-top:3px;"><button class="btn btn-xs btn-amber" data-apply-id="${r.id}" data-apply-price="${sugPrice}">Use ${fmtINR(sugPrice)}</button></div>`
                : "");
            return `<tr>
              <td><strong>${esc(r.sku_code)}</strong></td>
              <td>${esc(r.size)}</td>
              <td>${esc(r.brand)} ${esc(r.model || "")}</td>
              <td><span class="pill ${pCls}" title="${esc(r.aging_badge || "")}">${esc(dotLabel)}</span></td>
              <td class="num"><span class="pill ${low ? "bad" : "ok"}">${r.qty_in_stock}</span></td>
              <td class="num">${fmtINR(r.dealer_cost_inr)}</td>
              <td class="num"><strong>${fmtINR(curSell)}</strong>${sugHtml}</td>
              <td>
                <button class="btn btn-sm" data-adj-id="${r.id}" data-delta="1">+1</button>
                <button class="btn btn-sm" data-adj-id="${r.id}" data-delta="-1">-1</button>
              </td>
            </tr>`;
          }).join("")
        : '<tr><td colspan="8">No brand-new tyres stocked yet. Use "+ Receive Brand-New Stock" above.</td></tr>';

      $("newStockBody").querySelectorAll("button[data-adj-id]").forEach((b) => {
        b.addEventListener("click", async () => {
          b.disabled = true;
          await fetch("/api/inventory/new/adjust", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ item_id: parseInt(b.dataset.adjId, 10), qty_delta: parseInt(b.dataset.delta, 10) })
          });
          await loadShopInventory();
        });
      });

      $("newStockBody").querySelectorAll("button[data-apply-id]").forEach((b) => {
        b.addEventListener("click", async () => {
          b.disabled = true;
          await fetch("/api/inventory/new/adjust", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              item_id: parseInt(b.dataset.applyId, 10),
              selling_price_inr: parseFloat(b.dataset.applyPrice)
            })
          });
          await loadShopInventory();
        });
      });
    } else if (["IN_STOCK", "RETREAD_QUEUE", "SCRAP_BIN"].includes(mode)) {
      const rows = (state.usedStockCache.rows || []).filter((r) => r.status === mode);
      $("usedStockBody").innerHTML = rows.length
        ? rows.map((r) => {
            const actionBtns = mode === "IN_STOCK"
              ? `<button class="btn btn-sm btn-green" data-uid="${r.id}" data-st="SOLD" data-pr="${r.selling_price_inr}">Sell</button>
                 <button class="btn btn-sm btn-danger" data-uid="${r.id}" data-st="SCRAP_BIN">Scrap</button>`
              : (mode === "RETREAD_QUEUE"
                ? `<button class="btn btn-sm btn-danger" data-uid="${r.id}" data-st="SCRAP_BIN">To Scrap</button>`
                : `<button class="btn btn-sm" data-uid="${r.id}" data-st="DISPATCHED_SCRAP">Dispatch CPCB</button>`);
            return `<tr>
              <td><strong>${esc(r.stock_tag)}</strong></td>
              <td><strong>${esc(r.size)}</strong><br><span style="font-size:0.74rem;color:var(--muted);">${esc(r.brand)} ${esc(r.brand_model || "")}</span></td>
              <td><span class="pill ${r.grade === "SCRAP" ? "bad" : (r.grade === "RETREAD" ? "warn" : "ok")}">${esc(r.grade)}</span> ${r.rem_life_pct}% (${r.min_mm}mm)</td>
              <td>W${r.dot_week}/${r.dot_year} (${r.age_years}y)<br><span style="font-size:0.72rem;color:var(--muted);">${esc(r.axle_restriction)}</span></td>
              <td class="num">${fmtINR(r.buyback_cost_inr)} / <strong>${fmtINR(r.selling_price_inr)}</strong></td>
              <td>${actionBtns}</td>
            </tr>`;
          }).join("")
        : `<tr><td colspan="6">No tyres currently in ${esc(mode)}.</td></tr>`;

      $("usedStockBody").querySelectorAll("button[data-uid]").forEach((b) => {
        b.addEventListener("click", async () => {
          b.disabled = true;
          await fetch("/api/inventory/used/status", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              item_id: parseInt(b.dataset.uid, 10),
              new_status: b.dataset.st,
              sold_price_inr: b.dataset.pr ? Number(b.dataset.pr) : null,
              reason: `Manual ${b.dataset.st} from Inventory tab`
            })
          });
          await loadShopInventory();
        });
      });
    } else if (mode === "BILLS") {
      const bills = state.recentBills;
      $("recentBillsBody").innerHTML = bills.length
        ? bills.map((b, idx) => `
            <tr>
              <td><strong>${esc(b.bill_code)}</strong></td>
              <td>${esc(String(b.created_at || "").slice(0, 10))}</td>
              <td>${esc(b.vehicle_layout)} ${b.vehicle_reg ? "(" + esc(b.vehicle_reg) + ")" : ""}<br><span style="font-size:0.73rem;color:var(--muted);">${esc(b.customer_name || "Walk-In")}</span></td>
              <td class="num"><strong>${fmtINR(b.net_settlement_inr)}</strong></td>
              <td class="num pos">${fmtINR(b.est_dealer_profit_inr)}</td>
              <td><button class="btn btn-sm btn-primary" data-bidx="${idx}">Print A4</button></td>
            </tr>`).join("")
        : '<tr><td colspan="6">No finalized bills yet.</td></tr>';

      $("recentBillsBody").querySelectorAll("button[data-bidx]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const b = state.recentBills[parseInt(btn.dataset.bidx, 10)];
          if (b) openPrintModal(b, true);
        });
      });
    }
  }

  async function runWalkinSearch() {
    const sz = $("invSearchSize").value.trim().toUpperCase();
    if (!sz) return;
    const minT = $("invSearchMinTread").value;
    const box = $("walkinMatchBox");
    box.classList.remove("hidden");
    box.innerHTML = `<div class="alert info"><span class="inline-loader"><span class="spinner"></span> Searching exact stock for ${esc(sz)}...</span></div>`;

    try {
      const res = await fetch(`/api/inventory/match?size=${encodeURIComponent(sz)}&min_tread_pct=${encodeURIComponent(minT)}`);
      const d = await res.json();
      const newHtml = (d.new_stock || []).length
        ? d.new_stock.map((s) => {
            const ageNote = s.is_expired_new
              ? ` | <strong style="color:#fca5a5;">${esc(s.aging_badge)}</strong>`
              : (Number(s.suggested_discount_pct || 0) > 0
                ? ` | <span style="color:#fde68a;">${esc(s.aging_badge)} (Sug: ${fmtINR(s.suggested_price_inr)})</span>`
                : ` | DOT ${esc(s.dot_year)} Fresh`);
            return `<li><strong>[${esc(s.sku_code)}] ${esc(s.brand)} ${esc(s.model || "")}</strong> — Qty: ${s.qty_in_stock} | Counter Price: <strong>${fmtINR(s.selling_price_inr)}</strong>${ageNote}</li>`;
          }).join("")
        : "<li>No brand-new tyres in exact stock.</li>";
      const usedHtml = (d.used_stock || []).length
        ? d.used_stock.map((u) => `<li><strong>[${esc(u.stock_tag)}] ${esc(u.brand)} ${esc(u.brand_model || "")}</strong> — Grade ${esc(u.grade)} | ${u.rem_life_pct}% (${u.min_mm}mm) | DOT W${u.dot_week}/${u.dot_year} | Sell: <strong>${fmtINR(u.selling_price_inr)}</strong></li>`).join("")
        : `<li>No safe used tyres in exact stock with ≥${minT}% tread.</li>`;
      const pairNote = (d.matched_pairs || []).length
        ? `<div style="margin-top:4px;color:#86efac;font-size:0.78rem;">Matched Used Axle Pairs (±1mm): ${d.matched_pairs.map((p) => esc(p.join(" + "))).join(", ")}</div>`
        : "";

      box.innerHTML = `
        <div class="alert success" style="margin-bottom:0;">
          <strong>Exact Stock Results for ${esc(d.canonical_size)}</strong>
          <div style="margin-top:6px;"><u>Brand-New In Stock — FIFO Order (${(d.new_stock || []).length}):</u><ul class="diag-list">${newHtml}</ul></div>
          <div style="margin-top:6px;"><u>Used Stock ≥${minT}% Tread (${(d.used_stock || []).length}):</u><ul class="diag-list">${usedHtml}</ul>${pairNote}</div>
        </div>`;
    } catch (_) {
      box.innerHTML = `<div class="alert danger">Search error.</div>`;
    }
  }

  // ==================== 7. LIVE MARKET PRICE COMPARISON & DUAL-DATE MENU ====================
  function renderMarketDateCalendar() {
    const mc = state.marketCompare;
    const y = mc.calYear, m = mc.calMonth;
    $("calMonthLabel").textContent = `${MONTHS_LONG[m]} ${y}`;
    $("slotDateAVal").textContent = fmtShortDate(mc.draftA, mc.todayIso);
    $("slotDateBVal").textContent = fmtShortDate(mc.draftB, mc.todayIso);
    $("slotDateA").classList.toggle("active", mc.activeSlot === "A");
    $("slotDateB").classList.toggle("active", mc.activeSlot === "B");

    const rangeLow = mc.draftA <= mc.draftB ? mc.draftA : mc.draftB;
    const rangeHigh = mc.draftA <= mc.draftB ? mc.draftB : mc.draftA;

    const firstDow = new Date(Date.UTC(y, m, 1)).getUTCDay();
    const daysInMonth = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();

    const dows = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
    let html = dows.map((d) => `<div class="cal-dow">${d}</div>`).join("");
    for (let i = 0; i < firstDow; i++) html += `<div></div>`;

    for (let day = 1; day <= daysInMonth; day++) {
      const iso = partsToIso(y, m, day);
      const isFuture = mc.todayIso && iso > mc.todayIso;
      const isSel = iso === mc.draftA || iso === mc.draftB;
      const inRange = !isSel && iso > rangeLow && iso < rangeHigh;
      const isToday = iso === mc.todayIso;
      const hasData = mc.availableSet.has(iso);
      const cls = [
        "cal-day",
        isSel ? "selected" : "",
        inRange ? "in-range" : "",
        isToday ? "today-ring" : "",
        hasData ? "has-data" : ""
      ].filter(Boolean).join(" ");
      html += `<button type="button" class="${cls}" data-cal-iso="${iso}" ${isFuture ? "disabled" : ""}>${day}</button>`;
    }

    const grid = $("calGrid");
    grid.innerHTML = html;
    grid.querySelectorAll("button[data-cal-iso]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const picked = btn.dataset.calIso;
        if (mc.activeSlot === "A") {
          mc.draftA = picked;
        } else {
          mc.draftB = picked;
        }
        if (mc.draftA && mc.draftB && mc.draftA > mc.draftB) {
          const tmp = mc.draftA;
          mc.draftA = mc.draftB;
          mc.draftB = tmp;
        }
        document.querySelectorAll(".preset-btn").forEach((p) => p.classList.remove("active"));
        renderMarketDateCalendar();
      });
    });
  }

  function openMarketDateMenu() {
    const mc = state.marketCompare;
    const panel = $("marketDateMenu");
    const isHidden = panel.classList.contains("hidden");
    if (!isHidden) {
      panel.classList.add("hidden");
      return;
    }
    mc.draftA = mc.dateA;
    mc.draftB = mc.dateB;
    mc.activeSlot = "A";
    const pt = isoToParts(mc.draftB || mc.todayIso);
    if (pt) {
      mc.calYear = pt.y;
      mc.calMonth = pt.m;
    }
    panel.classList.remove("hidden");
    renderMarketDateCalendar();
  }

  async function loadMarket(dateA, dateB) {
    setAreaLoading("marketLoadingOverlay", true);
    const mc = state.marketCompare;
    try {
      const qs = new URLSearchParams();
      if (dateA) qs.set("date_a", dateA);
      if (dateB) qs.set("date_b", dateB);
      const qStr = qs.toString() ? `?${qs.toString()}` : "";
      const res = await fetch(`/api/market/compare${qStr}`);
      const data = await res.json();

      state.marketRows = data.rows || [];
      mc.dateA = data.date_a || "";
      mc.dateB = data.date_b || "";
      mc.todayIso = data.today_ist || mc.todayIso;
      mc.draftA = mc.dateA;
      mc.draftB = mc.dateB;
      mc.availableSet = new Set(data.available_dates || []);
      mc.summary = data.summary || { total: state.marketRows.length, increased: 0, decreased: 0, unchanged: 0, new_sizes: 0 };

      const lblA = fmtShortDate(mc.dateA, mc.todayIso);
      const lblB = fmtShortDate(mc.dateB, mc.todayIso);
      $("marketDateBtnLabel").textContent = `${lblA} → ${lblB}`;
      $("thDateA").textContent = `${lblA} ₹`;
      $("thDateB").textContent = `${lblB} ₹`;

      $("mktSumUp").textContent = `▲ ${mc.summary.increased || 0} Up`;
      $("mktSumDown").textContent = `▼ ${mc.summary.decreased || 0} Down`;
      $("mktSumFlat").textContent = `— ${mc.summary.unchanged || 0} Flat`;

      renderMarketTable();
    } catch (_) {
      $("marketTableBody").innerHTML = '<tr><td colspan="4">Could not load market comparison feed.</td></tr>';
    } finally {
      setAreaLoading("marketLoadingOverlay", false);
    }
  }

  function renderMarketTable() {
    const mc = state.marketCompare;
    const q = ($("marketSearch").value || "").toLowerCase().trim();

    let rows = state.marketRows.filter((r) => {
      if (mc.moversOnly && !(r.pct_change !== null && r.pct_change !== 0)) return false;
      if (!q) return true;
      return (
        String(r.size || "").toLowerCase().includes(q) ||
        String(r.category || "").toLowerCase().includes(q) ||
        String(r.price_source || "").toLowerCase().includes(q)
      );
    });

    const mode = mc.sortMode;
    rows = rows.slice().sort((a, b) => {
      if (mode === "UP_DESC") {
        const av = a.pct_change !== null ? a.pct_change : -9999;
        const bv = b.pct_change !== null ? b.pct_change : -9999;
        return bv - av || a.size.localeCompare(b.size);
      }
      if (mode === "DOWN_DESC") {
        const av = a.pct_change !== null ? a.pct_change : 9999;
        const bv = b.pct_change !== null ? b.pct_change : 9999;
        return av - bv || a.size.localeCompare(b.size);
      }
      if (mode === "SIZE_ASC") {
        return a.size.localeCompare(b.size);
      }
      if (mode === "PRICE_DESC") {
        return Number(b.price_b || 0) - Number(a.price_b || 0);
      }
      const aMoved = a.pct_change !== null && Math.abs(a.pct_change) > 0 ? 0 : 1;
      const bMoved = b.pct_change !== null && Math.abs(b.pct_change) > 0 ? 0 : 1;
      if (aMoved !== bMoved) return aMoved - bMoved;
      const aAbs = a.pct_change !== null ? Math.abs(a.pct_change) : -1;
      const bAbs = b.pct_change !== null ? Math.abs(b.pct_change) : -1;
      return bAbs - aAbs || a.size.localeCompare(b.size);
    });

    $("marketCountPill").textContent = `${rows.length} of ${state.marketRows.length} sizes`;
    $("marketTableBody").innerHTML = rows.length
      ? rows.map((r) => {
          const isWeb = String(r.price_source || "").toLowerCase().includes("web");
          const srcTag = isWeb
            ? `<span style="color:#7dd3fc;">Web</span>`
            : `<span style="color:var(--muted);">${esc(String(r.price_source || "Est").replace("AI_Model_", "").replace("Catalog_", ""))}</span>`;

          const pATxt = r.price_a !== null ? fmtINR(r.price_a) : "—";
          const pBTxt = r.price_b !== null ? fmtINR(r.price_b) : "—";
          const subA = r.date_a_actual && r.date_a_actual !== mc.dateA ? `<span class="sub-date">${esc(fmtTinyDate(r.date_a_actual))}</span>` : "";
          const subB = r.date_b_actual && r.date_b_actual !== mc.dateB ? `<span class="sub-date">${esc(fmtTinyDate(r.date_b_actual))}</span>` : "";

          let chgHtml = `<span class="chg-flat">0.0%</span>`;
          if (r.price_a === null && r.price_b !== null) {
            chgHtml = `<span class="pill info" style="font-size:0.68rem;padding:2px 6px;">NEW</span>`;
          } else if (r.pct_change !== null && r.pct_change > 0) {
            chgHtml = `<span class="chg-up">▲ +${r.pct_change.toFixed(1)}%</span><span class="sub-date chg-up">+${fmtINR(r.diff_inr)}</span>`;
          } else if (r.pct_change !== null && r.pct_change < 0) {
            chgHtml = `<span class="chg-down">▼ ${r.pct_change.toFixed(1)}%</span><span class="sub-date chg-down">-${fmtINR(Math.abs(r.diff_inr))}</span>`;
          }

          return `<tr>
            <td><strong>${esc(r.size)}</strong><br><span style="font-size:0.71rem;color:var(--muted);">${esc(r.category || "-")} • ${srcTag}</span></td>
            <td class="num">${pATxt}${subA}</td>
            <td class="num"><strong>${pBTxt}</strong>${subB}</td>
            <td class="num">${chgHtml}</td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="4">${mc.moversOnly ? "No price changes between these two dates. Tap 'Movers Only' to view all sizes." : "No matching sizes found."}</td></tr>`;
  }

  // ==================== 8. ACCURACY & ML TAB ====================
  function renderScatterSVG(containerEl, seriesList, xLabel, yLabel, unitPrefix, unitSuffix) {
    const allPts = seriesList.flatMap((s) => s.points);
    if (!allPts.length) {
      containerEl.innerHTML = `<div style="padding:22px 10px;text-align:center;color:#94a3b8;font-size:0.8rem;">Finalize bills or log ground-truth scans to populate this validation chart.</div>`;
      return;
    }
    const W = 520, H = 215, padL = 52, padR = 16, padT = 14, padB = 34;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    let maxVal = 1;
    allPts.forEach((p) => { maxVal = Math.max(maxVal, Number(p.x || 0), Number(p.y || 0)); });
    maxVal *= 1.1;
    const sx = (v) => padL + (Math.max(0, v) / maxVal) * plotW;
    const sy = (v) => padT + plotH - (Math.max(0, v) / maxVal) * plotH;

    let gridHtml = "";
    for (let i = 0; i <= 4; i++) {
      const val = (maxVal / 4) * i;
      const y = sy(val).toFixed(1), x = sx(val).toFixed(1);
      const lbl = unitPrefix ? `${unitPrefix}${Math.round(val)}` : `${val.toFixed(1)}${unitSuffix}`;
      gridHtml += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#1e293b" stroke-width="1" />`;
      gridHtml += `<text x="${padL - 6}" y="${Number(y) + 3}" text-anchor="end" fill="#94a3b8" font-size="9">${esc(lbl)}</text>`;
      gridHtml += `<text x="${x}" y="${H - 16}" text-anchor="middle" fill="#94a3b8" font-size="9">${esc(lbl)}</text>`;
    }
    const diag = `<line x1="${sx(0).toFixed(1)}" y1="${sy(0).toFixed(1)}" x2="${sx(maxVal).toFixed(1)}" y2="${sy(maxVal).toFixed(1)}" stroke="#64748b" stroke-dasharray="4 4" stroke-width="1.2" />`;
    let dotsHtml = "";
    seriesList.forEach((s) => s.points.forEach((p) => {
      dotsHtml += `<circle cx="${sx(p.x).toFixed(1)}" cy="${sy(p.y).toFixed(1)}" r="4.2" fill="${s.color}" fill-opacity="0.88" stroke="#0b1220" stroke-width="1"><title>${esc(p.tip || "")}</title></circle>`;
    }));

    containerEl.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">
      ${gridHtml}
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="#475569" stroke-width="1" />
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#475569" stroke-width="1" />
      ${diag}${dotsHtml}
      <text x="${padL + plotW / 2}" y="${H - 3}" text-anchor="middle" fill="#cbd5e1" font-size="10">${esc(xLabel)}</text>
      <text x="12" y="${padT + plotH / 2}" text-anchor="middle" fill="#cbd5e1" font-size="10" transform="rotate(-90 12 ${padT + plotH / 2})">${esc(yLabel)}</text>
    </svg>`;
  }

  async function loadAnalytics() {
    setAreaLoading("analyticsLoadingOverlay", true);
    try {
      const res = await fetch("/api/analytics");
      const d = await res.json();
      const ml = d.ml_status || {}, dm = d.depth_metrics || {}, fs = d.fleet_summary || {};
      updateMlHeaderPill(ml);

      $("anTotalScans").textContent = d.total_scans || 0;
      $("anDealerCount").textContent = `Dealer quotes: ${ml.samples || 0}/${ml.min_samples || 12}`;
      $("anBaseMae").textContent = ml.base_mae != null ? fmtINR(ml.base_mae) : "--";
      $("anBaseR2").textContent = `RMSE: ${ml.base_rmse != null ? fmtINR(ml.base_rmse) : "--"} | R²: ${ml.base_r2 ?? "--"}`;
      $("anMlMae").textContent = ml.cv_ml_mae != null ? fmtINR(ml.cv_ml_mae) : "--";
      $("anMlImp").textContent = ml.cv_ml_mae != null ? `${ml.improvement_pct >= 0 ? "+" : ""}${ml.improvement_pct}% vs Base` : `Need ${(ml.min_samples || 12) - (ml.samples || 0)} more`;

      $("anGateBanner").textContent = ml.gate_reason || "Waiting for dealer quotes.";
      $("anGateBadge").className = ml.active ? "pill ok" : ((ml.samples || 0) >= (ml.min_samples || 12) ? "pill warn" : "pill info");
      $("anGateBadge").textContent = ml.active ? "CV Passed (Active)" : ((ml.samples || 0) >= (ml.min_samples || 12) ? "CV Held Back" : `Collecting (${ml.samples || 0}/${ml.min_samples || 12})`);
      $("anGateBanner").className = ml.active ? "alert success" : ((ml.samples || 0) >= (ml.min_samples || 12) ? "alert warn" : "alert info");

      const qPts = d.quote_points || [];
      renderScatterSVG($("quoteScatterBox"), [
        { color: "#94a3b8", points: qPts.map((p) => ({ x: p.actual_quote, y: p.base_quote, tip: `${p.size} Base: ${fmtINR(p.base_quote)} vs Actual: ${fmtINR(p.actual_quote)}` })) },
        { color: "#22c55e", points: qPts.map((p) => ({ x: p.actual_quote, y: p.ml_quote, tip: `${p.size} ML: ${fmtINR(p.ml_quote)} vs Actual: ${fmtINR(p.actual_quote)}` })) }
      ], "Actual Dealer Quote (₹)", "Predicted Quote (₹)", "₹", "");

      $("anDepthCountPill").textContent = `${dm.samples || 0} pairs`;
      $("anDepthMae").textContent = dm.mae_mm != null ? `${dm.mae_mm} mm` : "--";
      $("anDepthRmse").textContent = `RMSE: ${dm.rmse_mm != null ? dm.rmse_mm + " mm" : "--"} | R²: ${dm.r2 ?? "--"}`;
      $("anCalMae").textContent = dm.calibrated_mae_mm != null ? `${dm.calibrated_mae_mm} mm` : "--";
      $("anCalN").textContent = `Samples: ${dm.calibrated_samples || 0}`;
      $("anUncalMae").textContent = dm.uncalibrated_mae_mm != null ? `${dm.uncalibrated_mae_mm} mm` : "--";
      $("anUncalN").textContent = `Samples: ${dm.uncalibrated_samples || 0}`;

      const dPts = d.depth_points || [];
      renderScatterSVG($("depthScatterBox"), [
        { color: "#38bdf8", points: dPts.filter((p) => p.calibrated).map((p) => ({ x: p.vernier_mm, y: p.ai_mm, tip: `${p.size} (₹5 Cal) AI: ${p.ai_mm}mm vs Vernier: ${p.vernier_mm}mm` })) },
        { color: "#f59e0b", points: dPts.filter((p) => !p.calibrated).map((p) => ({ x: p.vernier_mm, y: p.ai_mm, tip: `${p.size} AI: ${p.ai_mm}mm vs Vernier: ${p.vernier_mm}mm` })) }
      ], "Vernier Depth (mm)", "AI Depth (mm)", "", "mm");

      $("anEprTotalPill").textContent = `${fs.total_epr_rubber_kg || 0} kg EPR | ${fs.fraud_flagged_scans || 0} Fraud Alerts`;
      $("anSegmentBody").innerHTML = (d.segment_breakdown || []).length
        ? d.segment_breakdown.map((s) => `<tr><td>${esc(s.category)}</td><td class="num">${s.samples}</td><td class="num">${fmtINR(s.base_mae)}</td><td class="num">${fmtINR(s.ml_mae)}</td></tr>`).join("")
        : '<tr><td colspan="4">No dealer-verified quotes yet.</td></tr>';
      $("anFaultsBody").innerHTML = (fs.top_faults || []).length
        ? fs.top_faults.map((f) => `<tr><td>${esc(f.fault)}</td><td class="num">${f.count}</td></tr>`).join("")
        : '<tr><td colspan="2">No scans logged yet.</td></tr>';
      $("anRecentLogsBody").innerHTML = (d.recent_logs || []).length
        ? d.recent_logs.map((l) => `<tr><td>${esc(l.created_at || "-")}</td><td><strong>${esc(l.size)}</strong></td><td class="num">${l.ai_avg_mm}</td><td class="num">${l.vernier_mm ?? "-"}</td><td class="num">${l.final_quote != null ? fmtINR(l.final_quote) : "-"}</td><td class="num">${l.actual_quote != null ? fmtINR(l.actual_quote) : "-"}</td></tr>`).join("")
        : '<tr><td colspan="6">No feedback scans saved yet.</td></tr>';
    } catch (_) {
      $("anGateBanner").className = "alert danger";
      $("anGateBanner").textContent = "Could not load analytics.";
    } finally {
      setAreaLoading("analyticsLoadingOverlay", false);
    }
  }

  // ==================== 9. EVENT BINDINGS & BOOTSTRAP ====================
  async function loadBootstrap() {
    const savedShop = localStorage.getItem("atw_shop_name");
    if (savedShop) $("shopNameInput").value = savedShop;
    if ($("rnDotYear")) $("rnDotYear").value = String(new Date().getFullYear());

    try {
      const res = await fetch("/api/bootstrap");
      const data = await res.json();
      state.bootstrap = data;

      const dl = $("sizeDatalist");
      dl.innerHTML = "";
      (data.sizes || []).forEach((item) => {
        const opt = document.createElement("option");
        opt.value = item.size;
        opt.label = `${item.category} — ${item.vehicles}`;
        dl.appendChild(opt);
      });

      populateSelect($("brandTierInput"), data.brand_tiers);
      populateSelect($("wearInput"), data.wear_classes);
      populateSelect($("defectInput"), data.defect_classes);
      populateSelect($("internalInput"), data.internal_checks);

      $("catalogPill").textContent = `${data.catalog_count} Catalog Sizes`;
      updateMlHeaderPill(data.ml_status || {});
      renderVehicleMap();
    } catch (_) {
      $("mlStatusPill").className = "pill bad";
      $("mlStatusPill").textContent = "Server connection error";
    }
  }

  function bindEvents() {
    bindAutoUppercase();

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const t = btn.dataset.tab;
        ["inspect", "inventory", "market", "analytics"].forEach((id) => {
          $(`tab-${id}`).classList.toggle("hidden", t !== id);
        });
        if (t !== "inspect" && state.scanning) stopCamera();
        if (t === "inventory") loadShopInventory();
        if (t === "market") loadMarket(state.marketCompare.dateA, state.marketCompare.dateB);
        if (t === "analytics") loadAnalytics();
      });
    });

    document.querySelectorAll(".veh-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (Object.keys(state.wheels).length > 0 && state.vehicleGroup !== btn.dataset.veh) {
          if (!confirm("Switch vehicle type and start a fresh scan session?")) return;
          resetJobForNextVehicle();
        }
        document.querySelectorAll(".veh-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.vehicleGroup = btn.dataset.veh;
        renderVehicleMap();
        renderWheelTabs();
      });
    });

    $("spareToggle").addEventListener("change", (e) => {
      state.includeSpare = e.target.checked;
      renderVehicleMap();
    });
    $("btnPreset6W").addEventListener("click", () => { state.multiConfig = { frontAxles: 1, rearAxles: ["dual"] }; renderVehicleMap(); });
    $("btnPreset10W").addEventListener("click", () => { state.multiConfig = { frontAxles: 1, rearAxles: ["dual", "dual"] }; renderVehicleMap(); });
    $("btnPreset12W").addEventListener("click", () => { state.multiConfig = { frontAxles: 2, rearAxles: ["dual", "dual"] }; renderVehicleMap(); });
    $("btnPreset16W").addEventListener("click", () => { state.multiConfig = { frontAxles: 2, rearAxles: ["dual", "dual", "dual"] }; renderVehicleMap(); });
    $("btnAddFrontAxle").addEventListener("click", () => { if (state.multiConfig.frontAxles < 4) state.multiConfig.frontAxles++; renderVehicleMap(); });
    $("btnRemFrontAxle").addEventListener("click", () => { if (state.multiConfig.frontAxles > 1) state.multiConfig.frontAxles--; renderVehicleMap(); });
    $("btnAddRearDual").addEventListener("click", () => { if (state.multiConfig.rearAxles.length < 6) state.multiConfig.rearAxles.push("dual"); renderVehicleMap(); });
    $("btnAddRearSingle").addEventListener("click", () => { if (state.multiConfig.rearAxles.length < 6) state.multiConfig.rearAxles.push("single"); renderVehicleMap(); });
    $("btnRemRearAxle").addEventListener("click", () => { if (state.multiConfig.rearAxles.length > 1) state.multiConfig.rearAxles.pop(); renderVehicleMap(); });
    $("btnAddLoose").addEventListener("click", () => {
      state.looseSlots.push(`LOOSE-${state.looseSlots.length + 1}`);
      renderLooseTray();
    });

    document.querySelectorAll(".intent-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".intent-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.defaultIntent = btn.dataset.intent;
        Object.values(state.wheels).forEach((w) => {
          w.intent = state.defaultIntent;
          w.custom_credit_inr = null;
        });
        if (state.activeWheelPos && state.wheels[state.activeWheelPos]) {
          loadWheelIntoEditor(state.wheels[state.activeWheelPos]);
          renderActiveWheelOutputs(state.wheels[state.activeWheelPos]);
        }
        renderWheelTabs();
        renderBillingSummary();
      });
    });

    $("modeLiveBtn").addEventListener("click", () => {
      $("modeLiveBtn").classList.add("active");
      $("modeUploadBtn").classList.remove("active");
      $("livePane").classList.remove("hidden");
      $("uploadPane").classList.add("hidden");
    });
    $("modeUploadBtn").addEventListener("click", () => {
      stopCamera();
      $("modeUploadBtn").classList.add("active");
      $("modeLiveBtn").classList.remove("active");
      $("uploadPane").classList.remove("hidden");
      $("livePane").classList.add("hidden");
    });
    $("btnStartScan").addEventListener("click", startCamera);
    $("btnStopScan").addEventListener("click", () => { stopCamera(); $("hudMessage").textContent = "Scanner paused."; });
    $("btnTorch").addEventListener("click", () => setTorch(!state.torchOn));
    $("btnManualSnap").addEventListener("click", async () => {
      const b = await captureFullFrameBlob();
      if (b) await lockCurrentPass(b, "");
    });
    $("btnSkipSidewall").addEventListener("click", async () => {
      stopCamera();
      if (state.treadBlob) {
        $("sidewallStatusText").textContent = "Sidewall: Skipped";
        await runFullPhotoInspection(state.treadBlob, null);
      }
    });
    $("uploadTread").addEventListener("change", (e) => {
      const f = e.target.files[0];
      if (f) { state.treadBlob = f; showPreview($("treadPreview"), f); $("treadStatusText").textContent = `Tread: ${f.name}`; }
    });
    $("uploadSidewall").addEventListener("change", (e) => {
      const f = e.target.files[0];
      if (f) { state.sidewallBlob = f; showPreview($("sidewallPreview"), f); $("sidewallStatusText").textContent = `Sidewall: ${f.name}`; }
    });
    $("btnAnalyzeUpload").addEventListener("click", async () => {
      const tf = $("uploadTread").files[0] || state.treadBlob;
      const sf = $("uploadSidewall").files[0] || null;
      if (!tf) { alert("Please select Photo 1 (Tread Grooves)."); return; }
      await runFullPhotoInspection(tf, sf);
    });

    $("btnScanAnother").addEventListener("click", () => {
      stopCamera();
      $("postScanPrompt").classList.add("hidden");
      $("vehicleMapBox").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("btnCompleteScan").addEventListener("click", () => {
      stopCamera();
      $("scannerCard").classList.add("hidden");
      $("billingCard").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    $("btnRemoveWheel").addEventListener("click", () => {
      const pos = state.activeWheelPos;
      if (!pos) return;
      delete state.wheels[pos];
      const rem = Object.keys(state.wheels);
      state.activeWheelPos = rem.length ? rem[0] : null;
      if (state.activeWheelPos) {
        loadWheelIntoEditor(state.wheels[state.activeWheelPos]);
        renderActiveWheelOutputs(state.wheels[state.activeWheelPos]);
      } else {
        $("scannerCard").classList.add("hidden");
      }
      renderVehicleMap();
      renderWheelTabs();
      renderBillingSummary();
    });

    $("wheelIntentOverride").addEventListener("change", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (!wh) return;
      wh.intent = $("wheelIntentOverride").value;
      wh.custom_credit_inr = null;
      renderActiveWheelOutputs(wh);
      renderWheelTabs();
      renderBillingSummary();
    });

    $("customCreditInput").addEventListener("input", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (!wh) return;
      wh.custom_credit_inr = $("customCreditInput").value;
      renderBillingSummary();
    });

    $("sizeInput").addEventListener("input", () => {
      $("sizeInput").classList.remove("needs-check");
    });

    $("newSkuSelect").addEventListener("change", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (!wh) return;
      const val = $("newSkuSelect").value;
      if (val === "CUSTOM") {
        wh.new_sku_id = null;
      } else {
        const sku = ((wh.stock_match || {}).new_stock || []).find((x) => String(x.id) === val);
        if (sku) {
          wh.new_sku_id = sku.id;
          wh.replacement_label = formatSkuLabel(sku);
          wh.replacement_price_inr = Number(sku.selling_price_inr || 0);
          wh.replacement_cost_inr = Number(sku.dealer_cost_inr || 0);
          $("newRepLabel").value = wh.replacement_label;
          $("newRepPrice").value = Math.round(wh.replacement_price_inr);
        }
      }
      renderNewSkuAgingBanner(wh);
      renderBillingSummary();
    });

    $("newRepLabel").addEventListener("input", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (wh) { wh.replacement_label = $("newRepLabel").value.toUpperCase(); renderBillingSummary(); }
    });
    $("newRepPrice").addEventListener("input", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (wh) {
        wh.replacement_price_inr = parseFloat($("newRepPrice").value) || 0;
        renderNewSkuAgingBanner(wh);
        renderBillingSummary();
      }
    });
    $("usedMinTreadFilter").addEventListener("change", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (wh) {
        wh.used_min_tread_filter = parseFloat($("usedMinTreadFilter").value) || 0;
        renderWheelReplacementPicker(wh);
      }
    });
    $("usedRepPrice").addEventListener("input", () => {
      const wh = state.wheels[state.activeWheelPos];
      if (wh) { wh.replacement_price_inr = parseFloat($("usedRepPrice").value) || 0; renderBillingSummary(); }
    });

    $("btnRecalcWheel").addEventListener("click", async () => {
      const wh = state.wheels[state.activeWheelPos];
      if (!wh) return;
      syncEditorToWheel(wh);
      wh.custom_credit_inr = null;
      await evaluateWheel(wh.pos);
    });

    $("btnRecheckStock").addEventListener("click", async () => {
      const wh = state.wheels[state.activeWheelPos];
      if (!wh) return;
      syncEditorToWheel(wh);
      setAreaLoading("wheelLoadingOverlay", true, `Checking Exact Stock for ${wh.size}...`);
      try {
        const res = await fetch(`/api/inventory/match?size=${encodeURIComponent(wh.size)}&min_tread_pct=0`);
        wh.stock_match = await res.json();
        renderWheelReplacementPicker(wh);
      } finally {
        setAreaLoading("wheelLoadingOverlay", false);
      }
    });

    $("btnFinalizeBill").addEventListener("click", finalizeBill);
    $("btnOpenPrintModal").addEventListener("click", () => openPrintModal(null, false));
    $("btnClosePrintModal").addEventListener("click", () => $("printModal").classList.add("hidden"));
    $("btnPrintCustomerCopy").addEventListener("click", () => renderAndPrintA4("CUSTOMER"));
    $("btnPrintDealerCopy").addEventListener("click", () => renderAndPrintA4("DEALER"));

    $("btnStartNextJob").addEventListener("click", () => {
      $("nextJobModalText").textContent = "Close this completed bill and clear the screen for the next vehicle?";
      $("nextJobModal").classList.remove("hidden");
    });
    $("btnConfirmNextJob").addEventListener("click", () => {
      $("nextJobModal").classList.add("hidden");
      resetJobForNextVehicle();
    });
    $("btnStayOnJob").addEventListener("click", () => {
      $("nextJobModal").classList.add("hidden");
    });

    document.querySelectorAll(".inv-sub-btn").forEach((b) => {
      b.addEventListener("click", () => {
        document.querySelectorAll(".inv-sub-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.invSubTab = b.dataset.inv;
        renderInventorySubView();
      });
    });

    $("btnWalkinSearch").addEventListener("click", runWalkinSearch);

    $("btnReceiveNew").addEventListener("click", async () => {
      const size = $("rnSize").value.trim().toUpperCase();
      const brand = $("rnBrand").value.trim().toUpperCase();
      if (!size || !brand) { alert("Size and Brand are required."); return; }
      const rawDotYear = parseInt($("rnDotYear").value, 10);
      const dotYear = (!isNaN(rawDotYear) && rawDotYear >= 2015) ? rawDotYear : new Date().getFullYear();
      const rawDotWeek = parseInt($("rnDotWeek").value, 10);
      const dotWeek = (!isNaN(rawDotWeek) && rawDotWeek >= 1 && rawDotWeek <= 52) ? rawDotWeek : null;

      $("btnReceiveNew").disabled = true;
      $("btnReceiveNew").innerHTML = `<span class="spinner spinner-dark"></span> Saving...`;
      $("rnStatusMsg").innerHTML = `<span class="inline-loader"><span class="spinner"></span> Saving DOT ${dotYear} batch to Supabase...</span>`;
      try {
        const res = await fetch("/api/inventory/new/receive", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            size,
            brand,
            model: $("rnModel").value.trim().toUpperCase(),
            dot_year: dotYear,
            dot_week: dotWeek,
            qty_add: parseInt($("rnQty").value, 10) || 1,
            dealer_cost_inr: parseFloat($("rnCost").value) || 0,
            selling_price_inr: parseFloat($("rnSell").value) || 0,
            min_stock_alert: parseInt($("rnAlert").value, 10) || 2
          })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Save failed");
        $("rnStatusMsg").style.color = "#86efac";
        $("rnStatusMsg").textContent = `Saved ${data.item.sku_code} (${data.item.size} ${data.item.brand} • ${data.item.aging_badge}) — Live Qty: ${data.item.qty_in_stock}`;
        await loadShopInventory();
      } catch (err) {
        $("rnStatusMsg").style.color = "#fca5a5";
        $("rnStatusMsg").textContent = "Error: " + err.message;
      } finally {
        $("btnReceiveNew").disabled = false;
        $("btnReceiveNew").textContent = "Save DOT Batch Stock";
      }
    });

    // Market Feed Dual-Date Menu & Controls
    $("btnMarketDateMenu").addEventListener("click", openMarketDateMenu);
    $("btnCloseDateMenu").addEventListener("click", () => $("marketDateMenu").classList.add("hidden"));
    $("slotDateA").addEventListener("click", () => {
      state.marketCompare.activeSlot = "A";
      const pt = isoToParts(state.marketCompare.draftA);
      if (pt) { state.marketCompare.calYear = pt.y; state.marketCompare.calMonth = pt.m; }
      renderMarketDateCalendar();
    });
    $("slotDateB").addEventListener("click", () => {
      state.marketCompare.activeSlot = "B";
      const pt = isoToParts(state.marketCompare.draftB);
      if (pt) { state.marketCompare.calYear = pt.y; state.marketCompare.calMonth = pt.m; }
      renderMarketDateCalendar();
    });
    $("btnSnapToday").addEventListener("click", (e) => {
      e.stopPropagation();
      const mc = state.marketCompare;
      if (!mc.todayIso) return;
      mc.draftB = mc.todayIso;
      if (mc.draftA > mc.draftB) mc.draftA = shiftIsoDays(mc.draftB, -1);
      const pt = isoToParts(mc.draftB);
      if (pt) { mc.calYear = pt.y; mc.calMonth = pt.m; }
      renderMarketDateCalendar();
    });
    $("btnCalPrev").addEventListener("click", () => {
      const mc = state.marketCompare;
      mc.calMonth--;
      if (mc.calMonth < 0) { mc.calMonth = 11; mc.calYear--; }
      renderMarketDateCalendar();
    });
    $("btnCalNext").addEventListener("click", () => {
      const mc = state.marketCompare;
      mc.calMonth++;
      if (mc.calMonth > 11) { mc.calMonth = 0; mc.calYear++; }
      renderMarketDateCalendar();
    });
    document.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mc = state.marketCompare;
        const days = parseInt(btn.dataset.preset, 10) || 1;
        const base = mc.todayIso || partsToIso(new Date().getFullYear(), new Date().getMonth(), new Date().getDate());
        mc.draftB = base;
        mc.draftA = shiftIsoDays(base, -days);
        const pt = isoToParts(mc.draftA);
        if (pt) { mc.calYear = pt.y; mc.calMonth = pt.m; }
        document.querySelectorAll(".preset-btn").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        renderMarketDateCalendar();
      });
    });
    $("btnApplyMarketDates").addEventListener("click", async () => {
      $("marketDateMenu").classList.add("hidden");
      await loadMarket(state.marketCompare.draftA, state.marketCompare.draftB);
    });

    $("marketSearch").addEventListener("input", renderMarketTable);
    $("btnMoversOnly").addEventListener("click", () => {
      state.marketCompare.moversOnly = !state.marketCompare.moversOnly;
      $("btnMoversOnly").classList.toggle("btn-primary", state.marketCompare.moversOnly);
      renderMarketTable();
    });
    $("marketSortSelect").addEventListener("change", (e) => {
      state.marketCompare.sortMode = e.target.value;
      renderMarketTable();
    });

    $("btnRefresh").addEventListener("click", async () => {
      $("btnRefresh").disabled = true;
      $("btnRefresh").innerHTML = `<span class="spinner" style="width:12px;height:12px;border-width:2px;"></span> Syncing`;
      try {
        await fetch("/api/refresh", { method: "POST" });
        await loadBootstrap();
        if (!$("tab-inventory").classList.contains("hidden")) await loadShopInventory();
        if (!$("tab-market").classList.contains("hidden")) await loadMarket(state.marketCompare.dateA, state.marketCompare.dateB);
        if (!$("tab-analytics").classList.contains("hidden")) await loadAnalytics();
      } finally {
        $("btnRefresh").disabled = false;
        $("btnRefresh").textContent = "Refresh";
      }
    });
    if (!$("tab-analytics").classList.contains("hidden")) await loadAnalytics();
      } finally {
        $("btnRefresh").disabled = false;
        $("btnRefresh").textContent = "Refresh";
      }
    });

    // ---- PASTE THE NEW BLOCK HERE ----
    $("btnStayInApp").addEventListener("click", () => {
      exitApprovedNextBack = false;
      $("exitAppModal").classList.add("hidden");
    });

    $("btnConfirmExitApp").addEventListener("click", () => {
      exitApprovedNextBack = true;
      $("exitAppModal").classList.add("hidden");
      ignorePopOnce = false;
      try { window.history.back(); } catch (_) {}
    });

    window.addEventListener("popstate", handleAndroidBackPress);
    seedBackGuardHistory();
    // ---- END OF NEW BLOCK ----
  }

  bindEvents();
  loadBootstrap();
})();
