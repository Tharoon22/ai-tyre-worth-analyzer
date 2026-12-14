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

CATALOG = [
    ("90/90-12 (Scooter)",                 "Two-Wheeler",    1450,  5.5, 1.0,  2.8, "No"),
    ("90/100-10 (Scooter)",                "Two-Wheeler",    1350,  5.5, 1.0,  2.6, "No"),
    ("80/100-18 (Commuter Bike)",          "Two-Wheeler",    1900,  6.0, 1.0,  3.4, "No"),
    ("100/90-17 (Street Bike 125-160cc)",  "Two-Wheeler",    2400,  6.5, 1.0,  4.2, "No"),
    ("140/70-17 (Performance Bike)",       "Two-Wheeler",    4200,  6.5, 1.0,  5.4, "No"),
    ("145/80 R12 (Entry Hatchback)",       "Passenger Car",  3200,  7.5, 1.6,  6.2, "No"),
    ("155/80 R13 (Compact Hatchback)",     "Passenger Car",  3800,  7.8, 1.6,  6.8, "No"),
    ("165/80 R14 (Hatchback / Swift)",     "Passenger Car",  4500,  8.0, 1.6,  7.4, "No"),
    ("175/65 R15 (Premium Hatch / Sedan)", "Passenger Car",  5400,  8.0, 1.6,  7.8, "No"),
    ("185/65 R15 (Sedan / Compact)",       "Passenger Car",  5900,  8.0, 1.6,  8.2, "No"),
    ("195/55 R16 (Premium Hatch / i20)",   "Passenger Car",  6800,  8.0, 1.6,  8.5, "No"),
    ("195/65 R15 (Mid-Size Sedan)",        "Passenger Car",  6300,  8.0, 1.6,  8.6, "No"),
    ("205/65 R16 (Compact SUV / MPV)",     "SUV / MPV",      7800,  8.5, 1.6, 10.2, "No"),
    ("215/60 R17 (Mid-Size SUV / Creta)",  "SUV / MPV",      9200,  8.5, 1.6, 11.4, "No"),
    ("235/65 R17 (Full-Size SUV / XUV)",   "SUV / MPV",     11200,  9.0, 1.6, 13.5, "No"),
    ("265/65 R17 (Heavy SUV / Fortuner)",  "SUV / MPV",     14500,  9.5, 1.6, 16.0, "Yes"),
    ("185 R14 LT (Light Commercial Van)",  "Commercial",     6400, 10.5, 1.6, 12.5, "Yes"),
    ("7.00-15 LT (Mini Truck / Ace)",      "Commercial",     8200, 11.5, 1.6, 16.5, "Yes"),
    ("8.25-16 (Medium Commercial Truck)",  "Commercial",    14800, 13.0, 1.6, 28.0, "Yes"),
    ("10.00 R20 (Heavy Truck / Bus)",      "Commercial",    22500, 15.0, 1.6, 52.0, "Yes"),
    ("295/80 R22.5 (Highway Radial Bus)",  "Commercial",    26500, 15.5, 1.6, 56.0, "Yes"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-IN,en;q=0.9",
}

NOISE_KEYWORDS = ("retread", "remould", "second hand", "used", "scrap", "tube only", "OFF")


def fetch_rss4_and_scrap_rate():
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
    """Builds exact product listing URLs across Car, Two-Wheeler, and Commercial portals."""
    raw = size_label.split("(")[0].strip()

    if category == "Two-Wheeler":
        m = re.match(r"(\d+)/(\d+)-(\d+)", raw)
        if m:
            w, ar, rim = m.groups()
            tw_type = "scooter-tyres" if int(rim) <= 12 else "bike-tyres"
            return [
                f"https://www.tyremarket.com/Search/Two-Wheeler-Tyres/{w}-{ar}-{rim}",
                f"https://www.tyreplex.com/{tw_type}/{w}-{ar}-{rim}-size",
                f"https://tyresnmore.com/all/tyre-size/{w}-{ar}-r{rim}.html",
            ]

    if category == "Commercial":
        clean_comm = raw.replace("LT", "").strip()
        comm_slug = re.sub(r"[/\s]+", "-", clean_comm.lower()).replace("-r", "-")
        q = quote_plus(f"new {clean_comm} truck tyre")
        urls = [
            f"https://www.tyreplex.com/truck-tyres/{comm_slug}-size",
            f"https://dir.indiamart.com/search.mp?ss={q}",
        ]
        if "185" in clean_comm:
            urls.insert(0, "https://www.tyreplex.com/car-tyres/185-14-size")
        return urls

    slug_lower = re.sub(r"[/\s]+", "-", raw.lower())
    slug_upper = re.sub(r"[/\s]+", "-", raw.upper())
    return [
        f"https://tyresnmore.com/all/tyre-size/{slug_lower}.html",
        f"https://www.tyremarket.com/Search/Car-Tyres/{slug_upper}",
    ]


def scrape_all_stores_with_browser(catalog_items: list) -> dict:
    """Step 1: Uses headless Chromium to render Indian retail store pages for ALL 21 sizes."""
    scraped_bundle = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=HEADERS["User-Agent"],
            locale="en-IN",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        for size, cat, *_ in catalog_items:
            snippets = []
            for url in build_store_urls(size, cat):
                if len(snippets) >= 8:
                    break
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    page.wait_for_timeout(1800)
                    body_text = page.inner_text("body")
                    lines = [ln.strip() for ln in body_text.split("\n") if ln.strip()]
                    for i, line in enumerate(lines):
                        if re.search(r"(?:₹|Rs\.?)\s*[\d,]{3,6}", line):
                            card = " | ".join(lines[max(0, i - 2): min(len(lines), i + 2)])[:160]
                            low_card = card.lower()
                            if card not in snippets and not any(k.lower() in low_card for k in NOISE_KEYWORDS):
                                snippets.append(card)
                        if len(snippets) >= 8:
                            break
                except Exception:
                    continue

            if snippets:
                scraped_bundle[size] = snippets
                print(f"[DIAG] Scraped {len(snippets)} live listings for {size}")

        browser.close()

    return scraped_bundle


def verify_prices_with_gemini(scraped_data: dict, catalog_items: list) -> dict:
    """Step 2: Strict JSON Gemini analysis verifying scraped store listings across all 21 sizes."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[DIAG] GEMINI_API_KEY is missing!")
        return {}

    size_info = [
        {"size": s, "category": cat, "baseline_mrp": mrp, "scraped_listings": scraped_data.get(s, [])}
        for s, cat, mrp, *_ in catalog_items
    ]

    prompt = (
        "You are an Indian automotive tyre market analyst. Review all 21 Indian tyre sizes below.\n"
        "- For each size, determine the realistic median NEW, SINGLE-TYRE INR retail replacement price across "
        "mainstream Indian brands (MRF, Apollo, CEAT, Bridgestone, Yokohama, TVS, JK, Birla).\n"
        "- If 'scraped_listings' contains valid new-tyre prices reasonably close to 'baseline_mrp', extract that median "
        "(dividing '/pair' listings by 2, and ignoring retreaded/used casings, tubes, or run-flat outliers) and set "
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
                print(f"[DIAG] {model_name} verified {len(parsed)} sizes.")
                return parsed
        except Exception as e:
            print(f"[DIAG] {model_name} error: {e}")

    return {}


def sync_to_supabase(live_rows: list[dict]):
    """Upserts today's 21 market snapshots into Supabase PostgreSQL."""
    supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    supabase_key = os.getenv("SUPABASE_KEY", "").strip()
    if not supabase_url or not supabase_key:
        print("[WARN] SUPABASE_URL or SUPABASE_KEY not set; skipping cloud sync.")
        return

    payload = [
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
        for r in live_rows
    ]

    headers = {
        "apikey": supabase_key,
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }
    # Legacy JWT service_role keys also accept Authorization Bearer; new sb_secret_ keys use apikey only
    if not supabase_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {supabase_key}"

    endpoint = f"{supabase_url}/rest/v1/daily_market_snapshots?on_conflict=snapshot_date,size"
    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=20)
        if resp.status_code in (200, 201):
            print(f"[OK] Synced {len(payload)} rows to Supabase daily_market_snapshots.")
        else:
            print(f"[WARN] Supabase sync returned HTTP {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        print(f"[WARN] Supabase sync failed: {e}")


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rss4_rate, scrap_rate = fetch_rss4_and_scrap_rate()

    # Step 1: Headless browser scrape across Cars, Two-Wheelers & Commercial portals
    scraped_bundle = scrape_all_stores_with_browser(CATALOG)
    print(f"[DIAG] Total sizes with live web listings: {len(scraped_bundle)}/{len(CATALOG)}")

    # Step 2: AI verification with strict JSON output
    ai_results = verify_prices_with_gemini(scraped_bundle, CATALOG)

    rows = []
    for size, cat, base_mrp, oem_mm, legal_mm, weight_kg, retread in CATALOG:
        entry = ai_results.get(size, {})
        ai_val = entry.get("price") if isinstance(entry, dict) else None
        ai_src = entry.get("source", "AI_Model_Estimate") if isinstance(entry, dict) else "AI_Model_Estimate"

        # Category-aware sanity guardrail
        if cat == "Two-Wheeler":
            low_mult, high_mult = 0.55, 1.65
        elif cat == "Commercial":
            low_mult, high_mult = 0.65, 1.55
        else:
            low_mult, high_mult = 0.65, 1.40

        if isinstance(ai_val, (int, float)) and (base_mrp * low_mult <= ai_val <= base_mrp * high_mult):
            today_mrp = round(float(ai_val), 0)
            source = ai_src if ai_src in ("AI_Verified_Web", "AI_Model_Estimate") else "AI_Model_Estimate"
        else:
            today_mrp = float(base_mrp)
            source = "Catalog_Baseline"

        rows.append({
            "date": today,
            "size": size,
            "category": cat,
            "daily_mrp": today_mrp,
            "price_source": source,
            "oem_mm": oem_mm,
            "legal_mm": legal_mm,
            "weight_kg": weight_kg,
            "retread": retread,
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

    # 7-day rolling median MRP per tyre size
    live_rows = []
    for _, grp in hist_df.sort_values("date").groupby("size", sort=False):
        recent = grp.tail(7)
        latest = recent.iloc[-1].to_dict()
        latest["live_7d_median_mrp"] = round(float(recent["daily_mrp"].median()), 0)
        live_rows.append(latest)

    pd.DataFrame(live_rows).to_csv(LIVE_OUTPUT_FILE, index=False)
    print(f"[OK] Updated {LIVE_OUTPUT_FILE} for {today} | Scrap: ₹{scrap_rate}/kg")

    # Step 3: Push today's snapshot to Supabase cloud database
    sync_to_supabase(live_rows)


if __name__ == "__main__":
    run()
