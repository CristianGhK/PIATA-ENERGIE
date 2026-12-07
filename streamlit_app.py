"""SEN Monitor — Platformă web de analiză piață energie electrică (OPCOM PZU) și impact de mediu (Transelectrica SEN).

Entrypoint principal pentru Streamlit Community Cloud și rulare locală.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from sen_monitor.analytics import (
    build_sample_client_profile,
    compute_capture_prices,
    compute_monthly_capture_prices,
    simulate_bess_arbitrage,
    simulate_client_24_7,
)
from sen_monitor.collectors.orchestrator import (
    recalculate_all_emissions,
    run_backfill,
    run_live_collection,
)
from sen_monitor.config import (
    DB_PATH,
    LOGS_DIR,
    load_emission_factors,
    save_emission_factors,
)
from sen_monitor.database import EnergyDatabase
from sen_monitor.exporters import build_excel_bytes
from sen_monitor.scheduler import read_scheduler_status, start_daemon, stop_daemon

IS_CLOUD = Path("/mount/src").exists() or bool(os.environ.get("STREAMLIT_SHARING_MODE"))

st.set_page_config(
    page_title="SEN Monitor — Piață energie și emisii CO₂e România",
    page_icon=":material/bolt:",
    layout="wide",
    initial_sidebar_state="expanded",
)

SOURCE_STYLE = [
    ("nuclear_mw", "Nuclear", "#7C3AED"),
    ("hidro_mw", "Hidro", "#2563EB"),
    ("eolian_mw", "Eolian", "#06B6D4"),
    ("fotovoltaic_mw", "Fotovoltaic", "#F59E0B"),
    ("biomasa_mw", "Biomasă", "#15803D"),
    ("stocare_mw", "Stocare", "#14B8A6"),
    ("hidrocarburi_mw", "Hidrocarburi (gaz)", "#F97316"),
    ("carbune_mw", "Cărbune", "#4B5563"),
    ("altele_mw", "Altele", "#9CA3AF"),
]


def chart_card(
    title: str,
    fig: go.Figure,
    alt: str,
    subtitle: str | None = None,
    *,
    height: int = 410,
    show_legend: bool = True,
    legend_y: float = -0.22,
    bottom_margin: int = 84,
) -> None:
    """Randează un grafic Plotly într-un card curat, fără suprapunere între titlu și legendă."""
    layout_kwargs: dict = {
        "title": None,
        "height": height,
        "showlegend": show_legend,
        "margin": dict(l=12, r=12, t=16, b=bottom_margin if show_legend else 36),
        "font": dict(size=12),
    }
    if show_legend:
        layout_kwargs["legend"] = dict(
            orientation="h",
            yanchor="top",
            y=legend_y,
            xanchor="center",
            x=0.5,
            itemclick="toggle",
            itemdoubleclick="toggleothers",
        )
    fig.update_layout(**layout_kwargs)
    fig.update_xaxes(automargin=True)
    fig.update_yaxes(automargin=True)

    with st.container(border=True):
        st.markdown(f"**{title}**")
        if subtitle:
            st.caption(subtitle)
        st.plotly_chart(fig, alt=alt)


@st.cache_resource
def get_db() -> EnergyDatabase:
    return EnergyDatabase()


def _db_mtime() -> float:
    return DB_PATH.stat().st_mtime if DB_PATH.exists() else 0.0


@st.cache_data(ttl="5m")
def load_all_hourly(db_mtime: float) -> pd.DataFrame:
    _ = db_mtime
    return get_db().load_hourly_df()


@st.cache_data(ttl="5m")
def load_all_daily(db_mtime: float) -> pd.DataFrame:
    _ = db_mtime
    return get_db().load_daily_summary_df()


@st.cache_data(ttl="5m")
def load_stats(db_mtime: float) -> dict:
    _ = db_mtime
    return get_db().get_db_stats()


@st.cache_data(ttl="5m")
def cached_excel_report(start_iso: str, end_iso: str, db_mtime: float) -> bytes:
    _ = db_mtime
    db_local = get_db()
    h_df = db_local.load_hourly_df(start_date=start_iso, end_date=end_iso)
    d_df = db_local.load_daily_summary_df(start_date=start_iso, end_date=end_iso)
    return build_excel_bytes(h_df, d_df)


def _clear_data_caches() -> None:
    load_all_hourly.clear()
    load_all_daily.clear()
    load_stats.clear()
    cached_excel_report.clear()


db = get_db()
mtime = _db_mtime()
stats = load_stats(mtime)
factors = load_emission_factors()

# ======================== SIDEBAR: CONTROL & FILTRE ========================
with st.sidebar:
    st.title("SEN Monitor RO")
    st.caption("OPCOM PZU · Transelectrica SEN · Emisii CO₂e")

    st.subheader("Automatizare orară")
    if IS_CLOUD:
        st.badge("Cloud 24/7 (GitHub Actions)", icon=":material/cloud_done:", color="green")
        st.caption("Actualizare automată la minutul :05 al fiecărei ore.")
    else:
        sched = read_scheduler_status()
        if sched["running"]:
            st.badge(f"Pornită (PID {sched['pid']})", icon=":material/check_circle:", color="green")
            if sched.get("next_run_local"):
                st.caption(f"Următoarea colectare: `{sched['next_run_local'][:16]}`")
        else:
            st.badge("Oprită (mod local)", icon=":material/pause_circle:", color="red")

        with st.container(horizontal=True):
            if st.button(
                "Pornește",
                icon=":material/play_arrow:",
                key="btn_start_daemon",
                width="stretch",
                disabled=sched["running"],
            ):
                res = start_daemon(minute=5)
                st.toast(res["message"])
                st.rerun()
            if st.button(
                "Oprește",
                icon=":material/stop:",
                key="btn_stop_daemon",
                width="stretch",
                disabled=not sched["running"],
            ):
                res = stop_daemon()
                st.toast(res["message"])
                st.rerun()

    if st.button(
        "Actualizează datele live acum",
        icon=":material/refresh:",
        key="btn_collect_now",
        width="stretch",
    ):
        with st.spinner("Se preiau datele live Transelectrica, OPCOM PZU și piețele regionale..."):
            res = run_live_collection(db=db, run_type="manual", include_regional=True, lookback_days=2)
        _clear_data_caches()
        if res["status"] == "error":
            st.error(res["details"], title="Eroare la colectare")
        else:
            st.success(f"Actualizate {res['records_upserted']} ore ({res['records_15min']} intervale 15 min).")
            st.rerun()

    bf_exp = st.expander("Backfill istoric", icon=":material/history:", on_change="rerun")
    if bf_exp.open:
        with bf_exp:
            bf_days = st.selectbox(
                "Perioadă istorică",
                [30, 60, 90, 180, 365],
                index=2,
                format_func=lambda x: f"Ultimele {x} zile",
                key="bf_days",
            )
            bf_reg = st.checkbox("Include piețe vecine (HU, BG, DE)", value=True, key="bf_reg")
            if st.button("Rulează backfill", icon=":material/download:", key="btn_run_backfill", width="stretch"):
                prog = st.progress(0.0, text="Inițializare backfill...")

                def _cb(msg: str, frac: float) -> None:
                    prog.progress(min(max(frac, 0.0), 1.0), text=msg)

                res = run_backfill(days=bf_days, db=db, include_regional=bf_reg, progress_cb=_cb)
                _clear_data_caches()
                st.success(res["details"])
                st.rerun()

    st.divider()

    st.subheader("Filtre analiză")
    max_d = date.fromisoformat(stats["max_date"]) if stats["max_date"] else date.today()
    min_d = date.fromisoformat(stats["min_date"]) if stats["min_date"] else (date.today() - timedelta(days=30))

    preset = st.selectbox(
        "Interval de timp",
        ["Ultimele 48h", "Ultimele 7 zile", "Ultimele 30 zile", "Ultimele 90 zile", "Tot istoricul", "Personalizat"],
        index=2 if stats["total_hours"] > 200 else 1,
        key="time_preset",
    )
    if preset == "Ultimele 48h":
        sel_start, sel_end = max(min_d, max_d - timedelta(days=2)), max_d
    elif preset == "Ultimele 7 zile":
        sel_start, sel_end = max(min_d, max_d - timedelta(days=7)), max_d
    elif preset == "Ultimele 30 zile":
        sel_start, sel_end = max(min_d, max_d - timedelta(days=30)), max_d
    elif preset == "Ultimele 90 zile":
        sel_start, sel_end = max(min_d, max_d - timedelta(days=90)), max_d
    elif preset == "Tot istoricul":
        sel_start, sel_end = min_d, max_d
    else:
        c1, c2 = st.columns(2)
        sel_start = c1.date_input(
            "De la",
            value=max(min_d, max_d - timedelta(days=14)),
            min_value=min_d,
            max_value=max_d,
            key="custom_start",
        )
        sel_end = c2.date_input("Până la", value=max_d, min_value=min_d, max_value=max_d, key="custom_end")

    currency = st.segmented_control(
        "Monedă preț PZU",
        ["EUR/MWh", "RON/MWh"],
        default="EUR/MWh",
        key="currency_sel",
    ) or "EUR/MWh"
    price_col = "pzu_price_eur_mwh" if currency == "EUR/MWh" else "pzu_price_ron_mwh"

    co2_options = {
        "co2_direct_cons_g_kwh": "Direct Scope 2 (consum incl. import)",
        "co2_direct_prod_g_kwh": "Direct Scope 2 (producție internă)",
        "co2_lca_cons_g_kwh": "IPCC Lifecycle LCA (consum incl. import)",
        "co2_lca_prod_g_kwh": "IPCC Lifecycle LCA (producție internă)",
    }
    co2_col = st.selectbox(
        "Metodologie CO₂e principală",
        list(co2_options.keys()),
        format_func=lambda k: co2_options[k],
        key="co2_method_sel",
    )
    co2_label = co2_options[co2_col]

    st.divider()

    cur_eua = float(db.get_setting("eua_price_eur_t") or factors.get("eu_ets", {}).get("default_eua_price_eur_t", 72.0))
    new_eua = st.number_input(
        "Preț certificat EU ETS (EUR/tCO₂)",
        min_value=10.0,
        max_value=250.0,
        value=cur_eua,
        step=1.0,
        key="eua_input",
    )
    if abs(new_eua - cur_eua) >= 0.1:
        if st.button("Aplică preț EUA și recalculează", icon=":material/calculate:", key="btn_apply_eua", width="stretch"):
            n = recalculate_all_emissions(db=db, eua_price_eur_t=new_eua)
            _clear_data_caches()
            st.success(f"Recalculat pentru {n} ore.")
            st.rerun()

    st.caption(f"Bază de date: **{stats['total_hours']} ore** (`{stats['min_date']}` → `{stats['max_date']}`)")

# ======================== INCARCARE DATE FILTRATE ========================
all_df = load_all_hourly(mtime)
all_daily = load_all_daily(mtime)

if all_df.empty:
    st.warning(
        "Baza de date nu conține încă înregistrări. Apasă **Actualizează datele live acum** sau **Backfill istoric** din meniul lateral.",
        title="Lipsesc date",
    )
    st.stop()

df = all_df[(all_df["date_local"] >= sel_start.isoformat()) & (all_df["date_local"] <= sel_end.isoformat())].copy()
daily_df = all_daily[(all_daily["date_local"] >= sel_start.isoformat()) & (all_daily["date_local"] <= sel_end.isoformat())].copy()

if df.empty:
    st.warning("Nu există înregistrări pentru intervalul selectat. Extinde perioada din meniul lateral.")
    st.stop()

with st.sidebar:
    st.divider()
    st.subheader("Export raport")
    st.download_button(
        label="Descarcă Excel multi-sheet (.xlsx)",
        icon=":material/table_view:",
        data=cached_excel_report(sel_start.isoformat(), sel_end.isoformat(), mtime),
        file_name=f"raport_sen_pzu_{sel_start}_{sel_end}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        width="stretch",
    )
    csv_data = df.drop(columns=["ts_utc_dt", "ts_local_dt"], errors="ignore").to_csv(index=False).encode("utf-8-sig")
    st.download_button(
        label="Descarcă CSV orar",
        icon=":material/csv:",
        data=csv_data,
        file_name=f"sen_pzu_orare_{sel_start}_{sel_end}.csv",
        mime="text/csv",
        width="stretch",
    )

# ======================== HEADER & TABS ========================
st.header(f"Piața de energie și impact CO₂e — România ({sel_start} → {sel_end})", anchor=False)

tab_live, tab_market, tab_regional, tab_env, tab_client, tab_db = st.tabs(
    [
        ":material/bolt: Live SEN & PZU",
        ":material/trending_up: Piață, Capture Price & BESS",
        ":material/public: Cuplare regională",
        ":material/eco: Emisii CO₂e, MEF & EU ETS",
        ":material/factory: Simulator client 24/7",
        ":material/database: Bază de date & SQL",
    ],
    on_change="rerun",
)

# ======================== TAB 1: LIVE SEN & PZU ========================
if tab_live.open:
    with tab_live:
        mix_valid = df.dropna(subset=["productie_mw"])
        latest = mix_valid.iloc[-1] if not mix_valid.empty else df.iloc[-1]
        latest_price_df = df.dropna(subset=[price_col])
        latest_p = latest_price_df.iloc[-1] if not latest_price_df.empty else latest

        st.caption(
            f"Ultima oră raportată SEN: **{str(latest['ts_local'])[:16]}** · "
            f"Sursă mix: `{latest.get('mix_source')}` · Sursă preț: `{latest_p.get('price_source')}`"
        )

        p_now = latest.get(price_col) if pd.notna(latest.get(price_col)) else latest_p.get(price_col)
        p_avg = df[price_col].mean()
        sold_val = latest["sold_mw"]
        sold_rate = latest["import_export_rate_pct"]
        sold_dir = "Import net" if (pd.notna(sold_val) and sold_val > 0) else "Export net"

        # Grid 3x2 responsiv (fara trunchiere pe niciun ecran)
        with st.grid(3, min_column_width=230, gap="small"):
            st.metric(
                f"Preț PZU ({currency})",
                f"{p_now:,.2f}" if pd.notna(p_now) else "N/A",
                delta=f"Medie perioadă: {p_avg:,.1f}" if pd.notna(p_avg) else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/payments:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Producție SEN",
                f"{latest['productie_mw']:,.0f} MW" if pd.notna(latest["productie_mw"]) else "N/A",
                delta=f"Consum național: {latest['consum_mw']:,.0f} MW" if pd.notna(latest["consum_mw"]) else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/bolt:",
                border=True,
                height="stretch",
            )
            st.metric(
                f"Sold SEN ({sold_dir})",
                f"{sold_val:+,.0f} MW" if pd.notna(sold_val) else "N/A",
                delta=f"{sold_rate:+.1f}% din consum" if pd.notna(sold_rate) else None,
                delta_color="inverse",
                icon=":material/swap_horiz:",
                border=True,
                height="stretch",
            )
            st.metric(
                "CO₂e direct — Scope 2 (consum)",
                f"{latest['co2_direct_cons_g_kwh']:.0f} g/kWh" if pd.notna(latest["co2_direct_cons_g_kwh"]) else "N/A",
                delta=f"Producție internă: {latest['co2_direct_prod_g_kwh']:.0f} g/kWh" if pd.notna(latest["co2_direct_prod_g_kwh"]) else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/co2:",
                border=True,
                height="stretch",
            )
            st.metric(
                "CO₂e lifecycle — IPCC LCA (consum)",
                f"{latest['co2_lca_cons_g_kwh']:.0f} g/kWh" if pd.notna(latest["co2_lca_cons_g_kwh"]) else "N/A",
                delta=f"Medie perioadă: {df['co2_lca_cons_g_kwh'].mean():.0f} g/kWh" if df["co2_lca_cons_g_kwh"].notna().any() else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/eco:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Regenerabile în producție",
                f"{latest['res_share_pct']:.1f}%" if pd.notna(latest["res_share_pct"]) else "N/A",
                delta=f"Low-CO₂ (RES + Nuclear): {latest['low_carbon_share_pct']:.1f}%" if pd.notna(latest["low_carbon_share_pct"]) else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/wind_power:",
                border=True,
                height="stretch",
            )

        st.space("small")

        fig_mix = make_subplots(specs=[[{"secondary_y": True}]])
        x_ts = df["ts_local_dt"]
        for col, label, color in SOURCE_STYLE:
            if col in df.columns and df[col].fillna(0).abs().sum() > 0:
                fig_mix.add_trace(
                    go.Scatter(
                        x=x_ts,
                        y=df[col].clip(lower=0),
                        name=label,
                        stackgroup="prod",
                        mode="lines",
                        line=dict(width=0.5, color=color),
                        fillcolor=color,
                        hovertemplate=f"{label}: %{{y:,.0f}} MW<extra></extra>",
                    ),
                    secondary_y=False,
                )

        fig_mix.add_trace(
            go.Scatter(
                x=x_ts,
                y=df["consum_mw"],
                name="Consum SEN (MW)",
                mode="lines",
                line=dict(color="#111827", width=2, dash="dot"),
                hovertemplate="Consum: %{y:,.0f} MW<extra></extra>",
            ),
            secondary_y=False,
        )
        fig_mix.add_trace(
            go.Scatter(
                x=x_ts,
                y=df[price_col],
                name=f"Preț PZU ({currency})",
                mode="lines",
                line=dict(color="#DC2626", width=2.2),
                hovertemplate=f"PZU: %{{y:,.2f}} {currency}<extra></extra>",
            ),
            secondary_y=True,
        )
        fig_mix.update_layout(hovermode="x unified")
        fig_mix.update_yaxes(title_text="Putere (MW)", secondary_y=False)
        fig_mix.update_yaxes(title_text=f"Preț PZU ({currency})", secondary_y=True)
        chart_card(
            "Structura producției SEN (MW), consum național și preț PZU",
            fig_mix,
            alt="Evoluția orară a mixului de producție SEN, a consumului național și a prețului PZU",
            subtitle="Click pe orice sursă din legendă pentru a o ascunde sau izola (dublu-click).",
            height=470,
            legend_y=-0.18,
            bottom_margin=96,
        )

        st.space("small")

        col_pie, col_sold = st.columns([1, 1.75], gap="medium")
        with col_pie:
            pie_vals, pie_names, pie_colors = [], [], []
            for col, label, color in SOURCE_STYLE:
                val = latest.get(col)
                if pd.notna(val) and float(val) > 0:
                    pie_names.append(label)
                    pie_vals.append(float(val))
                    pie_colors.append(color)
            fig_pie = go.Figure(
                data=[
                    go.Pie(
                        labels=pie_names,
                        values=pie_vals,
                        hole=0.52,
                        marker_colors=pie_colors,
                        textinfo="percent",
                        textposition="inside",
                        insidetextorientation="horizontal",
                        hovertemplate="%{label}: %{value:,.0f} MW (%{percent})<extra></extra>",
                    )
                ]
            )
            chart_card(
                "Mix instantaneu SEN (ultima oră)",
                fig_pie,
                alt="Ponderea fiecărei surse de energie în ultima oră raportată de SEN",
                subtitle=f"Total producție: {latest['productie_mw']:,.0f} MW" if pd.notna(latest["productie_mw"]) else None,
                height=390,
                show_legend=True,
                legend_y=-0.08,
                bottom_margin=86,
            )

        with col_sold:
            sold_df = df.dropna(subset=["sold_mw"]).copy()
            colors_sold = ["#DC2626" if v > 0 else "#16A34A" for v in sold_df["sold_mw"]]
            fig_sold = make_subplots(specs=[[{"secondary_y": True}]])
            fig_sold.add_trace(
                go.Bar(
                    x=sold_df["ts_local_dt"],
                    y=sold_df["sold_mw"],
                    name="Sold SEN (MW)",
                    marker_color=colors_sold,
                    hovertemplate="Sold: %{y:+,.0f} MW<extra></extra>",
                ),
                secondary_y=False,
            )
            fig_sold.add_trace(
                go.Scatter(
                    x=sold_df["ts_local_dt"],
                    y=sold_df["import_export_rate_pct"],
                    name="Rată import/export (%)",
                    mode="lines",
                    line=dict(color="#1E3A8A", width=1.8),
                    hovertemplate="Rată: %{y:+.1f}% din consum<extra></extra>",
                ),
                secondary_y=True,
            )
            fig_sold.add_hline(y=0, line_color="#6B7280", line_width=1)
            fig_sold.update_layout(hovermode="x unified")
            fig_sold.update_yaxes(title_text="MW (+ Import / - Export)", secondary_y=False)
            fig_sold.update_yaxes(title_text="% din consum", secondary_y=True)
            chart_card(
                "Sold SEN: import net (+ roșu) vs. export net (- verde)",
                fig_sold,
                alt="Soldul orar import/export SEN în MW și ca procent din consum",
                subtitle="Valorile pozitive indică import net în România; valorile negative indică export net.",
                height=390,
                legend_y=-0.22,
                bottom_margin=84,
            )

# ======================== TAB 2: PIATA, CAPTURE PRICE & BESS ========================
if tab_market.open:
    with tab_market:
        valid_p = df.dropna(subset=["pzu_price_eur_mwh"])
        neg_hours = int((valid_p["pzu_price_eur_mwh"] < 0).sum())
        near_zero = int((valid_p["pzu_price_eur_mwh"] <= 5.0).sum())
        peak_p = valid_p[valid_p["hour_local"].between(8, 19)]["pzu_price_eur_mwh"].mean()
        offpeak_p = valid_p[~valid_p["hour_local"].between(8, 19)]["pzu_price_eur_mwh"].mean()

        with st.grid(3, min_column_width=230, gap="small"):
            st.metric(
                "Baseload mediu PZU",
                f"{valid_p['pzu_price_eur_mwh'].mean():,.2f} €/MWh",
                delta=f"Mediană: {valid_p['pzu_price_eur_mwh'].median():,.1f} €/MWh",
                delta_color="off",
                delta_arrow="off",
                icon=":material/analytics:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Medie Peak (08:00–20:00)",
                f"{peak_p:,.2f} €/MWh",
                delta=f"Off-peak: {offpeak_p:,.2f} €/MWh",
                delta_color="off",
                delta_arrow="off",
                icon=":material/wb_sunny:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Minim / Maxim PZU",
                f"{valid_p['pzu_price_eur_mwh'].min():,.1f} / {valid_p['pzu_price_eur_mwh'].max():,.1f} €",
                delta=f"Ecart absolut: {valid_p['pzu_price_eur_mwh'].max() - valid_p['pzu_price_eur_mwh'].min():,.1f} €/MWh",
                delta_color="off",
                delta_arrow="off",
                icon=":material/unfold_more:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Ore cu preț negativ (< 0 €)",
                f"{neg_hours} ore",
                delta=f"Ore ≤ 5 €/MWh: {near_zero} ore",
                delta_color="off",
                delta_arrow="off",
                icon=":material/trending_down:",
                border=True,
                height="stretch",
            )
            st.metric(
                "Volatilitate orară (Std dev)",
                f"{valid_p['pzu_price_eur_mwh'].std():,.1f} €/MWh",
                delta=f"Total ore analizate: {len(valid_p)}",
                delta_color="off",
                delta_arrow="off",
                icon=":material/show_chart:",
                border=True,
                height="stretch",
            )
            cap_df = compute_capture_prices(df)
            pv_row = cap_df[cap_df["Tehnologie"] == "Fotovoltaic"]
            pv_ratio = float(pv_row["Rata de captare (%)"].iloc[0]) if not pv_row.empty else None
            pv_cp = float(pv_row["Capture Price (EUR/MWh)"].iloc[0]) if not pv_row.empty else None
            st.metric(
                "Capture price fotovoltaic",
                f"{pv_cp:,.1f} €/MWh" if pv_cp is not None else "N/A",
                delta=f"Rată de captare: {pv_ratio:.1f}%" if pv_ratio is not None else None,
                delta_color="off",
                delta_arrow="off",
                icon=":material/solar_power:",
                border=True,
                height="stretch",
            )

        st.space("small")
        st.subheader("Capture price și efectul de canibalizare a regenerabilelor")
        c_tbl, c_bar = st.columns([1.15, 1], gap="medium")
        with c_tbl:
            with st.container(border=True):
                st.markdown("**Comparație pe tehnologii**")
                st.caption("Prețul mediu ponderat cu producția efectivă a fiecărei surse vs. media simplă Baseload.")
                st.dataframe(
                    cap_df,
                    hide_index=True,
                    height=340,
                    alt="Tabel comparativ capture price și rată de captare pe tehnologii de producție",
                )
        with c_bar:
            if not cap_df.empty:
                fig_cap = px.bar(
                    cap_df,
                    x="Tehnologie",
                    y="Capture Price (EUR/MWh)",
                    color="Rata de captare (%)",
                    color_continuous_scale="RdYlGn",
                    text_auto=".1f",
                )
                fig_cap.update_traces(textposition="outside", cliponaxis=False)
                fig_cap.update_xaxes(tickangle=-25, title="")
                fig_cap.update_coloraxes(colorbar=dict(title="%", thickness=14))
                chart_card(
                    "Capture price pe tehnologie (EUR/MWh)",
                    fig_cap,
                    alt="Comparație capture price în EUR/MWh pe tehnologii față de media baseload",
                    subtitle="Culoarea indică rata de captare față de Baseload (100%).",
                    height=340,
                    show_legend=False,
                )

        m_cap = compute_monthly_capture_prices(df)
        if len(m_cap) > 1:
            fig_mcap = go.Figure()
            fig_mcap.add_trace(go.Scatter(x=m_cap["Luna"], y=m_cap["Baseload (EUR/MWh)"], name="Baseload PZU", mode="lines+markers", line=dict(width=2.5, color="#111827")))
            fig_mcap.add_trace(go.Scatter(x=m_cap["Luna"], y=m_cap["Capture Solar (EUR/MWh)"], name="Capture fotovoltaic", mode="lines+markers", line=dict(width=2.5, color="#F59E0B")))
            fig_mcap.add_trace(go.Scatter(x=m_cap["Luna"], y=m_cap["Capture Eolian (EUR/MWh)"], name="Capture eolian", mode="lines+markers", line=dict(width=2.5, color="#06B6D4")))
            fig_mcap.update_yaxes(title_text="EUR/MWh")
            fig_mcap.update_layout(hovermode="x unified")
            chart_card(
                "Evoluție lunară: Baseload vs. Capture Price Solar & Eolian",
                fig_mcap,
                alt="Evoluția lunară a prețului baseload comparat cu capture price fotovoltaic și eolian",
                height=330,
                legend_y=-0.24,
                bottom_margin=76,
            )

        st.space("small")
        st.subheader("Profil orar PZU (heatmap oră × dată și curba medie zilnică)")
        ch1, ch2 = st.columns([1.45, 1], gap="medium")
        with ch1:
            piv = df.pivot_table(index="hour_local", columns="date_local", values=price_col, aggfunc="mean")
            fig_hm = px.imshow(
                piv,
                aspect="auto",
                color_continuous_scale="Turbo",
                labels=dict(x="Dată", y="Ora (EET/EEST)", color=currency),
            )
            fig_hm.update_coloraxes(colorbar=dict(thickness=14))
            chart_card(
                f"Heatmap preț PZU ({currency})",
                fig_hm,
                alt="Distribuția prețului PZU pe fiecare oră și zi a perioadei analizate",
                height=380,
                show_legend=False,
            )
        with ch2:
            h_prof = df.groupby("hour_local")[price_col].agg(
                ["mean", "median", lambda s: s.quantile(0.1), lambda s: s.quantile(0.9)]
            ).reset_index()
            h_prof.columns = ["Ora", "Medie", "Mediană", "P10", "P90"]
            fig_hp = go.Figure()
            fig_hp.add_trace(go.Scatter(x=h_prof["Ora"], y=h_prof["P90"], name="P90", line=dict(width=0), showlegend=False))
            fig_hp.add_trace(go.Scatter(x=h_prof["Ora"], y=h_prof["P10"], name="Bandă P10–P90", fill="tonexty", fillcolor="rgba(37,99,235,0.15)", line=dict(width=0)))
            fig_hp.add_trace(go.Scatter(x=h_prof["Ora"], y=h_prof["Medie"], name="Medie orară", line=dict(color="#1D4ED8", width=2.5)))
            fig_hp.add_trace(go.Scatter(x=h_prof["Ora"], y=h_prof["Mediană"], name="Mediană", line=dict(color="#DC2626", width=1.8, dash="dash")))
            fig_hp.update_xaxes(title_text="Ora zilei (0–23)")
            fig_hp.update_yaxes(title_text=currency)
            fig_hp.update_layout(hovermode="x unified")
            chart_card(
                f"Profil orar tipic ({currency})",
                fig_hp,
                alt="Curba medie orară a prețului PZU cu banda P10–P90",
                height=380,
                legend_y=-0.22,
                bottom_margin=78,
            )

        st.divider()
        st.subheader("Simulator arbitraj stocare în baterii (BESS — PZU day-ahead)")
        bess_def = factors.get("bess_defaults", {})
        with st.container(border=True):
            br1_a, br1_b, br1_c = st.columns(3, gap="medium")
            b_mw = br1_a.number_input("Putere BESS (MW)", min_value=0.5, max_value=500.0, value=10.0, step=1.0, key="bess_mw")
            b_dur = br1_b.selectbox("Durată stocare", [1, 2, 4], index=1, format_func=lambda x: f"{x}h ({b_mw * x:.0f} MWh)", key="bess_dur")
            b_cyc = br1_c.segmented_control("Cicluri / zi", [1, 2], default=1, key="bess_cyc") or 1

            br2_a, br2_b = st.columns(2, gap="medium")
            b_rte = br2_a.slider("Eficiență round-trip RTE (%)", 70, 95, int(bess_def.get("round_trip_efficiency", 0.86) * 100), key="bess_rte") / 100.0
            b_om = br2_b.number_input("Cost variabil degradare O&M (€/MWh)", 0.0, 30.0, float(bess_def.get("variable_om_eur_mwh", 4.0)), 0.5, key="bess_om")

        bess_df, bess_sum = simulate_bess_arbitrage(
            df,
            power_mw=b_mw,
            duration_h=b_dur,
            rte=b_rte,
            dod=float(bess_def.get("usable_dod", 0.90)),
            var_om_eur_mwh=b_om,
            cycles_per_day=b_cyc,
        )
        if bess_sum:
            st.space("small")
            with st.grid(4, min_column_width=210, gap="small"):
                st.metric("Spread zilnic mediu", f"{bess_sum['avg_daily_spread_eur_mwh']:,.1f} €/MWh", delta="Max − Min zilnic", delta_color="off", delta_arrow="off", border=True, height="stretch")
                st.metric("Profit net (perioadă)", f"{bess_sum['total_period_profit_eur']:,.0f} €", delta=f"{bess_sum['active_days']}/{bess_sum['days_analyzed']} zile active", delta_color="off", delta_arrow="off", border=True, height="stretch")
                st.metric("Venit anualizat / MW", f"{bess_sum['annualized_eur_per_mw']:,.0f} €", delta="EUR / MW / an", delta_color="off", delta_arrow="off", border=True, height="stretch")
                st.metric("Venit anualizat / MWh", f"{bess_sum['annualized_eur_per_mwh']:,.0f} €", delta="EUR / MWh / an", delta_color="off", delta_arrow="off", border=True, height="stretch")

            st.space("small")
            fig_bess = make_subplots(specs=[[{"secondary_y": True}]])
            fig_bess.add_trace(
                go.Bar(x=bess_df["date_local"], y=bess_df["net_profit_eur"], name="Profit net zilnic (€)", marker_color="#10B981"),
                secondary_y=False,
            )
            fig_bess.add_trace(
                go.Scatter(x=bess_df["date_local"], y=bess_df["capture_spread_eur_mwh"], name="Spread captat (€/MWh)", mode="lines", line=dict(color="#1E3A8A", width=2)),
                secondary_y=True,
            )
            fig_bess.update_layout(hovermode="x unified")
            fig_bess.update_yaxes(title_text="Profit net (EUR / zi)", secondary_y=False)
            fig_bess.update_yaxes(title_text="Spread (EUR / MWh)", secondary_y=True)
            chart_card(
                f"Venit zilnic arbitraj BESS ({b_mw:.0f} MW / {b_mw * b_dur:.0f} MWh, {b_cyc} ciclu/zi)",
                fig_bess,
                alt="Profitul zilnic net și spread-ul captat de sistemul BESS simulat",
                height=360,
                legend_y=-0.22,
                bottom_margin=78,
            )

# ======================== TAB 3: CUPLARE REGIONALA ========================
if tab_regional.open:
    with tab_regional:
        reg_df = df.dropna(subset=["pzu_price_eur_mwh"]).copy()
        reg_df["spread_ro_hu"] = reg_df["pzu_price_eur_mwh"] - reg_df["price_hu_eur_mwh"]
        reg_df["spread_ro_bg"] = reg_df["pzu_price_eur_mwh"] - reg_df["price_bg_eur_mwh"]
        reg_df["spread_ro_de"] = reg_df["pzu_price_eur_mwh"] - reg_df["price_de_eur_mwh"]

        with st.grid(4, min_column_width=210, gap="small"):
            st.metric(
                "Medie România (RO)",
                f"{reg_df['pzu_price_eur_mwh'].mean():,.2f} €/MWh",
                delta="Piață de referință",
                delta_color="off",
                delta_arrow="off",
                border=True,
                height="stretch",
            )
            st.metric(
                "Spread RO − HU",
                f"{reg_df['spread_ro_hu'].mean():+.2f} €/MWh" if reg_df["spread_ro_hu"].notna().any() else "N/A",
                delta=f"Medie HU: {reg_df['price_hu_eur_mwh'].mean():,.1f} €/MWh" if reg_df["price_hu_eur_mwh"].notna().any() else None,
                delta_color="off",
                delta_arrow="off",
                border=True,
                height="stretch",
            )
            st.metric(
                "Spread RO − BG",
                f"{reg_df['spread_ro_bg'].mean():+.2f} €/MWh" if reg_df["spread_ro_bg"].notna().any() else "N/A",
                delta=f"Medie BG: {reg_df['price_bg_eur_mwh'].mean():,.1f} €/MWh" if reg_df["price_bg_eur_mwh"].notna().any() else None,
                delta_color="off",
                delta_arrow="off",
                border=True,
                height="stretch",
            )
            st.metric(
                "Spread RO − DE",
                f"{reg_df['spread_ro_de'].mean():+.2f} €/MWh" if reg_df["spread_ro_de"].notna().any() else "N/A",
                delta=f"Medie DE: {reg_df['price_de_eur_mwh'].mean():,.1f} €/MWh" if reg_df["price_de_eur_mwh"].notna().any() else None,
                delta_color="off",
                delta_arrow="off",
                border=True,
                height="stretch",
            )

        st.space("small")

        fig_reg = go.Figure()
        for col, name, color, width in [
            ("pzu_price_eur_mwh", "România (RO)", "#DC2626", 2.4),
            ("price_hu_eur_mwh", "Ungaria (HU)", "#2563EB", 1.7),
            ("price_bg_eur_mwh", "Bulgaria (BG)", "#16A34A", 1.7),
            ("price_de_eur_mwh", "Germania (DE-LU)", "#6B7280", 1.5),
        ]:
            if col in reg_df.columns and reg_df[col].notna().any():
                fig_reg.add_trace(go.Scatter(x=reg_df["ts_local_dt"], y=reg_df[col], name=name, mode="lines", line=dict(color=color, width=width)))
        fig_reg.update_layout(hovermode="x unified")
        fig_reg.update_yaxes(title_text="EUR/MWh")
        chart_card(
            "Comparație prețuri spot day-ahead: România vs. piețele europene (EUR/MWh)",
            fig_reg,
            alt="Evoluția comparativă a prețurilor spot day-ahead în România, Ungaria, Bulgaria și Germania",
            height=410,
            legend_y=-0.18,
            bottom_margin=78,
        )

        st.space("small")

        cr1, cr2 = st.columns(2, gap="medium")
        with cr1:
            sc_df = reg_df.dropna(subset=["import_export_rate_pct", "pzu_price_eur_mwh"])
            if not sc_df.empty:
                corr_val = sc_df["import_export_rate_pct"].corr(sc_df["pzu_price_eur_mwh"])
                fig_sc = px.scatter(
                    sc_df,
                    x="import_export_rate_pct",
                    y="pzu_price_eur_mwh",
                    color="res_share_pct",
                    color_continuous_scale="Viridis",
                    labels={
                        "import_export_rate_pct": "Rată import (+)/export (-) [%]",
                        "pzu_price_eur_mwh": "Preț PZU (EUR/MWh)",
                        "res_share_pct": "% RES",
                    },
                    opacity=0.65,
                )
                fig_sc.add_vline(x=0, line_dash="dash", line_color="#6B7280")
                fig_sc.update_coloraxes(colorbar=dict(title="% RES", thickness=14))
                chart_card(
                    f"Corelație import/export vs. preț PZU (Pearson r = {corr_val:+.2f})",
                    fig_sc,
                    alt=f"Corelația dintre rata de import/export SEN și prețul PZU (r = {corr_val:+.2f})",
                    height=380,
                    show_legend=False,
                )
        with cr2:
            flow_cols = [
                ("flow_hu_mw", "Ungaria (HU)", "#2563EB"),
                ("flow_bg_mw", "Bulgaria (BG)", "#16A34A"),
                ("flow_rs_mw", "Serbia (RS)", "#F59E0B"),
                ("flow_ua_mw", "Ucraina (UA)", "#06B6D4"),
                ("flow_md_mw", "Moldova (MD)", "#9333EA"),
            ]
            avail_flows = [c for c in flow_cols if c[0] in df.columns and df[c[0]].notna().any()]
            if avail_flows:
                daily_f = df.groupby("date_local")[[c[0] for c in avail_flows]].mean().reset_index()
                fig_fl = go.Figure()
                for col, label, color in avail_flows:
                    fig_fl.add_trace(go.Bar(x=daily_f["date_local"], y=daily_f[col], name=label, marker_color=color))
                fig_fl.update_layout(barmode="relative", hovermode="x unified")
                fig_fl.update_yaxes(title_text="MW (+ Import / - Export)")
                chart_card(
                    "Fluxuri fizice medii zilnice pe granițe",
                    fig_fl,
                    alt="Fluxurile fizice medii zilnice pe granițele cu Ungaria, Bulgaria, Serbia, Ucraina și Moldova",
                    height=380,
                    legend_y=-0.24,
                    bottom_margin=84,
                )
            else:
                st.info("Nu există încă date de fluxuri fizice pe granițe pentru intervalul selectat.")

# ======================== TAB 4: EMISII CO2e, MEF & EU ETS ========================
if tab_env.open:
    with tab_env:
        env_df = df.dropna(subset=["co2_direct_prod_g_kwh"]).copy()
        if env_df.empty:
            st.info("Lipsesc date de mix energetic pentru calculul emisiilor în intervalul ales.")
        else:
            avg_ets_m = env_df["ets_cost_marginal_eur_mwh"].mean()
            avg_p_eur = env_df["pzu_price_eur_mwh"].mean()
            ets_share = (avg_ets_m / avg_p_eur * 100.0) if (pd.notna(avg_p_eur) and avg_p_eur > 0) else 0.0

            with st.grid(3, min_column_width=230, gap="small"):
                st.metric(
                    "CO₂e direct — consum (Scope 2)",
                    f"{env_df['co2_direct_cons_g_kwh'].mean():.1f} g/kWh",
                    delta=f"Producție internă: {env_df['co2_direct_prod_g_kwh'].mean():.1f} g/kWh",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/co2:",
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "CO₂e lifecycle — consum (LCA)",
                    f"{env_df['co2_lca_cons_g_kwh'].mean():.1f} g/kWh",
                    delta=f"Producție LCA: {env_df['co2_lca_prod_g_kwh'].mean():.1f} g/kWh",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/eco:",
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "Factor de emisie marginal (MEF)",
                    f"{env_df['mef_direct_g_kwh'].mean():.0f} g/kWh",
                    delta=f"MEF LCA: {env_df['mef_lca_g_kwh'].mean():.0f} g/kWh",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/trending_up:",
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "Emisii totale SEN (perioadă)",
                    f"{env_df['co2_direct_total_t_h'].sum() / 1000.0:,.1f} kt CO₂",
                    delta=f"Medie orară: {env_df['co2_direct_total_t_h'].mean():,.0f} t/h",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/factory:",
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "Cost EU ETS marginal estimat",
                    f"{avg_ets_m:,.1f} €/MWh",
                    delta=f"~{ets_share:.1f}% din PZU (EUA {cur_eua:.0f} €/t)",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/euro:",
                    border=True,
                    height="stretch",
                )
                st.metric(
                    "Pondere medie Low-CO₂",
                    f"{env_df['low_carbon_share_pct'].mean():.1f}%",
                    delta=f"RES: {env_df['res_share_pct'].mean():.1f}% · Fosile: {env_df['fossil_share_pct'].mean():.1f}%",
                    delta_color="off",
                    delta_arrow="off",
                    icon=":material/bolt:",
                    border=True,
                    height="stretch",
                )

            st.space("small")

            fig_co2 = go.Figure()
            fig_co2.add_trace(go.Scatter(x=env_df["ts_local_dt"], y=env_df["co2_direct_prod_g_kwh"], name="Direct producție (ANRE/Scope 2)", line=dict(color="#16A34A", width=2)))
            fig_co2.add_trace(go.Scatter(x=env_df["ts_local_dt"], y=env_df["co2_direct_cons_g_kwh"], name="Direct consum (ajustat import)", line=dict(color="#15803D", width=2, dash="dot")))
            fig_co2.add_trace(go.Scatter(x=env_df["ts_local_dt"], y=env_df["co2_lca_cons_g_kwh"], name="Lifecycle IPCC LCA (consum)", line=dict(color="#2563EB", width=2.2)))
            fig_co2.add_trace(go.Scatter(x=env_df["ts_local_dt"], y=env_df["mef_direct_g_kwh"], name="Factor marginal (MEF direct)", line=dict(color="#DC2626", width=1.4), opacity=0.65))
            fig_co2.update_layout(hovermode="x unified")
            fig_co2.update_yaxes(title_text="g CO₂e / kWh (= kg / MWh)")
            chart_card(
                "Intensitatea specifică a emisiilor CO₂e: direct vs. LCA vs. marginal (MEF)",
                fig_co2,
                alt="Evoluția orară a intensității CO₂e în g/kWh pe metodologiile direct, LCA și marginal",
                height=420,
                legend_y=-0.18,
                bottom_margin=84,
            )

            st.space("small")

            ce1, ce2 = st.columns([1.25, 1], gap="medium")
            with ce1:
                piv_co2 = env_df.pivot_table(index="hour_local", columns="date_local", values=co2_col, aggfunc="mean")
                fig_hm_c = px.imshow(
                    piv_co2,
                    aspect="auto",
                    color_continuous_scale="RdYlGn_r",
                    labels=dict(x="Dată", y="Ora", color="g/kWh"),
                )
                fig_hm_c.update_coloraxes(colorbar=dict(thickness=14))
                chart_card(
                    f"Heatmap intensitate CO₂e — {co2_label}",
                    fig_hm_c,
                    alt="Intensitatea CO₂e pe ore și zile pentru identificarea ferestrelor cu emisii reduse",
                    height=370,
                    show_legend=False,
                )
            with ce2:
                mtech = env_df["marginal_tech"].value_counts().reset_index()
                mtech.columns = ["Tehnologie marginală", "Ore"]
                fig_mt = px.bar(
                    mtech,
                    x="Ore",
                    y="Tehnologie marginală",
                    orientation="h",
                    color="Ore",
                    color_continuous_scale="OrRd",
                    text_auto=True,
                )
                fig_mt.update_traces(textposition="outside", cliponaxis=False)
                fig_mt.update_coloraxes(showscale=False)
                fig_mt.update_yaxes(title="", categoryorder="total ascending")
                chart_card(
                    "Frecvența tehnologiei marginale (merit-order)",
                    fig_mt,
                    alt="Numărul de ore în care fiecare tehnologie a fost generator marginal în SEN",
                    height=370,
                    show_legend=False,
                )

            st.space("small")

            ce3, ce4 = st.columns(2, gap="medium")
            with ce3:
                sc_e = env_df.dropna(subset=["pzu_price_eur_mwh", co2_col])
                if not sc_e.empty:
                    r_co2_p = sc_e[co2_col].corr(sc_e["pzu_price_eur_mwh"])
                    fig_cp = px.scatter(
                        sc_e,
                        x=co2_col,
                        y="pzu_price_eur_mwh",
                        color="marginal_tech",
                        labels={
                            co2_col: f"{co2_label} (g/kWh)",
                            "pzu_price_eur_mwh": "Preț PZU (EUR/MWh)",
                            "marginal_tech": "Tehnologie",
                        },
                        opacity=0.65,
                    )
                    chart_card(
                        f"Corelație intensitate CO₂e vs. preț PZU (r = {r_co2_p:+.2f})",
                        fig_cp,
                        alt=f"Relația dintre intensitatea CO₂e și prețul PZU pe tehnologii marginale (r = {r_co2_p:+.2f})",
                        height=390,
                        legend_y=-0.24,
                        bottom_margin=96,
                    )
            with ce4:
                ets_daily = env_df.groupby("date_local")[["pzu_price_eur_mwh", "ets_cost_marginal_eur_mwh", "ets_cost_avg_eur_mwh"]].mean().reset_index()
                fig_ets = go.Figure()
                fig_ets.add_trace(go.Scatter(x=ets_daily["date_local"], y=ets_daily["pzu_price_eur_mwh"], name="Preț mediu PZU", line=dict(color="#111827", width=2.2)))
                fig_ets.add_trace(go.Scatter(x=ets_daily["date_local"], y=ets_daily["ets_cost_marginal_eur_mwh"], name="Cost EU ETS marginal", fill="tozeroy", line=dict(color="#DC2626", width=1.8)))
                fig_ets.add_trace(go.Scatter(x=ets_daily["date_local"], y=ets_daily["ets_cost_avg_eur_mwh"], name="Cost EU ETS mediu mix", line=dict(color="#2563EB", width=1.6, dash="dash")))
                fig_ets.update_layout(hovermode="x unified")
                fig_ets.update_yaxes(title_text="EUR/MWh")
                chart_card(
                    f"Componentă estimată EU ETS în prețul PZU (EUA = {cur_eua:.0f} €/t)",
                    fig_ets,
                    alt="Ponderea estimată a costului EU ETS în prețul zilnic mediu PZU",
                    height=390,
                    legend_y=-0.24,
                    bottom_margin=96,
                )

            st.space("small")

            ef_exp = st.expander("Configurare factori de emisie CO₂e (g CO₂e / kWh)", icon=":material/tune:", on_change="rerun")
            if ef_exp.open:
                with ef_exp:
                    st.caption("Modifică factorii după ultimele rapoarte ANRE / IPCC și apasă Salvează și recalculează.")
                    direct_d = factors["direct_scope2_g_per_kwh"]
                    lca_d = factors["lifecycle_lca_g_per_kwh"]
                    ef_df = pd.DataFrame(
                        [
                            {"Sursa": k, "Direct_Scope2_g_kWh": float(direct_d[k]), "Lifecycle_LCA_g_kWh": float(lca_d.get(k, 0.0))}
                            for k in direct_d
                        ]
                    )
                    edited_ef = st.data_editor(
                        ef_df,
                        hide_index=True,
                        key="ef_editor",
                        alt="Tabel editabil cu factorii de emisie CO₂e direcți și pe ciclu de viață pe surse de energie",
                    )
                    if st.button("Salvează factorii și recalculează", icon=":material/save:", key="btn_save_ef"):
                        for _, er in edited_ef.iterrows():
                            s = er["Sursa"]
                            factors["direct_scope2_g_per_kwh"][s] = float(er["Direct_Scope2_g_kWh"])
                            factors["lifecycle_lca_g_per_kwh"][s] = float(er["Lifecycle_LCA_g_kWh"])
                        save_emission_factors(factors)
                        n = recalculate_all_emissions(db=db, eua_price_eur_t=cur_eua)
                        _clear_data_caches()
                        st.success(f"Factorii au fost salvați și {n} înregistrări orare au fost recalculate.")
                        st.rerun()

# ======================== TAB 5: SIMULATOR CLIENT 24/7 ========================
if tab_client.open:
    with tab_client:
        st.subheader("Simulator amprentă CO₂e 24/7 (Scope 2 hourly matching) și cost PZU")
        st.caption(
            "Încarcă curba de sarcină orară a unui consumator (CSV/Excel cu coloanele `date_local`, `hour_local`, `consum_client_mwh`) "
            "sau testează instant cu un profil predefinit."
        )

        client_df = pd.DataFrame()
        with st.container(border=True):
            sr1_a, sr1_b = st.columns(2, gap="medium", vertical_alignment="bottom")
            mode_src = sr1_a.segmented_control(
                "Sursă profil consum",
                ["Profil predefinit", "Upload CSV / Excel"],
                default="Profil predefinit",
                key="client_src",
            ) or "Profil predefinit"

            co2_sim_map = {
                "direct_cons": "Direct Scope 2 (consum)",
                "direct_prod": "Direct (producție)",
                "lca_cons": "LCA (consum)",
                "lca_prod": "LCA (producție)",
            }
            co2_sim_mode = sr1_b.selectbox(
                "Bază CO₂e",
                list(co2_sim_map.keys()),
                format_func=lambda k: co2_sim_map[k],
                key="client_co2_mode",
            )

            if mode_src == "Profil predefinit":
                sr2_a, sr2_b, sr2_c = st.columns(3, gap="medium")
                p_types = {
                    "industrial_24_7": "Fabrică / Industrial 24/7",
                    "commercial_day": "Clădire birouri / Retail (zi)",
                    "evening_peak": "Consum cu vârf de seară",
                }
                p_type = sr2_a.selectbox("Tip consumator", list(p_types.keys()), format_func=lambda k: p_types[k], key="client_preset")
                annual_mwh = sr2_b.number_input("Consum anual estimat (MWh/an)", min_value=50.0, max_value=500000.0, value=5000.0, step=250.0, key="client_annual")
                dr_shift = sr2_c.slider(
                    "Shift demand response (%)",
                    0,
                    40,
                    15,
                    help="% din consumul celor mai scumpe 4 ore/zi mutat în cele mai ieftine 4 ore/zi",
                    key="client_dr",
                )
                client_df = build_sample_client_profile(df, profile_type=p_type, annual_mwh=annual_mwh)
            else:
                sr2_a, sr2_b = st.columns(2, gap="medium", vertical_alignment="bottom")
                template_df = build_sample_client_profile(df.tail(168), "industrial_24_7", 5000.0)
                sr2_a.download_button(
                    "Descarcă template CSV",
                    icon=":material/download:",
                    data=template_df.to_csv(index=False).encode("utf-8"),
                    file_name="template_profil_client.csv",
                    mime="text/csv",
                    width="stretch",
                )
                dr_shift = sr2_b.slider(
                    "Shift demand response (%)",
                    0,
                    40,
                    15,
                    help="% din consumul celor mai scumpe 4 ore/zi mutat în cele mai ieftine 4 ore/zi",
                    key="client_dr",
                )
                uploaded = st.file_uploader("Încarcă profil orar client (CSV sau XLSX)", type=["csv", "xlsx"], key="client_upload")
                if uploaded is not None:
                    client_df = pd.read_csv(uploaded) if uploaded.name.endswith(".csv") else pd.read_excel(uploaded)

        if not client_df.empty:
            try:
                sim_df, sim_sum = simulate_client_24_7(df, client_df, co2_mode=co2_sim_mode, dr_shift_pct=float(dr_shift))
            except Exception as exc:
                st.error(f"Eroare la procesarea profilului: {exc}", title="Fișier invalid")
                sim_df, sim_sum = pd.DataFrame(), {}

            if sim_sum:
                st.space("small")
                with st.grid(3, min_column_width=230, gap="small"):
                    st.metric(
                        "Consum analizat",
                        f"{sim_sum['total_mwh']:,.1f} MWh",
                        delta=f"{sim_sum['hours_matched']} ore potrivite",
                        delta_color="off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Cost total PZU (perioadă)",
                        f"{sim_sum['total_cost_eur']:,.0f} €",
                        delta=f"{sim_sum['total_cost_ron']:,.0f} RON",
                        delta_color="off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Preț ponderat profil",
                        f"{sim_sum['weighted_price_eur_mwh']:,.2f} €/MWh",
                        delta=f"{sim_sum['profile_premium_pct']:+.1f}% vs. Baseload ({sim_sum['baseload_price_eur_mwh']:,.1f} €)",
                        delta_color="inverse",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Amprentă CO₂e 24/7",
                        f"{sim_sum['total_co2_t']:,.1f} t CO₂e",
                        delta=f"{sim_sum['weighted_co2_g_kwh']:.0f} g/kWh ({sim_sum['hourly_vs_flat_co2_diff_pct']:+.1f}% vs. medie)",
                        delta_color="inverse",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        "Scor 24/7 CFE (low-CO₂)",
                        f"{sim_sum['cfe_24_7_score_pct']:.1f}%",
                        delta="Acoperire orară RES + Nuclear",
                        delta_color="off",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )
                    st.metric(
                        f"Economie demand response ({dr_shift}%)",
                        f"{sim_sum['dr_savings_eur']:,.0f} €",
                        delta=f"-{sim_sum['dr_savings_pct']:.1f}% factură · {sim_sum['dr_co2_saved_t']:+,.1f} t CO₂",
                        delta_color="normal",
                        delta_arrow="off",
                        border=True,
                        height="stretch",
                    )

                st.space("small")

                sim_daily = sim_df.groupby("date_local").agg(
                    cost_eur=("cost_eur", "sum"),
                    co2_t=("co2_t", "sum"),
                    mwh=("consum_client_mwh", "sum"),
                ).reset_index()

                fig_sim = make_subplots(specs=[[{"secondary_y": True}]])
                fig_sim.add_trace(go.Bar(x=sim_daily["date_local"], y=sim_daily["cost_eur"], name="Cost zilnic PZU (€)", marker_color="#2563EB"), secondary_y=False)
                fig_sim.add_trace(go.Scatter(x=sim_daily["date_local"], y=sim_daily["co2_t"], name="Emisii zilnice (t CO₂e)", mode="lines+markers", line=dict(color="#16A34A", width=2.2)), secondary_y=True)
                fig_sim.update_layout(hovermode="x unified")
                fig_sim.update_yaxes(title_text="Cost energie (EUR / zi)", secondary_y=False)
                fig_sim.update_yaxes(title_text="Emisii (t CO₂e / zi)", secondary_y=True)
                chart_card(
                    "Cost zilnic energie PZU vs. emisii reale Scope 2 (24/7 hourly matching)",
                    fig_sim,
                    alt="Costul zilnic PZU și emisiile Scope 2 orare pentru profilul de consum simulat",
                    height=390,
                    legend_y=-0.22,
                    bottom_margin=78,
                )

                st.download_button(
                    "Descarcă rezultatele orare ale simulării (CSV)",
                    icon=":material/download:",
                    data=sim_df[["ts_local", "date_local", "hour_local", "consum_client_mwh", "pzu_price_eur_mwh", "cost_eur", "co2_t", "low_carbon_share_pct"]].to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"simulare_client_24_7_{sel_start}_{sel_end}.csv",
                    mime="text/csv",
                )

# ======================== TAB 6: BAZA DE DATE & AUTOMATIZARE ========================
if tab_db.open:
    with tab_db:
        st.subheader("Explorator bază de date SQLite și jurnal colector")
        st.caption(f"Fișier SQLite: `{db.db_path}`")

        with st.container(border=True):
            st.markdown("**Ultimele 120 de înregistrări orare**")
            disp_cols = [
                "ts_local", "pzu_price_eur_mwh", "pzu_price_ron_mwh", "consum_mw", "productie_mw",
                "sold_mw", "import_export_rate_pct", "nuclear_mw", "hidro_mw", "eolian_mw",
                "fotovoltaic_mw", "hidrocarburi_mw", "carbune_mw", "stocare_mw",
                "co2_direct_prod_g_kwh", "co2_direct_cons_g_kwh", "co2_lca_cons_g_kwh", "marginal_tech",
            ]
            existing_disp = [c for c in disp_cols if c in df.columns]
            st.dataframe(
                df[existing_disp].sort_values("ts_local", ascending=False).head(120),
                hide_index=True,
                alt="Ultimele 120 de înregistrări orare din baza de date SEN și PZU",
            )

        st.space("small")

        with st.container(border=True):
            st.markdown("**Interogare SQL rapidă (read-only)**")
            default_sql = (
                "SELECT date_local, ore_disponibile, pzu_avg_eur_mwh, pzu_spread_eur_mwh, "
                "import_rate_avg_pct, co2_direct_cons_avg, co2_lca_prod_avg, res_share_avg_pct\n"
                "FROM v_daily_summary\n"
                "LIMIT 30;"
            )
            with st.form("sql_query_form", border=False):
                sql_query = st.text_area("Interogare SQL (SELECT / WITH / PRAGMA)", value=default_sql, height=100, key="sql_input")
                run_sql = st.form_submit_button("Execută SQL", icon=":material/play_arrow:")

            if run_sql:
                cleaned = sql_query.strip().lower()
                if not (cleaned.startswith("select") or cleaned.startswith("with") or cleaned.startswith("pragma")):
                    st.error("Pentru siguranță, consola permite doar interogări SELECT, WITH sau PRAGMA.", title="Interogare blocată")
                else:
                    try:
                        with sqlite3.connect(f"file:{db.db_path}?mode=ro", uri=True) as ro_conn:
                            qdf = pd.read_sql_query(sql_query, ro_conn)
                        st.dataframe(qdf, hide_index=True, alt="Rezultatul interogării SQL read-only pe baza de date SEN")
                    except Exception as exc:
                        st.error(f"Eroare SQL: {exc}", title="Eroare interogare")

        st.space("small")

        c_runs, c_log = st.columns([1.4, 1], gap="medium")
        with c_runs:
            with st.container(border=True):
                st.markdown("**Jurnal rulări colector (`collector_runs`)**")
                st.dataframe(db.load_recent_runs(25), hide_index=True, alt="Istoricul ultimelor 25 de rulări ale colectorului de date")
        with c_log:
            with st.container(border=True):
                st.markdown("**Jurnal automatizare**")
                log_path = LOGS_DIR / "scheduler.log"
                if IS_CLOUD:
                    st.info("În modul Cloud, jurnalul rulărilor orare automate este disponibil în tab-ul **Actions** al repository-ului tău GitHub.")
                elif log_path.exists():
                    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
                    st.code("\n".join(lines), language="text")
                else:
                    st.info("Log-ul scheduler-ului local va apărea după pornirea automatizării orare.")
