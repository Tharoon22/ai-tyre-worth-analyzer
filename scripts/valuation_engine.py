import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import requests
from google import genai
from google.genai import types
from PIL import Image
from sklearn.linear_model import Ridge

LIVE_CSV_FALLBACK = Path("data/live_market_data.csv")

# Static physical specs per size (oem_mm, legal_mm, weight_kg, retread_eligible)
TYRE_SPECS = {
    "90/90-12 (Scooter)":                 ("Two-Wheeler",   1450,  5.5, 1.0,  2.8, False),
    "90/100-10 (Scooter)":                ("Two-Wheeler",   1350,  5.5, 1.0,  2.6, False),
    "80/100-18 (Commuter Bike)":          ("Two-Wheeler",   1900,  6.0, 1.0,  3.4, False),
    "100/90-17 (Street Bike 125-160cc)":  ("Two-Wheeler",   2400,  6.5, 1.0,  4.2, False),
    "140/70-17 (Performance Bike)":       ("Two-Wheeler",   4200,  6.5, 1.0,  5.4, False),
    "145/80 R12 (Entry Hatchback)":       ("Passenger Car", 3200,  7.5, 1.6,  6.2, False),
    "155/80 R13 (Compact Hatchback)":     ("Passenger Car", 3800,  7.8, 1.6,  6.8, False),
    "165/80 R14 (Hatchback / Swift)":     ("Passenger Car", 4500,  8.0, 1.6,  7.4, False),
    "175/65 R15 (Premium Hatch / Sedan)": ("Passenger Car", 5400,  8.0, 1.6,  7.8, False),
    "185/65 R15 (Sedan / Compact)":       ("Passenger Car", 5900,  8.0, 1.6,  8.2, False),
    "195/55 R16 (Premium Hatch / i20)":   ("Passenger Car", 6800,  8.0, 1.6,  8.5, False),
    "195/65 R15 (Mid-Size Sedan)":        ("Passenger Car", 6300,  8.0, 1.6,  8.6, False),
    "205/65 R16 (Compact SUV / MPV)":     ("SUV / MPV",     7800,  8.5, 1.6, 10.2, False),
    "215/60 R17 (Mid-Size SUV / Creta)":  ("SUV / MPV",     9200,  8.5, 1.6, 11.4, False),
    "235/65 R17 (Full-Size SUV / XUV)":   ("SUV / MPV",    11200,  9.0, 1.6, 13.5, False),
    "265/65 R17 (Heavy SUV / Fortuner)":  ("SUV / MPV",    14500,  9.5, 1.6, 16.0, True),
    "185 R14 LT (Light Commercial Van)":  ("Commercial",    6400, 10.5, 1.6, 12.5, True),
    "7.00-15 LT (Mini Truck / Ace)":      ("Commercial",    8200, 11.5, 1.6, 16.5, True),
    "8.25-16 (Medium Commercial Truck)":  ("Commercial",   14800, 13.0, 1.6, 28.0, True),
    "10.00 R20 (Heavy Truck / Bus)":      ("Commercial",   22500, 15.0, 1.6, 52.0, True),
    "295/80 R22.5 (Highway Radial Bus)":  ("Commercial",   26500, 15.5, 1.6, 56.0, True),
}

BRAND_MULTIPLIERS = {
    "Premium (Michelin / Bridgestone / Yokohama / Continental)": 1.10,
    "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip)": 1.00,
    "Budget / Unbranded": 0.85,
}

WEAR_MULTIPLIERS = {
    "Even Wear": 1.00,
    "Slight Shoulder / Center Wear": 0.85,
    "Severe Uneven / Cupping / Feathering": 0.65,
    "Bald / Exposed Cords": 0.00,
}

DEFECT_MULTIPLIERS = {
    "None": 1.00,
    "Repaired Tread Puncture (1-2 plugs)": 0.85,
    "Minor Surface Weather Cracking": 0.75,
    "Sidewall Bulge / Cut / Bead Damage": 0.00,
}

INTERNAL_MULTIPLIERS = {
    "Clean / Visual Only": 1.00,
    "Mushroom Patch Repaired": 0.85,
    "Run-Flat Liner Damage / Cord Separation": 0.00,
}

CATEGORY_CODE = {
    "Two-Wheeler": 0.0,
    "Passenger Car": 1.0,
    "SUV / MPV": 2.0,
    "Commercial": 3.0,
}


def _supabase_headers(supabase_key: str) -> dict:
    headers = {
        "apikey": supabase_key,
        "Content-Type": "application/json",
    }
    if not supabase_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {supabase_key}"
    return headers


def load_live_market_data(supabase_url: str = "", supabase_key: str = "") -> pd.DataFrame:
    """Fetches latest market snapshot per size from Supabase, falling back to local GitHub CSV."""
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()

    if url and key:
        try:
            endpoint = f"{url}/rest/v1/daily_market_snapshots?select=*&order=snapshot_date.desc&limit=100"
            resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
            if resp.status_code == 200 and resp.json():
                df = pd.DataFrame(resp.json())
                df = df.drop_duplicates(subset=["size"], keep="first").reset_index(drop=True)
                return df
        except Exception:
            pass

    if LIVE_CSV_FALLBACK.exists():
        df = pd.read_csv(LIVE_CSV_FALLBACK)
        if "date" in df.columns and "snapshot_date" not in df.columns:
            df = df.rename(columns={"date": "snapshot_date"})
        return df

    # Ultimate static fallback
    rows = [
        {
            "snapshot_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "size": s,
            "category": cat,
            "daily_mrp": mrp,
            "live_7d_median_mrp": mrp,
            "price_source": "Catalog_Baseline",
            "rss4_inr_kg": 185.0,
            "scrap_rate_inr_kg": 28.0,
        }
        for s, (cat, mrp, *_) in TYRE_SPECS.items()
    ]
    return pd.DataFrame(rows)


def compute_age_years(dot_week: int, dot_year: int) -> float:
    """Calculates tyre age in years from DOT week (1-52) and 4-digit year."""
    now = datetime.now(timezone.utc)
    try:
        mfg_year = int(dot_year)
        mfg_week = max(1, min(52, int(dot_week)))
        age = (now.year - mfg_year) + ((now.isocalendar().week - mfg_week) / 52.0)
        return round(max(0.0, age), 2)
    except Exception:
        return 3.0


def age_multiplier(age_years: float) -> float:
    if age_years <= 2.0:
        return 1.00
    if age_years <= 4.0:
        return 0.88
    if age_years <= 6.0:
        return 0.72
    if age_years <= 8.0:
        return 0.45
    return 0.00


def compute_image_quality_metrics(image_bytes: bytes) -> dict:
    """Runs fast OpenCV sharpness & tread-groove edge density checks on smartphone photos."""
    arr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return {"sharpness": 0.0, "groove_edge_density": 0.0, "photo_ok": False}

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    edges = cv2.Canny(gray, 60, 150)
    groove_density = float(np.mean(edges > 0) * 100.0)

    return {
        "sharpness": round(sharpness, 1),
        "groove_edge_density": round(groove_density, 2),
        "photo_ok": sharpness >= 45.0,
    }


def inspect_tyre_image_with_gemini(image_bytes: bytes, api_key: str = "") -> dict:
    """Uses Gemini Vision (strict JSON) to read size, brand, DOT, tread depth, and defects."""
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        return {"error": "GEMINI_API_KEY missing."}

    pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    pil_img.thumbnail((1280, 1280))

    size_options = list(TYRE_SPECS.keys())
    prompt = (
        "You are an automotive tyre inspection expert analyzing a smartphone photo of a used tyre in India.\n"
        "Inspect the tread grooves, wear indicator bars (TWI), wear evenness, sidewall cracks/bulges, and any visible sidewall text.\n"
        f"Valid catalog sizes: {json.dumps(size_options)}\n"
        f"Valid brand_tier values: {json.dumps(list(BRAND_MULTIPLIERS.keys()))}\n"
        f"Valid wear_class values: {json.dumps(list(WEAR_MULTIPLIERS.keys()))}\n"
        f"Valid defect_class values: {json.dumps(list(DEFECT_MULTIPLIERS.keys()))}\n\n"
        "Return ONLY raw JSON with these exact keys:\n"
        "{\n"
        '  "size": "<best matching catalog size string or null if not visible>",\n'
        '  "brand_name": "<brand name if visible else Unknown>",\n'
        '  "brand_tier": "<one of the valid brand_tier values>",\n'
        '  "dot_week": <integer 1-52 if visible else null>,\n'
        '  "dot_year": <4-digit integer year if visible else null>,\n'
        '  "inner_mm": <float estimated inner groove depth in mm>,\n'
        '  "center_mm": <float estimated center groove depth in mm>,\n'
        '  "outer_mm": <float estimated outer groove depth in mm>,\n'
        '  "wear_class": "<one of the valid wear_class values>",\n'
        '  "defect_class": "<one of the valid defect_class values>",\n'
        '  "confidence": "<High | Medium | Low>",\n'
        '  "inspection_notes": "<2 concise technical sentences explaining what you see>"\n'
        "}"
    )

    client = genai.Client(api_key=key)
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=[prompt, pil_img],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            parsed = json.loads(response.text or "{}")
            if isinstance(parsed, dict) and "center_mm" in parsed:
                parsed["model_used"] = model_name
                return parsed
        except Exception as e:
            last_err = str(e)
            continue

    return {"error": f"Vision analysis unavailable: {last_err}"}


def train_residual_ml_model(supabase_url: str = "", supabase_key: str = "") -> dict:
    """
    Loop 2 (Continuous Learning): Fetches logged dealer quotes from Supabase trade_in_feedback
    and trains a regularized Ridge regressor on (actual_dealer_quote - base_formula_quote).
    """
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    status = {"active": False, "samples": 0, "mae": None, "model": None}

    if not url or not key:
        return status

    try:
        endpoint = f"{url}/rest/v1/trade_in_feedback?select=*&actual_dealer_quote=not.is.null&limit=1000"
        resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
        if resp.status_code != 200:
            return status
        rows = resp.json()
        status["samples"] = len(rows)
        if len(rows) < 10:
            return status

        X, y = [], []
        for r in rows:
            size = r.get("size")
            if size not in TYRE_SPECS:
                continue
            cat, _, oem_mm, legal_mm, _, _ = TYRE_SPECS[size]
            depths = [
                float(r.get("inner_mm") or legal_mm),
                float(r.get("center_mm") or legal_mm),
                float(r.get("outer_mm") or legal_mm),
            ]
            rem_ratio = max(0.0, (min(depths) - legal_mm) / max(0.5, oem_mm - legal_mm))
            age = compute_age_years(r.get("dot_week") or 26, r.get("dot_year") or 2023)
            base_q = float(r.get("base_formula_quote") or 0.0)
            actual_q = float(r.get("actual_dealer_quote") or 0.0)
            X.append([CATEGORY_CODE.get(cat, 1.0), rem_ratio, age, base_q / 1000.0])
            y.append(actual_q - base_q)

        if len(X) < 10:
            return status

        X_arr, y_arr = np.array(X), np.array(y)
        model = Ridge(alpha=5.0)
        model.fit(X_arr, y_arr)
        preds = model.predict(X_arr)
        status.update({
            "active": True,
            "samples": len(X),
            "mae": round(float(np.mean(np.abs(y_arr - preds))), 1),
            "model": model,
        })
    except Exception:
        pass
    return status


def evaluate_tyre_worth(
    size: str,
    brand_tier: str,
    inner_mm: float,
    center_mm: float,
    outer_mm: float,
    dot_week: int,
    dot_year: int,
    wear_class: str,
    defect_class: str,
    internal_check: str,
    market_df: pd.DataFrame,
    ml_state: dict | None = None,
) -> dict:
    """Computes the 3-Tier Circular Routing Valuation + optional ML residual adjustment."""
    cat, fallback_mrp, oem_mm, legal_mm, weight_kg, retread_ok = TYRE_SPECS[size]

    match = market_df[market_df["size"] == size]
    if not match.empty:
        row = match.iloc[0]
        live_mrp = float(row.get("live_7d_median_mrp") or row.get("daily_mrp") or fallback_mrp)
        scrap_rate = float(row.get("scrap_rate_inr_kg") or 28.0)
        price_source = str(row.get("price_source") or "Catalog_Baseline")
        snapshot_date = str(row.get("snapshot_date") or "")
    else:
        live_mrp, scrap_rate, price_source, snapshot_date = float(fallback_mrp), 28.0, "Catalog_Baseline", ""

    min_mm = min(inner_mm, center_mm, outer_mm)
    avg_mm = (inner_mm + center_mm + outer_mm) / 3.0
    effective_mm = 0.60 * min_mm + 0.40 * avg_mm
    rem_life_pct = max(0.0, min(1.0, (effective_mm - legal_mm) / max(0.5, oem_mm - legal_mm)))

    age_yrs = compute_age_years(dot_week, dot_year)
    b_mult = BRAND_MULTIPLIERS.get(brand_tier, 1.0)
    a_mult = age_multiplier(age_yrs)
    w_mult = WEAR_MULTIPLIERS.get(wear_class, 1.0)
    d_mult = DEFECT_MULTIPLIERS.get(defect_class, 1.0)
    i_mult = INTERNAL_MULTIPLIERS.get(internal_check, 1.0)

    casing_intact = (d_mult > 0.0) and (i_mult > 0.0)

    # Tier 1: Direct Resale Trade-In Value
    if casing_intact and w_mult > 0.0 and a_mult > 0.0 and min_mm >= (legal_mm + 0.8):
        tier1_resale = round(live_mrp * 0.48 * (rem_life_pct ** 1.15) * b_mult * a_mult * w_mult * d_mult * i_mult, 0)
    else:
        tier1_resale = 0.0

    # Tier 2: Retread Casing Value (Heavy SUV & Commercial casings only)
    if retread_ok and casing_intact and age_yrs <= 7.0:
        tier2_retread = round(live_mrp * 0.20 * b_mult * max(0.50, a_mult), 0)
    else:
        tier2_retread = 0.0

    # Tier 3: Scrap / Crumb Rubber Floor (~65% recoverable elastomer mass)
    tier3_scrap = round(weight_kg * 0.65 * scrap_rate, 0)

    # Circular Routing Selection
    if tier1_resale >= max(tier2_retread, tier3_scrap) and tier1_resale > 0:
        route = "Tier 1: Direct Resale"
        base_quote = tier1_resale
    elif tier2_retread >= tier3_scrap and tier2_retread > 0:
        route = "Tier 2: Retread Casing"
        base_quote = tier2_retread
    else:
        route = "Tier 3: Scrap / Pyrolysis Recycling"
        base_quote = tier3_scrap

    # Continuous ML Residual Adjustment (activates automatically at >=10 real dealer quotes)
    ml_residual = 0.0
    if ml_state and ml_state.get("active") and ml_state.get("model") is not None:
        feats = np.array([[CATEGORY_CODE.get(cat, 1.0), rem_life_pct, age_yrs, base_quote / 1000.0]])
        raw_res = float(ml_state["model"].predict(feats)[0])
        max_shift = base_quote * 0.30
        ml_residual = round(float(np.clip(raw_res, -max_shift, max_shift)), 0)

    final_quote = round(max(tier3_scrap, base_quote + ml_residual), 0)

    return {
        "size": size,
        "category": cat,
        "live_mrp": live_mrp,
        "price_source": price_source,
        "snapshot_date": snapshot_date,
        "scrap_rate_inr_kg": scrap_rate,
        "oem_mm": oem_mm,
        "legal_mm": legal_mm,
        "min_mm": round(min_mm, 2),
        "rem_life_pct": round(rem_life_pct * 100.0, 1),
        "age_years": age_yrs,
        "tier1_resale": tier1_resale,
        "tier2_retread": tier2_retread,
        "tier3_scrap": tier3_scrap,
        "recommended_route": route,
        "base_formula_quote": base_quote,
        "ml_residual": ml_residual,
        "final_predicted_quote": final_quote,
    }


def log_feedback_to_supabase(record: dict, supabase_url: str = "", supabase_key: str = "") -> tuple[bool, str]:
    """Saves a completed tyre scan + optional actual dealer quote into Supabase trade_in_feedback."""
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key:
        return False, "Missing SUPABASE_URL or SUPABASE_KEY."

    endpoint = f"{url}/rest/v1/trade_in_feedback"
    try:
        resp = requests.post(endpoint, headers=_supabase_headers(key), json=record, timeout=15)
        if resp.status_code in (200, 201):
            return True, "Logged to Supabase trade_in_feedback."
        return False, f"HTTP {resp.status_code}: {resp.text[:180]}"
    except Exception as e:
        return False, str(e)
