import io
import json
import math
import os
import re
from collections import Counter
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
from sklearn.model_selection import KFold, cross_val_predict

LIVE_CSV_FALLBACK = Path("data/live_market_data.csv")
MIN_CV_SAMPLES = 12

# Fallback specs (Supabase tyre_catalog dynamically holds all 195+ sizes)
TYRE_SPECS = {
    "2.50-16":      ("Moped",                  950,   5.0, 1.0,  2.2, False),
    "4.00-8":       ("Three-Wheeler",         1450,   7.5, 1.6,  4.6, False),
    "90/100-10":    ("Scooter",               1350,   5.5, 1.0,  2.6, False),
    "90/90-12":     ("Scooter",               1450,   5.5, 1.0,  2.8, False),
    "80/100-18":    ("Motorcycle",            1900,   6.0, 1.0,  3.4, False),
    "100/80-17":    ("Motorcycle",            2300,   6.2, 1.0,  4.0, False),
    "100/90-17":    ("Motorcycle",            2400,   6.5, 1.0,  4.2, False),
    "140/70-17":    ("Motorcycle",            4200,   6.5, 1.0,  5.4, False),
    "180/55 ZR17":  ("Superbike",            15500,   6.0, 1.0,  6.6, False),
    "145/80 R12":   ("Passenger Car",         3200,   7.5, 1.6,  6.2, False),
    "155/80 R13":   ("Passenger Car",         3800,   7.8, 1.6,  6.8, False),
    "165/80 R14":   ("Passenger Car",         4500,   8.0, 1.6,  7.4, False),
    "175/65 R15":   ("Passenger Car",         5400,   8.0, 1.6,  7.8, False),
    "185/65 R15":   ("Passenger Car",         5900,   8.0, 1.6,  8.2, False),
    "195/55 R16":   ("Passenger Car",         6800,   8.0, 1.6,  8.5, False),
    "195/65 R15":   ("Passenger Car",         6300,   8.0, 1.6,  8.6, False),
    "205/65 R16":   ("SUV / MPV",             7800,   8.5, 1.6, 10.2, False),
    "215/60 R17":   ("SUV / MPV",             9200,   8.5, 1.6, 11.4, False),
    "235/65 R17":   ("SUV / MPV",            11200,   9.0, 1.6, 13.5, False),
    "265/65 R17":   ("SUV / MPV",            14500,   9.5, 1.6, 16.0, True),
    "305/30 R21":   ("Luxury / Sports",      41000,   7.5, 1.6, 15.0, False),
    "185 R14 LT":   ("LCV",                   6400,  10.5, 1.6, 12.5, True),
    "7.00-15 LT":   ("LCV",                   8200,  11.5, 1.6, 16.5, True),
    "8.25-16":      ("Commercial Truck / Bus", 14800, 13.0, 1.6, 28.0, True),
    "10.00 R20":    ("Commercial Truck / Bus", 23500, 15.5, 1.6, 54.0, True),
    "295/80 R22.5": ("Commercial Truck / Bus", 26500, 15.5, 1.6, 56.0, True),
    "13.6-28":      ("Tractor",              18500,  30.0, 3.0, 56.0, True),
    "17.5-25":      ("OTR / Industrial",     58000,  30.0, 4.0, 155.0, True),
}

BRAND_MULTIPLIERS = {
    "Premium (Michelin / Bridgestone / Pirelli / Continental / Yokohama)": 1.12,
    "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)": 1.00,
    "Budget / Unbranded": 0.85,
    "Premium (Michelin / Bridgestone / Yokohama / Continental)": 1.10,
    "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip)": 1.00,
}

PREMIUM_BRANDS = (
    "michelin", "pirelli", "bridgestone", "continental", "yokohama", "goodyear",
    "dunlop", "metzeler", "hankook", "bfgoodrich", "vredestein", "toyo", "falken",
)
MAINSTREAM_BRANDS = (
    "mrf", "apollo", "ceat", "jk", "tvs", "eurogrip", "birla", "bkt", "ralco",
    "maxxis", "timsun", "kenda", "kelly", "firestone", "kumho",
)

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
    "Moped": 0.0,
    "Three-Wheeler": 0.3,
    "Scooter": 0.5,
    "Motorcycle": 0.8,
    "Two-Wheeler": 0.8,
    "Superbike": 1.2,
    "Passenger Car": 1.5,
    "SUV / MPV": 2.0,
    "Luxury / Sports": 2.4,
    "LCV": 2.8,
    "Commercial": 3.0,
    "Commercial Truck / Bus": 3.2,
    "Tractor": 3.6,
    "OTR / Industrial": 4.0,
}

EXPECTED_NEW_LIFE_KM = {
    "Moped": 22000,
    "Three-Wheeler": 28000,
    "Scooter": 24000,
    "Motorcycle": 28000,
    "Two-Wheeler": 26000,
    "Superbike": 12000,
    "Passenger Car": 45000,
    "SUV / MPV": 52000,
    "Luxury / Sports": 32000,
    "LCV": 55000,
    "Commercial": 75000,
    "Commercial Truck / Bus": 85000,
    "Tractor": 60000,
    "OTR / Industrial": 50000,
}

SINGLE_AXLE_CATEGORIES = {"Moped", "Scooter", "Motorcycle", "Superbike", "Two-Wheeler"}

VEHICLE_GROUP_LABELS = {
    "2W": "Two-Wheeler (Moped / Scooter / Motorcycle / Superbike)",
    "3W": "Three-Wheeler Auto / E-Rickshaw",
    "4W": "Four-Wheeler (Passenger Car / SUV / MPV / Pickup / Luxury)",
    "MULTI": "Commercial Multi-Axle (>4 Wheels: Truck / Bus / LCV / Trailer)",
    "LOOSE": "Loose Off-Vehicle Tyre (Any Vehicle Segment)",
}


def _supabase_headers(supabase_key: str, prefer: str | None = None) -> dict:
    headers = {
        "apikey": supabase_key,
        "Content-Type": "application/json",
    }
    if not supabase_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {supabase_key}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


def _safe_r2(y_true: np.ndarray, y_pred: np.ndarray) -> float | None:
    if len(y_true) < 2:
        return None
    ss_tot = float(np.sum((y_true - np.mean(y_true)) ** 2))
    if ss_tot <= 1e-9:
        return None
    ss_res = float(np.sum((y_true - y_pred) ** 2))
    return round(1.0 - (ss_res / ss_tot), 3)


# ==============================================================================
# 1. UNIVERSAL ISO SIDEWALL PARSER & PHYSICS AUTO-SPEC ENGINE
# ==============================================================================

def parse_tyre_size(raw_size: str) -> dict:
    if not raw_size or not str(raw_size).strip():
        return {"valid": False, "canonical": "", "raw": ""}

    s = str(raw_size).split("(")[0].strip().upper()
    s = s.replace("×", "X").replace("–", "-").replace("—", "-")
    s = re.sub(r"\s+", " ", s)

    ply_match = re.search(r"\b(\d{1,2})\s*PR\b", s)
    ply_rating = int(ply_match.group(1)) if ply_match else None
    is_mc = bool(re.search(r"\bM/C\b|\bMC\b", s))
    is_3w = bool(re.search(r"\b3W\b", s))
    is_zr = "ZR" in s

    s_no_mc = re.sub(r"\bM/C\b|\bMC\b", "", s)
    is_lt = bool(re.search(r"(^LT\b|\bLT\b|\d\s*C(?:\b|$))", s_no_mc))

    clean = re.sub(r"\b(P|LT)\s*(?=\d)", "", s_no_mc)
    clean = re.sub(r"(\d)\s*C\b", r"\1", clean)
    clean = re.sub(r"\b(\d{1,2}\s*PR|XL|RF|RFT|TL|TT|TUBELESS|TUBE|M\+S|3PMSF)\b", "", clean)
    clean = re.sub(r"\b\d{2,3}(?:/\d{2,3})?[A-Z]\b", "", clean)
    clean = re.sub(r"\b(LT|3W)\b", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip()

    m_fl = re.match(r"^(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*([R\-])\s*(\d+(?:\.\d+)?)$", clean)
    if m_fl:
        od_in, w_in, sep, rim_in = float(m_fl.group(1)), float(m_fl.group(2)), m_fl.group(3), float(m_fl.group(4))
        w_mm = round(w_in * 25.4, 1)
        od_mm = round(od_in * 25.4, 1)
        sh_mm = max(20.0, (od_mm - rim_in * 25.4) / 2.0)
        ar = round((sh_mm / max(1.0, w_mm)) * 100.0, 1)
        canon = f"{od_in:g}X{w_in:g}{'-' if sep == '-' else ' R'}{rim_in:g}"
        return {
            "valid": True, "canonical": canon, "format": "flotation",
            "width_mm": w_mm, "aspect_ratio": ar, "rim_in": rim_in,
            "outer_diameter_mm": od_mm, "construction": sep,
            "is_lt": is_lt, "is_zr": is_zr, "is_mc": is_mc, "is_3w": is_3w, "ply_rating": ply_rating,
        }

    m_met = re.match(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+)\s*(ZR|R|B|-|\s)?\s*(\d+(?:\.\d+)?)$", clean)
    if m_met:
        w_raw, ar_str, constr, rim_str = m_met.groups()
        w_val = float(w_raw)
        ar = float(ar_str)
        rim_in = float(rim_str)
        constr = (constr or "-").strip() or "-"
        w_mm = round(w_val * 25.4, 1) if w_val < 30.0 else w_val
        od_mm = round((rim_in * 25.4) + 2.0 * (w_mm * (ar / 100.0)), 1)
        rim_fmt = f"{rim_in:g}"
        w_fmt = f"{w_val:g}"

        if constr in ("R", "ZR", "B"):
            canon = f"{w_fmt}/{int(ar)} {constr}{rim_fmt}"
        else:
            canon = f"{w_fmt}/{int(ar)}-{rim_fmt}"
        if is_3w and canon == "90/90-12":
            canon = "90/90-12 3W"
        elif is_lt and not is_mc and not canon.endswith("LT"):
            canon = f"{canon} LT"

        return {
            "valid": True, "canonical": canon, "format": "metric",
            "width_mm": w_mm, "aspect_ratio": ar, "rim_in": rim_in,
            "outer_diameter_mm": od_mm, "construction": constr,
            "is_lt": is_lt and not is_mc, "is_zr": is_zr or constr == "ZR",
            "is_mc": is_mc, "is_3w": is_3w, "ply_rating": ply_rating,
        }

    m_lcv = re.match(r"^(\d{3})\s*(R|-)\s*(\d+(?:\.\d+)?)$", clean)
    if m_lcv:
        w_mm = float(m_lcv.group(1))
        constr = m_lcv.group(2)
        rim_in = float(m_lcv.group(3))
        ar = 82.0
        od_mm = round((rim_in * 25.4) + 2.0 * (w_mm * (ar / 100.0)), 1)
        canon = f"{int(w_mm)} {constr}{rim_in:g} LT"
        return {
            "valid": True, "canonical": canon, "format": "metric_lcv",
            "width_mm": w_mm, "aspect_ratio": ar, "rim_in": rim_in,
            "outer_diameter_mm": od_mm, "construction": constr,
            "is_lt": True, "is_zr": False, "is_mc": False, "is_3w": is_3w, "ply_rating": ply_rating,
        }

    m_in = re.match(r"^(\d+(?:\.\d+)?)\s*(R|-|\s)\s*(\d+(?:\.\d+)?)$", clean)
    if m_in:
        w_in = float(m_in.group(1))
        constr = m_in.group(2).strip() or "-"
        rim_in = float(m_in.group(3))
        w_mm = round(w_in * 25.4, 1)
        ar = 92.0 if rim_in >= 20 else (85.0 if w_in >= 6.0 else 95.0)
        od_mm = round((rim_in * 25.4) + 2.0 * (w_mm * (ar / 100.0)), 1)

        w_str = m_in.group(1)
        if "." not in w_str and w_in < 10.0:
            w_str = f"{w_in:.2f}"
        rim_fmt = f"{rim_in:g}"
        canon = f"{w_str} R{rim_fmt}" if constr == "R" else f"{w_str}-{rim_fmt}"
        if is_lt and rim_in <= 16.5 and w_in <= 7.5:
            canon = f"{canon} LT"

        return {
            "valid": True, "canonical": canon, "format": "inch",
            "width_mm": w_mm, "aspect_ratio": ar, "rim_in": rim_in,
            "outer_diameter_mm": od_mm, "construction": constr,
            "is_lt": is_lt, "is_zr": False, "is_mc": is_mc, "is_3w": is_3w, "ply_rating": ply_rating,
        }

    return {"valid": False, "canonical": raw_size.strip().upper(), "raw": raw_size.strip().upper()}


def infer_specs_from_geometry(
    parsed: dict,
    hint_category: str | None = None,
    tread_type: str = "H/T",
) -> dict:
    if not parsed.get("valid"):
        return {
            "size": parsed.get("canonical", "UNKNOWN"),
            "category": hint_category or "Passenger Car",
            "vehicle_examples": "Auto-Discovered Tyre",
            "base_mrp": 5500.0, "oem_mm": 8.0, "legal_mm": 1.6,
            "weight_kg": 8.5, "retread_eligible": False,
        }

    w = parsed["width_mm"]
    ar = parsed["aspect_ratio"]
    rim = parsed["rim_in"]
    od = parsed["outer_diameter_mm"]
    constr = parsed["construction"]
    is_lt = parsed.get("is_lt", False)
    is_zr = parsed.get("is_zr", False)
    is_mc = parsed.get("is_mc", False)
    is_3w = parsed.get("is_3w", False)
    ply = parsed.get("ply_rating") or 0
    fmt = parsed.get("format", "metric")

    if hint_category in CATEGORY_CODE:
        cat = hint_category
    elif is_3w or (fmt == "inch" and rim in (8, 10, 12) and 92 <= w <= 125):
        cat = "Three-Wheeler"
    elif fmt == "flotation":
        cat = "OTR / Industrial" if (rim <= 15 and od <= 750) else "SUV / MPV"
    elif fmt == "inch" and rim >= 24 and w >= 220:
        cat = "OTR / Industrial" if rim == 25 else "Tractor"
    elif rim == 25 or (fmt == "inch" and rim in (9, 12) and w >= 145):
        cat = "OTR / Industrial"
    elif fmt == "inch" and rim in (15, 16) and 120 <= w <= 195 and not is_lt and ply < 8:
        cat = "Tractor"
    elif rim in (17.5, 19.5, 22.5) or (rim >= 20 and (fmt == "inch" or ar >= 65)) or (fmt == "inch" and w >= 200 and rim >= 16):
        cat = "Commercial Truck / Bus"
    elif is_lt or fmt == "metric_lcv" or ply >= 8:
        cat = "LCV"
    elif fmt == "inch" and w <= 72 and rim in (16, 17):
        cat = "Moped"
    elif w <= 145 and rim <= 15 and (constr == "-" or fmt == "inch" or is_mc):
        cat = "Scooter"
    elif (is_zr and rim == 17 and w <= 210) or constr == "B" or (is_mc and w >= 160):
        cat = "Superbike"
    elif is_mc or ((constr == "-" or fmt == "inch") and w <= 160 and rim in (15, 16, 17, 18, 19, 21)):
        cat = "Motorcycle"
    elif rim >= 20 or (rim >= 18 and ar <= 45) or (w >= 265 and ar <= 50) or (is_zr and w >= 215):
        cat = "Luxury / Sports"
    elif w >= 215 and (ar >= 55 or rim >= 17):
        cat = "SUV / MPV"
    else:
        cat = "Passenger Car"

    sw_h = w * (ar / 100.0)
    d_mean_m = (od - sw_h) / 1000.0
    tread_arc_m = (w + 1.8 * sw_h) / 1000.0
    shell_area_m2 = math.pi * d_mean_m * tread_arc_m

    density_factor = {
        "Moped": 8.0, "Three-Wheeler": 14.5, "Scooter": 9.5, "Motorcycle": 10.2,
        "Superbike": 10.8, "Passenger Car": 12.2, "SUV / MPV": 13.8, "Luxury / Sports": 16.0,
        "LCV": 17.5, "Commercial Truck / Bus": 31.0, "Tractor": 20.0, "OTR / Industrial": 34.0,
    }.get(cat, 12.0)
    weight_kg = round(max(1.8, shell_area_m2 * density_factor), 1)

    tread_boost = 2.0 if tread_type in ("A/T", "M/T") else 0.0
    oem_map = {
        "Moped": 5.0, "Three-Wheeler": 7.5, "Scooter": 5.8, "Motorcycle": 6.4,
        "Superbike": 6.0, "Passenger Car": 7.8, "SUV / MPV": 8.8, "Luxury / Sports": 7.8,
        "LCV": 11.0, "Commercial Truck / Bus": 15.0,
        "Tractor": 28.0 if rim >= 24 else 14.0,
        "OTR / Industrial": 30.0 if rim >= 20 else 16.0,
    }
    oem_mm = round(oem_map.get(cat, 8.0) + tread_boost, 1)
    legal_mm = 1.0 if cat in SINGLE_AXLE_CATEGORIES else (3.0 if cat in ("Tractor", "OTR / Industrial") and rim >= 20 else 1.6)
    retread_ok = cat in ("LCV", "Commercial Truck / Bus") or (cat in ("Tractor", "OTR / Industrial") and rim >= 16) or (cat == "SUV / MPV" and w >= 245)

    mrp_per_kg = {
        "Moped": 440, "Three-Wheeler": 330, "Scooter": 550, "Motorcycle": 620,
        "Superbike": 2300, "Passenger Car": 740, "SUV / MPV": 860, "Luxury / Sports": 2300,
        "LCV": 510, "Commercial Truck / Bus": 460, "Tractor": 340, "OTR / Industrial": 380,
    }.get(cat, 750)
    base_mrp = round((weight_kg * mrp_per_kg) / 100.0) * 100.0

    return {
        "size": parsed["canonical"], "category": cat,
        "vehicle_examples": f"Auto-Discovered ({cat})",
        "base_mrp": float(max(800.0, base_mrp)),
        "oem_mm": oem_mm, "legal_mm": legal_mm, "weight_kg": weight_kg, "retread_eligible": retread_ok,
    }


# ==============================================================================
# 2. SUPABASE CLOUD CATALOG + LIVE MARKET DATA + AUTO-DISCOVERY
# ==============================================================================

def load_tyre_catalog(supabase_url: str = "", supabase_key: str = "") -> dict[str, dict]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()

    if url and key:
        try:
            endpoint = f"{url}/rest/v1/tyre_catalog?select=*&limit=2000"
            resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
            if resp.status_code == 200 and resp.json():
                return {row["size"]: row for row in resp.json()}
        except Exception:
            pass

    return {
        sz: {
            "size": sz, "category": cat, "vehicle_examples": cat,
            "base_mrp": mrp, "oem_mm": oem, "legal_mm": leg,
            "weight_kg": wt, "retread_eligible": ret,
        }
        for sz, (cat, mrp, oem, leg, wt, ret) in TYRE_SPECS.items()
    }


def load_live_market_data(supabase_url: str = "", supabase_key: str = "") -> pd.DataFrame:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()

    if url and key:
        try:
            endpoint = f"{url}/rest/v1/daily_market_snapshots?select=*&order=snapshot_date.desc&limit=1000"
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

    rows = [
        {
            "snapshot_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "size": s, "category": cat, "daily_mrp": mrp, "live_7d_median_mrp": mrp,
            "price_source": "Catalog_Baseline", "rss4_inr_kg": 185.0, "scrap_rate_inr_kg": 28.0,
        }
        for s, (cat, mrp, *_) in TYRE_SPECS.items()
    ]
    return pd.DataFrame(rows)


def register_discovered_size(spec: dict, supabase_url: str = "", supabase_key: str = "") -> bool:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key or not spec.get("size"):
        return False

    payload = {
        "size": spec["size"],
        "category": spec["category"],
        "vehicle_examples": spec.get("vehicle_examples", f"Auto-Discovered ({spec['category']})"),
        "base_mrp": float(spec["base_mrp"]),
        "oem_mm": float(spec["oem_mm"]),
        "legal_mm": float(spec["legal_mm"]),
        "weight_kg": float(spec["weight_kg"]),
        "retread_eligible": bool(spec.get("retread_eligible", False)),
        "needs_web_verify": True,
        "is_auto_discovered": True,
    }
    try:
        endpoint = f"{url}/rest/v1/tyre_catalog?on_conflict=size"
        resp = requests.post(
            endpoint,
            headers=_supabase_headers(key, prefer="resolution=ignore-duplicates"),
            json=payload,
            timeout=10,
        )
        return resp.status_code in (200, 201)
    except Exception:
        return False


def price_unseen_size_on_demand(
    size: str,
    category: str,
    brand_model: str = "",
    baseline_mrp: float = 5000.0,
    api_key: str = "",
) -> tuple[float, str]:
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        return float(baseline_mrp), "Physics_Geometry_Estimate"

    brand_clause = f" specifically for '{brand_model}'" if brand_model else ""
    prompt = (
        f"Estimate the realistic current Indian retail replacement price (in INR, single NEW tyre) "
        f"for tyre size '{size}' ({category}){brand_clause}.\n"
        f"Geometry baseline reference: ₹{int(baseline_mrp)}.\n"
        'Return ONLY JSON: {"price": <integer_inr>, "vehicle_examples": "<short typical vehicles>"}'
    )
    client = genai.Client(api_key=key)
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2),
            )
            parsed = json.loads(resp.text or "{}")
            val = parsed.get("price")
            if isinstance(val, (int, float)) and 400 <= val <= 350000:
                return round(float(val), 0), "AI_OnDemand_Live"
        except Exception:
            continue
    return float(baseline_mrp), "Physics_Geometry_Estimate"


def resolve_tyre_size(
    raw_size: str,
    catalog: dict[str, dict],
    market_df: pd.DataFrame,
    brand_model: str = "",
    hint_category: str | None = None,
    tread_type: str = "H/T",
    api_key: str = "",
    supabase_url: str = "",
    supabase_key: str = "",
    auto_register: bool = True,
) -> dict:
    parsed = parse_tyre_size(raw_size)
    canonical = parsed["canonical"] if parsed.get("valid") else raw_size.strip().upper()

    spec = catalog.get(canonical) or catalog.get(raw_size.strip())
    auto_discovered = False

    if spec is None:
        norm_target = re.sub(r"[\s\-]", "", canonical.upper())
        for k, v in catalog.items():
            if re.sub(r"[\s\-]", "", k.upper()) == norm_target:
                spec = v
                canonical = k
                break

    if spec is None:
        spec = infer_specs_from_geometry(parsed, hint_category=hint_category, tread_type=tread_type)
        on_demand_mrp, on_demand_src = price_unseen_size_on_demand(
            spec["size"], spec["category"], brand_model, spec["base_mrp"], api_key=api_key
        )
        spec["base_mrp"] = on_demand_mrp
        auto_discovered = True
        if auto_register and parsed.get("valid"):
            register_discovered_size(spec, supabase_url=supabase_url, supabase_key=supabase_key)
        live_mrp, price_source, snapshot_date = (
            on_demand_mrp, on_demand_src, datetime.now(timezone.utc).strftime("%Y-%m-%d")
        )
    else:
        live_mrp = float(spec["base_mrp"])
        price_source = "Catalog_Seed_Baseline"
        snapshot_date = ""

    scrap_rate = 28.0
    if not market_df.empty:
        if "scrap_rate_inr_kg" in market_df.columns:
            valid_scraps = market_df["scrap_rate_inr_kg"].dropna()
            if not valid_scraps.empty:
                scrap_rate = float(valid_scraps.iloc[0])

        match = market_df[market_df["size"] == canonical]
        if match.empty:
            match = market_df[market_df["size"].astype(str).str.startswith(canonical)]
        if not match.empty:
            row = match.iloc[0]
            live_mrp = float(row.get("live_7d_median_mrp") or row.get("daily_mrp") or live_mrp)
            price_source = str(row.get("price_source") or price_source)
            snapshot_date = str(row.get("snapshot_date") or snapshot_date)
            if pd.notna(row.get("scrap_rate_inr_kg")):
                scrap_rate = float(row["scrap_rate_inr_kg"])

    return {
        "size": spec["size"],
        "category": spec["category"],
        "vehicle_examples": spec.get("vehicle_examples", spec["category"]),
        "oem_mm": float(spec["oem_mm"]),
        "legal_mm": float(spec["legal_mm"]),
        "weight_kg": float(spec["weight_kg"]),
        "retread_eligible": bool(spec.get("retread_eligible", False)),
        "live_mrp": float(live_mrp),
        "price_source": price_source,
        "snapshot_date": snapshot_date,
        "scrap_rate_inr_kg": float(scrap_rate),
        "auto_discovered": auto_discovered,
        "parsed_geometry": parsed,
    }


# ==============================================================================
# 3. COMPUTER VISION: QUALITY GATE, SIDEWALL CLAHE OCR & GEMINI VISION
# ==============================================================================

def enhance_sidewall_for_ocr(image_bytes: bytes, max_dim: int = 1600) -> Image.Image:
    """
    Enhances black-on-black embossed rubber sidewall lettering before Gemini OCR:
    Applies LAB-space CLAHE contrast boost + luminance unsharp masking while
    preserving crisp high-resolution character edges.
    """
    arr = np.frombuffer(image_bytes, np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        img.thumbnail((max_dim, max_dim))
        return img

    h, w = bgr.shape[:2]
    cur_max = max(h, w)
    if cur_max > max_dim:
        scale = max_dim / float(cur_max)
        bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=3.5, tileGridSize=(8, 8))
    l_enh = clahe.apply(l_ch)

    blur = cv2.GaussianBlur(l_enh, (0, 0), sigmaX=1.8)
    l_sharp = cv2.addWeighted(l_enh, 1.65, blur, -0.65, 0)

    merged = cv2.merge([l_sharp, a_ch, b_ch])
    enh_bgr = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
    enh_rgb = cv2.cvtColor(enh_bgr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(enh_rgb)


def compute_image_quality_metrics(image_bytes: bytes, detect_coin: bool = False) -> dict:
    arr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return {
            "sharpness": 0.0, "groove_edge_density": 0.0, "brightness": 0.0,
            "glare_pct": 0.0, "photo_ok": False, "shine_warning": False,
            "scale_calibrated": False, "px_per_mm": None,
        }

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    edges = cv2.Canny(gray, 60, 150)
    groove_density = float(np.mean(edges > 0) * 100.0)
    brightness = float(np.mean(gray))
    glare_pct = float(np.mean(gray >= 242) * 100.0)

    px_per_mm = None
    scale_calibrated = False
    if detect_coin:
        h, w = gray.shape[:2]
        min_r = max(18, int(min(h, w) * 0.04))
        max_r = max(min_r + 10, int(min(h, w) * 0.22))
        blurred = cv2.GaussianBlur(gray, (9, 9), 2)
        circles = cv2.HoughCircles(
            blurred, cv2.HOUGH_GRADIENT, dp=1.2, minDist=min_r * 2,
            param1=100, param2=42, minRadius=min_r, maxRadius=max_r,
        )
        if circles is not None and len(circles[0]) > 0:
            radius_px = float(circles[0][0][2])
            px_per_mm = round((2.0 * radius_px) / 23.0, 2)
            scale_calibrated = True

    return {
        "sharpness": round(sharpness, 1),
        "groove_edge_density": round(groove_density, 2),
        "brightness": round(brightness, 1),
        "glare_pct": round(glare_pct, 2),
        "photo_ok": sharpness >= 45.0 and 35.0 <= brightness <= 235.0,
        "shine_warning": glare_pct >= 8.5,
        "scale_calibrated": scale_calibrated,
        "px_per_mm": px_per_mm,
    }


def verify_live_frame_with_gemini(image_bytes: bytes, scan_pass: str = "tread", api_key: str = "") -> dict:
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        return {"ok": False, "feedback": "GEMINI_API_KEY missing on server."}

    if scan_pass == "sidewall":
        pil_img = enhance_sidewall_for_ocr(image_bytes, max_dim=1100)
        instruction = (
            "You are gating a live camera reading embossed lettering on a tyre SIDEWALL.\n"
            "Set ok=true ONLY if you can ACTUALLY READ every digit of the stamped tyre size code in the photo "
            "and transcribe it accurately into detected_size_preview.\n"
            "NEVER guess a size from memory. If the raised rubber numbers are blurry, too far away, dark, or cut off, "
            "set ok=false, detected_size_preview=null, and give a 5-8 word tip "
            "(e.g. 'Move closer to size numbers', 'Tilt phone slightly to light raised text', 'Center size marking inside box')."
        )
    else:
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        pil_img.thumbnail((850, 850))
        instruction = (
            "You are gating a live smartphone scanner inspecting tyre TREAD GROOVES.\n"
            "Set ok=true ONLY if a tyre tread face is clearly visible in focus with grooves/blocks measurable.\n"
            "If NOT readable, set ok=false and give a 5-8 word camera instruction "
            "(e.g. 'Point directly at tyre tread grooves', 'Turn on flash or move to light', 'Move closer to tread channels')."
        )

    prompt = instruction + '\nReturn ONLY JSON: {"ok": true/false, "feedback": "<short coaching>", "detected_size_preview": "<EXACT transcribed size or null>"}'
    client = genai.Client(api_key=key)
    for model_name in ("gemini-3.5-flash-lite", "gemini-3.8-flash"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[prompt, pil_img],
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.05),
            )
            parsed = json.loads(resp.text or "{}")
            if isinstance(parsed, dict) and "ok" in parsed:
                if scan_pass == "sidewall" and parsed.get("ok"):
                    preview = str(parsed.get("detected_size_preview") or "").strip().upper()
                    norm = parse_tyre_size(preview)
                    if not preview or not norm.get("valid"):
                        parsed["ok"] = False
                        parsed["detected_size_preview"] = None
                        parsed["feedback"] = "Size digits unclear — move closer & angle light across rubber."
                    else:
                        parsed["detected_size_preview"] = norm["canonical"]
                parsed["model_used"] = model_name
                return parsed
        except Exception:
            continue
    return {"ok": False, "feedback": "AI gate busy — hold steady for a second."}


def classify_brand_tier(brand_name: str) -> str:
    low = (brand_name or "").lower()
    if any(b in low for b in PREMIUM_BRANDS):
        return "Premium (Michelin / Bridgestone / Pirelli / Continental / Yokohama)"
    if any(b in low for b in MAINSTREAM_BRANDS):
        return "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)"
    return "Mainstream (MRF / Apollo / CEAT / JK / TVS / Eurogrip / BKT)" if not low or low == "unknown" else "Budget / Unbranded"


def inspect_tyre_dual_pass(
    tread_bytes: bytes,
    sidewall_bytes: bytes | None = None,
    coin_present: bool = False,
    px_per_mm: float | None = None,
    api_key: str = "",
    vehicle_group: str = "",
    wheel_position: str = "",
) -> dict:
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        return {"error": "GEMINI_API_KEY missing."}

    contents = []
    scale_hint = (
        "CALIBRATION REFERENCE: An Indian ₹5 coin (23.0 mm diameter) is present in Photo 1"
        + (f" (~{px_per_mm} px/mm)." if px_per_mm else ".")
        + " Anchor tread depth strictly against the coin and visible TWI bars.\n"
        if coin_present
        else "Anchor tread depth against visible Tread Wear Indicator (TWI) bars (1.6 mm cars/trucks, 1.0 mm 2-wheelers) and groove geometry.\n"
    )

    vg_clean = (vehicle_group or "").strip().upper()
    vg_desc = VEHICLE_GROUP_LABELS.get(vg_clean, "Any Vehicle Segment")
    pos_clause = f" Wheel position: {wheel_position.upper()}." if wheel_position else ""

    sw_clause = (
        "IMAGES PROVIDED:\n"
        "- Image 1: Tyre TREAD face (use for groove depths, wear pattern, and tread defects).\n"
        "- Image 2: Original SIDEWALL photo.\n"
        "- Image 3: High-contrast CLAHE-enhanced version of the SAME sidewall photo to make black embossed rubber letters easier to read.\n"
        if sidewall_bytes
        else "IMAGE PROVIDED: Image 1 is the tyre tread/overall photo (no separate sidewall photo provided).\n"
    )

    prompt = (
        "You are a precision automotive tyre OCR & inspection engineer in India.\n"
        f"VEHICLE CONTEXT SELECTED BY DEALER: {vg_desc}.{pos_clause}\n"
        + sw_clause
        + scale_hint
        + "CRITICAL ANTI-HALLUCINATION OCR RULES FOR TYRE SIZE & BRAND:\n"
        "1. Read embossed text carefully even if curved along the rim arc or upside-down.\n"
        "2. Transcribe ONLY characters physically stamped on the tyre sidewall in the photo (exact width, slash, aspect ratio, R/ZR/- construction, and rim diameter — e.g. digits followed by / and rim code, or inch format).\n"
        "3. NEVER guess, assume, or default to a popular tyre size from memory! If the sidewall size digits are not clearly legible in the photo (or no sidewall is shown), set size_raw to null and size_confidence to 'Unreadable'.\n"
        "4. Similarly, if the DOT 4-digit week/year code is not clearly legible, set dot_week and dot_year to null.\n"
        "5. Check for anti-fraud red flags: excessive glossy silicone shine hiding dry rot, hand-regrooved channels, or buffed-off DOT codes.\n\n"
        f"Valid wear_class values: {json.dumps(list(WEAR_MULTIPLIERS.keys()))}\n"
        f"Valid defect_class values: {json.dumps(list(DEFECT_MULTIPLIERS.keys()))}\n\n"
        "Return ONLY raw JSON with these exact keys:\n"
        "{\n"
        '  "size_raw": "<EXACT transcribed sidewall size string in UPPERCASE, or null if not clearly legible>",\n'
        '  "size_confidence": "<High|Medium|Unreadable>",\n'
        '  "vehicle_segment_hint": "<Moped|Three-Wheeler|Scooter|Motorcycle|Superbike|Passenger Car|SUV / MPV|Luxury / Sports|LCV|Commercial Truck / Bus|Tractor|OTR / Industrial|null>",\n'
        '  "brand_name": "<EXACT brand stamped on sidewall in UPPERCASE or UNKNOWN>",\n'
        '  "brand_model": "<model pattern in UPPERCASE or empty string>",\n'
        '  "load_speed_rating": "<e.g. 88H, 52P, 152/148K or empty string>",\n'
        '  "tread_type": "<H/T|A/T|M/T|Sport|Commercial>",\n'
        '  "dot_week": <integer 1-52 if clearly legible else null>,\n'
        '  "dot_year": <4-digit integer year if clearly legible else null>,\n'
        '  "inner_mm": <float inner shoulder groove depth in mm>,\n'
        '  "center_mm": <float center groove depth in mm>,\n'
        '  "outer_mm": <float outer shoulder groove depth in mm>,\n'
        '  "twi_visible": <true|false>,\n'
        '  "wear_class": "<one of the valid wear_class values>",\n'
        '  "defect_class": "<one of the valid defect_class values>",\n'
        '  "fraud_flags": ["<list any detected red flags or empty list []>"],\n'
        '  "confidence": "<High|Medium|Low>",\n'
        '  "inspection_notes": "<2 concise technical sentences describing groove wear and what sidewall markings were clearly visible>"\n'
        "}"
    )

    contents.append(prompt)
    tread_img = Image.open(io.BytesIO(tread_bytes)).convert("RGB")
    tread_img.thumbnail((1280, 1280))
    contents.append(tread_img)

    if sidewall_bytes:
        sw_orig = Image.open(io.BytesIO(sidewall_bytes)).convert("RGB")
        sw_orig.thumbnail((1600, 1600))
        sw_enh = enhance_sidewall_for_ocr(sidewall_bytes, max_dim=1600)
        contents.append(sw_orig)
        contents.append(sw_enh)

    client = genai.Client(api_key=key)
    last_err = "Unknown error"
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.1),
            )
            parsed = json.loads(response.text or "{}")
            if isinstance(parsed, dict) and "center_mm" in parsed:
                raw_sz = parsed.get("size_raw")
                sz_conf = str(parsed.get("size_confidence") or "Medium")
                if raw_sz and str(raw_sz).strip().lower() not in ("null", "none", "unknown", "") and sz_conf != "Unreadable":
                    norm = parse_tyre_size(str(raw_sz))
                    parsed["size"] = norm["canonical"] if norm.get("valid") else str(raw_sz).strip().upper()
                else:
                    parsed["size"] = None
                    parsed["size_confidence"] = "Unreadable"

                bname = str(parsed.get("brand_name") or "UNKNOWN").strip().upper()
                bmodel = str(parsed.get("brand_model") or "").strip().upper()
                parsed["brand_name"] = bname
                parsed["brand_model"] = bmodel
                parsed["brand_tier"] = classify_brand_tier(bname)
                parsed["model_used"] = model_name
                if not isinstance(parsed.get("fraud_flags"), list):
                    parsed["fraud_flags"] = []
                return parsed
        except Exception as e:
            last_err = str(e)
            continue

    return {"error": f"Vision analysis unavailable: {last_err}"}


def inspect_tyre_image_with_gemini(image_bytes: bytes, api_key: str = "") -> dict:
    return inspect_tyre_dual_pass(image_bytes, sidewall_bytes=None, api_key=api_key)


# ==============================================================================
# 4. AUTOMOTIVE DIAGNOSTICS, SAFETY RATING, CPCB EPR & VALUATION WATERFALL
# ==============================================================================

def compute_age_years(dot_week: int, dot_year: int) -> float:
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


def diagnose_wear_and_safety(
    inner_mm: float,
    center_mm: float,
    outer_mm: float,
    wear_class: str,
    defect_class: str,
    internal_check: str,
    category: str,
    oem_mm: float,
    legal_mm: float,
    age_years: float,
) -> dict:
    min_mm = min(inner_mm, center_mm, outer_mm)
    asymmetry = abs(inner_mm - outer_mm)
    faults = []

    if defect_class == "Sidewall Bulge / Cut / Bead Damage" or internal_check == "Run-Flat Liner Damage / Cord Separation":
        faults.append("Structural Carcass Failure — Unsafe for road use; scrap immediately.")
    if wear_class == "Bald / Exposed Cords" or min_mm <= legal_mm:
        faults.append("Tread At/Below Legal Limit — Severe aquaplaning & blowout hazard.")
    if (inner_mm - center_mm) >= 0.6 and (outer_mm - center_mm) >= 0.6:
        faults.append("Over-Inflation — Center tread worn faster than both shoulders; lower PSI to OEM spec.")
    elif (center_mm - inner_mm) >= 0.6 and (center_mm - outer_mm) >= 0.6:
        faults.append("Under-Inflation — Both shoulders worn faster than center; check pressure & valve leaks.")
    if asymmetry >= 1.0:
        side = "Inner" if inner_mm < outer_mm else "Outer"
        faults.append(f"Wheel Alignment Fault ({side} Edge Wear) — Inspect camber/toe geometry & tie-rod ends.")
    if wear_class == "Severe Uneven / Cupping / Feathering":
        faults.append("Suspension / Damper Wear — Check shock absorbers, struts, bushings & wheel balance.")
    if defect_class == "Minor Surface Weather Cracking" or age_years > 6.0:
        faults.append("Elastomer Aging / Ozone Dry Rot — Rubber hardening reduces wet grip.")

    if not faults:
        faults.append("Normal Even Wear — Alignment, inflation, and suspension appear healthy.")

    if (
        defect_class == "Sidewall Bulge / Cut / Bead Damage"
        or internal_check == "Run-Flat Liner Damage / Cord Separation"
        or wear_class == "Bald / Exposed Cords"
        or min_mm <= legal_mm
        or age_years > 8.0
    ):
        safety_status = "Unsafe / Illegal"
    elif min_mm < (legal_mm + 1.4):
        safety_status = "Caution (Replace Soon)"
    elif min_mm < (legal_mm + 3.4) or age_years > 5.5:
        safety_status = "Monitor"
    else:
        safety_status = "Good"

    rem_ratio = max(0.0, min(1.0, (min_mm - legal_mm) / max(0.5, oem_mm - legal_mm)))
    if safety_status == "Unsafe / Illegal":
        est_safe_km = 0
    else:
        base_km = EXPECTED_NEW_LIFE_KM.get(category, 45000)
        est_safe_km = int(round((base_km * rem_ratio) / 500.0) * 500)

    return {
        "primary_diagnosis": faults[0],
        "all_diagnoses": faults,
        "safety_status": safety_status,
        "estimated_safe_km": est_safe_km,
    }


def compute_cpcb_epr_module(weight_kg: float, quantity: int, route: str, scrap_rate: float) -> dict:
    total_mass = round(weight_kg * quantity, 2)
    recoverable_rubber_kg = round(total_mass * 0.65, 2)
    steel_cord_kg = round(total_mass * 0.18, 2)

    if "Tier 1" in route:
        epr_channel = "Direct Reuse (Extends Service Life — Zero Waste Generated)"
        co2_saved_kg = round(total_mass * 3.1, 1)
    elif "Tier 2" in route:
        epr_channel = "CPCB-Registered Retreader (1-Year EPR Credit Eligible)"
        co2_saved_kg = round(total_mass * 2.6, 1)
    else:
        epr_channel = "CPCB-Registered Crumb / Reclaimed Rubber / Pyrolysis Recycler"
        co2_saved_kg = round(total_mass * 1.4, 1)

    illegal_disposal_penalty_inr = round(12500.0 + (8.40 * total_mass), 0)

    return {
        "total_mass_kg": total_mass,
        "recoverable_rubber_kg": recoverable_rubber_kg,
        "steel_cord_kg": steel_cord_kg,
        "epr_channel": epr_channel,
        "co2_saved_kg": co2_saved_kg,
        "illegal_disposal_penalty_inr": illegal_disposal_penalty_inr,
        "scrap_floor_per_kg": scrap_rate,
    }


def get_set_multiplier(category: str, quantity: int) -> tuple[float, str]:
    if category in SINGLE_AXLE_CATEGORIES:
        return 1.00, "Standard Single-Fitment Segment (1.00x)"
    if quantity >= 4:
        return 1.12, "Matched Full Set of 4 Bonus (+12%)"
    if quantity == 2:
        return 1.05, "Matched Axle Pair Bonus (+5%)"
    if quantity == 3:
        return 0.96, "Odd Set of 3 Adjustment (-4%)"
    return 0.88, "Single Orphan Tyre Discount (-12%)"


# ==============================================================================
# 5. 5-FOLD CV-GATED ML RESIDUAL MODEL & LIVE VALIDATION ANALYTICS
# ==============================================================================

def _fit_cv_gated_residual_on_rows(rows: list[dict]) -> tuple[dict, list[dict]]:
    status = {
        "active": False,
        "samples": 0,
        "min_samples": MIN_CV_SAMPLES,
        "base_mae": None,
        "base_rmse": None,
        "base_r2": None,
        "cv_ml_mae": None,
        "cv_ml_rmse": None,
        "cv_ml_r2": None,
        "mae": None,
        "improvement_pct": 0.0,
        "gate_reason": f"Collecting dealer quotes (0/{MIN_CV_SAMPLES} required for 5-Fold CV)",
        "model": None,
    }

    X, y, base_list, actual_list, meta_rows = [], [], [], [], []
    for r in rows:
        raw_actual = r.get("actual_dealer_quote")
        if raw_actual is None:
            continue
        try:
            actual_q = float(raw_actual)
        except (TypeError, ValueError):
            continue
        if actual_q <= 0:
            continue

        cat = r.get("category") or "Passenger Car"
        parsed = parse_tyre_size(r.get("size") or "")
        spec = infer_specs_from_geometry(parsed, hint_category=cat)
        oem_mm, legal_mm = spec["oem_mm"], spec["legal_mm"]
        depths = [
            float(r.get("inner_mm") or legal_mm),
            float(r.get("center_mm") or legal_mm),
            float(r.get("outer_mm") or legal_mm),
        ]
        rem_ratio = max(0.0, min(1.0, (min(depths) - legal_mm) / max(0.5, oem_mm - legal_mm)))
        age = compute_age_years(r.get("dot_week") or 26, r.get("dot_year") or 2023)
        base_q = float(r.get("base_formula_quote") or 0.0)

        X.append([CATEGORY_CODE.get(cat, 1.5), rem_ratio, age, base_q / 1000.0])
        y.append(actual_q - base_q)
        base_list.append(base_q)
        actual_list.append(actual_q)
        meta_rows.append(r)

    n = len(X)
    status["samples"] = n
    if n == 0:
        return status, []

    base_arr = np.array(base_list, dtype=float)
    actual_arr = np.array(actual_list, dtype=float)
    base_mae = round(float(np.mean(np.abs(actual_arr - base_arr))), 1)
    base_rmse = round(float(np.sqrt(np.mean((actual_arr - base_arr) ** 2))), 1)
    base_r2 = _safe_r2(actual_arr, base_arr)

    status.update({
        "base_mae": base_mae,
        "base_rmse": base_rmse,
        "base_r2": base_r2,
        "mae": base_mae,
    })

    if n < MIN_CV_SAMPLES:
        status["gate_reason"] = f"Collecting dealer quotes ({n}/{MIN_CV_SAMPLES} required for 5-Fold CV)"
        quote_points = [
            {
                "size": mr.get("size") or "",
                "category": mr.get("category") or "",
                "base_quote": round(base_list[i], 0),
                "ml_quote": round(float(mr.get("final_predicted_quote") or base_list[i]), 0),
                "actual_quote": round(actual_list[i], 0),
                "base_err": round(base_list[i] - actual_list[i], 0),
                "ml_err": round(float(mr.get("final_predicted_quote") or base_list[i]) - actual_list[i], 0),
            }
            for i, mr in enumerate(meta_rows)
        ]
        return status, quote_points

    X_arr, y_arr = np.array(X, dtype=float), np.array(y, dtype=float)
    kf = KFold(n_splits=5, shuffle=True, random_state=42)
    cv_raw_res = cross_val_predict(Ridge(alpha=5.0), X_arr, y_arr, cv=kf)
    max_shift = np.maximum(150.0, base_arr * 0.30)
    cv_preds = np.maximum(0.0, base_arr + np.clip(cv_raw_res, -max_shift, max_shift))

    cv_ml_mae = round(float(np.mean(np.abs(actual_arr - cv_preds))), 1)
    cv_ml_rmse = round(float(np.sqrt(np.mean((actual_arr - cv_preds) ** 2))), 1)
    cv_ml_r2 = _safe_r2(actual_arr, cv_preds)
    imp_pct = round(((base_mae - cv_ml_mae) / max(1.0, base_mae)) * 100.0, 1)

    status.update({
        "cv_ml_mae": cv_ml_mae,
        "cv_ml_rmse": cv_ml_rmse,
        "cv_ml_r2": cv_ml_r2,
        "improvement_pct": imp_pct,
    })

    if cv_ml_mae < base_mae:
        final_model = Ridge(alpha=5.0)
        final_model.fit(X_arr, y_arr)
        status.update({
            "active": True,
            "mae": cv_ml_mae,
            "gate_reason": f"5-Fold CV Passed: ML beats Base Formula by {imp_pct}% (₹{cv_ml_mae} vs ₹{base_mae})",
            "model": final_model,
        })
    else:
        status.update({
            "active": False,
            "mae": base_mae,
            "gate_reason": f"5-Fold CV Held Back: Base Formula (₹{base_mae}) outperforms ML (₹{cv_ml_mae})",
            "model": None,
        })

    quote_points = [
        {
            "size": mr.get("size") or "",
            "category": mr.get("category") or "",
            "base_quote": round(base_list[i], 0),
            "ml_quote": round(float(cv_preds[i]), 0),
            "actual_quote": round(actual_list[i], 0),
            "base_err": round(base_list[i] - actual_list[i], 0),
            "ml_err": round(float(cv_preds[i]) - actual_list[i], 0),
        }
        for i, mr in enumerate(meta_rows)
    ]
    return status, quote_points


def fetch_feedback_rows(supabase_url: str = "", supabase_key: str = "", limit: int = 1000) -> list[dict]:
    url = (supabase_url or os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
    key = (supabase_key or os.getenv("SUPABASE_KEY", "")).strip()
    if not url or not key:
        return []
    try:
        endpoint = f"{url}/rest/v1/trade_in_feedback?select=*&order=created_at.desc&limit={limit}"
        resp = requests.get(endpoint, headers=_supabase_headers(key), timeout=15)
        if resp.status_code == 200 and isinstance(resp.json(), list):
            return resp.json()
    except Exception:
        pass
    return []


def train_residual_ml_model(supabase_url: str = "", supabase_key: str = "") -> dict:
    rows = fetch_feedback_rows(supabase_url, supabase_key, limit=1000)
    status, _ = _fit_cv_gated_residual_on_rows(rows)
    return status


def compute_validation_analytics(supabase_url: str = "", supabase_key: str = "", rows: list[dict] | None = None) -> dict:
    all_rows = rows if rows is not None else fetch_feedback_rows(supabase_url, supabase_key, limit=1000)
    ml_status, quote_points = _fit_cv_gated_residual_on_rows(all_rows)
    ml_public = {k: v for k, v in ml_status.items() if k != "model"}

    depth_points = []
    ai_depths, vernier_depths = [], []
    cal_errs, uncal_errs = [], []

    for r in all_rows:
        raw_v = r.get("vernier_actual_mm")
        if raw_v is None:
            continue
        try:
            v_mm = float(raw_v)
        except (TypeError, ValueError):
            continue
        if v_mm <= 0:
            continue

        inner = float(r.get("inner_mm") or 0.0)
        center = float(r.get("center_mm") or 0.0)
        outer = float(r.get("outer_mm") or 0.0)
        ai_avg = round((inner + center + outer) / 3.0, 2)
        err = round(ai_avg - v_mm, 2)
        is_cal = bool(r.get("scale_calibrated"))

        ai_depths.append(ai_avg)
        vernier_depths.append(v_mm)
        (cal_errs if is_cal else uncal_errs).append(abs(err))

        depth_points.append({
            "size": r.get("size") or "",
            "category": r.get("category") or "",
            "ai_mm": ai_avg,
            "vernier_mm": round(v_mm, 2),
            "error_mm": err,
            "calibrated": is_cal,
        })

    if depth_points:
        v_arr = np.array(vernier_depths, dtype=float)
        a_arr = np.array(ai_depths, dtype=float)
        depth_metrics = {
            "samples": len(depth_points),
            "mae_mm": round(float(np.mean(np.abs(a_arr - v_arr))), 2),
            "rmse_mm": round(float(np.sqrt(np.mean((a_arr - v_arr) ** 2))), 2),
            "bias_mm": round(float(np.mean(a_arr - v_arr)), 2),
            "r2": _safe_r2(v_arr, a_arr),
            "calibrated_mae_mm": round(float(np.mean(cal_errs)), 2) if cal_errs else None,
            "calibrated_samples": len(cal_errs),
            "uncalibrated_mae_mm": round(float(np.mean(uncal_errs)), 2) if uncal_errs else None,
            "uncalibrated_samples": len(uncal_errs),
        }
    else:
        depth_metrics = {
            "samples": 0, "mae_mm": None, "rmse_mm": None, "bias_mm": None, "r2": None,
            "calibrated_mae_mm": None, "calibrated_samples": 0,
            "uncalibrated_mae_mm": None, "uncalibrated_samples": 0,
        }

    seg_buckets: dict[str, list[dict]] = {}
    for qp in quote_points:
        seg = qp["category"] or "Other"
        seg_buckets.setdefault(seg, []).append(qp)

    segment_breakdown = []
    for seg, pts in sorted(seg_buckets.items(), key=lambda kv: -len(kv[1])):
        b_mae = round(float(np.mean([abs(p["base_err"]) for p in pts])), 1)
        m_mae = round(float(np.mean([abs(p["ml_err"]) for p in pts])), 1)
        segment_breakdown.append({
            "category": seg,
            "samples": len(pts),
            "base_mae": b_mae,
            "ml_mae": m_mae,
        })

    fault_counts = Counter()
    seg_counts = Counter()
    total_epr_kg = 0.0
    fraud_flagged_scans = 0

    for r in all_rows:
        seg_counts[r.get("category") or "Unknown"] += 1
        fault = (r.get("diagnosed_fault") or "").split("—")[0].strip()
        if fault:
            fault_counts[fault] += 1
        if r.get("cpr_epr_kg"):
            try:
                total_epr_kg += float(r["cpr_epr_kg"])
            except (TypeError, ValueError):
                pass
        if (r.get("fraud_flags") or "").strip():
            fraud_flagged_scans += 1

    recent_logs = [
        {
            "created_at": str(r.get("created_at") or "")[:10],
            "size": r.get("size") or "-",
            "category": r.get("category") or "-",
            "brand": r.get("brand") or "-",
            "ai_avg_mm": round((float(r.get("inner_mm") or 0) + float(r.get("center_mm") or 0) + float(r.get("outer_mm") or 0)) / 3.0, 1),
            "vernier_mm": r.get("vernier_actual_mm"),
            "base_quote": r.get("base_formula_quote"),
            "final_quote": r.get("final_predicted_quote"),
            "actual_quote": r.get("actual_dealer_quote"),
            "calibrated": bool(r.get("scale_calibrated")),
        }
        for r in all_rows[:25]
    ]

    return {
        "total_scans": len(all_rows),
        "ml_status": ml_public,
        "depth_metrics": depth_metrics,
        "depth_points": depth_points,
        "quote_points": quote_points,
        "segment_breakdown": segment_breakdown,
        "fleet_summary": {
            "total_epr_rubber_kg": round(total_epr_kg, 2),
            "fraud_flagged_scans": fraud_flagged_scans,
            "top_faults": [{"fault": k, "count": v} for k, v in fault_counts.most_common(6)],
            "segment_counts": [{"category": k, "count": v} for k, v in seg_counts.most_common(12)],
        },
        "recent_logs": recent_logs,
    }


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
    catalog: dict[str, dict] | None = None,
    quantity: int = 1,
    brand_model: str = "",
    hint_category: str | None = None,
    tread_type: str = "H/T",
    scale_calibrated: bool = False,
    ai_confidence: str = "Medium",
    fraud_flags: list[str] | None = None,
    photo_metrics: dict | None = None,
    api_key: str = "",
    supabase_url: str = "",
    supabase_key: str = "",
    auto_register: bool = True,
) -> dict:
    active_catalog = catalog if catalog is not None else {
        sz: {
            "size": sz, "category": c, "vehicle_examples": c,
            "base_mrp": m, "oem_mm": o, "legal_mm": l, "weight_kg": w, "retread_eligible": r,
        }
        for sz, (c, m, o, l, w, r) in TYRE_SPECS.items()
    }

    resolved = resolve_tyre_size(
        raw_size=size,
        catalog=active_catalog,
        market_df=market_df,
        brand_model=brand_model,
        hint_category=hint_category,
        tread_type=tread_type,
        api_key=api_key,
        supabase_url=supabase_url,
        supabase_key=supabase_key,
        auto_register=auto_register,
    )

    canonical_size = resolved["size"]
    cat = resolved["category"]
    live_mrp = resolved["live_mrp"]
    oem_mm = resolved["oem_mm"]
    legal_mm = resolved["legal_mm"]
    weight_kg = resolved["weight_kg"]
    retread_ok = resolved["retread_eligible"]
    scrap_rate = resolved["scrap_rate_inr_kg"]

    qty = max(1, min(12, int(quantity)))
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
    set_mult, set_label = get_set_multiplier(cat, qty)

    casing_intact = (d_mult > 0.0) and (i_mult > 0.0)

    waterfall = []
    if casing_intact and w_mult > 0.0 and a_mult > 0.0 and min_mm >= (legal_mm + 0.8):
        s0 = live_mrp
        s1 = s0 * 0.48
        s2 = s1 * (rem_life_pct ** 1.15)
        s3 = s2 * b_mult
        s4 = s3 * a_mult
        s5 = s4 * w_mult * d_mult * i_mult
        s6 = s5 * set_mult
        tier1_resale = round(s6, 0)
        waterfall = [
            {"label": "Live New Retail MRP (Single)", "delta": round(s0, 0), "running": round(s0, 0)},
            {"label": "Used Dealer Resale Ceiling (48%)", "delta": round(s1 - s0, 0), "running": round(s1, 0)},
            {"label": f"Tread Wear ({round(rem_life_pct * 100, 1)}% remaining)", "delta": round(s2 - s1, 0), "running": round(s2, 0)},
            {"label": "Brand Tier Adjustment", "delta": round(s3 - s2, 0), "running": round(s3, 0)},
            {"label": f"DOT Age Depreciation ({age_yrs} yrs)", "delta": round(s4 - s3, 0), "running": round(s4, 0)},
            {"label": "Wear, Defects & Liner Deductions", "delta": round(s5 - s4, 0), "running": round(s5, 0)},
            {"label": set_label, "delta": round(s6 - s5, 0), "running": round(s6, 0)},
        ]
    else:
        tier1_resale = 0.0

    if retread_ok and casing_intact and age_yrs <= 7.0:
        tier2_retread = round(live_mrp * 0.20 * b_mult * max(0.50, a_mult), 0)
    else:
        tier2_retread = 0.0

    tier3_scrap = round(weight_kg * 0.65 * scrap_rate, 0)

    if tier1_resale >= max(tier2_retread, tier3_scrap) and tier1_resale > 0:
        route = "Tier 1: Direct Resale"
        base_quote = tier1_resale
    elif tier2_retread >= tier3_scrap and tier2_retread > 0:
        route = "Tier 2: Retread Casing"
        base_quote = tier2_retread
        waterfall = [
            {"label": "Live New Retail MRP", "delta": round(live_mrp, 0), "running": round(live_mrp, 0)},
            {"label": "Commercial Casing Retread Rate (~20% x Brand x Age)", "delta": round(tier2_retread - live_mrp, 0), "running": round(tier2_retread, 0)},
        ]
    else:
        route = "Tier 3: Scrap / Pyrolysis Recycling"
        base_quote = tier3_scrap
        waterfall = [
            {"label": f"Recoverable Rubber ({round(weight_kg * 0.65, 2)} kg x ₹{scrap_rate}/kg)", "delta": round(tier3_scrap, 0), "running": round(tier3_scrap, 0)},
        ]

    ml_residual = 0.0
    if ml_state and ml_state.get("active") and ml_state.get("model") is not None:
        feats = np.array([[CATEGORY_CODE.get(cat, 1.5), rem_life_pct, age_yrs, base_quote / 1000.0]])
        raw_res = float(ml_state["model"].predict(feats)[0])
        max_shift = max(150.0, base_quote * 0.30)
        ml_residual = round(float(np.clip(raw_res, -max_shift, max_shift)), 0)
        if ml_residual != 0:
            waterfall.append({
                "label": "5-Fold CV ML Local Dealer Calibration",
                "delta": ml_residual,
                "running": round(max(tier3_scrap, base_quote + ml_residual), 0),
            })

    final_single = round(max(tier3_scrap, base_quote + ml_residual), 0)
    final_total = round(final_single * qty, 0)

    spread = 0.11
    if resolved["price_source"] == "AI_Verified_Web":
        spread -= 0.02
    if scale_calibrated:
        spread -= 0.025
    if str(ai_confidence).lower().startswith("high"):
        spread -= 0.015
    if ml_state and ml_state.get("active"):
        spread -= 0.015
    if resolved["auto_discovered"]:
        spread += 0.03
    spread = max(0.05, min(0.18, spread))

    low_single = round(max(tier3_scrap, final_single * (1.0 - spread)), 0)
    high_single = round(final_single * (1.0 + spread * 0.85), 0)

    diagnostics = diagnose_wear_and_safety(
        inner_mm, center_mm, outer_mm, wear_class, defect_class, internal_check,
        cat, oem_mm, legal_mm, age_yrs,
    )

    combined_fraud = list(fraud_flags or [])
    if photo_metrics and photo_metrics.get("shine_warning"):
        flag = "High Specular Gloss Detected (Possible Silicone Tyre Shine Masking Dry Rot)"
        if flag not in combined_fraud:
            combined_fraud.append(flag)
    if age_yrs > 7.5 and defect_class == "None" and min_mm > (oem_mm * 0.65):
        combined_fraud.append("Aged Casing with High Tread (Check for Old Stock / Retread / Regrooving)")

    epr_info = compute_cpcb_epr_module(weight_kg, qty, route, scrap_rate)

    return {
        "size": canonical_size,
        "category": cat,
        "vehicle_examples": resolved["vehicle_examples"],
        "auto_discovered": resolved["auto_discovered"],
        "live_mrp": live_mrp,
        "price_source": resolved["price_source"],
        "snapshot_date": resolved["snapshot_date"],
        "scrap_rate_inr_kg": scrap_rate,
        "oem_mm": oem_mm,
        "legal_mm": legal_mm,
        "weight_kg": weight_kg,
        "min_mm": round(min_mm, 2),
        "rem_life_pct": round(rem_life_pct * 100.0, 1),
        "age_years": age_yrs,
        "quantity": qty,
        "set_multiplier": set_mult,
        "set_label": set_label,
        "tier1_resale": tier1_resale,
        "tier2_retread": tier2_retread,
        "tier3_scrap": tier3_scrap,
        "recommended_route": route,
        "base_formula_quote": base_quote,
        "ml_residual": ml_residual,
        "final_predicted_quote": final_single,
        "final_total_quote": final_total,
        "negotiation_range_single": [low_single, high_single],
        "negotiation_range_total": [round(low_single * qty, 0), round(high_single * qty, 0)],
        "waterfall": waterfall,
        "diagnostics": diagnostics,
        "fraud_flags": combined_fraud,
        "epr": epr_info,
    }


def log_feedback_to_supabase(record: dict, supabase_url: str = "", supabase_key: str = "") -> tuple[bool, str]:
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
