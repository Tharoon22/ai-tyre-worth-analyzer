import json
import os
import re
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

IST = timezone(timedelta(hours=5, minutes=30))
GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]
GENERIC_BRANDS = {"", "UNKNOWN", "UNBRANDED", "GENERIC", "OTHER", "NA", "N/A", "NONE"}


def _supabase_headers(key: str) -> dict[str, str]:
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def _clean_size(size: str) -> str:
    return re.sub(r"\s+", " ", (size or "").strip().upper())


def _clean_brand(brand: str) -> str:
    return re.sub(r"\s+", " ", (brand or "").strip().upper())


def _clean_model(model: str) -> str:
    return re.sub(r"\s+", " ", (model or "").strip().upper())


def _round_to_50(val: float) -> int:
    return int(round(val / 50.0) * 50)


def _compute_shelf_age_years(dot_year: int | None, dot_week: int | None, today_dt: date | None = None) -> float:
    now_d = today_dt or datetime.now(IST).date()
    if not dot_year or int(dot_year) < 2005:
        return 0.5
    yr = int(dot_year)
    wk = int(dot_week) if (dot_week and 1 <= int(dot_week) <= 52) else 26
    try:
        mfg_d = date.fromisocalendar(yr, wk, 1)
    except ValueError:
        mfg_d = date(yr, 7, 1)
    age_days = max(0, (now_d - mfg_d).days)
    return round(age_days / 365.25, 2)


def _dot_floor_policy(age_years: float) -> tuple[str, float, float, bool]:
    """
    Returns (tier_name, min_margin_pct, clearance_discount_pct, allow_price_hike).
    DOT-tiered protection:
      Fresh (<1y):          6% floor, 0% clearance, hikes allowed
      FIFO (1-1.99y):       4% floor, 0% clearance, small hikes held
      Aging (2-3.49y):      2% floor, 15% clearance, hikes blocked
      Clearance (3.5-5y):   0% floor, 30% clearance, hikes blocked
      Expired (>=5y):       EXPIRED (do not sell as new)
    """
    if age_years >= 5.0:
        return ("EXPIRED", 0.0, 0.0, False)
    if age_years >= 3.5:
        return ("CLEARANCE", 0.0, 30.0, False)
    if age_years >= 2.0:
        return ("OLD_STOCK", 2.0, 15.0, False)
    if age_years >= 1.0:
        return ("SLIGHT_AGE", 4.0, 0.0, False)
    return ("FRESH", 6.0, 0.0, True)


def compute_reprice_advice(
    sku: dict[str, Any],
    brand_snap: dict[str, Any] | None = None,
    size_fallback_mrp: float | None = None,
    today_dt: date | None = None,
) -> dict[str, Any]:
    """
    Intelligent multi-factor counter repricing advisor.
    Never overwrites manual prices automatically; returns an explainable 1-tap recommendation.
    """
    sell = float(sku.get("selling_price_inr") or 0)
    cost = float(sku.get("dealer_cost_inr") or 0)
    qty = int(sku.get("qty_in_stock") or 0)
    locked = bool(sku.get("price_locked", False))

    age_years = sku.get("shelf_age_years")
    if age_years is None:
        age_years = _compute_shelf_age_years(sku.get("dot_year"), sku.get("dot_week"), today_dt=today_dt)
    age_years = float(age_years)

    tier, floor_pct, clearance_pct, allow_hike = _dot_floor_policy(age_years)
    floor_price = _round_to_50(cost * (1.0 + floor_pct / 100.0)) if cost > 0 else 0

    mkt_mrp = None
    prev_mrp = None
    mkt_source = ""
    mkt_date = ""
    if brand_snap:
        mkt_mrp = float(brand_snap.get("live_7d_median_mrp") or brand_snap.get("daily_mrp") or 0) or None
        prev_mrp = float(brand_snap.get("prev_mrp") or 0) or None
        mkt_source = str(brand_snap.get("price_source") or "")
        mkt_date = str(brand_snap.get("snapshot_date") or "")[:10]
    elif size_fallback_mrp and float(size_fallback_mrp) > 0:
        mkt_mrp = float(size_fallback_mrp)
        mkt_source = "Size_Baseline"

    is_web_verified = "web" in mkt_source.lower()
    confidence = "HIGH" if is_web_verified else ("LOW" if mkt_mrp else "NONE")

    base_meta = {
        "market_mrp": round(mkt_mrp, 0) if mkt_mrp else None,
        "prev_market_mrp": round(prev_mrp, 0) if prev_mrp else None,
        "market_source": mkt_source,
        "market_date": mkt_date,
        "shelf_age_years": age_years,
        "dot_tier": tier,
        "floor_margin_pct": floor_pct,
        "floor_price_inr": floor_price,
        "price_locked": locked,
        "confidence": confidence,
    }

    # Gate 1: Expired new stock (>5 yrs DOT)
    if tier == "EXPIRED":
        return {
            **base_meta,
            "action": "EXPIRED",
            "recommended_price_inr": None,
            "delta_inr": 0,
            "delta_pct": 0.0,
            "badge": "EXPIRED (>5y DOT)",
            "reason": f"Unused batch is {age_years:.1f} yrs old — do not bill as new.",
        }

    # Gate 2: Dealer explicitly pinned this SKU price
    if locked:
        return {
            **base_meta,
            "action": "LOCKED",
            "recommended_price_inr": round(sell, 0),
            "delta_inr": 0,
            "delta_pct": 0.0,
            "badge": "Price Locked",
            "reason": "Manual lock active — automated repricing paused for this batch.",
        }

    # Gate 3: No market benchmark yet
    if not mkt_mrp or sell <= 0:
        return {
            **base_meta,
            "action": "HOLD",
            "recommended_price_inr": round(sell, 0),
            "delta_inr": 0,
            "delta_pct": 0.0,
            "badge": "Sync Brand MRP",
            "reason": "No brand-wise market snapshot synced yet. Tap 'Sync Brand Prices' to check live MRP.",
        }

    # Target price factors in DOT clearance discount for aging stock (2y+)
    target_raw = mkt_mrp * (1.0 - clearance_pct / 100.0)
    if qty >= 8 and tier in ("SLIGHT_AGE", "OLD_STOCK"):
        target_raw *= 0.985

    # Respect DOT-tiered margin floor above dealer cost
    clamped_to_floor = False
    if floor_price > 0 and target_raw < floor_price:
        target_raw = float(floor_price)
        clamped_to_floor = True

    rec_price = _round_to_50(target_raw)
    delta_inr = int(rec_price - round(sell))
    delta_pct = round((delta_inr / sell) * 100.0, 1) if sell > 0 else 0.0

    # Gate 4: Noise filter (<2% AND <₹100 difference)
    if abs(delta_pct) < 2.0 and abs(delta_inr) < 100:
        return {
            **base_meta,
            "action": "HOLD",
            "recommended_price_inr": round(sell, 0),
            "delta_inr": 0,
            "delta_pct": delta_pct,
            "badge": "Hold (Aligned)",
            "reason": f"Counter ₹{int(round(sell)):,} is within ±2% of market ₹{int(round(mkt_mrp)):,}.",
        }

    # Gate 5: Market wants a HIKE
    if delta_inr > 0:
        if not allow_hike:
            return {
                **base_meta,
                "action": "HOLD",
                "recommended_price_inr": round(sell, 0),
                "delta_inr": 0,
                "delta_pct": delta_pct,
                "badge": f"Hold ({tier.replace('_', ' ').title()})",
                "reason": (
                    f"Market rose to ₹{int(round(mkt_mrp)):,}, but batch is {age_years:.1f} yrs old — "
                    f"hold ₹{int(round(sell)):,} to clear stock faster instead of raising price."
                ),
            }
        if not is_web_verified:
            return {
                **base_meta,
                "action": "REVIEW",
                "recommended_price_inr": rec_price,
                "delta_inr": delta_inr,
                "delta_pct": delta_pct,
                "badge": f"Check ₹{rec_price:,} (Est)",
                "reason": (
                    f"AI estimate suggests +₹{delta_inr:,} ({delta_pct:+.1f}%), "
                    f"but source is not web-verified — confirm with distributor first."
                ),
            }
        return {
            **base_meta,
            "action": "RAISE",
            "recommended_price_inr": rec_price,
            "delta_inr": delta_inr,
            "delta_pct": delta_pct,
            "badge": f"▲ Raise to ₹{rec_price:,}",
            "reason": (
                f"Fresh DOT ({age_years:.1f}y) + web-verified market MRP ₹{int(round(mkt_mrp)):,} "
                f"(+{delta_pct:.1f}% above current counter price)."
            ),
        }

    # Gate 6: Market / DOT aging wants a DROP
    if not is_web_verified and clearance_pct == 0:
        return {
            **base_meta,
            "action": "REVIEW",
            "recommended_price_inr": rec_price,
            "delta_inr": delta_inr,
            "delta_pct": delta_pct,
            "badge": f"Check ₹{rec_price:,} (Est)",
            "reason": (
                f"Estimate is lower ({delta_pct:.1f}%), but not web-verified — verify before discounting."
            ),
        }

    floor_note = (
        f" Protected by {int(floor_pct)}% DOT margin floor (₹{floor_price:,})."
        if clamped_to_floor
        else f" Safely above {int(floor_pct)}% margin floor (₹{floor_price:,})."
    )
    age_note = f" Includes -{int(clearance_pct)}% aging clearance." if clearance_pct > 0 else ""
    return {
        **base_meta,
        "action": "DROP",
        "recommended_price_inr": rec_price,
        "delta_inr": delta_inr,
        "delta_pct": delta_pct,
        "badge": f"▼ Drop to ₹{rec_price:,}",
        "reason": f"Market MRP ₹{int(round(mkt_mrp)):,} ({delta_pct:.1f}%).{age_note}{floor_note}".strip(),
    }


def _parse_json_from_text(text: str) -> dict[str, Any]:
    if not text:
        return {}
    cleaned = text.strip()
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


def query_gemini_brand_mrp(
    size: str,
    brand: str,
    model: str = "",
    api_key: str = "",
) -> dict[str, Any]:
    """
    Uses Gemini REST API with Google Search grounding to verify live Indian retail MRP (INR)
    for a specific tyre size + brand + model.
    """
    sz = _clean_size(size)
    br = _clean_brand(brand)
    md = _clean_model(model)
    if not api_key or not sz or br in GENERIC_BRANDS:
        return {"ok": False, "error": "Missing API key, size, or brand."}

    tyre_desc = f"{br} {md} {sz}".replace("  ", " ").strip()
    prompt = (
        f"Find the current new retail selling price in India (INR, single tyre, inclusive of GST) "
        f"for this exact tyre: {tyre_desc}. "
        f"Check Indian retail tyre portals (TyreDekho, Tyremarket, Amazon India, Flipkart, official brand sites). "
        f"Ignore used/second-hand listings and multi-tyre pack prices. "
        f"Return ONLY valid JSON with keys: "
        f"{{\"mrp_inr\": <integer single-tyre INR price>, \"verified_from_web\": <true/false>, \"source_notes\": \"<short 1-line source note>\"}}."
    )

    last_err = "No model responded"
    for model_id in GEMINI_MODELS:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.1},
        }
        try:
            r = requests.post(endpoint, json=payload, timeout=25)
            if r.status_code != 200:
                last_err = f"{model_id} HTTP {r.status_code}"
                continue
            body = r.json()
            cands = body.get("candidates") or []
            if not cands:
                continue
            cand = cands[0]
            parts = (cand.get("content") or {}).get("parts") or []
            raw_text = "\n".join(str(p.get("text") or "") for p in parts)
            parsed = _parse_json_from_text(raw_text)
            mrp = float(parsed.get("mrp_inr") or 0)
            if mrp < 400 or mrp > 250000:
                last_err = f"{model_id} invalid MRP {mrp}"
                continue

            gm = cand.get("groundingMetadata") or {}
            chunks = gm.get("groundingChunks") or []
            has_web_chunks = len(chunks) > 0
            source = "AI_Verified_Web" if (has_web_chunks and parsed.get("verified_from_web", True)) else "AI_Model_Estimate"
            return {
                "ok": True,
                "size": sz,
                "brand": br,
                "model": md,
                "daily_mrp": round(mrp, 0),
                "price_source": source,
                "source_notes": str(parsed.get("source_notes") or f"{model_id} ({len(chunks)} web refs)")[:180],
                "model_used": model_id,
            }
        except Exception as exc:
            last_err = str(exc)
            continue

    return {"ok": False, "error": last_err}


def upsert_brand_snapshot(
    size: str,
    brand: str,
    model: str,
    daily_mrp: float,
    price_source: str,
    source_notes: str = "",
    supabase_url: str = "",
    supabase_key: str = "",
    snapshot_date: date | None = None,
) -> tuple[bool, Any]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key:
        return False, "Missing Supabase credentials"

    sz = _clean_size(size)
    br = _clean_brand(brand)
    md = _clean_model(model)
    snap_d = snapshot_date or datetime.now(IST).date()
    hdrs = _supabase_headers(key)

    recent_prices = [float(daily_mrp)]
    try:
        r_hist = requests.get(
            f"{url}/rest/v1/brand_market_snapshots",
            headers=hdrs,
            params={
                "select": "daily_mrp,snapshot_date",
                "size": f"eq.{sz}",
                "brand": f"eq.{br}",
                "model": f"eq.{md}",
                "snapshot_date": f"lt.{snap_d.isoformat()}",
                "order": "snapshot_date.desc",
                "limit": "6",
            },
            timeout=10,
        )
        if r_hist.status_code == 200 and isinstance(r_hist.json(), list):
            for row in r_hist.json():
                val = float(row.get("daily_mrp") or 0)
                if val > 0:
                    recent_prices.append(val)
    except Exception:
        pass

    median_7d = round(float(statistics.median(recent_prices)), 0)
    record = {
        "snapshot_date": snap_d.isoformat(),
        "size": sz,
        "brand": br,
        "model": md,
        "daily_mrp": round(float(daily_mrp), 0),
        "live_7d_median_mrp": median_7d,
        "price_source": price_source,
        "source_notes": (source_notes or "")[:200],
    }

    try:
        up_hdrs = {**hdrs, "Prefer": "resolution=merge-duplicates,return=representation"}
        r_up = requests.post(
            f"{url}/rest/v1/brand_market_snapshots?on_conflict=snapshot_date,size,brand,model",
            headers=up_hdrs,
            json=record,
            timeout=12,
        )
        if r_up.status_code in (200, 201):
            rows = r_up.json()
            return True, (rows[0] if isinstance(rows, list) and rows else record)
        return False, f"HTTP {r_up.status_code}: {r_up.text[:200]}"
    except Exception as exc:
        return False, str(exc)


def fetch_latest_brand_snapshots_map(
    supabase_url: str = "",
    supabase_key: str = "",
    sizes: list[str] | None = None,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """
    Returns {(SIZE, BRAND, MODEL): {snapshot_date, live_7d_median_mrp, prev_mrp, price_source, ...}}
    and also stores a brand-only fallback key (SIZE, BRAND, "") so model typos still match.
    """
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key:
        return {}

    params: dict[str, str] = {
        "select": "snapshot_date,size,brand,model,daily_mrp,live_7d_median_mrp,price_source,source_notes",
        "order": "snapshot_date.desc",
        "limit": "1000",
    }
    if sizes:
        clean_sizes = sorted({_clean_size(s) for s in sizes if _clean_size(s)})
        if clean_sizes:
            quoted = ",".join(f'"{s}"' for s in clean_sizes)
            params["size"] = f"in.({quoted})"

    try:
        r = requests.get(
            f"{url}/rest/v1/brand_market_snapshots",
            headers=_supabase_headers(key),
            params=params,
            timeout=12,
        )
        if r.status_code != 200 or not isinstance(r.json(), list):
            return {}
    except Exception:
        return {}

    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in r.json():
        sz = _clean_size(row.get("size") or "")
        br = _clean_brand(row.get("brand") or "")
        md = _clean_model(row.get("model") or "")
        if not sz or not br:
            continue
        for k in ((sz, br, md), (sz, br, "")):
            if k not in out:
                out[k] = {
                    "snapshot_date": str(row.get("snapshot_date") or "")[:10],
                    "size": sz,
                    "brand": br,
                    "model": md,
                    "daily_mrp": float(row.get("daily_mrp") or 0),
                    "live_7d_median_mrp": float(row.get("live_7d_median_mrp") or row.get("daily_mrp") or 0),
                    "prev_mrp": None,
                    "price_source": str(row.get("price_source") or ""),
                    "source_notes": str(row.get("source_notes") or ""),
                }
            elif out[k]["prev_mrp"] is None and str(row.get("snapshot_date") or "")[:10] < out[k]["snapshot_date"]:
                out[k]["prev_mrp"] = float(row.get("live_7d_median_mrp") or row.get("daily_mrp") or 0)
    return out


def enrich_inventory_with_repricing(
    rows: list[dict[str, Any]],
    supabase_url: str = "",
    supabase_key: str = "",
    size_mrp_map: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    if not rows:
        return rows
    sizes = [str(r.get("size") or "") for r in rows]
    brand_map = fetch_latest_brand_snapshots_map(
        supabase_url=supabase_url, supabase_key=supabase_key, sizes=sizes
    )
    fallback_map = size_mrp_map or {}

    enriched = []
    for r in rows:
        item = dict(r)
        sz = _clean_size(item.get("size") or "")
        br = _clean_brand(item.get("brand") or "")
        md = _clean_model(item.get("model") or "")
        snap = brand_map.get((sz, br, md)) or brand_map.get((sz, br, ""))
        advice = compute_reprice_advice(
            item,
            brand_snap=snap,
            size_fallback_mrp=fallback_map.get(sz),
        )
        item["price_locked"] = bool(item.get("price_locked", False))
        item["brand_market_mrp"] = advice.get("market_mrp")
        item["brand_price_source"] = advice.get("market_source") or ""
        item["reprice_advice"] = advice
        enriched.append(item)
    return enriched


def set_new_stock_price_lock(
    item_id: int,
    locked: bool,
    supabase_url: str = "",
    supabase_key: str = "",
) -> tuple[bool, Any]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key:
        return False, "Missing Supabase credentials"
    try:
        r = requests.patch(
            f"{url}/rest/v1/new_tyre_inventory?id=eq.{int(item_id)}",
            headers=_supabase_headers(key),
            json={"price_locked": bool(locked)},
            timeout=10,
        )
        if r.status_code in (200, 204):
            rows = r.json() if r.text else []
            return True, (rows[0] if isinstance(rows, list) and rows else {"id": item_id, "price_locked": bool(locked)})
        return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as exc:
        return False, str(exc)


def sync_inventory_brand_prices(
    max_items: int = 20,
    force: bool = False,
    supabase_url: str = "",
    supabase_key: str = "",
    api_key: str = "",
) -> dict[str, Any]:
    """
    Inventory-First Brand Sync:
    Fetches live retail MRPs for unique (size, brand, model) tuples stocked in new_tyre_inventory,
    prioritizing stale/missing entries first.
    """
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    gkey = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not url or not key:
        return {"ok": False, "error": "Missing Supabase credentials", "synced": 0}
    if not gkey:
        return {"ok": False, "error": "Missing GEMINI_API_KEY", "synced": 0}

    hdrs = _supabase_headers(key)
    try:
        r_inv = requests.get(
            f"{url}/rest/v1/new_tyre_inventory",
            headers=hdrs,
            params={"select": "size,brand,model,qty_in_stock", "qty_in_stock": "gt.0", "limit": "500"},
            timeout=12,
        )
        inv_rows = r_inv.json() if (r_inv.status_code == 200 and isinstance(r_inv.json(), list)) else []
    except Exception as exc:
        return {"ok": False, "error": str(exc), "synced": 0}

    unique_pairs: dict[tuple[str, str, str], int] = {}
    for row in inv_rows:
        sz = _clean_size(row.get("size") or "")
        br = _clean_brand(row.get("brand") or "")
        md = _clean_model(row.get("model") or "")
        if sz and br not in GENERIC_BRANDS:
            unique_pairs[(sz, br, md)] = unique_pairs.get((sz, br, md), 0) + int(row.get("qty_in_stock") or 0)

    if not unique_pairs:
        return {"ok": True, "synced": 0, "skipped_fresh": 0, "message": "No stocked SKUs with brand names found."}

    existing_map = fetch_latest_brand_snapshots_map(supabase_url=url, supabase_key=key)
    today_str = datetime.now(IST).date().isoformat()

    queue: list[tuple[str, tuple[str, str, str]]] = []
    skipped_fresh = 0
    for pair in unique_pairs:
        snap = existing_map.get(pair)
        last_dt = snap["snapshot_date"] if snap else ""
        if not force and last_dt == today_str:
            skipped_fresh += 1
            continue
        queue.append((last_dt or "0000-00-00", pair))

    queue.sort(key=lambda x: (x[0], x[1]))
    batch = queue[: max(1, int(max_items))]

    synced_items = []
    errors = []
    for _, (sz, br, md) in batch:
        qres = query_gemini_brand_mrp(sz, br, md, api_key=gkey)
        if not qres.get("ok"):
            errors.append(f"{sz} {br} {md}: {qres.get('error')}")
            continue
        ok, saved = upsert_brand_snapshot(
            size=sz,
            brand=br,
            model=md,
            daily_mrp=qres["daily_mrp"],
            price_source=qres["price_source"],
            source_notes=qres.get("source_notes", ""),
            supabase_url=url,
            supabase_key=key,
        )
        if ok:
            synced_items.append(saved)
        else:
            errors.append(f"{sz} {br}: {saved}")

    return {
        "ok": True,
        "total_stocked_pairs": len(unique_pairs),
        "synced": len(synced_items),
        "skipped_fresh": skipped_fresh,
        "remaining_in_queue": max(0, len(queue) - len(batch)),
        "items": synced_items,
        "errors": errors[:5],
    }


def compare_brand_market_prices(
    date_a: date,
    date_b: date,
    size: str = "",
    supabase_url: str = "",
    supabase_key: str = "",
) -> dict[str, Any]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    sz = _clean_size(size)
    rows: list[dict[str, Any]] = []
    used_rpc = False

    if url and key:
        try:
            r = requests.post(
                f"{url}/rest/v1/rpc/get_brand_market_comparison",
                headers=_supabase_headers(key),
                json={
                    "p_date_a": date_a.isoformat(),
                    "p_date_b": date_b.isoformat(),
                    "p_size": sz,
                },
                timeout=15,
            )
            if r.status_code == 200 and isinstance(r.json(), list):
                used_rpc = True
                for item in r.json():
                    p_a = float(item["price_a"]) if item.get("price_a") is not None else None
                    p_b = float(item["price_b"]) if item.get("price_b") is not None else None
                    diff = round(p_b - p_a, 0) if (p_a is not None and p_b is not None) else None
                    pct = (
                        round(((p_b - p_a) / p_a) * 100.0, 2)
                        if (p_a is not None and p_b is not None and p_a > 0)
                        else None
                    )
                    rows.append({
                        "size": item.get("size") or "",
                        "brand": item.get("brand") or "",
                        "model": item.get("model") or "",
                        "price_a": round(p_a, 0) if p_a is not None else None,
                        "date_a_actual": str(item.get("date_a_actual") or "")[:10],
                        "price_b": round(p_b, 0) if p_b is not None else None,
                        "date_b_actual": str(item.get("date_b_actual") or "")[:10],
                        "price_source": item.get("price_source_b") or "",
                        "diff_inr": diff,
                        "pct_change": pct,
                    })
        except Exception:
            pass

    rows.sort(
        key=lambda x: (
            x["size"],
            0 if (x["pct_change"] is not None and abs(x["pct_change"]) > 0) else 1,
            -abs(x["pct_change"]) if x["pct_change"] is not None else 0.0,
            x["brand"],
            x["model"],
        )
    )
    return {
        "date_a": date_a.isoformat(),
        "date_b": date_b.isoformat(),
        "size": sz,
        "used_rpc": used_rpc,
        "count": len(rows),
        "rows": rows,
    }


if __name__ == "__main__":
    res = sync_inventory_brand_prices(max_items=30, force=False)
    print(json.dumps(res, indent=2, default=str))
