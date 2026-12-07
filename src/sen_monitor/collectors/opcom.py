"""Colector preturi PZU (OPCOM oficial CSV 15-min/orar + Energy-Charts SDAC RO/HU/BG/DE)."""

from __future__ import annotations

import csv
import io
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd
import requests

from ..config import RO_TZ, UTC_TZ

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )
}


def _to_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(" ", "").replace(",", ".")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_opcom_pzu_day(target_date: date, timeout: int = 20) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Descarca raportul oficial OPCOM PZU (PIP si Volum Tranzactionat) pentru o zi.

    Returneaza:
      - `hourly_records`: lista de dict-uri agregate orar (ts_utc, ts_local, date_local, hour_local, pzu_price_ron_mwh, pzu_volume_mwh, price_source)
      - `records_15min`: lista de dict-uri la rezolutie de 15 minute (cand OPCOM publica PT15M)
    """
    url = (
        f"https://www.opcom.ro/rapoarte-pzu-raportPIP-export-csv/"
        f"{target_date.day:02d}/{target_date.month:02d}/{target_date.year}/ro"
    )
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    text = resp.content.decode("utf-8-sig", errors="replace")

    # Parsam CSV-ul OPCOM — cautam antetul tabelului de intervale
    reader = csv.reader(io.StringIO(text))
    header_found = False
    raw_intervals: list[dict[str, Any]] = []

    for row in reader:
        if not row:
            continue
        first = row[0].strip().lower()
        if "zona de tranzactionare" in first or "trading zone" in first:
            header_found = True
            continue
        if not header_found:
            continue
        if len(row) < 4:
            continue
        # Ex: "Romania","1","1384.78","1148.8","684.0","1148.8","PT15M"
        if "romania" not in first:
            continue
        interval_str = row[1].strip()
        try:
            idx = int(interval_str)
        except ValueError:
            continue

        price_ron = _to_float(row[2])
        vol_mw = _to_float(row[3])
        resolution = row[-1].strip().upper() if len(row) >= 5 else "PT60M"
        raw_intervals.append(
            {
                "interval": idx,
                "price_ron": price_ron,
                "volume_mw": vol_mw,
                "resolution": resolution,
            }
        )

    if not raw_intervals:
        return [], []

    # Determinam rezolutia (15 min vs 60 min)
    is_15min = any("15" in item["resolution"] for item in raw_intervals) or len(raw_intervals) > 30
    step_minutes = 15 if is_15min else 60

    # Construim timestamp-uri exacte pornind de la miezul noptii local (gestionand corect DST)
    start_local = datetime(target_date.year, target_date.month, target_date.day, 0, 0, tzinfo=RO_TZ)
    start_utc = start_local.astimezone(UTC_TZ)

    records_15min: list[dict[str, Any]] = []
    hourly_buckets: dict[str, dict[str, Any]] = {}

    for item in raw_intervals:
        offset_min = (item["interval"] - 1) * step_minutes
        ts_utc_dt = start_utc + timedelta(minutes=offset_min)
        ts_local_dt = ts_utc_dt.astimezone(RO_TZ)

        # Volumul in MWh pe interval (MW * 0.25h pentru 15 min, sau MW * 1h pentru 60 min)
        vol_mwh_interval = (
            item["volume_mw"] * (step_minutes / 60.0) if item["volume_mw"] is not None else None
        )

        if is_15min:
            records_15min.append(
                {
                    "ts_utc": ts_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "ts_local": ts_local_dt.isoformat(),
                    "date_local": ts_local_dt.strftime("%Y-%m-%d"),
                    "interval_index": item["interval"],
                    "price_eur_mwh": None,
                    "price_ron_mwh": item["price_ron"],
                    "volume_mwh": round(vol_mwh_interval, 3) if vol_mwh_interval is not None else None,
                    "source": "opcom_csv",
                }
            )

        # Agregare pe ora UTC (care corespunde exact orei locale)
        hour_utc_dt = ts_utc_dt.replace(minute=0, second=0, microsecond=0)
        hour_local_dt = hour_utc_dt.astimezone(RO_TZ)
        hour_key = hour_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        bucket = hourly_buckets.setdefault(
            hour_key,
            {
                "ts_utc": hour_key,
                "ts_local": hour_local_dt.isoformat(),
                "date_local": hour_local_dt.strftime("%Y-%m-%d"),
                "hour_local": hour_local_dt.hour,
                "prices": [],
                "volumes_mwh": [],
            },
        )
        if item["price_ron"] is not None:
            bucket["prices"].append(item["price_ron"])
        if vol_mwh_interval is not None:
            bucket["volumes_mwh"].append(vol_mwh_interval)

    hourly_records: list[dict[str, Any]] = []
    for bucket in hourly_buckets.values():
        avg_ron = round(sum(bucket["prices"]) / len(bucket["prices"]), 2) if bucket["prices"] else None
        sum_vol = round(sum(bucket["volumes_mwh"]), 2) if bucket["volumes_mwh"] else None
        hourly_records.append(
            {
                "ts_utc": bucket["ts_utc"],
                "ts_local": bucket["ts_local"],
                "date_local": bucket["date_local"],
                "hour_local": bucket["hour_local"],
                "pzu_price_ron_mwh": avg_ron,
                "pzu_volume_mwh": sum_vol,
                "price_source": "opcom_csv",
            }
        )

    return hourly_records, records_15min


def fetch_energy_charts_prices(
    bzn: str,
    start_date: date,
    end_date: date,
    timeout: int = 25,
    retries: int = 3,
) -> dict[str, float]:
    """Descarca preturile spot Day-Ahead (EUR/MWh) de pe api.energy-charts.info, agregate orar (UTC).

    Zone suportate: 'RO', 'HU', 'BG', 'DE-LU'.
    Returneaza dict {ts_utc_iso: avg_price_eur_mwh}.
    """
    params = {
        "bzn": bzn,
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
    }
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(
                "https://api.energy-charts.info/price",
                params=params,
                headers=HEADERS,
                timeout=timeout,
            )
            if resp.status_code == 429:
                time.sleep(2.5 * (attempt + 1))
                continue
            resp.raise_for_status()
            payload = resp.json()
            unix_list = payload.get("unix_seconds") or []
            price_list = payload.get("price") or []
            if not unix_list or not price_list:
                return {}

            df = pd.DataFrame({"unix": unix_list, "price": price_list}).dropna(subset=["price"])
            if df.empty:
                return {}
            df["ts_utc"] = pd.to_datetime(df["unix"], unit="s", utc=True).dt.floor("h")
            hourly = df.groupby("ts_utc")["price"].mean()
            return {
                ts.strftime("%Y-%m-%dT%H:%M:%SZ"): round(float(val), 2)
                for ts, val in hourly.items()
            }
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))

    if last_err:
        raise RuntimeError(f"Eroare preluare preturi Energy-Charts ({bzn}): {last_err}") from last_err
    return {}
