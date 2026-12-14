import os
import streamlit as st
from scripts.valuation_engine import (
    BRAND_MULTIPLIERS,
    DEFECT_MULTIPLIERS,
    INTERNAL_MULTIPLIERS,
    TYRE_SPECS,
    WEAR_MULTIPLIERS,
    compute_image_quality_metrics,
    evaluate_tyre_worth,
    inspect_tyre_image_with_gemini,
    load_live_market_data,
    log_feedback_to_supabase,
    train_residual_ml_model,
)

st.set_page_config(
    page_title="AI Tyre Worth Analyzer",
    page_icon="🛞",
    layout="centered",
)


def get_secret(key: str) -> str:
    try:
        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return os.getenv(key, "").strip()


GEMINI_API_KEY = get_secret("GEMINI_API_KEY")
SUPABASE_URL = get_secret("SUPABASE_URL")
SUPABASE_KEY = get_secret("SUPABASE_KEY")


@st.cache_data(ttl=600)
def fetch_market_data(url: str, key: str):
    return load_live_market_data(url, key)


@st.cache_resource(ttl=600)
def fetch_ml_state(url: str, key: str):
    return train_residual_ml_model(url, key)


# Default session state for inspection inputs
SIZE_LIST = list(TYRE_SPECS.keys())
BRAND_LIST = list(BRAND_MULTIPLIERS.keys())
WEAR_LIST = list(WEAR_MULTIPLIERS.keys())
DEFECT_LIST = list(DEFECT_MULTIPLIERS.keys())
INTERNAL_LIST = list(INTERNAL_MULTIPLIERS.keys())

DEFAULTS = {
    "size": "185/65 R15 (Sedan / Compact)",
    "brand_tier": BRAND_LIST[1],
    "brand_name": "",
    "inner_mm": 5.0,
    "center_mm": 5.0,
    "outer_mm": 5.0,
    "dot_week": 26,
    "dot_year": 2024,
    "wear_class": WEAR_LIST[0],
    "defect_class": DEFECT_LIST[0],
    "internal_check": INTERNAL_LIST[0],
    "ai_notes": "",
    "ai_confidence": "",
    "photo_metrics": None,
}
for k, v in DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

market_df = fetch_market_data(SUPABASE_URL, SUPABASE_KEY)
ml_state = fetch_ml_state(SUPABASE_URL, SUPABASE_KEY)

# --- Header ---
st.title("AI Tyre Worth Analyzer")
st.caption("Smartphone Visual Inspection + Live Indian Market Data + 3-Tier Circular Valuation")

top_c1, top_c2 = st.columns([3, 1])
with top_c1:
    if ml_state["active"]:
        st.success(f"ML Residual Model: Active ({ml_state['samples']} dealer quotes | MAE: ₹{ml_state['mae']})")
    else:
        st.info(f"ML Residual Model: Learning ({ml_state['samples']}/10 real dealer quotes logged)")
with top_c2:
    if st.button("Refresh Data", use_container_width=True):
        st.cache_data.clear()
        st.cache_resource.clear()
        st.rerun()

tab_eval, tab_market = st.tabs(["Inspect & Quote", "Live Market Prices"])

with tab_eval:
    # --- Step 1: Optional Smartphone Photo Scan ---
    st.subheader("1. Smartphone Tyre Scan (Optional)")
    input_mode = st.radio(
        "Photo Input",
        ["Upload Photo", "Use Phone Camera"],
        horizontal=True,
        label_visibility="collapsed",
    )

    photo_file = (
        st.camera_input("Snap a clear close-up of the tread grooves & sidewall")
        if input_mode == "Use Phone Camera"
        else st.file_uploader("Upload a tyre photo (JPG/PNG)", type=["jpg", "jpeg", "png"])
    )

    if photo_file is not None:
        img_bytes = photo_file.getvalue()
        if st.button("Analyze Photo with AI", type="primary", use_container_width=True):
            with st.spinner("Running OpenCV sharpness check & Gemini Vision inspection..."):
                metrics = compute_image_quality_metrics(img_bytes)
                st.session_state["photo_metrics"] = metrics
                ai_res = inspect_tyre_image_with_gemini(img_bytes, GEMINI_API_KEY)

            if "error" in ai_res:
                st.error(ai_res["error"])
            else:
                if ai_res.get("size") in SIZE_LIST:
                    st.session_state["size"] = ai_res["size"]
                if ai_res.get("brand_tier") in BRAND_LIST:
                    st.session_state["brand_tier"] = ai_res["brand_tier"]
                if ai_res.get("brand_name") and ai_res["brand_name"] != "Unknown":
                    st.session_state["brand_name"] = str(ai_res["brand_name"])
                if ai_res.get("wear_class") in WEAR_LIST:
                    st.session_state["wear_class"] = ai_res["wear_class"]
                if ai_res.get("defect_class") in DEFECT_LIST:
                    st.session_state["defect_class"] = ai_res["defect_class"]

                for depth_key in ("inner_mm", "center_mm", "outer_mm"):
                    val = ai_res.get(depth_key)
                    if isinstance(val, (int, float)):
                        st.session_state[depth_key] = round(max(0.0, min(20.0, float(val))), 1)

                if isinstance(ai_res.get("dot_week"), int):
                    st.session_state["dot_week"] = max(1, min(52, ai_res["dot_week"]))
                if isinstance(ai_res.get("dot_year"), int):
                    st.session_state["dot_year"] = max(2010, min(2027, ai_res["dot_year"]))

                st.session_state["ai_notes"] = ai_res.get("inspection_notes", "")
                st.session_state["ai_confidence"] = f"{ai_res.get('confidence', 'Medium')} ({ai_res.get('model_used', 'Gemini')})"
                st.rerun()

    if st.session_state["photo_metrics"]:
        pm = st.session_state["photo_metrics"]
        m1, m2, m3 = st.columns(3)
        m1.metric("Photo Sharpness", pm["sharpness"])
        m2.metric("Groove Edge %", f"{pm['groove_edge_density']}%")
        m3.metric("AI Confidence", st.session_state["ai_confidence"] or "-")
        if not pm["photo_ok"]:
            st.warning("Photo looks slightly blurry—verify tread depth manually or retake in brighter light.")
        if st.session_state["ai_notes"]:
            st.caption(f"AI Inspection Notes: {st.session_state['ai_notes']}")

    st.divider()

    # --- Step 2: Engineering Inspection Parameters ---
    st.subheader("2. Verify Tyre Specifications & Tread")
    c1, c2 = st.columns(2)
    with c1:
        st.selectbox("Tyre Size", SIZE_LIST, key="size")
    with c2:
        st.selectbox("Brand Tier", BRAND_LIST, key="brand_tier")

    d1, d2, d3 = st.columns(3)
    with d1:
        st.number_input("Inner Tread (mm)", min_value=0.0, max_value=20.0, step=0.1, key="inner_mm")
    with d2:
        st.number_input("Center Tread (mm)", min_value=0.0, max_value=20.0, step=0.1, key="center_mm")
    with d3:
        st.number_input("Outer Tread (mm)", min_value=0.0, max_value=20.0, step=0.1, key="outer_mm")

    y1, y2 = st.columns(2)
    with y1:
        st.number_input("DOT Mfg Week (1–52)", min_value=1, max_value=52, step=1, key="dot_week")
    with y2:
        st.number_input("DOT Mfg Year", min_value=2010, max_value=2027, step=1, key="dot_year")

    st.selectbox("Tread Wear Pattern", WEAR_LIST, key="wear_class")
    st.selectbox("Visible Sidewall / Tread Defects", DEFECT_LIST, key="defect_class")
    st.selectbox("Internal Liner Check", INTERNAL_LIST, key="internal_check")

    # --- Step 3: Live 3-Tier Valuation Output ---
    result = evaluate_tyre_worth(
        size=st.session_state["size"],
        brand_tier=st.session_state["brand_tier"],
        inner_mm=float(st.session_state["inner_mm"]),
        center_mm=float(st.session_state["center_mm"]),
        outer_mm=float(st.session_state["outer_mm"]),
        dot_week=int(st.session_state["dot_week"]),
        dot_year=int(st.session_state["dot_year"]),
        wear_class=st.session_state["wear_class"],
        defect_class=st.session_state["defect_class"],
        internal_check=st.session_state["internal_check"],
        market_df=market_df,
        ml_state=ml_state,
    )

    st.divider()
    st.subheader("3. Estimated Trade-In Valuation")

    q1, q2, q3 = st.columns(3)
    q1.metric("Final Trade-In Worth", f"₹{int(result['final_predicted_quote']):,}")
    q2.metric("Live 7d New MRP", f"₹{int(result['live_mrp']):,}")
    q3.metric("Usable Tread Life", f"{result['rem_life_pct']}%")

    st.info(
        f"**Recommended Circular Route:** {result['recommended_route']}  \n"
        f"**Market Feed:** `{result['price_source']}` (Updated: {result['snapshot_date'] or 'Local'}) | "
        f"**Tyre Age:** {result['age_years']} yrs | **Scrap Floor:** ₹{result['scrap_rate_inr_kg']}/kg"
    )

    st.table(
        {
            "Valuation Tier": [
                "Tier 1: Direct Resale",
                "Tier 2: Retread Casing",
                "Tier 3: Scrap / Pyrolysis",
                "Base Formula Quote",
                "ML Residual Adjustment",
            ],
            "Amount (₹)": [
                f"₹{int(result['tier1_resale']):,}",
                f"₹{int(result['tier2_retread']):,}",
                f"₹{int(result['tier3_scrap']):,}",
                f"₹{int(result['base_formula_quote']):,}",
                f"{'+' if result['ml_residual'] >= 0 else ''}₹{int(result['ml_residual']):,}",
            ],
        }
    )

    # --- Step 4: Dealer Feedback Logger (Continuous Learning Loop) ---
    st.divider()
    with st.expander("4. Log Actual Dealer Quote (Trains the AI)", expanded=False):
        st.caption("Save this scan to Supabase. Adding a real local shop quote teaches the ML residual model.")
        f1, f2, f3 = st.columns(3)
        with f1:
            brand_input = st.text_input("Tyre Brand (e.g., MRF, CEAT)", value=st.session_state["brand_name"])
        with f2:
            actual_dealer = st.number_input("Actual Dealer Quote (₹, 0 if none)", min_value=0, max_value=50000, value=0, step=50)
        with f3:
            vernier_mm = st.number_input("Vernier Caliper Depth (mm, 0 if none)", min_value=0.0, max_value=20.0, value=0.0, step=0.1)

        if st.button("Save Scan to Supabase Cloud", use_container_width=True):
            record = {
                "size": result["size"],
                "category": result["category"],
                "brand": brand_input.strip() or st.session_state["brand_tier"].split(" ")[0],
                "inner_mm": float(st.session_state["inner_mm"]),
                "center_mm": float(st.session_state["center_mm"]),
                "outer_mm": float(st.session_state["outer_mm"]),
                "dot_week": int(st.session_state["dot_week"]),
                "dot_year": int(st.session_state["dot_year"]),
                "wear_class": st.session_state["wear_class"],
                "defect_class": st.session_state["defect_class"],
                "internal_check": st.session_state["internal_check"],
                "base_formula_quote": float(result["base_formula_quote"]),
                "ml_residual": float(result["ml_residual"]),
                "final_predicted_quote": float(result["final_predicted_quote"]),
                "actual_dealer_quote": float(actual_dealer) if actual_dealer > 0 else None,
                "vernier_actual_mm": float(vernier_mm) if vernier_mm > 0 else None,
            }
            ok, msg = log_feedback_to_supabase(record, SUPABASE_URL, SUPABASE_KEY)
            if ok:
                st.success(msg)
                st.cache_resource.clear()
            else:
                st.error(f"Could not save: {msg}")

with tab_market:
    st.subheader("Live Cloud Market Feed (Supabase)")
    if not market_df.empty:
        display_cols = [
            c for c in ["snapshot_date", "size", "category", "live_7d_median_mrp", "price_source", "scrap_rate_inr_kg"]
            if c in market_df.columns
        ]
        st.dataframe(market_df[display_cols], use_container_width=True, hide_index=True)
    else:
        st.warning("No market rows loaded yet.")
