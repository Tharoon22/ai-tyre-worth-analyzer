import os
import re
from datetime import datetime, timezone
from typing import Any

import requests

from scripts.valuation_engine import (
    SINGLE_AXLE_CATEGORIES,
    _supabase_headers,
    compute_age_years,
    infer_specs_from_geometry,
    parse_tyre_size,
)

TWO_WHEELER_CATS = {"Moped", "Scooter", "Motorcycle", "Superbike", "Two-Wheeler"}
COMMERCIAL_CATS = {"LCV", "Commercial", "Commercial Truck / Bus", "Tractor", "OTR / Industrial"}
SHELF_LIFE_MAX_YEARS = 6.5
NEW_TYRE_EXPIRE_YEARS = 5.0


def _sb_creds(supabase_url: str = "", supabase_key: str = "") -> tuple[str, str]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    return url, key


def _up(val: Any) -> str:
    return str(val or "").strip().upper()


def _is_steer_position(wheel_position: str) -> bool:
    pos = _up(wheel_position)
    return bool(re.match(r"^(S\d|FS|FRONT\s*STEER)", pos))


def annotate_new_stock_aging(row: dict) -> dict:
    """
    Computes unused shelf age from DOT week/year and adds FIFO aging tier,
    recommended clearance discount, and expiry protection for brand-new stock.
    """
    item = dict(row)
    now_yr = datetime.now(timezone.utc).year
    raw_yr = item.get("dot_year")
    try:
        dot_yr = int(raw_yr) if raw_yr is not None else now_yr
    except (TypeError, ValueError):
        dot_yr = now_yr

    raw_wk = item.get("dot_week")
    try:
        dot_wk = max(1, min(52, int(raw_wk))) if raw_wk else 26
    except (TypeError, ValueError):
        dot_wk = 26

    if raw_wk is None and dot_yr >= now_yr:
        shelf_age = 0.0
    else:
        shelf_age = compute_age_years(dot_wk, dot_yr)

    sell_price = float(item.get("selling_price_inr") or 0.0)

    if shelf_age > NEW_TYRE_EXPIRE_YEARS:
        tier = "EXPIRED"
        disc_pct = 100
        badge = f"EXPIRED ({dot_yr} • {shelf_age}y) — Do Not Sell as New"
        suggested_price = 0.0
        fifo_rank = 99
    elif shelf_age >= 3.5:
        tier = "CLEARANCE"
        disc_pct = 30
        badge = f"Clearance DOT ({dot_yr} • {shelf_age}y) — Suggest 30% Off"
        suggested_price = round((sell_price * 0.70) / 10.0) * 10.0 if sell_price > 0 else 0.0
        fifo_rank = 1
    elif shelf_age >= 2.0:
        tier = "OLD_STOCK"
        disc_pct = 15
        badge = f"Aging Stock ({dot_yr} • {shelf_age}y) — Suggest 15% Off"
        suggested_price = round((sell_price * 0.85) / 10.0) * 10.0 if sell_price > 0 else 0.0
        fifo_rank = 2
    elif shelf_age >= 1.0:
        tier = "SLIGHT_AGE"
        disc_pct = 5
        badge = f"1–2 Yr DOT ({dot_yr}) — Sell First (FIFO, ~5% Off)"
        suggested_price = round((sell_price * 0.95) / 10.0) * 10.0 if sell_price > 0 else 0.0
        fifo_rank = 3
    else:
        tier = "FRESH"
        disc_pct = 0
        badge = f"Fresh ({dot_yr})"
        suggested_price = sell_price
        fifo_rank = 4

    item["dot_year"] = dot_yr
    item["shelf_age_years"] = shelf_age
    item["aging_tier"] = tier
    item["aging_badge"] = badge
    item["suggested_discount_pct"] = disc_pct
    item["suggested_price_inr"] = round(suggested_price, 0)
    item["is_expired_new"] = tier == "EXPIRED"
    item["_fifo_rank"] = fifo_rank
    return item


# ==============================================================================
# 1. 3-GATE AUTOMATED USED-TYRE INTAKE & AUTO-SCRAP CLASSIFIER
# ==============================================================================

def classify_used_tyre_intake(
    evaluation: dict,
    wear_class: str = "Even Wear",
    defect_class: str = "None",
    internal_check: str = "Clean / Visual Only",
    wheel_position: str = "",
) -> dict:
    """
    Deterministic 3-Gate intake router for any incoming used tyre:
      - Gate 1: Structural & anti-fraud tampering check
      - Gate 2: Elastomer DOT age ceiling (5.0 yrs resale, 6.5 yrs retread/expiry)
      - Gate 3: Segment-aware tread cutoff (2W vs Car/SUV vs Commercial/OTR)
    """
    cat = evaluation.get("category") or "Passenger Car"
    min_mm = float(evaluation.get("min_mm") or 0.0)
    rem_pct = float(evaluation.get("rem_life_pct") or 0.0)
    age_yrs = float(evaluation.get("age_years") or 0.0)
    live_mrp = float(evaluation.get("live_mrp") or 0.0)
    tier2_retread = float(evaluation.get("tier2_retread") or 0.0)
    tier3_scrap = round(float(evaluation.get("tier3_scrap") or 0.0), 0)
    fair_trade_quote = float(evaluation.get("final_predicted_quote") or tier3_scrap)
    fraud_flags = evaluation.get("fraud_flags") or []
    retread_eligible = tier2_retread > 0.0

    severe_fraud = any("regroov" in str(f).lower() for f in fraud_flags)
    structural_fail = (
        defect_class == "Sidewall Bulge / Cut / Bead Damage"
        or internal_check == "Run-Flat Liner Damage / Cord Separation"
        or wear_class == "Bald / Exposed Cords"
        or severe_fraud
    )
    if structural_fail:
        return {
            "status": "SCRAP_BIN",
            "grade": "SCRAP",
            "status_reason": "Gate 1 Reject: Structural carcass/liner failure or regrooving detected.",
            "axle_restriction": "Scrap Only — Do Not Mount",
            "exchange_credit_inr": tier3_scrap,
            "cash_buyback_inr": tier3_scrap,
            "used_selling_price_inr": tier3_scrap,
        }

    if age_yrs > SHELF_LIFE_MAX_YEARS:
        return {
            "status": "SCRAP_BIN",
            "grade": "SCRAP",
            "status_reason": f"Gate 2 Reject: DOT age {age_yrs} yrs exceeds {SHELF_LIFE_MAX_YEARS} yr maximum limit.",
            "axle_restriction": "Scrap Only — Expired Rubber",
            "exchange_credit_inr": tier3_scrap,
            "cash_buyback_inr": tier3_scrap,
            "used_selling_price_inr": tier3_scrap,
        }

    if age_yrs > 5.0:
        if retread_eligible:
            ret_credit = round(max(tier3_scrap, tier2_retread), 0)
            return {
                "status": "RETREAD_QUEUE",
                "grade": "RETREAD",
                "status_reason": f"Gate 2 Route: DOT age {age_yrs} yrs (>5.0 yrs resale cap); intact commercial casing sent to Retread.",
                "axle_restriction": "Drive / Trailer Axle Only (Not for Steer)",
                "exchange_credit_inr": ret_credit,
                "cash_buyback_inr": round(max(tier3_scrap, ret_credit * 0.85), 0),
                "used_selling_price_inr": round(ret_credit * 1.25, 0),
            }
        return {
            "status": "SCRAP_BIN",
            "grade": "SCRAP",
            "status_reason": f"Gate 2 Reject: DOT age {age_yrs} yrs exceeds 5.0 yr second-hand stock limit.",
            "axle_restriction": "Scrap Only — Aged Elastomer",
            "exchange_credit_inr": tier3_scrap,
            "cash_buyback_inr": tier3_scrap,
            "used_selling_price_inr": tier3_scrap,
        }

    if cat in TWO_WHEELER_CATS:
        min_pct_req, min_mm_req = 45.0, 3.0
    elif cat in COMMERCIAL_CATS:
        min_pct_req, min_mm_req = 35.0, 6.0
    else:
        min_pct_req, min_mm_req = 40.0, 4.0

    passes_resale = (rem_pct >= min_pct_req) and (min_mm >= min_mm_req)

    if passes_resale:
        if rem_pct >= 75.0 and age_yrs <= 2.5 and defect_class == "None" and wear_class == "Even Wear":
            grade = "A"
        elif rem_pct >= 55.0 and age_yrs <= 4.0:
            grade = "B"
        else:
            grade = "C"

        exchange_credit = round(max(tier3_scrap, fair_trade_quote), 0)
        cash_buyback = round(max(tier3_scrap, fair_trade_quote * 0.85), 0)

        raw_sell = round((exchange_credit * 1.35) / 10.0) * 10.0
        mrp_cap = round((live_mrp * 0.72) / 10.0) * 10.0 if live_mrp > 0 else raw_sell
        used_sell = max(exchange_credit + 100.0, min(raw_sell, mrp_cap)) if live_mrp > 0 else raw_sell

        axle_note = "Any Axle"
        if cat in COMMERCIAL_CATS and (grade == "C" or defect_class != "None" or internal_check != "Clean / Visual Only"):
            axle_note = "Drive / Trailer Axle Only (Not for Steer)"
        elif defect_class != "None" or internal_check != "Clean / Visual Only":
            axle_note = "Rear Axle Recommended (Repaired)"

        return {
            "status": "IN_STOCK",
            "grade": grade,
            "status_reason": f"Admitted Grade {grade}: {rem_pct}% tread ({min_mm} mm >= {min_mm_req} mm cutoff), DOT {age_yrs} yrs.",
            "axle_restriction": axle_note,
            "exchange_credit_inr": exchange_credit,
            "cash_buyback_inr": cash_buyback,
            "used_selling_price_inr": round(used_sell, 0),
        }

    if retread_eligible and min_mm >= 2.5:
        ret_credit = round(max(tier3_scrap, tier2_retread), 0)
        return {
            "status": "RETREAD_QUEUE",
            "grade": "RETREAD",
            "status_reason": f"Gate 3 Route: Tread {rem_pct}% ({min_mm} mm) below resale cutoff; intact casing routed to Retread.",
            "axle_restriction": "Drive / Trailer Axle Only (Not for Steer)",
            "exchange_credit_inr": ret_credit,
            "cash_buyback_inr": round(max(tier3_scrap, ret_credit * 0.85), 0),
            "used_selling_price_inr": round(ret_credit * 1.25, 0),
        }

    return {
        "status": "SCRAP_BIN",
        "grade": "SCRAP",
        "status_reason": f"Gate 3 Auto-Scrap: Tread {rem_pct}% ({min_mm} mm) below {min_pct_req:.0f}% / {min_mm_req} mm second-hand threshold.",
        "axle_restriction": "Scrap Only — Below Resale Cutoff",
        "exchange_credit_inr": tier3_scrap,
        "cash_buyback_inr": tier3_scrap,
        "used_selling_price_inr": tier3_scrap,
    }


# ==============================================================================
# 2. POSITION-AWARE CHASSIS DIAGNOSTICS & STEER AXLE SAFETY INTERLOCK
# ==============================================================================

def enrich_position_diagnostics(
    evaluation: dict,
    vehicle_group: str = "",
    wheel_position: str = "",
    inner_mm: float = 5.0,
    center_mm: float = 5.0,
    outer_mm: float = 5.0,
) -> dict:
    diag = evaluation.get("diagnostics") or {}
    all_diags = list(diag.get("all_diagnoses") or [])
    vg = _up(vehicle_group)
    pos = _up(wheel_position)
    steer_warning = False

    if vg == "2W" or evaluation.get("category") in TWO_WHEELER_CATS:
        all_diags = [
            (
                "Rear Center Flat-Spotting — Typical of highway commuting or high PSI; adjust rear pressure."
                if ("Over-Inflation" in d and "REAR" in pos)
                else (
                    "Asymmetric Shoulder Wear (2W) — Check chain/wheel axle alignment, swingarm bushes, or fork balance."
                    if "Wheel Alignment Fault" in d
                    else d
                )
            )
            for d in all_diags
        ]
        if "FRONT" in pos and abs(inner_mm - outer_mm) >= 1.0:
            all_diags.append("2W Front Fork Check — Inspect fork oil level, seals, and steering stem bearings.")

    elif vg in ("4W", "3W"):
        if pos in ("FR", "FL") and abs(inner_mm - outer_mm) >= 1.0:
            all_diags.append(f"Front Axle ({pos}) — Priority check for tie-rod ends, lower arm ball joints, and curb camber shift.")
        elif pos in ("RR", "RL") and "Suspension" in " ".join(all_diags):
            all_diags.append(f"Rear Axle ({pos}) — Inspect rear damper leak and beam/trailing-arm bushes.")

    elif vg == "MULTI" or evaluation.get("category") in COMMERCIAL_CATS:
        if _is_steer_position(pos):
            steer_warning = True
            if abs(inner_mm - outer_mm) >= 1.0:
                all_diags.append(f"Commercial Steer Axle ({pos}) — Check kingpin play, drag link, and toe-in geometry.")
            all_diags.append("Steer Axle Safety Policy — Brand-new virgin tyres strongly recommended on front steer axles (avoid retreads).")
        elif pos.startswith("R"):
            all_diags.append(f"Dual/Rear Axle ({pos}) — Match rolling diameter within ±3 mm against twin tyre to prevent premature heat failure.")

    diag["all_diagnoses"] = all_diags
    if all_diags:
        diag["primary_diagnosis"] = all_diags[0]
    diag["wheel_position"] = pos or "UNSPECIFIED"
    diag["steer_axle_warning"] = steer_warning
    evaluation["diagnostics"] = diag
    return evaluation


# ==============================================================================
# 3. AUTOMATIC 6.5-YEAR SHELF-LIFE SWEEPER
# ==============================================================================

def sweep_expired_used_stock(supabase_url: str = "", supabase_key: str = "") -> dict:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return {"checked": 0, "expired_moved": 0}

    try:
        endpoint = f"{url}/rest/v1/used_tyre_inventory?status=eq.IN_STOCK&select=id,stock_tag,dot_week,dot_year&limit=1000"
        resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
        if resp.status_code != 200:
            return {"checked": 0, "expired_moved": 0}
        rows = resp.json() or []
        expired_ids = []
        for r in rows:
            age = compute_age_years(r.get("dot_week") or 26, r.get("dot_year") or 2024)
            if age > SHELF_LIFE_MAX_YEARS:
                expired_ids.append((r["id"], age))

        now_iso = datetime.now(timezone.utc).isoformat()
        moved = 0
        for row_id, age in expired_ids:
            patch_ep = f"{url}/rest/v1/used_tyre_inventory?id=eq.{row_id}"
            pr = requests.patch(
                patch_ep,
                headers=_supabase_headers(key),
                json={
                    "status": "SCRAP_BIN",
                    "grade": "SCRAP",
                    "age_years": age,
                    "axle_restriction": "Scrap Only — Expired Rubber",
                    "status_reason": f"Auto-Sweeper: DOT age reached {age} yrs (>{SHELF_LIFE_MAX_YEARS} yr shelf-life cap).",
                    "updated_at": now_iso,
                },
                timeout=10,
            )
            if pr.status_code in (200, 204):
                moved += 1
        return {"checked": len(rows), "expired_moved": moved}
    except Exception:
        return {"checked": 0, "expired_moved": 0}


# ==============================================================================
# 4. BRAND-NEW TYRE INVENTORY CRUD (DOT-YEAR BATCHES + FIFO + WEIGHTED COST)
# ==============================================================================

def list_new_inventory(
    size: str = "",
    in_stock_only: bool = False,
    supabase_url: str = "",
    supabase_key: str = "",
) -> list[dict]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return []
    try:
        params = ["select=*", "order=size.asc,dot_year.asc,brand.asc", "limit=1000"]
        if size.strip():
            parsed = parse_tyre_size(size)
            canon = parsed["canonical"] if parsed.get("valid") else _up(size)
            params.append(f"size=eq.{requests.utils.quote(canon)}")
        if in_stock_only:
            params.append("qty_in_stock=gt.0")
        endpoint = f"{url}/rest/v1/new_tyre_inventory?{'&'.join(params)}"
        resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
        if resp.status_code == 200:
            raw_rows = resp.json() or []
            annotated = [annotate_new_stock_aging(r) for r in raw_rows]
            annotated.sort(
                key=lambda x: (
                    str(x.get("size") or ""),
                    1 if x.get("is_expired_new") else 0,
                    int(x.get("dot_year") or 9999),
                    str(x.get("brand") or ""),
                )
            )
            for x in annotated:
                x.pop("_fifo_rank", None)
            return annotated
    except Exception:
        pass
    return []


def receive_new_stock(
    size: str,
    brand: str,
    model: str,
    qty_add: int,
    dealer_cost_inr: float,
    selling_price_inr: float,
    category: str = "",
    load_speed_rating: str = "",
    dot_week: int | None = None,
    dot_year: int | None = None,
    min_stock_alert: int = 2,
    supabase_url: str = "",
    supabase_key: str = "",
) -> tuple[bool, dict | str]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return False, "Missing Supabase credentials."

    parsed = parse_tyre_size(size)
    canon = parsed["canonical"] if parsed.get("valid") else _up(size)
    inferred_cat = category or infer_specs_from_geometry(parsed)["category"]
    clean_brand = _up(brand)
    clean_model = _up(model)
    clean_rating = _up(load_speed_rating)
    qty_int = max(1, int(qty_add))
    now_yr = datetime.now(timezone.utc).year
    clean_dot_yr = int(dot_year) if (dot_year and 2015 <= int(dot_year) <= now_yr + 1) else now_yr
    clean_dot_wk = max(1, min(52, int(dot_week))) if dot_week else None
    now_iso = datetime.now(timezone.utc).isoformat()

    try:
        # Match by (size, brand, model, dot_year) so different DOT batches stay separate
        check_ep = (
            f"{url}/rest/v1/new_tyre_inventory?"
            f"size=eq.{requests.utils.quote(canon)}"
            f"&brand=eq.{requests.utils.quote(clean_brand)}"
            f"&model=eq.{requests.utils.quote(clean_model)}"
            f"&dot_year=eq.{clean_dot_yr}"
            f"&select=*&limit=1"
        )
        cr = requests.get(check_ep, headers=_supabase_headers(key), timeout=12)
        existing = cr.json() if cr.status_code == 200 else []

        if existing:
            row = existing[0]
            old_qty = max(0, int(row.get("qty_in_stock") or 0))
            old_cost = float(row.get("dealer_cost_inr") or 0.0)
            new_qty = old_qty + qty_int

            if dealer_cost_inr > 0 and old_qty > 0 and old_cost > 0:
                blended_cost = round(((old_qty * old_cost) + (qty_int * float(dealer_cost_inr))) / new_qty, 2)
            elif dealer_cost_inr > 0:
                blended_cost = float(dealer_cost_inr)
            else:
                blended_cost = old_cost

            patch_payload = {
                "qty_in_stock": new_qty,
                "dealer_cost_inr": blended_cost,
                "selling_price_inr": float(selling_price_inr) if selling_price_inr > 0 else float(row.get("selling_price_inr") or 0),
                "min_stock_alert": int(min_stock_alert),
                "updated_at": now_iso,
            }
            if clean_rating:
                patch_payload["load_speed_rating"] = clean_rating
            if clean_dot_wk:
                patch_payload["dot_week"] = clean_dot_wk

            pr = requests.patch(
                f"{url}/rest/v1/new_tyre_inventory?id=eq.{row['id']}",
                headers=_supabase_headers(key, prefer="return=representation"),
                json=patch_payload,
                timeout=12,
            )
            if pr.status_code in (200, 201):
                out = pr.json()
                saved = out[0] if isinstance(out, list) and out else row
                ann = annotate_new_stock_aging(saved)
                ann.pop("_fifo_rank", None)
                return True, ann
            return False, f"HTTP {pr.status_code}: {pr.text[:180]}"

        insert_payload = {
            "size": canon,
            "category": inferred_cat,
            "brand": clean_brand,
            "model": clean_model,
            "load_speed_rating": clean_rating,
            "dot_week": clean_dot_wk,
            "dot_year": clean_dot_yr,
            "qty_in_stock": qty_int,
            "min_stock_alert": max(0, int(min_stock_alert)),
            "dealer_cost_inr": float(dealer_cost_inr),
            "selling_price_inr": float(selling_price_inr),
            "updated_at": now_iso,
        }
        ir = requests.post(
            f"{url}/rest/v1/new_tyre_inventory",
            headers=_supabase_headers(key, prefer="return=representation"),
            json=insert_payload,
            timeout=12,
        )
        if ir.status_code in (200, 201):
            out = ir.json()
            saved = out[0] if isinstance(out, list) and out else insert_payload
            ann = annotate_new_stock_aging(saved)
            ann.pop("_fifo_rank", None)
            return True, ann
        return False, f"HTTP {ir.status_code}: {ir.text[:180]}"
    except Exception as e:
        return False, str(e)


def adjust_new_stock(
    item_id: int,
    qty_delta: int | None = None,
    selling_price_inr: float | None = None,
    dealer_cost_inr: float | None = None,
    supabase_url: str = "",
    supabase_key: str = "",
) -> tuple[bool, dict | str]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return False, "Missing Supabase credentials."
    try:
        gr = requests.get(
            f"{url}/rest/v1/new_tyre_inventory?id=eq.{int(item_id)}&select=*&limit=1",
            headers=_supabase_headers(key),
            timeout=10,
        )
        rows = gr.json() if gr.status_code == 200 else []
        if not rows:
            return False, "New tyre SKU not found."
        row = rows[0]
        patch: dict[str, Any] = {"updated_at": datetime.now(timezone.utc).isoformat()}
        if qty_delta is not None:
            patch["qty_in_stock"] = max(0, int(row.get("qty_in_stock") or 0) + int(qty_delta))
        if selling_price_inr is not None and selling_price_inr >= 0:
            patch["selling_price_inr"] = float(selling_price_inr)
        if dealer_cost_inr is not None and dealer_cost_inr >= 0:
            patch["dealer_cost_inr"] = float(dealer_cost_inr)

        pr = requests.patch(
            f"{url}/rest/v1/new_tyre_inventory?id=eq.{int(item_id)}",
            headers=_supabase_headers(key, prefer="return=representation"),
            json=patch,
            timeout=10,
        )
        if pr.status_code in (200, 201):
            out = pr.json()
            saved = out[0] if isinstance(out, list) and out else row
            ann = annotate_new_stock_aging(saved)
            ann.pop("_fifo_rank", None)
            return True, ann
        return False, f"HTTP {pr.status_code}: {pr.text[:180]}"
    except Exception as e:
        return False, str(e)


# ==============================================================================
# 5. USED / RETREAD / SCRAP INVENTORY + EXACT-SIZE MATCHING
# ==============================================================================

def list_used_inventory(
    status: str = "",
    size: str = "",
    min_tread_pct: float = 0.0,
    run_sweeper: bool = True,
    supabase_url: str = "",
    supabase_key: str = "",
) -> dict:
    url, key = _sb_creds(supabase_url, supabase_key)
    sweep_info = sweep_expired_used_stock(url, key) if (run_sweeper and url and key) else {"checked": 0, "expired_moved": 0}
    if not url or not key:
        return {"rows": [], "counts": {}, "sweep": sweep_info}

    try:
        endpoint = f"{url}/rest/v1/used_tyre_inventory?select=*&order=created_at.desc&limit=1000"
        resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
        all_rows = resp.json() if resp.status_code == 200 else []
    except Exception:
        all_rows = []

    counts = {"IN_STOCK": 0, "RETREAD_QUEUE": 0, "SCRAP_BIN": 0, "SOLD": 0, "DISPATCHED_SCRAP": 0}
    for r in all_rows:
        st = r.get("status") or "SCRAP_BIN"
        if st in counts:
            counts[st] += 1

    canon_filter = ""
    if size.strip():
        parsed = parse_tyre_size(size)
        canon_filter = (parsed["canonical"] if parsed.get("valid") else _up(size))

    filtered = []
    for r in all_rows:
        if status and r.get("status") != status:
            continue
        if canon_filter and _up(r.get("size")) != canon_filter:
            continue
        if min_tread_pct > 0 and float(r.get("rem_life_pct") or 0.0) < min_tread_pct:
            continue
        filtered.append(r)

    return {"rows": filtered, "counts": counts, "sweep": sweep_info}


def match_exact_stock(
    size: str,
    min_tread_pct: float = 0.0,
    supabase_url: str = "",
    supabase_key: str = "",
) -> dict:
    parsed = parse_tyre_size(size)
    canon = parsed["canonical"] if parsed.get("valid") else _up(size)

    new_items = list_new_inventory(size=canon, in_stock_only=True, supabase_url=supabase_url, supabase_key=supabase_key)
    used_bundle = list_used_inventory(
        status="IN_STOCK",
        size=canon,
        min_tread_pct=min_tread_pct,
        run_sweeper=True,
        supabase_url=supabase_url,
        supabase_key=supabase_key,
    )
    used_items = sorted(
        used_bundle["rows"],
        key=lambda x: (-float(x.get("rem_life_pct") or 0), float(x.get("age_years") or 9)),
    )

    matched_pair_tags: list[list[str]] = []
    for i in range(len(used_items)):
        for j in range(i + 1, len(used_items)):
            d1 = float(used_items[i].get("min_mm") or 0)
            d2 = float(used_items[j].get("min_mm") or 0)
            if abs(d1 - d2) <= 1.0:
                matched_pair_tags.append([used_items[i]["stock_tag"], used_items[j]["stock_tag"]])
                if len(matched_pair_tags) >= 5:
                    break
        if len(matched_pair_tags) >= 5:
            break

    return {
        "canonical_size": canon,
        "min_tread_pct": min_tread_pct,
        "new_stock": new_items,
        "used_stock": used_items,
        "matched_pairs": matched_pair_tags,
        "sweep": used_bundle["sweep"],
    }


def update_used_tyre_status(
    item_id: int,
    new_status: str,
    sold_price_inr: float | None = None,
    sold_bill_code: str | None = None,
    reason: str = "",
    supabase_url: str = "",
    supabase_key: str = "",
) -> tuple[bool, dict | str]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return False, "Missing Supabase credentials."
    if new_status not in ("IN_STOCK", "RETREAD_QUEUE", "SCRAP_BIN", "SOLD", "DISPATCHED_SCRAP"):
        return False, f"Invalid status: {new_status}"

    now_iso = datetime.now(timezone.utc).isoformat()
    patch: dict[str, Any] = {"status": new_status, "updated_at": now_iso}
    if reason:
        patch["status_reason"] = reason
    if new_status == "SCRAP_BIN":
        patch["grade"] = "SCRAP"
    if new_status == "SOLD":
        patch["sold_at"] = now_iso
        if sold_price_inr is not None:
            patch["sold_price_inr"] = float(sold_price_inr)
        if sold_bill_code:
            patch["sold_bill_code"] = _up(sold_bill_code)

    try:
        pr = requests.patch(
            f"{url}/rest/v1/used_tyre_inventory?id=eq.{int(item_id)}",
            headers=_supabase_headers(key, prefer="return=representation"),
            json=patch,
            timeout=12,
        )
        if pr.status_code in (200, 201):
            out = pr.json()
            return True, out[0] if isinstance(out, list) and out else patch
        return False, f"HTTP {pr.status_code}: {pr.text[:180]}"
    except Exception as e:
        return False, str(e)


# ==============================================================================
# 6. ATOMIC MULTI-WHEEL DEALER BILLING & INVENTORY SETTLEMENT
# ==============================================================================

def finalize_dealer_bill(
    bill_req: dict,
    supabase_url: str = "",
    supabase_key: str = "",
) -> tuple[bool, dict | str]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return False, "Missing Supabase credentials."

    wheels = bill_req.get("wheels") or []
    if not wheels:
        return False, "At least one wheel item is required to finalize a bill."

    size_counts: dict[str, int] = {}
    for w in wheels:
        intent = _up(w.get("intent") or "NEW")
        if intent == "INSPECT_ONLY":
            continue
        ev = w.get("evaluation") or {}
        if ev.get("category") not in SINGLE_AXLE_CATEGORIES:
            intake_preview = classify_used_tyre_intake(
                ev,
                wear_class=w.get("wear_class", "Even Wear"),
                defect_class=w.get("defect_class", "None"),
                internal_check=w.get("internal_check", "Clean / Visual Only"),
                wheel_position=w.get("wheel_position", ""),
            )
            if intake_preview["status"] == "IN_STOCK":
                sz = _up(ev.get("size") or w.get("size"))
                size_counts[sz] = size_counts.get(sz, 0) + 1

    bill_insert = {
        "shop_name": str(bill_req.get("shop_name") or "").strip(),
        "customer_name": str(bill_req.get("customer_name") or "").strip(),
        "customer_phone": str(bill_req.get("customer_phone") or "").strip(),
        "vehicle_reg": _up(bill_req.get("vehicle_reg")),
        "vehicle_layout": _up(bill_req.get("vehicle_layout") or "4-WHEELER"),
        "default_intent": _up(bill_req.get("default_intent") or "NEW"),
        "wheel_count": len(wheels),
        "total_replacement_inr": 0,
        "total_trade_credit_inr": 0,
        "net_settlement_inr": 0,
        "settlement_type": "EVEN_SWAP",
        "est_dealer_profit_inr": 0,
        "total_epr_kg": 0,
        "line_items": [],
    }
    try:
        br = requests.post(
            f"{url}/rest/v1/dealer_bills",
            headers=_supabase_headers(key, prefer="return=representation"),
            json=bill_insert,
            timeout=15,
        )
        if br.status_code not in (200, 201):
            return False, f"Failed creating bill HTTP {br.status_code}: {br.text[:180]}"
        bill_row = br.json()[0]
        bill_id = bill_row["id"]
        bill_code = bill_row["bill_code"]
    except Exception as e:
        return False, f"Bill creation error: {e}"

    total_replacement = 0.0
    total_credit = 0.0
    total_dealer_profit = 0.0
    total_epr_kg = 0.0
    processed_lines = []

    for w in wheels:
        intent = _up(w.get("intent") or "NEW")
        pos = _up(w.get("wheel_position") or "WHEEL")
        ev = w.get("evaluation") or {}
        sz = _up(ev.get("size") or w.get("size") or "UNKNOWN")
        cat = ev.get("category") or "Passenger Car"
        w_brand = _up(w.get("brand") or "UNKNOWN")
        w_model = _up(w.get("brand_model"))

        intake = classify_used_tyre_intake(
            ev,
            wear_class=w.get("wear_class", "Even Wear"),
            defect_class=w.get("defect_class", "None"),
            internal_check=w.get("internal_check", "Clean / Visual Only"),
            wheel_position=pos,
        )

        matched_cnt = size_counts.get(sz, 1)
        pair_bonus_mult = 1.0
        if intake["status"] == "IN_STOCK" and cat not in SINGLE_AXLE_CATEGORIES and float(ev.get("set_multiplier") or 1.0) < 1.0:
            if matched_cnt >= 4:
                pair_bonus_mult = round(1.12 / 0.88, 4)
            elif matched_cnt >= 2:
                pair_bonus_mult = round(1.05 / 0.88, 4)

        adj_exchange = round(intake["exchange_credit_inr"] * pair_bonus_mult, 0)
        adj_cash = round(intake["cash_buyback_inr"] * pair_bonus_mult, 0)

        override_credit = w.get("custom_credit_inr")
        if intent == "INSPECT_ONLY":
            trade_credit = 0.0
        elif override_credit is not None and float(override_credit) >= 0:
            trade_credit = round(float(override_credit), 0)
        elif intent == "CASH_ONLY":
            trade_credit = adj_cash
        else:
            trade_credit = adj_exchange

        rep_price = 0.0
        rep_cost = 0.0
        rep_label = "NO REPLACEMENT (CASH BUYBACK ONLY)" if intent == "CASH_ONLY" else "INSPECTION ONLY"
        outgoing_ref = ""

        if intent == "NEW":
            rep_price = round(float(w.get("replacement_price_inr") or ev.get("live_mrp") or 0.0), 0)
            rep_cost = round(float(w.get("replacement_cost_inr") or (rep_price * 0.84)), 0)
            rep_label = _up(w.get("replacement_label") or f"NEW TYRE ({sz})")
            new_sku_id = w.get("new_sku_id")
            if new_sku_id:
                ok_adj, sku_res = adjust_new_stock(
                    int(new_sku_id),
                    qty_delta=-1,
                    supabase_url=url,
                    supabase_key=key,
                )
                if ok_adj and isinstance(sku_res, dict):
                    outgoing_ref = sku_res.get("sku_code") or f"SKU-{new_sku_id}"
                    if float(sku_res.get("dealer_cost_inr") or 0) > 0:
                        rep_cost = float(sku_res["dealer_cost_inr"])

        elif intent == "USED":
            rep_price = round(float(w.get("replacement_price_inr") or 0.0), 0)
            rep_cost = round(float(w.get("replacement_cost_inr") or (rep_price * 0.74)), 0)
            rep_label = _up(w.get("replacement_label") or f"USED TYRE ({sz})")
            used_stock_id = w.get("used_stock_id")
            if used_stock_id:
                ok_u, u_res = update_used_tyre_status(
                    int(used_stock_id),
                    new_status="SOLD",
                    sold_price_inr=rep_price,
                    sold_bill_code=bill_code,
                    reason=f"Sold via {bill_code} ({pos})",
                    supabase_url=url,
                    supabase_key=key,
                )
                if ok_u and isinstance(u_res, dict):
                    outgoing_ref = u_res.get("stock_tag") or f"UT-{used_stock_id}"
                    if float(u_res.get("buyback_cost_inr") or 0) > 0:
                        rep_cost = float(u_res["buyback_cost_inr"])

        incoming_tag = ""
        if intent in ("NEW", "USED", "CASH_ONLY"):
            incoming_payload = {
                "size": sz,
                "category": cat,
                "brand": w_brand,
                "brand_model": w_model,
                "inner_mm": float(w.get("inner_mm") or 0),
                "center_mm": float(w.get("center_mm") or 0),
                "outer_mm": float(w.get("outer_mm") or 0),
                "min_mm": float(ev.get("min_mm") or min(float(w.get("inner_mm") or 0), float(w.get("center_mm") or 0), float(w.get("outer_mm") or 0))),
                "rem_life_pct": float(ev.get("rem_life_pct") or 0),
                "dot_week": int(w.get("dot_week") or 26),
                "dot_year": int(w.get("dot_year") or 2024),
                "age_years": float(ev.get("age_years") or 0),
                "wear_class": w.get("wear_class") or "Even Wear",
                "defect_class": w.get("defect_class") or "None",
                "internal_check": w.get("internal_check") or "Clean / Visual Only",
                "diagnosed_fault": (ev.get("diagnostics") or {}).get("primary_diagnosis", ""),
                "fraud_flags": " | ".join(ev.get("fraud_flags") or []),
                "weight_kg": float(ev.get("weight_kg") or 8.0),
                "grade": intake["grade"],
                "axle_restriction": intake["axle_restriction"],
                "status": intake["status"],
                "status_reason": intake["status_reason"],
                "buyback_cost_inr": trade_credit,
                "selling_price_inr": intake["used_selling_price_inr"],
                "source_bill_code": bill_code,
            }
            try:
                ur = requests.post(
                    f"{url}/rest/v1/used_tyre_inventory",
                    headers=_supabase_headers(key, prefer="return=representation"),
                    json=incoming_payload,
                    timeout=12,
                )
                if ur.status_code in (200, 201) and ur.json():
                    incoming_tag = ur.json()[0].get("stock_tag", "")
            except Exception:
                pass

            try:
                fb_payload = {
                    "size": sz,
                    "category": cat,
                    "brand": w_brand,
                    "brand_model": w_model,
                    "quantity_set": matched_cnt,
                    "inner_mm": float(w.get("inner_mm") or 0),
                    "center_mm": float(w.get("center_mm") or 0),
                    "outer_mm": float(w.get("outer_mm") or 0),
                    "dot_week": int(w.get("dot_week") or 26),
                    "dot_year": int(w.get("dot_year") or 2024),
                    "wear_class": w.get("wear_class") or "Even Wear",
                    "defect_class": w.get("defect_class") or "None",
                    "internal_check": w.get("internal_check") or "Clean / Visual Only",
                    "base_formula_quote": float(ev.get("base_formula_quote") or 0),
                    "ml_residual": float(ev.get("ml_residual") or 0),
                    "final_predicted_quote": float(ev.get("final_predicted_quote") or 0),
                    "actual_dealer_quote": trade_credit if trade_credit > 0 else None,
                    "diagnosed_fault": (ev.get("diagnostics") or {}).get("primary_diagnosis", ""),
                    "cpr_epr_kg": float((ev.get("epr") or {}).get("recoverable_rubber_kg") or 0),
                    "fraud_flags": " | ".join(ev.get("fraud_flags") or []),
                    "scale_calibrated": bool(w.get("scale_calibrated", False)),
                }
                requests.post(
                    f"{url}/rest/v1/trade_in_feedback",
                    headers=_supabase_headers(key),
                    json=fb_payload,
                    timeout=10,
                )
            except Exception:
                pass

        rep_margin = (rep_price - rep_cost) if intent in ("NEW", "USED") else 0.0
        casing_expected_val = intake["used_selling_price_inr"] if intent != "INSPECT_ONLY" else 0.0
        casing_margin = (casing_expected_val - trade_credit) if intent != "INSPECT_ONLY" else 0.0
        line_profit = round(rep_margin + casing_margin, 0)

        line_net = round(rep_price - trade_credit, 0)
        epr_kg = float((ev.get("epr") or {}).get("recoverable_rubber_kg") or 0.0)

        total_replacement += rep_price
        total_credit += trade_credit
        total_dealer_profit += line_profit
        total_epr_kg += epr_kg

        processed_lines.append({
            "wheel_position": pos,
            "size": sz,
            "category": cat,
            "brand": w_brand,
            "brand_model": w_model,
            "intent": intent,
            "inner_mm": float(w.get("inner_mm") or 0),
            "center_mm": float(w.get("center_mm") or 0),
            "outer_mm": float(w.get("outer_mm") or 0),
            "min_mm": float(ev.get("min_mm") or 0),
            "rem_life_pct": float(ev.get("rem_life_pct") or 0),
            "dot_week": int(w.get("dot_week") or 26),
            "dot_year": int(w.get("dot_year") or 2024),
            "age_years": float(ev.get("age_years") or 0),
            "safety_status": (ev.get("diagnostics") or {}).get("safety_status", "-"),
            "primary_diagnosis": (ev.get("diagnostics") or {}).get("primary_diagnosis", "-"),
            "all_diagnoses": (ev.get("diagnostics") or {}).get("all_diagnoses", []),
            "fraud_flags": ev.get("fraud_flags") or [],
            "recommended_route": ev.get("recommended_route") or "",
            "base_formula_quote": float(ev.get("base_formula_quote") or 0),
            "ml_residual": float(ev.get("ml_residual") or 0),
            "waterfall": ev.get("waterfall") or [],
            "epr": ev.get("epr") or {},
            "intake_status": intake["status"] if intent != "INSPECT_ONLY" else "NOT_TRADED",
            "intake_grade": intake["grade"] if intent != "INSPECT_ONLY" else "-",
            "intake_reason": intake["status_reason"] if intent != "INSPECT_ONLY" else "Inspection Only",
            "incoming_stock_tag": incoming_tag,
            "replacement_label": rep_label,
            "outgoing_stock_ref": outgoing_ref,
            "replacement_price_inr": rep_price,
            "replacement_cost_inr": rep_cost,
            "trade_credit_inr": trade_credit,
            "expected_resale_inr": casing_expected_val,
            "line_net_inr": line_net,
            "est_line_profit_inr": line_profit,
        })

    net_settlement = round(total_replacement - total_credit, 0)
    if net_settlement > 0:
        settlement_type = "CUSTOMER_PAYS"
    elif net_settlement < 0:
        settlement_type = "SHOP_PAYOUT"
    else:
        settlement_type = "EVEN_SWAP"

    final_update = {
        "total_replacement_inr": round(total_replacement, 0),
        "total_trade_credit_inr": round(total_credit, 0),
        "net_settlement_inr": net_settlement,
        "settlement_type": settlement_type,
        "est_dealer_profit_inr": round(total_dealer_profit, 0),
        "total_epr_kg": round(total_epr_kg, 2),
        "line_items": processed_lines,
    }
    try:
        pr = requests.patch(
            f"{url}/rest/v1/dealer_bills?id=eq.{bill_id}",
            headers=_supabase_headers(key, prefer="return=representation"),
            json=final_update,
            timeout=15,
        )
        if pr.status_code in (200, 201) and pr.json():
            return True, pr.json()[0]
    except Exception:
        pass

    bill_row.update(final_update)
    return True, bill_row


def list_recent_bills(limit: int = 30, supabase_url: str = "", supabase_key: str = "") -> list[dict]:
    url, key = _sb_creds(supabase_url, supabase_key)
    if not url or not key:
        return []
    try:
        resp = requests.get(
            f"{url}/rest/v1/dealer_bills?select=*&order=created_at.desc&limit={int(limit)}",
            headers=_supabase_headers(key),
            timeout=15,
        )
        if resp.status_code == 200:
            return resp.json() or []
    except Exception:
        pass
    return []
