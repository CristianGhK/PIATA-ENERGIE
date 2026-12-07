"""Motor de analize avansate de piata energetica si impact de mediu:
- Capture Price & efectul de canibalizare (Fotovoltaic, Eolian, Hidro, Nuclear)
- Analiza preturilor negative / zero
- Simulator arbitraj BESS (Stocare in baterii 1h / 2h / 4h)
- Analiza spread-uri regionale (RO vs HU, BG, DE) & corelatii import/export
- Simulator amprenta CO2e & cost PZU 24/7 pe profil orar de consum client (+ Demand Response)
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def compute_capture_prices(df: pd.DataFrame) -> pd.DataFrame:
    """Calculeaza Pretul Captat (Capture Price) si Rata de Captare (%) pe fiecare tehnologie."""
    valid = df.dropna(subset=["pzu_price_eur_mwh"]).copy()
    if valid.empty:
        return pd.DataFrame()

    baseload_eur = float(valid["pzu_price_eur_mwh"].mean())
    baseload_ron = float(valid["pzu_price_ron_mwh"].mean()) if valid["pzu_price_ron_mwh"].notna().any() else np.nan

    tech_cols = [
        ("Fotovoltaic", "fotovoltaic_mw"),
        ("Eolian", "eolian_mw"),
        ("Hidro", "hidro_mw"),
        ("Nuclear", "nuclear_mw"),
        ("Hidrocarburi (Gaz)", "hidrocarburi_mw"),
        ("Carbune", "carbune_mw"),
        ("Biomasa", "biomasa_mw"),
    ]

    rows: list[dict[str, Any]] = [
        {
            "Tehnologie": "Baseload PZU (Medie simpla)",
            "Productie totala (GWh)": round(valid["productie_mw"].clip(lower=0).sum() / 1000.0, 2)
            if valid["productie_mw"].notna().any()
            else np.nan,
            "Capture Price (EUR/MWh)": round(baseload_eur, 2),
            "Capture Price (RON/MWh)": round(baseload_ron, 2) if not np.isnan(baseload_ron) else np.nan,
            "Rata de captare (%)": 100.0,
            "Canibalizare (EUR/MWh)": 0.0,
        }
    ]

    for label, col in tech_cols:
        if col not in valid.columns:
            continue
        sub = valid.dropna(subset=[col])
        weights = sub[col].clip(lower=0.0)
        w_sum = float(weights.sum())
        if w_sum <= 0:
            continue
        cp_eur = float((sub["pzu_price_eur_mwh"] * weights).sum() / w_sum)
        cp_ron = (
            float((sub["pzu_price_ron_mwh"] * weights).sum() / w_sum)
            if sub["pzu_price_ron_mwh"].notna().all()
            else np.nan
        )
        ratio = (cp_eur / baseload_eur * 100.0) if baseload_eur != 0 else np.nan
        rows.append(
            {
                "Tehnologie": label,
                "Productie totala (GWh)": round(w_sum / 1000.0, 2),
                "Capture Price (EUR/MWh)": round(cp_eur, 2),
                "Capture Price (RON/MWh)": round(cp_ron, 2) if not np.isnan(cp_ron) else np.nan,
                "Rata de captare (%)": round(ratio, 1) if not np.isnan(ratio) else np.nan,
                "Canibalizare (EUR/MWh)": round(cp_eur - baseload_eur, 2),
            }
        )

    return pd.DataFrame(rows)


def compute_monthly_capture_prices(df: pd.DataFrame) -> pd.DataFrame:
    """Evolutie lunara Baseload vs Capture Price Solar & Eolian."""
    valid = df.dropna(subset=["pzu_price_eur_mwh"]).copy()
    if valid.empty:
        return pd.DataFrame()
    valid["month"] = valid["date_local"].str.slice(0, 7)

    out_rows = []
    for month, grp in valid.groupby("month"):
        base = float(grp["pzu_price_eur_mwh"].mean())
        pv_w = grp["fotovoltaic_mw"].fillna(0).clip(lower=0)
        wind_w = grp["eolian_mw"].fillna(0).clip(lower=0)
        cp_pv = float((grp["pzu_price_eur_mwh"] * pv_w).sum() / pv_w.sum()) if pv_w.sum() > 0 else np.nan
        cp_wind = float((grp["pzu_price_eur_mwh"] * wind_w).sum() / wind_w.sum()) if wind_w.sum() > 0 else np.nan
        out_rows.append(
            {
                "Luna": month,
                "Baseload (EUR/MWh)": round(base, 2),
                "Capture Solar (EUR/MWh)": round(cp_pv, 2) if not np.isnan(cp_pv) else np.nan,
                "Capture Eolian (EUR/MWh)": round(cp_wind, 2) if not np.isnan(cp_wind) else np.nan,
                "Solar Capture Ratio (%)": round(cp_pv / base * 100, 1) if (base and not np.isnan(cp_pv)) else np.nan,
                "Eolian Capture Ratio (%)": round(cp_wind / base * 100, 1) if (base and not np.isnan(cp_wind)) else np.nan,
            }
        )
    return pd.DataFrame(out_rows)


def simulate_bess_arbitrage(
    df: pd.DataFrame,
    power_mw: float = 1.0,
    duration_h: int = 2,
    rte: float = 0.86,
    dod: float = 0.90,
    var_om_eur_mwh: float = 4.0,
    cycles_per_day: int = 1,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Simuleaza arbitrajul zilnic pe PZU al unei baterii (BESS) cu previziune perfecta Day-Ahead.

    Model:
      - Capacitate utila = power_mw * duration_h * dod (MWh livrati)
      - Pentru 1 ciclu/zi: incarca in cele mai ieftine `duration_h` ore si descarca in cele mai scumpe `duration_h` ore
        (respectand ordinea cronologica sau ciclu standard: minim diurn/nocturn -> varf de seara).
      - Pentru 2 cicluri/zi: 2 ferestre ne-suprapuse (noapte->dimineata + pranz->seara).
      - Venit net zilnic = (Venit descarcare - Cost incarcare / RTE - Cost O&M degradare), doar cand profit > 0.
    """
    valid = df.dropna(subset=["pzu_price_eur_mwh"]).copy()
    if valid.empty:
        return pd.DataFrame(), {}

    usable_mwh = power_mw * duration_h * dod
    # Energie livrata per ora de descarcare
    mwh_per_slot = usable_mwh / duration_h

    daily_records: list[dict[str, Any]] = []

    for d_str, grp in valid.groupby("date_local"):
        grp = grp.sort_values("hour_local")
        prices = grp["pzu_price_eur_mwh"].to_numpy(dtype=float)
        hours = grp["hour_local"].to_numpy(dtype=int)
        if len(prices) < max(duration_h * 2, 18):
            continue

        if cycles_per_day == 1:
            # Cel mai bun ciclu cronologic: cautam split t astfel incat incarcam inainte de t si descarcam dupa t
            best_profit = 0.0
            best_buy = np.nan
            best_sell = np.nan
            for split in range(duration_h, len(prices) - duration_h + 1):
                buy_prices = np.sort(prices[:split])[:duration_h]
                sell_prices = np.sort(prices[split:])[-duration_h:]
                avg_buy = float(buy_prices.mean())
                avg_sell = float(sell_prices.mean())
                # Venit pe MWh descarcat = avg_sell - avg_buy / rte - var_om
                margin_per_mwh = avg_sell - (avg_buy / rte) - var_om_eur_mwh
                profit = margin_per_mwh * usable_mwh
                if profit > best_profit:
                    best_profit = profit
                    best_buy = avg_buy
                    best_sell = avg_sell

            daily_records.append(
                {
                    "date_local": d_str,
                    "avg_buy_eur_mwh": round(best_buy, 2) if not np.isnan(best_buy) else None,
                    "avg_sell_eur_mwh": round(best_sell, 2) if not np.isnan(best_sell) else None,
                    "raw_spread_eur_mwh": round(float(prices.max() - prices.min()), 2),
                    "capture_spread_eur_mwh": round(best_sell - best_buy, 2) if not np.isnan(best_buy) else 0.0,
                    "net_profit_eur": round(best_profit, 2),
                    "net_profit_per_mw_eur": round(best_profit / power_mw, 2),
                    "cycled": best_profit > 0,
                }
            )
        else:
            # 2 cicluri/zi: fereastra 1 (00..11) si fereastra 2 (11..23)
            windows = [
                prices[(hours >= 0) & (hours <= 11)],
                prices[(hours >= 11) & (hours <= 23)],
            ]
            total_profit = 0.0
            buys: list[float] = []
            sells: list[float] = []
            for w in windows:
                if len(w) < duration_h * 2:
                    continue
                w_best = 0.0
                w_buy = np.nan
                w_sell = np.nan
                for split in range(duration_h, len(w) - duration_h + 1):
                    bp = np.sort(w[:split])[:duration_h].mean()
                    sp = np.sort(w[split:])[-duration_h:].mean()
                    prof = (float(sp) - float(bp) / rte - var_om_eur_mwh) * usable_mwh
                    if prof > w_best:
                        w_best = prof
                        w_buy = float(bp)
                        w_sell = float(sp)
                if w_best > 0:
                    total_profit += w_best
                    buys.append(w_buy)
                    sells.append(w_sell)

            daily_records.append(
                {
                    "date_local": d_str,
                    "avg_buy_eur_mwh": round(float(np.mean(buys)), 2) if buys else None,
                    "avg_sell_eur_mwh": round(float(np.mean(sells)), 2) if sells else None,
                    "raw_spread_eur_mwh": round(float(prices.max() - prices.min()), 2),
                    "capture_spread_eur_mwh": round(float(np.mean(sells) - np.mean(buys)), 2) if buys else 0.0,
                    "net_profit_eur": round(total_profit, 2),
                    "net_profit_per_mw_eur": round(total_profit / power_mw, 2),
                    "cycled": total_profit > 0,
                }
            )

    res_df = pd.DataFrame(daily_records)
    if res_df.empty:
        return res_df, {}

    n_days = len(res_df)
    total_net = float(res_df["net_profit_eur"].sum())
    annualized_eur = (total_net / n_days) * 365.0
    annualized_per_mw = annualized_eur / power_mw
    annualized_per_mwh = annualized_eur / (power_mw * duration_h)

    summary = {
        "days_analyzed": n_days,
        "active_days": int(res_df["cycled"].sum()),
        "avg_daily_spread_eur_mwh": round(float(res_df["raw_spread_eur_mwh"].mean()), 2),
        "avg_daily_profit_eur": round(total_net / n_days, 2),
        "total_period_profit_eur": round(total_net, 2),
        "annualized_profit_eur": round(annualized_eur, 0),
        "annualized_eur_per_mw": round(annualized_per_mw, 0),
        "annualized_eur_per_mwh": round(annualized_per_mwh, 0),
        "mwh_per_slot": round(mwh_per_slot, 3),
    }
    return res_df, summary


def build_sample_client_profile(df: pd.DataFrame, profile_type: str = "industrial_24_7", annual_mwh: float = 5000.0) -> pd.DataFrame:
    """Genereaza un profil orar realist de consum (MWh) aliniat cu timestamp-urile din baza de date."""
    valid = df[["ts_local", "date_local", "hour_local"]].copy()
    if valid.empty:
        return pd.DataFrame()

    # Coeficienti orari (0..23)
    if profile_type == "industrial_24_7":
        hourly_shape = np.array([
            0.88, 0.86, 0.85, 0.85, 0.86, 0.90,
            0.96, 1.04, 1.10, 1.12, 1.12, 1.10,
            1.08, 1.08, 1.09, 1.08, 1.05, 1.02,
            0.98, 0.96, 0.94, 0.92, 0.90, 0.89,
        ])
    elif profile_type == "commercial_day":
        hourly_shape = np.array([
            0.35, 0.32, 0.30, 0.30, 0.32, 0.40,
            0.60, 0.95, 1.35, 1.55, 1.65, 1.70,
            1.65, 1.65, 1.60, 1.55, 1.45, 1.30,
            1.10, 0.85, 0.65, 0.50, 0.42, 0.38,
        ])
    else:  # evening_peak / rezidential agregat
        hourly_shape = np.array([
            0.65, 0.58, 0.54, 0.52, 0.55, 0.65,
            0.85, 1.05, 1.05, 0.95, 0.90, 0.88,
            0.90, 0.92, 0.95, 1.02, 1.18, 1.42,
            1.65, 1.72, 1.62, 1.40, 1.12, 0.84,
        ])

    weights = valid["hour_local"].map(lambda h: hourly_shape[int(h) % 24]).to_numpy(dtype=float)
    # Scalam astfel incat consumul pe perioada sa corespunda ratei anuale alese
    period_mwh = annual_mwh * (len(valid) / 8760.0)
    valid["consum_client_mwh"] = (weights / weights.sum()) * period_mwh
    return valid


def simulate_client_24_7(
    market_df: pd.DataFrame,
    client_df: pd.DataFrame,
    co2_mode: str = "direct_cons",
    dr_shift_pct: float = 15.0,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Simuleaza costul PZU si amprenta de carbon orara 24/7 (Scope 2 Hourly Matching) + Demand Response.

    `client_df` trebuie sa aiba coloana `consum_client_mwh` si fie `ts_local`, fie (`date_local`, `hour_local`).
    `co2_mode`: 'direct_cons', 'direct_prod', 'lca_cons', 'lca_prod'.
    """
    co2_col_map = {
        "direct_cons": "co2_direct_cons_g_kwh",
        "direct_prod": "co2_direct_prod_g_kwh",
        "lca_cons": "co2_lca_cons_g_kwh",
        "lca_prod": "co2_lca_prod_g_kwh",
    }
    co2_col = co2_col_map.get(co2_mode, "co2_direct_cons_g_kwh")

    if "date_local" in client_df.columns and "hour_local" in client_df.columns:
        merged = pd.merge(
            market_df,
            client_df[["date_local", "hour_local", "consum_client_mwh"]],
            on=["date_local", "hour_local"],
            how="inner",
        )
    elif "ts_local" in client_df.columns:
        merged = pd.merge(
            market_df,
            client_df[["ts_local", "consum_client_mwh"]],
            on="ts_local",
            how="inner",
        )
    else:
        raise ValueError("Fisierul client trebuie sa contina coloanele (date_local, hour_local) sau ts_local si consum_client_mwh.")

    merged = merged.dropna(subset=["pzu_price_eur_mwh", co2_col, "consum_client_mwh"]).copy()
    if merged.empty:
        return merged, {}

    merged["cost_eur"] = merged["consum_client_mwh"] * merged["pzu_price_eur_mwh"]
    merged["cost_ron"] = merged["consum_client_mwh"] * merged["pzu_price_ron_mwh"].fillna(
        merged["pzu_price_eur_mwh"] * merged["eur_ron_fx"].fillna(5.05)
    )
    # MWh * (g/kWh == kg/MWh) / 1000 = tone CO2e
    merged["co2_t"] = merged["consum_client_mwh"] * merged[co2_col] / 1000.0
    # 24/7 Carbon-Free Energy matched (MWh acoperiti de surse low-carbon in fiecare ora)
    merged["cfe_mwh"] = merged["consum_client_mwh"] * (merged["low_carbon_share_pct"].fillna(0) / 100.0)

    total_mwh = float(merged["consum_client_mwh"].sum())
    total_cost_eur = float(merged["cost_eur"].sum())
    total_cost_ron = float(merged["cost_ron"].sum())
    total_co2_t = float(merged["co2_t"].sum())

    weighted_price_eur = total_cost_eur / total_mwh if total_mwh > 0 else 0.0
    baseload_price_eur = float(merged["pzu_price_eur_mwh"].mean())
    weighted_co2_g = (total_co2_t * 1000.0) / total_mwh if total_mwh > 0 else 0.0
    flat_avg_co2_g = float(merged[co2_col].mean())
    cfe_score_pct = (float(merged["cfe_mwh"].sum()) / total_mwh * 100.0) if total_mwh > 0 else 0.0

    # Simulare Demand Response: mutam `dr_shift_pct`% din consumul celor mai scumpe 4 ore ale fiecarei zile
    # catre cele mai ieftine 4 ore ale aceleiasi zile (conservand energia totala zilnica)
    dr_cost_eur = 0.0
    dr_co2_t = 0.0
    shift_frac = max(0.0, min(50.0, dr_shift_pct)) / 100.0

    for _, dgrp in merged.groupby("date_local"):
        if len(dgrp) < 8:
            dr_cost_eur += float(dgrp["cost_eur"].sum())
            dr_co2_t += float(dgrp["co2_t"].sum())
            continue
        d = dgrp.sort_values("pzu_price_eur_mwh").copy()
        load = d["consum_client_mwh"].to_numpy(dtype=float).copy()
        top_idx = slice(-4, None)
        low_idx = slice(0, 4)
        shifted_energy = load[top_idx] * shift_frac
        load[top_idx] = load[top_idx] - shifted_energy
        load[low_idx] = load[low_idx] + (shifted_energy.sum() / 4.0)

        dr_cost_eur += float((load * d["pzu_price_eur_mwh"].to_numpy(dtype=float)).sum())
        dr_co2_t += float((load * d[co2_col].to_numpy(dtype=float) / 1000.0).sum())

    savings_eur = total_cost_eur - dr_cost_eur
    savings_pct = (savings_eur / total_cost_eur * 100.0) if total_cost_eur > 0 else 0.0
    co2_delta_t = total_co2_t - dr_co2_t

    summary = {
        "hours_matched": len(merged),
        "total_mwh": round(total_mwh, 2),
        "total_cost_eur": round(total_cost_eur, 2),
        "total_cost_ron": round(total_cost_ron, 2),
        "weighted_price_eur_mwh": round(weighted_price_eur, 2),
        "baseload_price_eur_mwh": round(baseload_price_eur, 2),
        "profile_premium_pct": round(((weighted_price_eur / baseload_price_eur) - 1.0) * 100.0, 2)
        if baseload_price_eur
        else 0.0,
        "total_co2_t": round(total_co2_t, 2),
        "weighted_co2_g_kwh": round(weighted_co2_g, 1),
        "flat_avg_co2_g_kwh": round(flat_avg_co2_g, 1),
        "hourly_vs_flat_co2_diff_pct": round(((weighted_co2_g / flat_avg_co2_g) - 1.0) * 100.0, 2)
        if flat_avg_co2_g
        else 0.0,
        "cfe_24_7_score_pct": round(cfe_score_pct, 1),
        "dr_shift_pct": dr_shift_pct,
        "dr_savings_eur": round(savings_eur, 2),
        "dr_savings_pct": round(savings_pct, 2),
        "dr_co2_saved_t": round(co2_delta_t, 2),
    }
    return merged, summary
