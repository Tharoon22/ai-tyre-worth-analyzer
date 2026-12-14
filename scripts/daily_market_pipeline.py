import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

import numpy as np
import pandas as pd
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

DATA_DIR = Path("data")
DATA_DIR.mkdir(exist_ok=True)
HISTORY_FILE = DATA_DIR / "price_history.csv"
LIVE_OUTPUT_FILE = DATA_DIR / "live_market_data.csv"

BATCH_SIZE = int(os.getenv("BATCH_SIZE", "35"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-IN,en;q=0.9",
}

NOISE_KEYWORDS = ("retread", "remould", "second hand", "used", "scrap", "tube only", "OFF")

# Minimal emergency fallback if Supabase is unreachable
FALLBACK_CATALOG = [
    {"size": "2.50-16", "category": "Moped", "vehicle_examples": "TVS XL 100", "base_mrp": 950, "oem_mm": 5.0, "legal_mm": 1.0, "weight_kg": 2.2, "retread_eligible": False, "needs_web_verify": True, "is_auto_discovered": False, "last_verified_at": None},
    {"size": "90/90-12", "category": "Scooter", "vehicle_examples": "Activa 125 / Jupiter", "base_mrp": 1450, "oem_mm": 5.5, "legal_mm": 1.0, "weight_kg": 2.8, "retread_eligible": False, "needs_web_verify": True, "is_auto_discovered": False, "last_verified_at": None},
    {"size": "185/65 R15", "category": "Passenger Car", "vehicle_examples": "Swift / Dzire / Baleno", "base_mrp": 5900, "oem_mm": 8.0, "legal_mm": 1.6, "weight_kg": 8.2, "retread_eligible": False, "needs_web_verify": True, "is_auto_discovered": False, "last_verified_at": None},
    {"size": "10.00 R20", "category": "Commercial Truck / Bus", "vehicle_examples": "Heavy Radial Truck / Bus", "base_mrp": 23500, "oem_mm": 15.5, "legal_mm": 1.6, "weight_kg": 54.0, "retread_eligible": True, "needs_web_verify": True, "is_auto_discovered": False, "last_verified_at": None},
]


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


def fetch_catalog_batch_from_supabase(batch_size: int = BATCH_SIZE) -> list[dict]:
    """Pulls the full tyre_catalog from Supabase and picks the highest-priority batch to scrape."""
    supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    supabase_key = os.getenv("SUPABASE_KEY", "").strip()
    if not supabase_url or not supabase_key:
        print("[WARN] Supabase credentials missing; using emergency fallback catalog.")
        return FALLBACK_CATALOG

    try:
        endpoint = f"{supabase_url}/rest/v1/tyre_catalog?select=*&limit=2000"
        resp = requests.get(endpoint, headers=_supabase_headers(supabase_key), timeout=20)
        if resp.status_code != 200:
            print(f"[WARN] tyre_catalog fetch HTTP {resp.status_code}: {resp.text[:180]}")
            return FALLBACK_CATALOG

        all_items = resp.json()
        if not all_items:
            print("[WARN] tyre_catalog is empty; using emergency fallback catalog.")
            return FALLBACK_CATALOG

        # Priority sort:
        # 1. Auto-discovered unseen sizes needing verification
        # 2. Seeded sizes needing initial verification
        # 3. Stalest last_verified_at timestamp
        def sort_key(item: dict):
            needs = bool(item.get("needs_web_verify", True))
            auto = bool(item.get("is_auto_discovered", False))
            last_ver = item.get("last_verified_at") or ""
            if auto and needs:
                tier = 0
            elif needs or not last_ver:
                tier = 1
            else:
                tier = 2
            return (tier, last_ver, item.get("size", ""))

        all_items.sort(key=sort_key)
        batch = all_items[:batch_size]
        unverified_left = sum(1 for x in all_items if x.get("needs_web_verify", True))
        print(f"[DIAG] Loaded {len(all_items)} catalog sizes ({unverified_left} pending initial check). Running batch of {len(batch)}.")
        return batch
    except Exception as e:
        print(f"[WARN] tyre_catalog fetch failed: {e}")
        return FALLBACK_CATALOG


def fetch_rss4_and_scrap_rate() -> tuple[float, float]:
    """Fetches live Indian RSS4 natural rubber rate to scale scrap-rubber payout."""
    baseline_rss4 = 185.0
    baseline_scrap = 28.0
    try:
        r = requests.get("https://rubberboard.gov.in/public", headers=HEADERS, timeout=15)
        if r.status_code == 200:
            text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
            m = re.search(r"RSS\s*4[^\d]{0,25}(\d{3}(?:\.\d{1,2})?)", text, re.IGNORECASE)
            if m:
                rss4 = float(m.group(1))
                scrap = round(float(np.clip(baseline_scrap * (rss4 / baseline_rss4), 20.0, 45.0)), 1)
                return rss4, scrap
    except Exception as e:
        print(f"[DIAG] Rubber Board fetch skipped: {e}")
    return baseline_rss4, baseline_scrap


def build_store_urls(size_label: str, category: str) -> list[str]:
    """Builds product listing URLs across all 12 Indian vehicle segments."""
    raw = size_label.split("(")[0].strip()
    clean_no_lt = re.sub(r"\b(LT|3W|C)\b", "", raw, flags=re.IGNORECASE).strip()

    # Mopeds, Scooters, Motorcycles, Superbikes
    if category in ("Moped", "Scooter", "Motorcycle", "Superbike", "Two-Wheeler"):
        m = re.match(r"^(\d+)/(\d+)[-\s]*(?:Z?R|B)?(\d+(?:\.\d+)?)$", clean_no_lt, re.IGNORECASE)
        if m:
            w, ar, rim = m.groups()
            tw_type = "scooter-tyres" if category in ("Scooter", "Moped") else "bike-tyres"
            urls = [
                f"https://www.tyremarket.com/Search/Two-Wheeler-Tyres/{w}-{ar}-{rim}",
                f"https://www.tyreplex.com/{tw_type}/{w}-{ar}-{rim}-size",
            ]
            if category == "Superbike":
                q = quote_plus(f"new {raw} superbike tyre")
                urls.append(f"https://dir.indiamart.com/search.mp?ss={q}")
            else:
                urls.append(f"https://tyresnmore.com/all/tyre-size/{w}-{ar}-r{rim}.html")
            return urls
        slug = re.sub(r"[/\s]+", "-", clean_no_lt)
        q = quote_plus(f"new {raw} {category.lower()} tyre")
        return [
            f"https://www.tyremarket.com/Search/Two-Wheeler-Tyres/{slug}",
            f"https://dir.indiamart.com/search.mp?ss={q}",
        ]

    # Three-Wheelers
    if category == "Three-Wheeler":
        q = quote_plus(f"new {clean_no_lt} auto rickshaw tyre")
        return [f"https://dir.indiamart.com/search.mp?ss={q}"]

    # LCV & Commercial Trucks / Buses
    if category in ("LCV", "Commercial Truck / Bus", "Commercial"):
        comm_slug = re.sub(r"[/\s]+", "-", clean_no_lt.lower()).replace("-r", "-")
        q = quote_plus(f"new {clean_no_lt} truck tyre")
        urls = [
            f"https://www.tyreplex.com/truck-tyres/{comm_slug}-size",
            f"https://dir.indiamart.com/search.mp?ss={q}",
        ]
        m_lcv = re.match(r"^(\d{3})\s*R(\d{2})", clean_no_lt, re.IGNORECASE)
        if category == "LCV" and m_lcv:
            urls.insert(0, f"https://www.tyreplex.com/car-tyres/{m_lcv.group(1)}-{m_lcv.group(2)}-size")
        return urls

    # Tractors
    if category == "Tractor":
        slug = re.sub(r"[/\s]+", "-", clean_no_lt.lower())
        q = quote_plus(f"new {clean_no_lt} tractor tyre")
        return [
            f"https://www.tyreplex.com/tractor-tyres/{slug}-size",
            f"https://dir.indiamart.com/search.mp?ss={q}",
        ]

    # OTR / Industrial / Forklifts
    if category == "OTR / Industrial":
        q = quote_plus(f"new {clean_no_lt} industrial otr tyre")
        return [f"https://dir.indiamart.com/search.mp?ss={q}"]

    # Passenger Cars, SUVs / MPVs, Luxury / Sports
    slug_lower = re.sub(r"[/\s]+", "-", clean_no_lt.lower())
    slug_upper = re.sub(r"[/\s]+", "-", clean_no_lt.upper())
    urls = [
        f"https://tyresnmore.com/all/tyre-size/{slug_lower}.html",
        f"https://www.tyremarket.com/Search/Car-Tyres/{slug_upper}",
    ]
    m_car = re.match(r"^(\d+)/(\d+)\s*Z?R(\d+)$", clean_no_lt, re.IGNORECASE)
    if m_car:
        w, ar, rim = m_car.groups()
        urls.append(f"https://www.tyreplex.com/car-tyres/{w}-{ar}-{rim}-size")
    return urls


def scrape_batch_with_browser(batch_items: list[dict]) -> dict:
    """Uses headless Chromium to render Indian retail store pages for the active batch."""
    scraped_bundle = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=HEADERS["User-Agent"],
            locale="en-IN",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        for item in batch_items:
            size = item["size"]
            cat = item["category"]
            snippets = []
            for url in build_store_urls(size, cat):
                if len(snippets) >= 6:
                    break
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=12000)
                    page.wait_for_timeout(1200)
                    body_text = page.inner_text("body")
                    lines = [ln.strip() for ln in body_text.split("\n") if ln.strip()]
                    for i, line in enumerate(lines):
                        if re.search(r"(?:₹|Rs\.?)\s*[\d,]{3,7}", line):
                            card = " | ".join(lines[max(0, i - 2): min(len(lines), i + 2)])[:160]
                            low_card = card.lower()
                            if card not in snippets and not any(k.lower() in low_card for k in NOISE_KEYWORDS):
                                snippets.append(card)
                        if len(snippets) >= 6:
                            break
                except Exception:
                    continue

            if snippets:
                scraped_bundle[size] = snippets
                print(f"[DIAG] Scraped {len(snippets)} live listings for {size} ({cat})")

        browser.close()

    return scraped_bundle


def verify_prices_with_gemini(scraped_data: dict, batch_items: list[dict]) -> dict:
    """Strict JSON Gemini analysis verifying scraped store listings across the batch."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[DIAG] GEMINI_API_KEY is missing!")
        return {}

    size_info = [
        {
            "size": item["size"],
            "category": item["category"],
            "vehicles": item.get("vehicle_examples", ""),
            "baseline_mrp": float(item["base_mrp"]),
            "scraped_listings": scraped_data.get(item["size"], []),
        }
        for item in batch_items
    ]

    prompt = (
        "You are an Indian automotive tyre market analyst. Review all Indian tyre sizes below.\n"
        "- For each size, determine the realistic median NEW, SINGLE-TYRE INR retail replacement price in India "
        "for mainstream brands fitting that segment (MRF, Apollo, CEAT, TVS, JK, Bridgestone, Yokohama, Michelin, Pirelli, BKT).\n"
        "- If 'scraped_listings' contains valid new-tyre prices reasonably close to 'baseline_mrp', extract that median "
        "(dividing '/pair' listings by 2, and ignoring retreaded/used casings, tubes, or unrelated wheel sizes) and set "
        "source to 'AI_Verified_Web'.\n"
        "- If 'scraped_listings' is empty or contains only noisy B2B/bulk/used outliers far from 'baseline_mrp', "
        "output a realistic current Indian retail single-tyre INR price near 'baseline_mrp' and set source to 'AI_Model_Estimate'.\n\n"
        "Return ONLY a JSON object mapping each exact 'size' string to {\"price\": <int>, \"source\": <str>}.\n\n"
        f"INPUT:\n{json.dumps(size_info, indent=2)}"
    )

    client = genai.Client(api_key=api_key)
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            parsed = json.loads(response.text or "{}")
            if isinstance(parsed, dict) and len(parsed) > 0:
                print(f"[DIAG] {model_name} verified {len(parsed)}/{len(batch_items)} sizes.")
                return parsed
        except Exception as e:
            print(f"[DIAG] {model_name} error: {e}")

    return {}


def guardrail_bounds(category: str) -> tuple[float, float]:
    if category in ("Moped", "Scooter", "Motorcycle", "Three-Wheeler", "Two-Wheeler"):
        return 0.55, 1.70
    if category in ("Superbike", "Luxury / Sports"):
        return 0.55, 1.80
    if category in ("LCV", "Commercial Truck / Bus", "Commercial", "Tractor", "OTR / Industrial"):
        return 0.60, 1.65
    return 0.60, 1.50


def sync_to_supabase(batch_live_rows: list[dict], batch_items: list[dict]):
    """Upserts today's batch snapshots AND marks verified rows in tyre_catalog."""
    supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    supabase_key = os.getenv("SUPABASE_KEY", "").strip()
    if not supabase_url or not supabase_key:
        print("[WARN] SUPABASE_URL or SUPABASE_KEY not set; skipping cloud sync.")
        return

    # 1. Upsert daily_market_snapshots
    snap_payload = [
        {
            "snapshot_date": r["date"],
            "size": r["size"],
            "category": r["category"],
            "daily_mrp": r["daily_mrp"],
            "live_7d_median_mrp": r["live_7d_median_mrp"],
            "price_source": r["price_source"],
            "rss4_inr_kg": r["rss4_inr_kg"],
            "scrap_rate_inr_kg": r["scrap_rate_inr_kg"],
        }
        for r in batch_live_rows
    ]
    snap_endpoint = f"{supabase_url}/rest/v1/daily_market_snapshots?on_conflict=snapshot_date,size"
    try:
        resp = requests.post(
            snap_endpoint,
            headers=_supabase_headers(supabase_key, prefer="resolution=merge-duplicates"),
            json=snap_payload,
            timeout=20,
        )
        if resp.status_code in (200, 201):
            print(f"[OK] Synced {len(snap_payload)} rows to Supabase daily_market_snapshots.")
        else:
            print(f"[WARN] daily_market_snapshots HTTP {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        print(f"[WARN] daily_market_snapshots sync failed: {e}")

    # 2. Mark processed batch items as verified in tyre_catalog so the queue rotates tomorrow
    now_iso = datetime.now(timezone.utc).isoformat()
    catalog_updates = [
        {
            "size": item["size"],
            "category": item["category"],
            "vehicle_examples": item.get("vehicle_examples", item["category"]),
            "base_mrp": float(item["base_mrp"]),
            "oem_mm": float(item["oem_mm"]),
            "legal_mm": float(item["legal_mm"]),
            "weight_kg": float(item["weight_kg"]),
            "retread_eligible": bool(item.get("retread_eligible", False)),
            "needs_web_verify": False,
            "is_auto_discovered": bool(item.get("is_auto_discovered", False)),
            "last_verified_at": now_iso,
        }
        for item in batch_items
    ]
    cat_endpoint = f"{supabase_url}/rest/v1/tyre_catalog?on_conflict=size"
    try:
        resp2 = requests.post(
            cat_endpoint,
            headers=_supabase_headers(supabase_key, prefer="resolution=merge-duplicates"),
            json=catalog_updates,
            timeout=20,
        )
        if resp2.status_code in (200, 201):
            print(f"[OK] Marked {len(catalog_updates)} catalog sizes verified in tyre_catalog.")
        else:
            print(f"[WARN] tyre_catalog update HTTP {resp2.status_code}: {resp2.text[:200]}")
    except Exception as e:
        print(f"[WARN] tyre_catalog update failed: {e}")


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rss4_rate, scrap_rate = fetch_rss4_and_scrap_rate()

    # Step 1: Pull next priority batch (35 sizes) dynamically from Supabase tyre_catalog
    batch_items = fetch_catalog_batch_from_supabase(BATCH_SIZE)

    # Step 2: Headless Chromium scrape across Indian stores
    scraped_bundle = scrape_batch_with_browser(batch_items)
    print(f"[DIAG] Batch sizes with live web listings: {len(scraped_bundle)}/{len(batch_items)}")

    # Step 3: Strict JSON Gemini price verification
    ai_results = verify_prices_with_gemini(scraped_bundle, batch_items)

    rows = []
    for item in batch_items:
        size = item["size"]
        cat = item["category"]
        base_mrp = float(item["base_mrp"])

        entry = ai_results.get(size, {})
        ai_val = entry.get("price") if isinstance(entry, dict) else None
        ai_src = entry.get("source", "AI_Model_Estimate") if isinstance(entry, dict) else "AI_Model_Estimate"

        low_mult, high_mult = guardrail_bounds(cat)
        if isinstance(ai_val, (int, float)) and (base_mrp * low_mult <= ai_val <= base_mrp * high_mult):
            today_mrp = round(float(ai_val), 0)
            source = ai_src if ai_src in ("AI_Verified_Web", "AI_Model_Estimate") else "AI_Model_Estimate"
        else:
            today_mrp = base_mrp
            source = "Catalog_Baseline"

        rows.append({
            "date": today,
            "size": size,
            "category": cat,
            "daily_mrp": today_mrp,
            "price_source": source,
            "oem_mm": float(item["oem_mm"]),
            "legal_mm": float(item["legal_mm"]),
            "weight_kg": float(item["weight_kg"]),
            "retread": "Yes" if item.get("retread_eligible") else "No",
            "rss4_inr_kg": rss4_rate,
            "scrap_rate_inr_kg": scrap_rate,
        })

    new_df = pd.DataFrame(rows)
    if HISTORY_FILE.exists():
        hist_df = pd.concat([pd.read_csv(HISTORY_FILE), new_df], ignore_index=True)
        hist_df = hist_df.drop_duplicates(subset=["date", "size"], keep="last")
    else:
        hist_df = new_df

    hist_df.to_csv(HISTORY_FILE, index=False)

    # 7-day rolling median MRP per tyre size across full history
    live_rows = []
    batch_sizes = {item["size"] for item in batch_items}
    batch_live_rows = []
    for size_key, grp in hist_df.sort_values("date").groupby("size", sort=False):
        recent = grp.tail(7)
        latest = recent.iloc[-1].to_dict()
        latest["live_7d_median_mrp"] = round(float(recent["daily_mrp"].median()), 0)
        live_rows.append(latest)
        if size_key in batch_sizes:
            batch_live_rows.append(latest)

    pd.DataFrame(live_rows).to_csv(LIVE_OUTPUT_FILE, index=False)
    print(f"[OK] Updated {LIVE_OUTPUT_FILE} ({len(live_rows)} total tracked sizes) | Scrap: ₹{scrap_rate}/kg")

    # Step 4: Push today's batch to Supabase & advance rolling queue
    sync_to_supabase(batch_live_rows, batch_items)


if __name__ == "__main__":
    run()
