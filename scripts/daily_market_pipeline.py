import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

import numpy as np
import pandas as pd
import requests
from bs4 import BeautifulSoup
from google import genai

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
        print(f"[INFO] Using baseline rubber index ({e})")
    return baseline_rss4, baseline_scrap


def scrape_raw_market_snippets(size_label: str) -> list[str]:
    """Fetches public search snippets containing INR tyre prices for a given size."""
    raw_size = size_label.split("(")[0].strip()
    query = quote_plus(f"{raw_size} tubeless tyre price India Rs")
    snippets = []

    sources = [
        (f"https://www.bing.com/search?q={query}&cc=IN", ".b_caption p"),
        (f"https://html.duckduckgo.com/html/?q={query}", ".result__snippet"),
    ]

    for url, selector in sources:
        if snippets:
            break
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                for tag in soup.select(selector)[:8]:
                    txt = tag.get_text(" ", strip=True)
                    if re.search(r"(?:₹|Rs\.?|INR)\s*[\d,]{3,6}", txt, re.IGNORECASE):
                        snippets.append(txt)
        except Exception:
            continue
    return snippets


def analyze_market_with_gemini(scraped_bundle: dict) -> dict:
    """Uses free-tier gemini-3.8-flash in 1 call to extract clean unit INR prices."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("[WARN] GEMINI_API_KEY secret missing.")
        return {}

    prompt = (
        "You are an Indian automotive tyre market analyst. Below are live web search snippets for Indian tyre sizes.\n"
        "For each tyre size, extract the realistic single-tyre retail replacement price in INR (ignore tubes, rims, "
        "or divide by 2 or 4 if a snippet quotes a pair or set of 4). If snippets for a size have no clear price, omit that key.\n"
        "Return ONLY a valid JSON object mapping the exact tyre size key to an integer INR price.\n\n"
        f"SCRAPED DATA:\n{json.dumps(scraped_bundle, indent=2)}"
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-3.8-flash",
            contents=prompt,
        )
        raw_text = response.text or ""
        json_match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group(0))
            print(f"[OK] Gemini 3.8 Flash analyzed {len(parsed)} live market prices.")
            return parsed
    except Exception as e:
        print(f"[WARN] Gemini analysis fallback: {e}")
    return {}


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rss4_rate, scrap_rate = fetch_rss4_and_scrap_rate()

    scraped_bundle = {}
    for size, *_ in CATALOG:
        snips = scrape_raw_market_snippets(size)
        if snips:
            scraped_bundle[size] = snips
        time.sleep(0.4)

    print(f"[INFO] Collected web price snippets for {len(scraped_bundle)}/{len(CATALOG)} tyre sizes.")
    ai_mrps = analyze_market_with_gemini(scraped_bundle) if scraped_bundle else {}

    rows = []
    for size, cat, base_mrp, oem_mm, legal_mm, weight_kg, retread in CATALOG:
        ai_val = ai_mrps.get(size)
        # Guardrail: accept AI price only within ±35% of baseline MRP
        if isinstance(ai_val, (int, float)) and (base_mrp * 0.65 <= ai_val <= base_mrp * 1.35):
            today_mrp = round(float(ai_val), 0)
            source = "AI_Market_Analysis"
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
