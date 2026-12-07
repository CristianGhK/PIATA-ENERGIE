"""Configuratie centralizata pentru SEN Monitor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

RO_TZ = ZoneInfo("Europe/Bucharest")
UTC_TZ = ZoneInfo("UTC")

# Root proiect (PIATA ENERGIE/)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
EXPORTS_DIR = PROJECT_ROOT / "exports"
LOGS_DIR = PROJECT_ROOT / "logs"

DB_PATH = DATA_DIR / "sen_energie.db"
EMISSION_FACTORS_PATH = CONFIG_DIR / "emission_factors.json"
PID_FILE = DATA_DIR / "scheduler.pid"
SCHEDULER_STATUS_FILE = DATA_DIR / "scheduler_status.json"

# Asiguram existenta directoarelor
for _dir in (CONFIG_DIR, DATA_DIR, EXPORTS_DIR, LOGS_DIR):
    _dir.mkdir(parents=True, exist_ok=True)


def load_emission_factors(path: Path | None = None) -> dict[str, Any]:
    """Incarca factorii de emisie CO2e si parametrii impliciti din JSON."""
    target = path or EMISSION_FACTORS_PATH
    with target.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def save_emission_factors(data: dict[str, Any], path: Path | None = None) -> None:
    """Salveaza factorii de emisie actualizati."""
    target = path or EMISSION_FACTORS_PATH
    with target.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
