"""Orchestrator de colectare si consolidare date SEN + PZU + Emisii CO2e."""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from ..config import RO_TZ, UTC_TZ, load_emission_factors
from ..database import EnergyDatabase
from ..emissions import calculate_emissions
from .bnr import fetch_eur_ron_range, fetch_latest_eur_ron
from .opcom import fetch_energy_charts_prices, fetch_opcom_pzu_day
from .transelectrica import (
    fetch_cross_border_flows,
    fetch_energy_charts_power_mix,
    fetch_transelectrica_history,
    fetch_transelectrica_live,
)

logger = logging.getLogger("sen_monitor.orchestrator")


def _ts_metadata(ts_utc_str: str) -> tuple[str, str, int]:
    dt_utc = datetime.strptime(ts_utc_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC_TZ)
    dt_local = dt_utc.astimezone(RO_TZ)
    return dt_local.isoformat(), dt_local.strftime("%Y-%m-%d"), dt_local.hour


def _merge_and_compute_rows(
    all_ts: set[str],
    mix_live_map: dict[str, dict[str, Any]],
    mix_ec_map: dict[str, dict[str, Any]],
    flows_map: dict[str, dict[str, float]],
    opcom_map: dict[str, dict[str, Any]],
    price_ro_ec: dict[str, float],
    price_hu_ec: dict[str, float],
    price_bg_ec: dict[str, float],
    price_de_ec: dict[str, float],
    fx_by_date: dict[str, float],
    default_fx: float,
    eua_price: float,
    factors: dict[str, Any],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    for ts_utc in sorted(all_ts):
        ts_local, date_local, hour_local = _ts_metadata(ts_utc)
        fx = fx_by_date.get(date_local, default_fx)

        # Prioritate mix: Transelectrica live (sistemulenergetic.ro) > Energy-Charts (ENTSO-E)
        # Daca avem ambele, completam lignit/huila din ENTSO-E daca live are doar carbune agregat
        live = mix_live_map.get(ts_utc)
        ec_mix = mix_ec_map.get(ts_utc)
        mix_rec: dict[str, Any] = {}
        if ec_mix:
            mix_rec.update(ec_mix)
        if live:
            mix_rec.update(live)
            if ec_mix:
                if mix_rec.get("lignit_mw") is None and ec_mix.get("lignit_mw") is not None:
                    mix_rec["lignit_mw"] = ec_mix["lignit_mw"]
                if mix_rec.get("huila_mw") is None and ec_mix.get("huila_mw") is not None:
                    mix_rec["huila_mw"] = ec_mix["huila_mw"]

        # Preturi PZU RO: combinam OPCOM oficial (RON/MWh + Volum) cu Energy-Charts SDAC (EUR/MWh)
        opcom = opcom_map.get(ts_utc, {})
        eur_price = price_ro_ec.get(ts_utc)
        ron_price = opcom.get("pzu_price_ron_mwh")
        vol_mwh = opcom.get("pzu_volume_mwh")

        if ron_price is not None and eur_price is None and fx > 0:
            eur_price = round(ron_price / fx, 2)
        elif eur_price is not None and ron_price is None and fx > 0:
            ron_price = round(eur_price * fx, 2)

        if opcom and ts_utc in price_ro_ec:
            price_source = "opcom_csv+sdac"
        elif opcom:
            price_source = "opcom_csv"
        elif ts_utc in price_ro_ec:
            price_source = "energy_charts_sdac"
        else:
            price_source = None

        flows = flows_map.get(ts_utc, {})

        # Calcul automat emisii CO2e + MEF + EU ETS
        mix_for_co2 = {
            "carbune": mix_rec.get("carbune_mw"),
            "lignit": mix_rec.get("lignit_mw"),
            "huila": mix_rec.get("huila_mw"),
            "hidrocarburi": mix_rec.get("hidrocarburi_mw"),
            "nuclear": mix_rec.get("nuclear_mw"),
            "hidro": mix_rec.get("hidro_mw"),
            "eolian": mix_rec.get("eolian_mw"),
            "fotovoltaic": mix_rec.get("fotovoltaic_mw"),
            "biomasa": mix_rec.get("biomasa_mw"),
            "stocare": mix_rec.get("stocare_mw"),
            "altele": mix_rec.get("altele_mw"),
        }
        cb_for_co2 = {
            "HU": flows.get("flow_hu_mw"),
            "BG": flows.get("flow_bg_mw"),
            "RS": flows.get("flow_rs_mw"),
            "UA": flows.get("flow_ua_mw"),
            "MD": flows.get("flow_md_mw"),
        }

        em = calculate_emissions(
            mix=mix_for_co2,
            consum_mw=mix_rec.get("consum_mw"),
            sold_mw=mix_rec.get("sold_mw"),
            price_eur_mwh=eur_price,
            cross_border=cb_for_co2 if any(v is not None for v in cb_for_co2.values()) else None,
            eua_price_eur_t=eua_price,
            factors=factors,
        )

        rows.append(
            {
                "ts_utc": ts_utc,
                "ts_local": ts_local,
                "date_local": date_local,
                "hour_local": hour_local,
                "pzu_price_eur_mwh": eur_price,
                "pzu_price_ron_mwh": ron_price,
                "pzu_volume_mwh": vol_mwh,
                "eur_ron_fx": round(fx, 4),
                "price_hu_eur_mwh": price_hu_ec.get(ts_utc),
                "price_bg_eur_mwh": price_bg_ec.get(ts_utc),
                "price_de_eur_mwh": price_de_ec.get(ts_utc),
                "consum_mw": mix_rec.get("consum_mw"),
                "productie_mw": mix_rec.get("productie_mw"),
                "sold_mw": mix_rec.get("sold_mw"),
                "import_export_rate_pct": mix_rec.get("import_export_rate_pct"),
                "carbune_mw": mix_rec.get("carbune_mw"),
                "lignit_mw": mix_rec.get("lignit_mw"),
                "huila_mw": mix_rec.get("huila_mw"),
                "hidrocarburi_mw": mix_rec.get("hidrocarburi_mw"),
                "nuclear_mw": mix_rec.get("nuclear_mw"),
                "hidro_mw": mix_rec.get("hidro_mw"),
                "eolian_mw": mix_rec.get("eolian_mw"),
                "fotovoltaic_mw": mix_rec.get("fotovoltaic_mw"),
                "biomasa_mw": mix_rec.get("biomasa_mw"),
                "stocare_mw": mix_rec.get("stocare_mw"),
                "altele_mw": mix_rec.get("altele_mw"),
                "flow_hu_mw": flows.get("flow_hu_mw"),
                "flow_bg_mw": flows.get("flow_bg_mw"),
                "flow_rs_mw": flows.get("flow_rs_mw"),
                "flow_ua_mw": flows.get("flow_ua_mw"),
                "flow_md_mw": flows.get("flow_md_mw"),
                "co2_direct_prod_g_kwh": em.co2_direct_prod_g_kwh,
                "co2_lca_prod_g_kwh": em.co2_lca_prod_g_kwh,
                "co2_direct_cons_g_kwh": em.co2_direct_cons_g_kwh,
                "co2_lca_cons_g_kwh": em.co2_lca_cons_g_kwh,
                "co2_direct_total_t_h": em.co2_direct_total_t_h,
                "co2_lca_total_t_h": em.co2_lca_total_t_h,
                "res_share_pct": em.res_share_pct,
                "low_carbon_share_pct": em.low_carbon_share_pct,
                "fossil_share_pct": em.fossil_share_pct,
                "marginal_tech": em.marginal_tech,
                "mef_direct_g_kwh": em.mef_direct_g_kwh,
                "mef_lca_g_kwh": em.mef_lca_g_kwh,
                "eua_price_eur_t": eua_price,
                "ets_cost_avg_eur_mwh": em.ets_cost_avg_eur_mwh,
                "ets_cost_marginal_eur_mwh": em.ets_cost_marginal_eur_mwh,
                "price_source": price_source,
                "mix_source": mix_rec.get("mix_source"),
            }
        )

    return rows


def run_live_collection(
    db: EnergyDatabase | None = None,
    run_type: str = "hourly",
    include_regional: bool = True,
    lookback_days: int = 2,
) -> dict[str, Any]:
    """Ruleaza o colectare live completa (ultimele `lookback_days` + ziua curenta + maine PZU daca e publicat).

    Combina:
      - Transelectrica live (sistemulenergetic.ro)
      - OPCOM PZU oficial CSV (azi, ieri, si maine dupa ora 14:00)
      - Energy-Charts SDAC preturi RO + regionale (HU, BG, DE-LU) + fluxuri transfrontaliere (CBPF)
      - Curs valutar EUR/RON
    """
    db = db or EnergyDatabase()
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors: list[str] = []
    factors = load_emission_factors()

    eua_str = db.get_setting("eua_price_eur_t")
    eua_price = float(eua_str) if eua_str else float(factors.get("eu_ets", {}).get("default_eua_price_eur_t", 72.0))

    now_ro = datetime.now(RO_TZ)
    today = now_ro.date()
    start_d = today - timedelta(days=lookback_days)
    # Dupa ora 13:45 ora Romaniei, OPCOM publica de regula PZU pentru ziua de maine
    end_price_d = today + timedelta(days=1) if now_ro.hour >= 14 else today

    # 1. Curs EUR/RON
    try:
        fx_by_date = fetch_eur_ron_range(start_d, end_price_d)
        default_fx = fetch_latest_eur_ron()
    except Exception as exc:
        errors.append(f"FX: {exc}")
        fx_by_date = {}
        default_fx = 5.05

    # 2. Transelectrica Live (sistemulenergetic.ro)
    mix_live_map: dict[str, dict[str, Any]] = {}
    try:
        live_rows = fetch_transelectrica_live()
        mix_live_map = {r["ts_utc"]: r for r in live_rows}
    except Exception as exc:
        errors.append(f"Transelectrica live: {exc}")

    # 3. Energy-Charts public_power (pentru lignit/huila split + backup SEN) & CBPF (fluxuri granite)
    mix_ec_map: dict[str, dict[str, Any]] = {}
    flows_map: dict[str, dict[str, float]] = {}
    try:
        mix_ec_map = fetch_energy_charts_power_mix(start_d, today)
    except Exception as exc:
        errors.append(f"Energy-Charts mix: {exc}")

    try:
        flows_map = fetch_cross_border_flows(start_d, today)
    except Exception as exc:
        errors.append(f"Energy-Charts cbpf: {exc}")

    # 4. OPCOM PZU oficial CSV (pentru zilele recente + azi + maine)
    opcom_map: dict[str, dict[str, Any]] = {}
    all_15min: list[dict[str, Any]] = []
    cur = start_d
    while cur <= end_price_d:
        try:
            h_rows, q_rows = fetch_opcom_pzu_day(cur)
            for r in h_rows:
                opcom_map[r["ts_utc"]] = r
            all_15min.extend(q_rows)
        except Exception as exc:
            # Pentru maine e normal sa nu fie inca publicat inainte de 14:00
            if cur <= today:
                errors.append(f"OPCOM {cur}: {exc}")
        cur += timedelta(days=1)

    # 5. Preturi SDAC EUR/MWh RO + Regionale (HU, BG, DE-LU)
    price_ro_ec: dict[str, float] = {}
    price_hu_ec: dict[str, float] = {}
    price_bg_ec: dict[str, float] = {}
    price_de_ec: dict[str, float] = {}

    try:
        price_ro_ec = fetch_energy_charts_prices("RO", start_d, end_price_d)
    except Exception as exc:
        errors.append(f"EC Price RO: {exc}")

    if include_regional:
        for bzn, target_dict in [("HU", price_hu_ec), ("BG", price_bg_ec), ("DE-LU", price_de_ec)]:
            try:
                time.sleep(0.5)
                target_dict.update(fetch_energy_charts_prices(bzn, start_d, end_price_d))
            except Exception as exc:
                errors.append(f"EC Price {bzn}: {exc}")

    all_ts = (
        set(mix_live_map.keys())
        | set(mix_ec_map.keys())
        | set(opcom_map.keys())
        | set(price_ro_ec.keys())
    )

    merged_rows = _merge_and_compute_rows(
        all_ts=all_ts,
        mix_live_map=mix_live_map,
        mix_ec_map=mix_ec_map,
        flows_map=flows_map,
        opcom_map=opcom_map,
        price_ro_ec=price_ro_ec,
        price_hu_ec=price_hu_ec,
        price_bg_ec=price_bg_ec,
        price_de_ec=price_de_ec,
        fx_by_date=fx_by_date,
        default_fx=default_fx,
        eua_price=eua_price,
        factors=factors,
    )

    upserted = db.upsert_hourly_rows(merged_rows)
    upserted_15 = db.upsert_15min_rows(all_15min)

    status = "ok" if not errors else ("partial" if upserted > 0 else "error")
    details = (
        f"Live={len(mix_live_map)}h, EC_Mix={len(mix_ec_map)}h, OPCOM={len(opcom_map)}h "
        f"({upserted_15}x15m), SDAC_RO={len(price_ro_ec)}h"
    )
    if errors:
        details += " | Avertismente: " + "; ".join(errors)

    db.log_run(
        started_at_utc=started_at,
        run_type=run_type,
        status=status,
        records_upserted=upserted,
        details=details,
    )
    return {
        "status": status,
        "records_upserted": upserted,
        "records_15min": upserted_15,
        "errors": errors,
        "details": details,
    }


def run_backfill(
    days: int = 90,
    db: EnergyDatabase | None = None,
    include_regional: bool = True,
    opcom_recent_days: int = 7,
    progress_cb: Callable[[str, float], None] | None = None,
) -> dict[str, Any]:
    """Descarca istoricul complet pe ultimele `days` zile in calupuri lunare (respectand rate limit-ul API).

    Foloseste Energy-Charts (date oficiale Transelectrica/ENTSO-E + SDAC) pentru istoric rapid,
    plus OPCOM CSV + Transelectrica live pentru cele mai recente zile.
    """
    db = db or EnergyDatabase()
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    factors = load_emission_factors()
    eua_str = db.get_setting("eua_price_eur_t")
    eua_price = float(eua_str) if eua_str else float(factors.get("eu_ets", {}).get("default_eua_price_eur_t", 72.0))

    today = datetime.now(RO_TZ).date()
    start_all = today - timedelta(days=days)

    if progress_cb:
        progress_cb("Preluare istoric curs EUR/RON (BCE)...", 0.05)

    try:
        fx_by_date = fetch_eur_ron_range(start_all, today + timedelta(days=1))
        default_fx = fetch_latest_eur_ron()
    except Exception:
        fx_by_date = {}
        default_fx = 5.05

    # Impartim in ferestre de max 30 zile pentru stabilitate si rapiditate
    chunks: list[tuple[date, date]] = []
    cur = start_all
    while cur <= today:
        chunk_end = min(cur + timedelta(days=29), today)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)

    total_upserted = 0
    errors: list[str] = []

    for idx, (c_start, c_end) in enumerate(chunks):
        frac = 0.1 + 0.75 * (idx / max(len(chunks), 1))
        if progress_cb:
            progress_cb(f"Descarcare interval {c_start} -> {c_end} ({idx + 1}/{len(chunks)})...", frac)

        mix_tr: dict[str, dict[str, Any]] = {}
        mix_ec: dict[str, dict[str, Any]] = {}
        flows: dict[str, dict[str, float]] = {}
        p_ro: dict[str, float] = {}
        p_hu: dict[str, float] = {}
        p_bg: dict[str, float] = {}
        p_de: dict[str, float] = {}

        try:
            mix_tr = fetch_transelectrica_history(c_start, c_end)
        except Exception as exc:
            errors.append(f"Transelectrica CSV {c_start}..{c_end}: {exc}")

        try:
            mix_ec = fetch_energy_charts_power_mix(c_start, c_end)
        except Exception as exc:
            errors.append(f"Mix {c_start}..{c_end}: {exc}")

        try:
            flows = fetch_cross_border_flows(c_start, c_end)
        except Exception as exc:
            errors.append(f"CBPF {c_start}..{c_end}: {exc}")

        try:
            p_ro = fetch_energy_charts_prices("RO", c_start, c_end)
        except Exception as exc:
            errors.append(f"Price RO {c_start}..{c_end}: {exc}")

        if include_regional:
            for bzn, dest in [("HU", p_hu), ("BG", p_bg), ("DE-LU", p_de)]:
                try:
                    time.sleep(0.6)
                    dest.update(fetch_energy_charts_prices(bzn, c_start, c_end))
                except Exception as exc:
                    errors.append(f"Price {bzn} {c_start}..{c_end}: {exc}")

        all_ts = set(mix_tr.keys()) | set(mix_ec.keys()) | set(p_ro.keys())
        rows = _merge_and_compute_rows(
            all_ts=all_ts,
            mix_live_map=mix_tr,
            mix_ec_map=mix_ec,
            flows_map=flows,
            opcom_map={},
            price_ro_ec=p_ro,
            price_hu_ec=p_hu,
            price_bg_ec=p_bg,
            price_de_ec=p_de,
            fx_by_date=fx_by_date,
            default_fx=default_fx,
            eua_price=eua_price,
            factors=factors,
        )
        total_upserted += db.upsert_hourly_rows(rows)
        time.sleep(0.8)

    # Adaugam stratul oficial OPCOM CSV + Transelectrica live pentru cele mai recente zile
    if progress_cb:
        progress_cb("Actualizare date live Transelectrica + OPCOM oficial 15-min...", 0.90)

    live_res = run_live_collection(
        db=db,
        run_type="backfill_live_overlay",
        include_regional=include_regional,
        lookback_days=min(opcom_recent_days, days),
    )
    total_upserted += live_res["records_upserted"]
    errors.extend(live_res["errors"])

    status = "ok" if not errors else ("partial" if total_upserted > 0 else "error")
    details = f"Backfill {days} zile ({start_all} -> {today}): {total_upserted} inregistrari procesate."
    if errors:
        details += " | Avertismente: " + "; ".join(errors[:5])

    db.log_run(
        started_at_utc=started_at,
        run_type="backfill",
        status=status,
        records_upserted=total_upserted,
        details=details,
    )

    if progress_cb:
        progress_cb("Backfill finalizat!", 1.0)

    return {
        "status": status,
        "records_upserted": total_upserted,
        "errors": errors,
        "details": details,
    }


def recalculate_all_emissions(
    db: EnergyDatabase | None = None,
    eua_price_eur_t: float | None = None,
) -> int:
    """Recalculeaza automat emisiile CO2e, MEF si EU ETS pentru toate randurile existente in DB."""
    db = db or EnergyDatabase()
    factors = load_emission_factors()
    if eua_price_eur_t is None:
        s = db.get_setting("eua_price_eur_t")
        eua_price = float(s) if s else float(factors.get("eu_ets", {}).get("default_eua_price_eur_t", 72.0))
    else:
        eua_price = float(eua_price_eur_t)
        db.set_setting("eua_price_eur_t", str(eua_price))

    df = db.load_hourly_df()
    if df.empty:
        return 0

    updates: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        mix = {
            "carbune": None if row["carbune_mw"] != row["carbune_mw"] else row["carbune_mw"],
            "lignit": None if row["lignit_mw"] != row["lignit_mw"] else row["lignit_mw"],
            "huila": None if row["huila_mw"] != row["huila_mw"] else row["huila_mw"],
            "hidrocarburi": None if row["hidrocarburi_mw"] != row["hidrocarburi_mw"] else row["hidrocarburi_mw"],
            "nuclear": None if row["nuclear_mw"] != row["nuclear_mw"] else row["nuclear_mw"],
            "hidro": None if row["hidro_mw"] != row["hidro_mw"] else row["hidro_mw"],
            "eolian": None if row["eolian_mw"] != row["eolian_mw"] else row["eolian_mw"],
            "fotovoltaic": None if row["fotovoltaic_mw"] != row["fotovoltaic_mw"] else row["fotovoltaic_mw"],
            "biomasa": None if row["biomasa_mw"] != row["biomasa_mw"] else row["biomasa_mw"],
            "stocare": None if row["stocare_mw"] != row["stocare_mw"] else row["stocare_mw"],
            "altele": None if row["altele_mw"] != row["altele_mw"] else row["altele_mw"],
        }
        cb = {
            "HU": None if row["flow_hu_mw"] != row["flow_hu_mw"] else row["flow_hu_mw"],
            "BG": None if row["flow_bg_mw"] != row["flow_bg_mw"] else row["flow_bg_mw"],
            "RS": None if row["flow_rs_mw"] != row["flow_rs_mw"] else row["flow_rs_mw"],
            "UA": None if row["flow_ua_mw"] != row["flow_ua_mw"] else row["flow_ua_mw"],
            "MD": None if row["flow_md_mw"] != row["flow_md_mw"] else row["flow_md_mw"],
        }
        consum = None if row["consum_mw"] != row["consum_mw"] else row["consum_mw"]
        sold = None if row["sold_mw"] != row["sold_mw"] else row["sold_mw"]
        price = None if row["pzu_price_eur_mwh"] != row["pzu_price_eur_mwh"] else row["pzu_price_eur_mwh"]

        em = calculate_emissions(
            mix=mix,
            consum_mw=consum,
            sold_mw=sold,
            price_eur_mwh=price,
            cross_border=cb if any(v is not None for v in cb.values()) else None,
            eua_price_eur_t=eua_price,
            factors=factors,
        )
        updates.append(
            {
                "ts_utc": row["ts_utc"],
                "ts_local": row["ts_local"],
                "date_local": row["date_local"],
                "hour_local": int(row["hour_local"]),
                "co2_direct_prod_g_kwh": em.co2_direct_prod_g_kwh,
                "co2_lca_prod_g_kwh": em.co2_lca_prod_g_kwh,
                "co2_direct_cons_g_kwh": em.co2_direct_cons_g_kwh,
                "co2_lca_cons_g_kwh": em.co2_lca_cons_g_kwh,
                "co2_direct_total_t_h": em.co2_direct_total_t_h,
                "co2_lca_total_t_h": em.co2_lca_total_t_h,
                "res_share_pct": em.res_share_pct,
                "low_carbon_share_pct": em.low_carbon_share_pct,
                "fossil_share_pct": em.fossil_share_pct,
                "marginal_tech": em.marginal_tech,
                "mef_direct_g_kwh": em.mef_direct_g_kwh,
                "mef_lca_g_kwh": em.mef_lca_g_kwh,
                "eua_price_eur_t": eua_price,
                "ets_cost_avg_eur_mwh": em.ets_cost_avg_eur_mwh,
                "ets_cost_marginal_eur_mwh": em.ets_cost_marginal_eur_mwh,
            }
        )

    return db.upsert_hourly_rows(updates)
