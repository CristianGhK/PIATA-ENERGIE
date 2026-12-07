"""Colector curs valutar EUR/RON (ECB / Frankfurter API)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests

HEADERS = {
    "User-Agent": "SEN-Monitor/1.0 (+https://local-energy-analytics)",
}
DEFAULT_FX_FALLBACK = 5.05


def fetch_latest_eur_ron(timeout: int = 12) -> float:
    """Returneaza cel mai recent curs oficial EUR/RON (ECB via Frankfurter, cu fallback ECB XML)."""
    try:
        resp = requests.get(
            "https://api.frankfurter.dev/v1/latest",
            params={"base": "EUR", "symbols": "RON"},
            headers=HEADERS,
            timeout=timeout,
        )
        if resp.ok:
            rate = resp.json().get("rates", {}).get("RON")
            if rate:
                return float(rate)
    except Exception:
        pass

    # Fallback direct XML oficial BCE (ECB)
    try:
        resp = requests.get(
            "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
            headers=HEADERS,
            timeout=timeout,
        )
        if resp.ok:
            root = ET.fromstring(resp.text)
            for cube in root.iter():
                if cube.attrib.get("currency") == "RON":
                    return float(cube.attrib["rate"])
    except Exception:
        pass

    return DEFAULT_FX_FALLBACK


def fetch_eur_ron_range(start_date: date, end_date: date, timeout: int = 15) -> dict[str, float]:
    """Returneaza dict {YYYY-MM-DD: eur_ron_rate} completat (forward-fill pentru weekend/sarbatori)."""
    # Extindem cu 7 zile in urma ca sa avem intotdeauna o zi lucratoare anterioara
    query_start = start_date - timedelta(days=7)
    raw_rates: dict[str, float] = {}
    try:
        resp = requests.get(
            f"https://api.frankfurter.dev/v1/{query_start.isoformat()}..{end_date.isoformat()}",
            params={"base": "EUR", "symbols": "RON"},
            headers=HEADERS,
            timeout=timeout,
        )
        if resp.ok:
            rates = resp.json().get("rates", {})
            for d_str, obj in rates.items():
                if isinstance(obj, dict) and "RON" in obj:
                    raw_rates[d_str] = float(obj["RON"])
    except Exception:
        pass

    if not raw_rates:
        latest = fetch_latest_eur_ron(timeout=timeout)
        raw_rates[start_date.isoformat()] = latest

    # Forward-fill pentru fiecare zi din [start_date, end_date]
    sorted_dates = sorted(raw_rates.keys())
    filled: dict[str, float] = {}
    last_val = raw_rates[sorted_dates[0]]
    cur = query_start
    while cur <= end_date:
        key = cur.isoformat()
        if key in raw_rates:
            last_val = raw_rates[key]
        if cur >= start_date:
            filled[key] = last_val
        cur += timedelta(days=1)

    return filled
