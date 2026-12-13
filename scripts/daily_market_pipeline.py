import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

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
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}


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


def scrape_store_listings(size_label: str) -> list[str]:
    """Step 1: Collects live Indian retail price lines from TyresNmore and Tyremarket."""
    raw = size_label.split("(")[0].strip().lower()
    slug = re.sub(r"[/\s]+", "-", raw)
    urls = [
        f"https://tyresnmore.com/all/tyre-size/{slug}.html",
        f"https://www.tyremarket.com/Search/{slug}-tyres",
    ]
    listings = []
    for url in urls:
        if len(listings) >= 8:
            break
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                lines = [ln.strip() for ln in soup.get_text("\n", strip=True).split("\n") if ln.strip()]
                for i, line in enumerate(lines):
                    if re.search(r"(?:₹|Rs\.?)\s*[\d,]{3,6}", line):
                        snippet = " | ".join(lines[max(0, i - 1): min(len(lines), i + 2)])[:140]
                        if snippet not in listings:
                            listings.append(snippet)
                    if len(listings) >= 8:
                        break
        except Exception:
            continue
    return listings


def verify_prices_with_gemini(scraped_data: dict, catalog_items: list) -> dict:
    """
    Step 2: Uses strict JSON mode to verify scraped retail prices and estimate any unscraped sizes.
    Returns: { size_label: {"price": int, "source": "AI_Verified_Web" | "AI_Model_Estimate"} }
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[DIAG] GEMINI_API_KEY is missing!")
        return {}

    size_info = [
        {"size": s, "baseline_mrp": mrp, "scraped_listings": scraped_data.get(s, [])}
        for s, _, mrp, *_ in catalog_items
    ]

    prompt = (
        "You are an Indian automotive tyre market analyst. Review the 21 Indian tyre sizes below.\n"
        "- If 'scraped_listings' is non-empty, extract the median single-tyre INR retail price across mainstream brands "
        "(MRF, Apollo, CEAT, Bridgestone, Yokohama, TVS), ignoring Run-Flat outliers or tubes, and set source to 'AI_Verified_Web'.\n"
        "- If 'scraped_listings' is empty, provide a realistic current Indian retail single-tyre INR replacement price "
        "and set source to 'AI_Model_Estimate'.\n\n"
        "Return a JSON object where each key is the exact 'size' string and its value is {\"price\": <int>, \"source\": <str>}.\n\n"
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
                print(f"[DIAG] {model_name} returned {len(parsed)} verified JSON entries.")
                return parsed
        except Exception as e:
            print(f"[DIAG] {model_name} error: {e}")

    return {}


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rss4_rate, scrap_rate = fetch_rss4_and_scrap_rate()

    # Step 1: Scrape live Indian retail store listings
    scraped_bundle = {}
    for size, *_ in CATALOG:
        hits = scrape_store_listings(size)
        if hits:
            scraped_bundle[size] = hits
        time.sleep(0.3)

    print(f"[DIAG] Scraped live store listings for {len(scraped_bundle)}/{len(CATALOG)} sizes.")

    # Step 2: AI verification with strict JSON output
    ai_results = verify_prices_with_gemini(scraped_bundle, CATALOG)

    rows = []
    for size, cat, base_mrp, oem_mm, legal_mm, weight_kg, retread in CATALOG:
        entry = ai_results.get(size, {})
        ai_val = entry.get("price") if isinstance(entry, dict) else None
        ai_src = entry.get("source", "AI_Model_Estimate") if isinstance(entry, dict) else "AI_Model_Estimate"

        # Guardrail: accept only values within ±35% of baseline MRP
        if isinstance(ai_val, (int, float)) and (base_mrp * 0.65 <= ai_val <= base_mrp * 1.35):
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


if __name__ == "__main__":
    run()
