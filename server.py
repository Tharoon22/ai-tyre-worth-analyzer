import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from scripts.inventory_service import (
    adjust_new_stock,
    classify_used_tyre_intake,
    enrich_position_diagnostics,
    finalize_dealer_bill,
    list_new_inventory,
    list_recent_bills,
    list_used_inventory,
    match_exact_stock,
    receive_new_stock,
    update_used_tyre_status,
)
from scripts.valuation_engine import (
    DEFECT_MULTIPLIERS,
    INTERNAL_MULTIPLIERS,
    WEAR_MULTIPLIERS,
    _supabase_headers,
    compute_image_quality_metrics,
    compute_validation_analytics,
    evaluate_tyre_worth,
    inspect_tyre_dual_pass,
    load_live_market_data,
    load_tyre_catalog,
    log_feedback_to_supabase,
    train_residual_ml_model,
    verify_live_frame_with_gemini,
)

from datetime import date as _bp_date, datetime as _bp_dt, timedelta as _bp_td

try:
    from scripts.brand_pricing_service import (
        IST as BRAND_IST,
        compare_brand_market_prices,
        enrich_inventory_with_repricing,
        query_gemini_brand_mrp,
        set_new_stock_price_lock,
        sync_inventory_brand_prices,
        upsert_brand_snapshot,
    )
except ImportError:
    from brand_pricing_service import (
        IST as BRAND_IST,
        compare_brand_market_prices,
        enrich_inventory_with_repricing,
        query_gemini_brand_mrp,
        set_new_stock_price_lock,
        sync_inventory_brand_prices,
        upsert_brand_snapshot,
    )
    
app = FastAPI(title="AI Tyre Worth Analyzer — Dealer OS", version="3.2")

STATIC_DIR = Path("static")
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

IST = timezone(timedelta(hours=5, minutes=30))
CACHE_TTL_SEC = 600
_cache: dict[str, Any] = {
    "ts": 0.0,
    "catalog": None,
    "market_df": None,
    "ml_state": None,
}

VEHICLE_GROUP_DEFAULT_CAT = {
    "2W": "Motorcycle",
    "3W": "Three-Wheeler",
    "4W": "Passenger Car",
    "MULTI": "Commercial Truck / Bus",
    "LOOSE": None,
}


def _env(key: str) -> str:
    return os.getenv(key, "").strip()


def _public_ml_status(ml_state: dict) -> dict:
    return {k: v for k, v in ml_state.items() if k != "model"}


def get_cached_state(force: bool = False) -> tuple[dict, Any, dict]:
    now = time.time()
    if force or _cache["catalog"] is None or (now - _cache["ts"]) > CACHE_TTL_SEC:
        url, key = _env("SUPABASE_URL"), _env("SUPABASE_KEY")
        _cache["catalog"] = load_tyre_catalog(url, key)
        _cache["market_df"] = load_live_market_data(url, key)
        _cache["ml_state"] = train_residual_ml_model(url, key)
        _cache["ts"] = now
    return _cache["catalog"], _cache["market_df"], _cache["ml_state"]


@app.get("/")
def serve_home():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found.")
    return FileResponse(str(index_path))


@app.get("/manifest.json")
def serve_manifest():
    return JSONResponse(
        {
            "id": "/",
            "name": "AI Tyre Worth Analyzer",
            "short_name": "TyreWorth OS",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "background_color": "#0f172a",
            "theme_color": "#0f172a",
            "description": "Dealer Tyre Inspection, Circular Inventory & Multi-Wheel Billing",
            "icons": [
                {
                    "src": "/static/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
                {
                    "src": "/static/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
            ],
        }
    )


@app.get("/sw.js")
def serve_service_worker():
    sw_path = STATIC_DIR / "sw.js"
    if not sw_path.exists():
        raise HTTPException(status_code=404, detail="static/sw.js not found.")
    return FileResponse(
        str(sw_path),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


@app.get("/.well-known/assetlinks.json")
def serve_assetlinks():
    al_path = STATIC_DIR / "assetlinks.json"
    if al_path.exists():
        return FileResponse(str(al_path), media_type="application/json")
    return JSONResponse([])

@app.get("/api/health")
def health():
    return {"status": "ok", "version": "3.2"}


@app.post("/api/refresh")
def refresh_cache():
    catalog, market_df, ml_state = get_cached_state(force=True)
    return {
        "ok": True,
        "catalog_count": len(catalog),
        "market_rows": len(market_df),
        "ml_status": _public_ml_status(ml_state),
    }


@app.get("/api/bootstrap")
def bootstrap():
    catalog, market_df, ml_state = get_cached_state()
    sizes = sorted(
        [
            {
                "size": v["size"],
                "category": v.get("category", ""),
                "vehicles": v.get("vehicle_examples", ""),
            }
            for v in catalog.values()
        ],
        key=lambda x: (x["category"], x["size"]),
    )
    brand_tiers = [
        "Premium (Michelin / Bridgestone / Pirelli / Continental / Yokohama)",
        "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)",
        "Budget / Unbranded",
    ]
    return {
        "catalog_count": len(sizes),
        "sizes": sizes,
        "brand_tiers": brand_tiers,
        "wear_classes": list(WEAR_MULTIPLIERS.keys()),
        "defect_classes": list(DEFECT_MULTIPLIERS.keys()),
        "internal_checks": list(INTERNAL_MULTIPLIERS.keys()),
        "ml_status": _public_ml_status(ml_state),
        "market_count": len(market_df),
    }


@app.get("/api/market")
def get_market_data():
    _, market_df, _ = get_cached_state()
    if market_df is None or market_df.empty:
        return {"rows": []}
    cols = [
        c
        for c in [
            "snapshot_date",
            "size",
            "category",
            "live_7d_median_mrp",
            "price_source",
            "scrap_rate_inr_kg",
        ]
        if c in market_df.columns
    ]
    clean_df = market_df[cols].fillna("")
    return {"rows": clean_df.to_dict(orient="records")}


def _parse_iso_date(raw: str, fallback: date) -> date:
    if not raw or not raw.strip():
        return fallback
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid date format '{raw}'. Expected YYYY-MM-DD.")


@app.get("/api/market/compare")
def compare_market_prices(
    date_a: str = Query("", description="From date YYYY-MM-DD (default: yesterday IST)"),
    date_b: str = Query("", description="To date YYYY-MM-DD (default: today IST)"),
):
    today_ist = datetime.now(IST).date()
    d_b = _parse_iso_date(date_b, today_ist)
    d_a = _parse_iso_date(date_a, d_b - timedelta(days=1))

    if d_a > d_b:
        d_a, d_b = d_b, d_a

    url, key = _env("SUPABASE_URL").rstrip("/"), _env("SUPABASE_KEY")
    rows: list[dict[str, Any]] = []
    available_dates: list[str] = []
    used_rpc = False

    if url and key:
        hdrs = _supabase_headers(key)
        try:
            r_cmp = requests.post(
                f"{url}/rest/v1/rpc/get_market_comparison",
                headers=hdrs,
                json={"p_date_a": d_a.isoformat(), "p_date_b": d_b.isoformat()},
                timeout=15,
            )
            if r_cmp.status_code == 200 and isinstance(r_cmp.json(), list):
                raw_rows = r_cmp.json()
                used_rpc = True
                for r in raw_rows:
                    p_a = float(r["price_a"]) if r.get("price_a") is not None else None
                    p_b = float(r["price_b"]) if r.get("price_b") is not None else None
                    diff = round(p_b - p_a, 0) if (p_a is not None and p_b is not None) else None
                    pct = (
                        round(((p_b - p_a) / p_a) * 100.0, 2)
                        if (p_a is not None and p_b is not None and p_a > 0)
                        else None
                    )
                    rows.append({
                        "size": r.get("size") or "",
                        "category": r.get("category") or "",
                        "price_a": round(p_a, 0) if p_a is not None else None,
                        "date_a_actual": str(r.get("date_a_actual") or "")[:10],
                        "price_b": round(p_b, 0) if p_b is not None else None,
                        "date_b_actual": str(r.get("date_b_actual") or "")[:10],
                        "price_source": r.get("price_source_b") or "",
                        "diff_inr": diff,
                        "pct_change": pct,
                    })
        except Exception:
            pass

        try:
            r_dt = requests.post(
                f"{url}/rest/v1/rpc/get_market_snapshot_dates",
                headers=hdrs,
                json={"p_limit": 120},
                timeout=10,
            )
            if r_dt.status_code == 200 and isinstance(r_dt.json(), list):
                available_dates = [
                    str(item.get("snapshot_date") or "")[:10]
                    for item in r_dt.json()
                    if item.get("snapshot_date")
                ]
        except Exception:
            pass

    if not used_rpc:
        _, market_df, _ = get_cached_state()
        if market_df is not None and not market_df.empty:
            for rec in market_df.fillna("").to_dict(orient="records"):
                p = float(rec.get("live_7d_median_mrp") or rec.get("daily_mrp") or 0)
                snap = str(rec.get("snapshot_date") or "")[:10]
                rows.append({
                    "size": rec.get("size") or "",
                    "category": rec.get("category") or "",
                    "price_a": round(p, 0) if p > 0 else None,
                    "date_a_actual": snap,
                    "price_b": round(p, 0) if p > 0 else None,
                    "date_b_actual": snap,
                    "price_source": rec.get("price_source") or "",
                    "diff_inr": 0.0,
                    "pct_change": 0.0,
                })

    # Default sort: biggest absolute % movers first, then alphabetical by size
    rows.sort(
        key=lambda x: (
            0 if (x["pct_change"] is not None and abs(x["pct_change"]) > 0) else 1,
            -abs(x["pct_change"]) if x["pct_change"] is not None else 0.0,
            x["size"],
        )
    )

    increased = sum(1 for r in rows if r["pct_change"] is not None and r["pct_change"] > 0)
    decreased = sum(1 for r in rows if r["pct_change"] is not None and r["pct_change"] < 0)
    unchanged = sum(1 for r in rows if r["pct_change"] is not None and r["pct_change"] == 0)
    new_only = sum(1 for r in rows if r["price_a"] is None and r["price_b"] is not None)

    return {
        "date_a": d_a.isoformat(),
        "date_b": d_b.isoformat(),
        "today_ist": today_ist.isoformat(),
        "used_rpc": used_rpc,
        "available_dates": available_dates,
        "summary": {
            "total": len(rows),
            "increased": increased,
            "decreased": decreased,
            "unchanged": unchanged,
            "new_sizes": new_only,
        },
        "rows": rows,
    }


@app.get("/api/analytics")
def get_validation_analytics():
    return compute_validation_analytics(_env("SUPABASE_URL"), _env("SUPABASE_KEY"))


# ==================== VISION GATE & DUAL-PASS INSPECTION ====================

@app.post("/api/gate")
async def gate_live_frame(
    file: UploadFile = File(...),
    scan_pass: str = Form("tread"),
    detect_coin: bool = Form(False),
):
    img_bytes = await file.read()
    if not img_bytes:
        raise HTTPException(status_code=400, detail="Empty camera frame.")

    metrics = compute_image_quality_metrics(img_bytes, detect_coin=detect_coin)

    if metrics["sharpness"] < 40.0:
        return {
            "ok": False,
            "stage": "opencv",
            "feedback": "Slightly blurry — hold steady or step back 5 cm.",
            "metrics": metrics,
        }
    if metrics["brightness"] < 32.0:
        return {
            "ok": False,
            "stage": "opencv",
            "feedback": "Too dark — tap Torch/Flash or move into brighter light.",
            "metrics": metrics,
        }

    gate_res = verify_live_frame_with_gemini(
        img_bytes, scan_pass=scan_pass, api_key=_env("GEMINI_API_KEY")
    )
    return {
        "ok": bool(gate_res.get("ok", False)),
        "stage": "gemini",
        "feedback": gate_res.get("feedback", ""),
        "detected_size_preview": gate_res.get("detected_size_preview"),
        "metrics": metrics,
    }


@app.post("/api/inspect")
async def inspect_photos(
    tread_file: UploadFile = File(...),
    sidewall_file: UploadFile | None = File(None),
    coin_present: bool = Form(False),
    vehicle_group: str = Form(""),
    wheel_position: str = Form(""),
):
    tread_bytes = await tread_file.read()
    if not tread_bytes:
        raise HTTPException(status_code=400, detail="Tread photo is required.")

    sidewall_bytes = await sidewall_file.read() if sidewall_file is not None else None
    if sidewall_bytes is not None and len(sidewall_bytes) == 0:
        sidewall_bytes = None

    vg = vehicle_group.strip().upper()
    pos = wheel_position.strip().upper()

    metrics = compute_image_quality_metrics(tread_bytes, detect_coin=coin_present)
    ai_res = inspect_tyre_dual_pass(
        tread_bytes=tread_bytes,
        sidewall_bytes=sidewall_bytes,
        coin_present=coin_present,
        px_per_mm=metrics.get("px_per_mm"),
        api_key=_env("GEMINI_API_KEY"),
        vehicle_group=vg,
        wheel_position=pos,
    )
    if "error" in ai_res:
        raise HTTPException(status_code=502, detail=ai_res["error"])

    if not ai_res.get("vehicle_segment_hint") and vg in VEHICLE_GROUP_DEFAULT_CAT:
        ai_res["vehicle_segment_hint"] = VEHICLE_GROUP_DEFAULT_CAT[vg]
    ai_res["wheel_position"] = pos

    return {
        "ai": ai_res,
        "photo_metrics": metrics,
    }


# ==================== VALUATION + 3-GATE INTAKE + EXACT STOCK MATCH ====================

class EvaluateRequest(BaseModel):
    size: str
    brand_tier: str = "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)"
    brand_model: str = ""
    quantity: int = 1
    inner_mm: float = 5.0
    center_mm: float = 5.0
    outer_mm: float = 5.0
    dot_week: int = 26
    dot_year: int = 2024
    wear_class: str = "Even Wear"
    defect_class: str = "None"
    internal_check: str = "Clean / Visual Only"
    hint_category: str | None = None
    vehicle_group: str = ""
    wheel_position: str = ""
    tread_type: str = "H/T"
    scale_calibrated: bool = False
    ai_confidence: str = "Medium"
    fraud_flags: list[str] = []
    photo_metrics: dict | None = None
    include_stock_match: bool = True


@app.post("/api/evaluate")
def evaluate_tyre(req: EvaluateRequest):
    if not req.size.strip():
        raise HTTPException(status_code=400, detail="Tyre size is required.")

    catalog, market_df, ml_state = get_cached_state()
    vg = req.vehicle_group.strip().upper()
    hint_cat = req.hint_category or VEHICLE_GROUP_DEFAULT_CAT.get(vg)

    result = evaluate_tyre_worth(
        size=req.size.strip().upper(),
        brand_tier=req.brand_tier,
        inner_mm=req.inner_mm,
        center_mm=req.center_mm,
        outer_mm=req.outer_mm,
        dot_week=req.dot_week,
        dot_year=req.dot_year,
        wear_class=req.wear_class,
        defect_class=req.defect_class,
        internal_check=req.internal_check,
        market_df=market_df,
        ml_state=ml_state,
        catalog=catalog,
        quantity=req.quantity,
        brand_model=req.brand_model.strip().upper(),
        hint_category=hint_cat,
        tread_type=req.tread_type,
        scale_calibrated=req.scale_calibrated,
        ai_confidence=req.ai_confidence,
        fraud_flags=req.fraud_flags,
        photo_metrics=req.photo_metrics,
        api_key=_env("GEMINI_API_KEY"),
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
        auto_register=True,
    )

    result = enrich_position_diagnostics(
        result,
        vehicle_group=vg,
        wheel_position=req.wheel_position,
        inner_mm=req.inner_mm,
        center_mm=req.center_mm,
        outer_mm=req.outer_mm,
    )
    result["intake"] = classify_used_tyre_intake(
        result,
        wear_class=req.wear_class,
        defect_class=req.defect_class,
        internal_check=req.internal_check,
        wheel_position=req.wheel_position,
    )

    if req.include_stock_match:
        result["stock_match"] = match_exact_stock(
            size=result["size"],
            min_tread_pct=0.0,
            supabase_url=_env("SUPABASE_URL"),
            supabase_key=_env("SUPABASE_KEY"),
        )

    if result.get("auto_discovered"):
        _cache["ts"] = 0.0
    return result


# ==================== SHOP INVENTORY (NEW + USED + RETREAD + SCRAP) ====================

@app.get("/api/inventory/new")
def api_list_new_inventory(size: str = "", in_stock_only: bool = False):
    rows = list_new_inventory(
        size=size,
        in_stock_only=in_stock_only,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    low_stock = sum(
        1 for r in rows if int(r.get("qty_in_stock") or 0) <= int(r.get("min_stock_alert") or 2)
    )
    total_units = sum(int(r.get("qty_in_stock") or 0) for r in rows)
    rows = enrich_inventory_with_repricing(rows)
    return {"rows": rows, "total_skus": len(rows), "total_units": total_units, "low_stock_count": low_stock}


class ReceiveNewStockRequest(BaseModel):
    size: str
    brand: str
    model: str = ""
    category: str = ""
    load_speed_rating: str = ""
    dot_week: int | None = None
    dot_year: int | None = None
    qty_add: int = 1
    min_stock_alert: int = 2
    dealer_cost_inr: float = 0
    selling_price_inr: float = 0


@app.post("/api/inventory/new/receive")
def api_receive_new_stock(req: ReceiveNewStockRequest):
    if not req.size.strip() or not req.brand.strip():
        raise HTTPException(status_code=400, detail="Size and Brand are required.")
    ok, res = receive_new_stock(
        size=req.size,
        brand=req.brand,
        model=req.model,
        qty_add=req.qty_add,
        dealer_cost_inr=req.dealer_cost_inr,
        selling_price_inr=req.selling_price_inr,
        category=req.category,
        load_speed_rating=req.load_speed_rating,
        dot_week=req.dot_week,
        dot_year=req.dot_year,
        min_stock_alert=req.min_stock_alert,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    if not ok:
        raise HTTPException(status_code=500, detail=str(res))
    return {"ok": True, "item": res}


class AdjustNewStockRequest(BaseModel):
    item_id: int
    qty_delta: int | None = None
    selling_price_inr: float | None = None
    dealer_cost_inr: float | None = None


@app.post("/api/inventory/new/adjust")
def api_adjust_new_stock(req: AdjustNewStockRequest):
    ok, res = adjust_new_stock(
        item_id=req.item_id,
        qty_delta=req.qty_delta,
        selling_price_inr=req.selling_price_inr,
        dealer_cost_inr=req.dealer_cost_inr,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    if not ok:
        raise HTTPException(status_code=500, detail=str(res))
    return {"ok": True, "item": res}


@app.get("/api/inventory/used")
def api_list_used_inventory(
    status: str = "",
    size: str = "",
    min_tread_pct: float = Query(0.0, ge=0.0, le=100.0),
):
    return list_used_inventory(
        status=status,
        size=size,
        min_tread_pct=min_tread_pct,
        run_sweeper=True,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )


class UsedStatusRequest(BaseModel):
    item_id: int
    new_status: str
    sold_price_inr: float | None = None
    reason: str = ""


@app.post("/api/inventory/used/status")
def api_update_used_status(req: UsedStatusRequest):
    ok, res = update_used_tyre_status(
        item_id=req.item_id,
        new_status=req.new_status,
        sold_price_inr=req.sold_price_inr,
        reason=req.reason,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    if not ok:
        raise HTTPException(status_code=500, detail=str(res))
    return {"ok": True, "item": res}


@app.get("/api/inventory/match")
def api_match_exact_stock(
    size: str,
    min_tread_pct: float = Query(0.0, ge=0.0, le=100.0),
):
    if not size.strip():
        raise HTTPException(status_code=400, detail="Size is required.")
    return match_exact_stock(
        size=size,
        min_tread_pct=min_tread_pct,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )


# ==================== CONSOLIDATED MULTI-WHEEL BILLING ====================

class FinalizeBillRequest(BaseModel):
    shop_name: str = ""
    customer_name: str = ""
    customer_phone: str = ""
    vehicle_reg: str = ""
    vehicle_layout: str = "4-WHEELER"
    default_intent: str = "NEW"
    wheels: list[dict[str, Any]]


@app.post("/api/bills/finalize")
def api_finalize_bill(req: FinalizeBillRequest):
    ok, res = finalize_dealer_bill(
        req.model_dump(),
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    if not ok:
        raise HTTPException(status_code=500, detail=str(res))
    _cache["ts"] = 0.0
    return {"ok": True, "bill": res}


@app.get("/api/bills")
def api_list_bills(limit: int = Query(30, ge=1, le=200)):
    rows = list_recent_bills(
        limit=limit,
        supabase_url=_env("SUPABASE_URL"),
        supabase_key=_env("SUPABASE_KEY"),
    )
    return {"rows": rows}


# ==================== GROUND-TRUTH FEEDBACK LOGGER ====================

class FeedbackRequest(BaseModel):
    size: str
    category: str
    brand: str = ""
    brand_model: str = ""
    quantity_set: int = 1
    inner_mm: float
    center_mm: float
    outer_mm: float
    dot_week: int
    dot_year: int
    wear_class: str
    defect_class: str
    internal_check: str
    base_formula_quote: float
    ml_residual: float = 0.0
    final_predicted_quote: float
    actual_dealer_quote: float | None = None
    vernier_actual_mm: float | None = None
    diagnosed_fault: str = ""
    cpr_epr_kg: float | None = None
    fraud_flags: str = ""
    scale_calibrated: bool = False


@app.post("/api/feedback")
def save_feedback(req: FeedbackRequest):
    record = req.model_dump()
    if record["actual_dealer_quote"] is not None and record["actual_dealer_quote"] <= 0:
        record["actual_dealer_quote"] = None
    if record["vernier_actual_mm"] is not None and record["vernier_actual_mm"] <= 0:
        record["vernier_actual_mm"] = None

    ok, msg = log_feedback_to_supabase(
        record, supabase_url=_env("SUPABASE_URL"), supabase_key=_env("SUPABASE_KEY")
    )
    if not ok:
        raise HTTPException(status_code=500, detail=msg)

    _cache["ts"] = 0.0
    return {"ok": True, "message": msg}
    
class PriceLockPayload(BaseModel):
    item_id: int
    locked: bool


class BrandSyncPayload(BaseModel):
    max_items: int = 15
    force: bool = False


class BrandLookupPayload(BaseModel):
    size: str
    brand: str
    model: str = ""


def _parse_brand_iso_date(val: str | None, fallback: _bp_date) -> _bp_date:
    if not val:
        return fallback
    try:
        return _bp_date.fromisoformat(val.strip()[:10])
    except ValueError:
        return fallback


@app.post("/api/inventory/new/lock")
def api_lock_new_stock_price(payload: PriceLockPayload):
    ok, result = set_new_stock_price_lock(
        item_id=payload.item_id,
        locked=payload.locked,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=str(result))
    return {"ok": True, "item": result}

class RepriceApplyPayload(BaseModel):
    item_id: int
    selling_price_inr: float


@app.post("/api/inventory/new/reprice")
def api_apply_new_stock_reprice(payload: RepriceApplyPayload):
    if payload.selling_price_inr <= 0:
        raise HTTPException(status_code=400, detail="Selling price must be greater than 0.")
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_KEY", "").strip()
    if not url or not key:
        raise HTTPException(status_code=500, detail="Missing Supabase credentials.")
    import requests as _req
    r = _req.patch(
        f"{url}/rest/v1/new_tyre_inventory?id=eq.{int(payload.item_id)}",
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        json={"selling_price_inr": round(float(payload.selling_price_inr), 0)},
        timeout=10,
    )
    if r.status_code not in (200, 204):
        raise HTTPException(status_code=400, detail=f"Supabase error: {r.text[:200]}")
    rows = r.json() if r.text else []
    return {
        "ok": True,
        "item": rows[0] if isinstance(rows, list) and rows else {"id": payload.item_id, "selling_price_inr": payload.selling_price_inr},
    }

@app.post("/api/market/brands/sync")
def api_sync_brand_prices(payload: BrandSyncPayload | None = None):
    cfg = payload or BrandSyncPayload()
    res = sync_inventory_brand_prices(
        max_items=max(1, min(int(cfg.max_items or 15), 35)),
        force=bool(cfg.force),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("error", "Brand sync failed"))
    return res


@app.post("/api/market/brands/lookup")
def api_lookup_single_brand_mrp(payload: BrandLookupPayload):
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY not configured on server.")
    qres = query_gemini_brand_mrp(
        size=payload.size,
        brand=payload.brand,
        model=payload.model,
        api_key=api_key,
    )
    if not qres.get("ok"):
        raise HTTPException(status_code=404, detail=qres.get("error", "Could not verify brand MRP."))
    ok, saved = upsert_brand_snapshot(
        size=qres["size"],
        brand=qres["brand"],
        model=qres["model"],
        daily_mrp=qres["daily_mrp"],
        price_source=qres["price_source"],
        source_notes=qres.get("source_notes", ""),
    )
    if not ok:
        raise HTTPException(status_code=500, detail=str(saved))
    return {"ok": True, "snapshot": saved, "model_used": qres.get("model_used")}


@app.get("/api/market/brands/compare")
def api_compare_brand_market(
    date_a: str | None = None,
    date_b: str | None = None,
    size: str = "",
):
    today_ist = _bp_dt.now(BRAND_IST).date()
    d_b = _parse_brand_iso_date(date_b, today_ist)
    d_a = _parse_brand_iso_date(date_a, d_b - _bp_td(days=1))
    if d_a > d_b:
        d_a, d_b = d_b, d_a
    data = compare_brand_market_prices(d_a, d_b, size=size)
    data["today_ist"] = today_ist.isoformat()
    return data
