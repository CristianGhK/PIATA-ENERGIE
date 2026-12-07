"""Colector structura productie SEN si import/export:
1. Live oficial Transelectrica (via sistemulenergetic.ro, rezolutie ~10 min, ultimele 3 zile)
2. Istoric & fluxuri transfrontaliere ENTSO-E (via api.energy-charts.info/public_power & /cbpf)
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup

from ..config import RO_TZ, UTC_TZ

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )
}

# Mapare surse Energy-Charts (ENTSO-E) -> coloanele standard Transelectrica SEN
ENERGY_CHARTS_SOURCE_MAP: dict[str, str] = {
    "Nuclear": "nuclear_mw",
    "Hydro Run-of-River": "hidro_mw",
    "Hydro water reservoir": "hidro_mw",
    "Hydro pumped storage": "hidro_mw",
    "Wind onshore": "eolian_mw",
    "Wind offshore": "eolian_mw",
    "Solar": "fotovoltaic_mw",
    "Biomass": "biomasa_mw",
    "Fossil brown coal / lignite": "lignit_mw",
    "Fossil hard coal": "huila_mw",
    "Fossil gas": "hidrocarburi_mw",
    "Fossil oil": "hidrocarburi_mw",
    "Fossil coal-derived gas": "hidrocarburi_mw",
    "Battery": "stocare_mw",
    "Battery Storage": "stocare_mw",
    "Geothermal": "altele_mw",
    "Waste": "altele_mw",
    "Others": "altele_mw",
    "Other": "altele_mw",
}

NEIGHBOR_NAME_MAP: dict[str, str] = {
    "Hungary": "flow_hu_mw",
    "Bulgaria": "flow_bg_mw",
    "Serbia": "flow_rs_mw",
    "Ukraine": "flow_ua_mw",
    "Moldova": "flow_md_mw",
}


def _parse_float(val: str) -> float | None:
    s = val.strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_transelectrica_live(timeout: int = 20) -> list[dict[str, Any]]:
    """Preia tabelul live SEN (date Transelectrica din sistemulenergetic.ro) si il agregheaza orar.

    Include: consum, productie, nuclear, eolian, hidro, hidrocarburi, carbune, fotovoltaic, biomasa, stocare, sold.
    """
    resp = requests.get("https://www.sistemulenergetic.ro/", headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.content, "lxml")

    table = soup.find("table")
    if not table:
        return []

    rows = table.find_all("tr")
    if len(rows) < 2:
        return []

    parsed_rows: list[dict[str, Any]] = []
    for tr in rows[1:]:
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if len(cells) < 12:
            continue
        ts_str = cells[0]
        try:
            dt_naive = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        dt_local = dt_naive.replace(tzinfo=RO_TZ)
        dt_utc = dt_local.astimezone(UTC_TZ).replace(minute=0, second=0, microsecond=0)

        parsed_rows.append(
            {
                "ts_utc_dt": dt_utc,
                "consum_mw": _parse_float(cells[1]),
                "productie_mw": _parse_float(cells[2]),
                "nuclear_mw": _parse_float(cells[3]),
                "eolian_mw": _parse_float(cells[4]),
                "hidro_mw": _parse_float(cells[5]),
                "hidrocarburi_mw": _parse_float(cells[6]),
                "carbune_mw": _parse_float(cells[7]),
                "fotovoltaic_mw": _parse_float(cells[8]),
                "biomasa_mw": _parse_float(cells[9]),
                "stocare_mw": _parse_float(cells[10]),
                "sold_mw": _parse_float(cells[11]),
            }
        )

    if not parsed_rows:
        return []

    df = pd.DataFrame(parsed_rows)
    numeric_cols = [c for c in df.columns if c != "ts_utc_dt"]
    hourly = df.groupby("ts_utc_dt")[numeric_cols].mean().reset_index()

    results: list[dict[str, Any]] = []
    for _, row in hourly.iterrows():
        ts_utc_dt: datetime = row["ts_utc_dt"].to_pydatetime()
        ts_local_dt = ts_utc_dt.astimezone(RO_TZ)
        consum = None if pd.isna(row["consum_mw"]) else round(float(row["consum_mw"]), 2)
        prod = None if pd.isna(row["productie_mw"]) else round(float(row["productie_mw"]), 2)
        sold = None if pd.isna(row["sold_mw"]) else round(float(row["sold_mw"]), 2)
        imp_rate = round((sold / consum) * 100.0, 2) if (sold is not None and consum and consum > 0) else None

        results.append(
            {
                "ts_utc": ts_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "ts_local": ts_local_dt.isoformat(),
                "date_local": ts_local_dt.strftime("%Y-%m-%d"),
                "hour_local": ts_local_dt.hour,
                "consum_mw": consum,
                "productie_mw": prod,
                "sold_mw": sold,
                "import_export_rate_pct": imp_rate,
                "nuclear_mw": None if pd.isna(row["nuclear_mw"]) else round(float(row["nuclear_mw"]), 2),
                "eolian_mw": None if pd.isna(row["eolian_mw"]) else round(float(row["eolian_mw"]), 2),
                "hidro_mw": None if pd.isna(row["hidro_mw"]) else round(float(row["hidro_mw"]), 2),
                "hidrocarburi_mw": None if pd.isna(row["hidrocarburi_mw"]) else round(float(row["hidrocarburi_mw"]), 2),
                "carbune_mw": None if pd.isna(row["carbune_mw"]) else round(float(row["carbune_mw"]), 2),
                "fotovoltaic_mw": None if pd.isna(row["fotovoltaic_mw"]) else round(float(row["fotovoltaic_mw"]), 2),
                "biomasa_mw": None if pd.isna(row["biomasa_mw"]) else round(float(row["biomasa_mw"]), 2),
                "stocare_mw": None if pd.isna(row["stocare_mw"]) else round(float(row["stocare_mw"]), 2),
                "altele_mw": 0.0,
                "mix_source": "transelectrica_live",
            }
        )

    return results


def fetch_transelectrica_history(
    start_date: date,
    end_date: date,
    timeout: int = 30,
) -> dict[str, dict[str, Any]]:
    """Descarca istoricul oficial Transelectrica SEN prin exportul CSV sistemulenergetic.ro si agregheaza orar.

    URL: https://www.sistemulenergetic.ro/statistics/export/{y1}/{m1}/{d1}/0/0/{y2}/{m2}/{d2}/23/59
    Coloane CSV: date,carbune,consum,hidro,hidrocarburi,nuclear,eolian,productie,fotovolt,biomasa,stocare,sold
    """
    import csv
    import io

    url = (
        f"https://www.sistemulenergetic.ro/statistics/export/"
        f"{start_date.year}/{start_date.month}/{start_date.day}/0/0/"
        f"{end_date.year}/{end_date.month}/{end_date.day}/23/59"
    )
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    text = resp.content.decode("utf-8-sig", errors="replace")

    reader = csv.DictReader(io.StringIO(text))
    parsed_rows: list[dict[str, Any]] = []
    for r in reader:
        ts_str = (r.get("date") or "").strip()
        if not ts_str:
            continue
        try:
            dt_naive = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        dt_local = dt_naive.replace(tzinfo=RO_TZ)
        dt_utc = dt_local.astimezone(UTC_TZ).replace(minute=0, second=0, microsecond=0)
        parsed_rows.append(
            {
                "ts_utc_dt": dt_utc,
                "consum_mw": _parse_float(r.get("consum") or ""),
                "productie_mw": _parse_float(r.get("productie") or ""),
                "nuclear_mw": _parse_float(r.get("nuclear") or ""),
                "eolian_mw": _parse_float(r.get("eolian") or ""),
                "hidro_mw": _parse_float(r.get("hidro") or ""),
                "hidrocarburi_mw": _parse_float(r.get("hidrocarburi") or ""),
                "carbune_mw": _parse_float(r.get("carbune") or ""),
                "fotovoltaic_mw": _parse_float(r.get("fotovolt") or ""),
                "biomasa_mw": _parse_float(r.get("biomasa") or ""),
                "stocare_mw": _parse_float(r.get("stocare") or ""),
                "sold_mw": _parse_float(r.get("sold") or ""),
            }
        )

    if not parsed_rows:
        return {}

    df = pd.DataFrame(parsed_rows)
    num_cols = [c for c in df.columns if c != "ts_utc_dt"]
    hourly = df.groupby("ts_utc_dt")[num_cols].mean().reset_index()

    out: dict[str, dict[str, Any]] = {}
    for _, row in hourly.iterrows():
        ts_utc_dt: datetime = row["ts_utc_dt"].to_pydatetime()
        ts_local_dt = ts_utc_dt.astimezone(RO_TZ)
        ts_key = ts_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        consum = None if pd.isna(row["consum_mw"]) else round(float(row["consum_mw"]), 2)
        prod = None if pd.isna(row["productie_mw"]) else round(float(row["productie_mw"]), 2)
        sold = None if pd.isna(row["sold_mw"]) else round(float(row["sold_mw"]), 2)
        imp_rate = round((sold / consum) * 100.0, 2) if (sold is not None and consum and consum > 0) else None
        out[ts_key] = {
            "ts_utc": ts_key,
            "ts_local": ts_local_dt.isoformat(),
            "date_local": ts_local_dt.strftime("%Y-%m-%d"),
            "hour_local": ts_local_dt.hour,
            "consum_mw": consum,
            "productie_mw": prod,
            "sold_mw": sold,
            "import_export_rate_pct": imp_rate,
            "nuclear_mw": None if pd.isna(row["nuclear_mw"]) else round(float(row["nuclear_mw"]), 2),
            "eolian_mw": None if pd.isna(row["eolian_mw"]) else round(float(row["eolian_mw"]), 2),
            "hidro_mw": None if pd.isna(row["hidro_mw"]) else round(float(row["hidro_mw"]), 2),
            "hidrocarburi_mw": None if pd.isna(row["hidrocarburi_mw"]) else round(float(row["hidrocarburi_mw"]), 2),
            "carbune_mw": None if pd.isna(row["carbune_mw"]) else round(float(row["carbune_mw"]), 2),
            "fotovoltaic_mw": None if pd.isna(row["fotovoltaic_mw"]) else round(float(row["fotovoltaic_mw"]), 2),
            "biomasa_mw": None if pd.isna(row["biomasa_mw"]) else round(float(row["biomasa_mw"]), 2),
            "stocare_mw": None if pd.isna(row["stocare_mw"]) else round(float(row["stocare_mw"]), 2),
            "altele_mw": 0.0,
            "mix_source": "transelectrica_csv",
        }
    return out


def fetch_energy_charts_power_mix(
    start_date: date,
    end_date: date,
    timeout: int = 30,
    retries: int = 3,
) -> dict[str, dict[str, Any]]:
    """Preia mixul energetic SEN raportat de Transelectrica catre ENTSO-E (via Energy-Charts), agregat orar.

    Returneaza dict {ts_utc_iso: {consum_mw, productie_mw, sold_mw, surse..., mix_source}}.
    """
    params = {
        "country": "ro",
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
    }
    payload: dict[str, Any] | None = None
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(
                "https://api.energy-charts.info/public_power",
                params=params,
                headers=HEADERS,
                timeout=timeout,
            )
            if resp.status_code == 429:
                time.sleep(2.5 * (attempt + 1))
                continue
            resp.raise_for_status()
            payload = resp.json()
            break
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))

    if payload is None:
        raise RuntimeError(f"Eroare preluare public_power Energy-Charts: {last_err}")

    unix_list = payload.get("unix_seconds") or []
    prod_types = payload.get("production_types") or []
    if not unix_list or not prod_types:
        return {}

    raw_df = pd.DataFrame({"unix": unix_list})
    raw_df["ts_utc_dt"] = pd.to_datetime(raw_df["unix"], unit="s", utc=True).dt.floor("h")

    # Acumulam fiecare serie in coloana corespunzatoare
    target_cols = [
        "nuclear_mw",
        "hidro_mw",
        "eolian_mw",
        "fotovoltaic_mw",
        "biomasa_mw",
        "lignit_mw",
        "huila_mw",
        "hidrocarburi_mw",
        "stocare_mw",
        "altele_mw",
        "consum_mw",
        "sold_mw",
    ]
    for col in target_cols:
        raw_df[col] = 0.0

    has_load = False
    has_cbt = False
    has_lignit = False
    has_huila = False

    for pt in prod_types:
        name = pt.get("name", "")
        data = pt.get("data") or []
        if len(data) != len(unix_list):
            continue
        series = pd.to_numeric(pd.Series(data), errors="coerce")

        if name == "Load":
            raw_df["consum_mw"] = series
            has_load = True
        elif name == "Cross border electricity trading":
            # In Energy-Charts: (+) = import, (-) = export — exact conventia Transelectrica!
            raw_df["sold_mw"] = series
            has_cbt = True
        elif name in ENERGY_CHARTS_SOURCE_MAP:
            dest = ENERGY_CHARTS_SOURCE_MAP[name]
            if dest == "lignit_mw":
                has_lignit = True
            elif dest == "huila_mw":
                has_huila = True
            raw_df[dest] = raw_df[dest] + series.fillna(0.0)

    # Carbune total = lignit + huila
    raw_df["carbune_mw"] = raw_df["lignit_mw"] + raw_df["huila_mw"]

    # Productie totala interna = suma surselor
    gen_cols = [
        "nuclear_mw",
        "hidro_mw",
        "eolian_mw",
        "fotovoltaic_mw",
        "biomasa_mw",
        "carbune_mw",
        "hidrocarburi_mw",
        "stocare_mw",
        "altele_mw",
    ]
    raw_df["productie_mw"] = raw_df[gen_cols].sum(axis=1)

    # Daca lipseste Load, il deducem din productie + sold
    if not has_load:
        raw_df["consum_mw"] = raw_df["productie_mw"] + raw_df["sold_mw"]
    if not has_cbt:
        raw_df["sold_mw"] = raw_df["consum_mw"] - raw_df["productie_mw"]

    agg_cols = gen_cols + ["lignit_mw", "huila_mw", "productie_mw", "consum_mw", "sold_mw"]
    hourly = raw_df.groupby("ts_utc_dt")[agg_cols].mean().reset_index()

    results: dict[str, dict[str, Any]] = {}
    for _, row in hourly.iterrows():
        prod = float(row["productie_mw"])
        # Ignoram orele goale (viitor sau lipsa raportare ENTSO-E)
        if prod <= 10.0:
            continue
        ts_utc_dt: datetime = row["ts_utc_dt"].to_pydatetime()
        ts_local_dt = ts_utc_dt.astimezone(RO_TZ)
        ts_key = ts_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        consum = None if pd.isna(row["consum_mw"]) else round(float(row["consum_mw"]), 2)
        sold = None if pd.isna(row["sold_mw"]) else round(float(row["sold_mw"]), 2)
        if sold is None and consum is not None:
            sold = round(consum - prod, 2)
        imp_rate = round((sold / consum) * 100.0, 2) if (sold is not None and consum and consum > 0) else None

        results[ts_key] = {
            "ts_utc": ts_key,
            "ts_local": ts_local_dt.isoformat(),
            "date_local": ts_local_dt.strftime("%Y-%m-%d"),
            "hour_local": ts_local_dt.hour,
            "consum_mw": consum,
            "productie_mw": round(prod, 2),
            "sold_mw": sold,
            "import_export_rate_pct": imp_rate,
            "carbune_mw": round(float(row["carbune_mw"]), 2),
            "lignit_mw": round(float(row["lignit_mw"]), 2) if has_lignit else None,
            "huila_mw": round(float(row["huila_mw"]), 2) if has_huila else None,
            "hidrocarburi_mw": round(float(row["hidrocarburi_mw"]), 2),
            "nuclear_mw": round(float(row["nuclear_mw"]), 2),
            "hidro_mw": round(float(row["hidro_mw"]), 2),
            "eolian_mw": round(float(row["eolian_mw"]), 2),
            "fotovoltaic_mw": round(float(row["fotovoltaic_mw"]), 2),
            "biomasa_mw": round(float(row["biomasa_mw"]), 2),
            "stocare_mw": round(float(row["stocare_mw"]), 2),
            "altele_mw": round(float(row["altele_mw"]), 2),
            "mix_source": "energy_charts_entsoe",
        }

    return results


def fetch_cross_border_flows(
    start_date: date,
    end_date: date,
    timeout: int = 25,
    retries: int = 3,
) -> dict[str, dict[str, float]]:
    """Preia fluxurile fizice transfrontaliere pe granitele Romaniei (MW: + import, - export).

    Energy-Charts /cbpf returneaza valori in GW; convertim la MW (* 1000).
    """
    params = {
        "country": "ro",
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
    }
    payload: dict[str, Any] | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(
                "https://api.energy-charts.info/cbpf",
                params=params,
                headers=HEADERS,
                timeout=timeout,
            )
            if resp.status_code == 429:
                time.sleep(2.5 * (attempt + 1))
                continue
            resp.raise_for_status()
            payload = resp.json()
            break
        except Exception:
            time.sleep(1.5 * (attempt + 1))

    if not payload:
        return {}

    unix_list = payload.get("unix_seconds") or []
    countries = payload.get("countries") or []
    if not unix_list or not countries:
        return {}

    df = pd.DataFrame({"unix": unix_list})
    df["ts_utc_dt"] = pd.to_datetime(df["unix"], unit="s", utc=True).dt.floor("h")
    cols_added: list[str] = []

    for c in countries:
        cname = c.get("name", "")
        col = NEIGHBOR_NAME_MAP.get(cname)
        if not col:
            continue
        data = c.get("data") or []
        if len(data) == len(unix_list):
            # Convert GW -> MW
            df[col] = pd.to_numeric(pd.Series(data), errors="coerce") * 1000.0
            cols_added.append(col)

    if not cols_added:
        return {}

    hourly = df.groupby("ts_utc_dt")[cols_added].mean().reset_index()
    out: dict[str, dict[str, float]] = {}
    for _, row in hourly.iterrows():
        ts_key = row["ts_utc_dt"].to_pydatetime().strftime("%Y-%m-%dT%H:%M:%SZ")
        item: dict[str, float] = {}
        for col in cols_added:
            if not pd.isna(row[col]):
                item[col] = round(float(row[col]), 2)
        if item:
            out[ts_key] = item
    return out
