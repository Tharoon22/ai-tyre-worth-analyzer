import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from scripts.valuation_engine import (
    DEFECT_MULTIPLIERS,
    INTERNAL_MULTIPLIERS,
    WEAR_MULTIPLIERS,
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

app = FastAPI(title="AI Tyre Worth Analyzer", version="2.1")

STATIC_DIR = Path("static")
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

CACHE_TTL_SEC = 600
_cache: dict[str, Any] = {
    "ts": 0.0,
    "catalog": None,
    "market_df": None,
    "ml_state": None,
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
            "name": "AI Tyre Worth Analyzer",
            "short_name": "TyreWorth AI",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#0f172a",
            "description": "Universal Live AI Tyre Scanner & 3-Tier Circular Valuation",
        }
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}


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


@app.get("/api/analytics")
def get_validation_analytics():
    return compute_validation_analytics(_env("SUPABASE_URL"), _env("SUPABASE_KEY"))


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
):
    tread_bytes = await tread_file.read()
    if not tread_bytes:
        raise HTTPException(status_code=400, detail="Tread photo is required.")

    sidewall_bytes = await sidewall_file.read() if sidewall_file is not None else None
    if sidewall_bytes is not None and len(sidewall_bytes) == 0:
        sidewall_bytes = None

    metrics = compute_image_quality_metrics(tread_bytes, detect_coin=coin_present)
    ai_res = inspect_tyre_dual_pass(
        tread_bytes=tread_bytes,
        sidewall_bytes=sidewall_bytes,
        coin_present=coin_present,
        px_per_mm=metrics.get("px_per_mm"),
        api_key=_env("GEMINI_API_KEY"),
    )
    if "error" in ai_res:
        raise HTTPException(status_code=502, detail=ai_res["error"])

    return {
        "ai": ai_res,
        "photo_metrics": metrics,
    }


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
    tread_type: str = "H/T"
    scale_calibrated: bool = False
    ai_confidence: str = "Medium"
    fraud_flags: list[str] = []
    photo_metrics: dict | None = None


@app.post("/api/evaluate")
def evaluate_tyre(req: EvaluateRequest):
    if not req.size.strip():
        raise HTTPException(status_code=400, detail="Tyre size is required.")

    catalog, market_df, ml_state = get_cached_state()
    result = evaluate_tyre_worth(
        size=req.size,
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
        brand_model=req.brand_model,
        hint_category=req.hint_category,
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
    if result.get("auto_discovered"):
        _cache["ts"] = 0.0
    return result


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
