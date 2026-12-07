"""Strat de persistenta SQLite pentru baza de date orara a SEN si PZU."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from .config import DB_PATH

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- Tabel principal orar: combina PZU (OPCOM / ENTSO-E), Productia SEN (Transelectrica),
-- Import/Export, Emisiile CO2e calculate automat si preturile regionale (HU, BG, DE).
CREATE TABLE IF NOT EXISTS hourly_sen_data (
    ts_utc TEXT PRIMARY KEY,              -- ISO8601 UTC ex: 2026-12-05T09:00:00Z
    ts_local TEXT NOT NULL,               -- Ora Romaniei (EET/EEST) ISO8601
    date_local TEXT NOT NULL,             -- YYYY-MM-DD (ora locala)
    hour_local INTEGER NOT NULL,          -- 0..23 (ora locala)

    -- Preturi PZU Romania (OPCOM / SDAC)
    pzu_price_eur_mwh REAL,
    pzu_price_ron_mwh REAL,
    pzu_volume_mwh REAL,
    eur_ron_fx REAL,

    -- Preturi regionale pentru analiza de cuplare (EUR / MWh)
    price_hu_eur_mwh REAL,
    price_bg_eur_mwh REAL,
    price_de_eur_mwh REAL,

    -- Bilant SEN (MW - medie orara sau valoare instantanee la colectare)
    consum_mw REAL,
    productie_mw REAL,
    sold_mw REAL,                         -- (+) IMPORT NET, (-) EXPORT NET (conventie Transelectrica)
    import_export_rate_pct REAL,          -- sold_mw / consum_mw * 100 (+% dependenta import, -% export net)

    -- Structura productiei pe surse (MW)
    carbune_mw REAL,
    lignit_mw REAL,
    huila_mw REAL,
    hidrocarburi_mw REAL,
    nuclear_mw REAL,
    hidro_mw REAL,
    eolian_mw REAL,
    fotovoltaic_mw REAL,
    biomasa_mw REAL,
    stocare_mw REAL,
    altele_mw REAL,

    -- Fluxuri fizice transfrontaliere (MW: + import in RO, - export din RO)
    flow_hu_mw REAL,
    flow_bg_mw REAL,
    flow_rs_mw REAL,
    flow_ua_mw REAL,
    flow_md_mw REAL,

    -- Indicatori calculati automat: Emisii CO2e si Structura Mix
    co2_direct_prod_g_kwh REAL,           -- Scope 1/2 ANRE pe productie interna
    co2_lca_prod_g_kwh REAL,              -- IPCC Lifecycle pe productie interna
    co2_direct_cons_g_kwh REAL,           -- Scope 2 ajustat cu importuri
    co2_lca_cons_g_kwh REAL,              -- IPCC LCA ajustat cu importuri
    co2_direct_total_t_h REAL,            -- Tone CO2e / ora (direct)
    co2_lca_total_t_h REAL,               -- Tone CO2e / ora (LCA)
    res_share_pct REAL,                   -- % Regenerabile in productie
    low_carbon_share_pct REAL,            -- % Regenerabile + Nuclear
    fossil_share_pct REAL,                -- % Fosile (Carbune + Gaz)

    -- Factor de emisie marginal (MEF) si componenta EU ETS
    marginal_tech TEXT,
    mef_direct_g_kwh REAL,
    mef_lca_g_kwh REAL,
    eua_price_eur_t REAL,
    ets_cost_avg_eur_mwh REAL,
    ets_cost_marginal_eur_mwh REAL,

    -- Metadate provenienta
    price_source TEXT,                    -- 'opcom_csv', 'energy_charts', etc.
    mix_source TEXT,                      -- 'transelectrica_live', 'energy_charts', etc.
    updated_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_hourly_date_local ON hourly_sen_data(date_local);
CREATE INDEX IF NOT EXISTS idx_hourly_ts_local ON hourly_sen_data(ts_local);

-- Tabel pentru date PZU la rezolutie de 15 minute (OPCOM SDAC 15-min MTU)
CREATE TABLE IF NOT EXISTS pzu_15min_data (
    ts_utc TEXT PRIMARY KEY,
    ts_local TEXT NOT NULL,
    date_local TEXT NOT NULL,
    interval_index INTEGER NOT NULL,      -- 1..96 (sau 92/100 la schimbare de ora)
    price_eur_mwh REAL,
    price_ron_mwh REAL,
    volume_mwh REAL,
    source TEXT,
    updated_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_15min_date ON pzu_15min_data(date_local);

-- Jurnal rulari colector automat
CREATE TABLE IF NOT EXISTS collector_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    run_type TEXT NOT NULL,               -- 'hourly', 'backfill', 'manual'
    status TEXT NOT NULL,                 -- 'ok', 'partial', 'error'
    records_upserted INTEGER DEFAULT 0,
    details TEXT
);

-- Setari persistente (ex: pret EUA personalizat, curs EUR/RON fallback)
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

-- View gata de interogat pentru analize rapide si export Excel
CREATE VIEW IF NOT EXISTS v_daily_summary AS
SELECT
    date_local,
    COUNT(*) AS ore_disponibile,
    ROUND(AVG(pzu_price_eur_mwh), 2) AS pzu_avg_eur_mwh,
    ROUND(MIN(pzu_price_eur_mwh), 2) AS pzu_min_eur_mwh,
    ROUND(MAX(pzu_price_eur_mwh), 2) AS pzu_max_eur_mwh,
    ROUND(MAX(pzu_price_eur_mwh) - MIN(pzu_price_eur_mwh), 2) AS pzu_spread_eur_mwh,
    ROUND(AVG(pzu_price_ron_mwh), 2) AS pzu_avg_ron_mwh,
    SUM(CASE WHEN pzu_price_eur_mwh < 0 THEN 1 ELSE 0 END) AS ore_pret_negativ,
    ROUND(AVG(consum_mw), 1) AS consum_avg_mw,
    ROUND(AVG(productie_mw), 1) AS productie_avg_mw,
    ROUND(AVG(sold_mw), 1) AS sold_avg_mw,
    ROUND(AVG(import_export_rate_pct), 2) AS import_rate_avg_pct,
    ROUND(AVG(co2_direct_prod_g_kwh), 1) AS co2_direct_prod_avg,
    ROUND(AVG(co2_lca_prod_g_kwh), 1) AS co2_lca_prod_avg,
    ROUND(AVG(co2_direct_cons_g_kwh), 1) AS co2_direct_cons_avg,
    ROUND(SUM(co2_direct_total_t_h), 1) AS co2_direct_total_t_zi,
    ROUND(AVG(res_share_pct), 1) AS res_share_avg_pct,
    ROUND(AVG(low_carbon_share_pct), 1) AS low_carbon_avg_pct,
    ROUND(AVG(pzu_price_eur_mwh - price_hu_eur_mwh), 2) AS spread_ro_hu_eur,
    ROUND(AVG(pzu_price_eur_mwh - price_bg_eur_mwh), 2) AS spread_ro_bg_eur,
    ROUND(AVG(pzu_price_eur_mwh - price_de_eur_mwh), 2) AS spread_ro_de_eur
FROM hourly_sen_data
GROUP BY date_local
ORDER BY date_local DESC;
"""

HOURLY_COLUMNS = [
    "ts_utc",
    "ts_local",
    "date_local",
    "hour_local",
    "pzu_price_eur_mwh",
    "pzu_price_ron_mwh",
    "pzu_volume_mwh",
    "eur_ron_fx",
    "price_hu_eur_mwh",
    "price_bg_eur_mwh",
    "price_de_eur_mwh",
    "consum_mw",
    "productie_mw",
    "sold_mw",
    "import_export_rate_pct",
    "carbune_mw",
    "lignit_mw",
    "huila_mw",
    "hidrocarburi_mw",
    "nuclear_mw",
    "hidro_mw",
    "eolian_mw",
    "fotovoltaic_mw",
    "biomasa_mw",
    "stocare_mw",
    "altele_mw",
    "flow_hu_mw",
    "flow_bg_mw",
    "flow_rs_mw",
    "flow_ua_mw",
    "flow_md_mw",
    "co2_direct_prod_g_kwh",
    "co2_lca_prod_g_kwh",
    "co2_direct_cons_g_kwh",
    "co2_lca_cons_g_kwh",
    "co2_direct_total_t_h",
    "co2_lca_total_t_h",
    "res_share_pct",
    "low_carbon_share_pct",
    "fossil_share_pct",
    "marginal_tech",
    "mef_direct_g_kwh",
    "mef_lca_g_kwh",
    "eua_price_eur_t",
    "ets_cost_avg_eur_mwh",
    "ets_cost_marginal_eur_mwh",
    "price_source",
    "mix_source",
    "updated_at_utc",
]


class EnergyDatabase:
    """Interfata SQLite pentru stocare si interogare date SEN + PZU."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path or DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def checkpoint_for_git(self) -> None:
        """Consolideaza jurnalul WAL in fisierul principal .db (ideal inainte de commit in GitHub Actions)."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("PRAGMA journal_mode=DELETE;")
            conn.commit()
        finally:
            conn.close()

    def upsert_hourly_rows(self, rows: list[dict[str, Any]]) -> int:
        """Insereaza sau actualizeaza inteligent randurile orare (COALESCE pastreaza datele existente cand noul camp e None)."""
        if not rows:
            return 0

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        placeholders = ", ".join(f":{col}" for col in HOURLY_COLUMNS)
        cols_csv = ", ".join(HOURLY_COLUMNS)

        # La conflict pe ts_utc: suprascriem cu noua valoare DOAR daca nu e NULL,
        # exceptie updated_at_utc si campurile calculate CO2 care se actualizeaza mereu cand sunt furnizate.
        update_assignments = []
        for col in HOURLY_COLUMNS:
            if col == "ts_utc":
                continue
            if col == "updated_at_utc":
                update_assignments.append("updated_at_utc = excluded.updated_at_utc")
            else:
                update_assignments.append(f"{col} = COALESCE(excluded.{col}, hourly_sen_data.{col})")

        sql = f"""
        INSERT INTO hourly_sen_data ({cols_csv})
        VALUES ({placeholders})
        ON CONFLICT(ts_utc) DO UPDATE SET
            {', '.join(update_assignments)}
        """

        prepared = []
        for r in rows:
            item = {col: r.get(col) for col in HOURLY_COLUMNS}
            item["updated_at_utc"] = now_iso
            prepared.append(item)

        with self.connect() as conn:
            conn.executemany(sql, prepared)
        return len(prepared)

    def upsert_15min_rows(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sql = """
        INSERT INTO pzu_15min_data (
            ts_utc, ts_local, date_local, interval_index,
            price_eur_mwh, price_ron_mwh, volume_mwh, source, updated_at_utc
        ) VALUES (
            :ts_utc, :ts_local, :date_local, :interval_index,
            :price_eur_mwh, :price_ron_mwh, :volume_mwh, :source, :updated_at_utc
        )
        ON CONFLICT(ts_utc) DO UPDATE SET
            price_eur_mwh = COALESCE(excluded.price_eur_mwh, pzu_15min_data.price_eur_mwh),
            price_ron_mwh = COALESCE(excluded.price_ron_mwh, pzu_15min_data.price_ron_mwh),
            volume_mwh = COALESCE(excluded.volume_mwh, pzu_15min_data.volume_mwh),
            source = COALESCE(excluded.source, pzu_15min_data.source),
            updated_at_utc = excluded.updated_at_utc
        """
        prepared = [{**r, "updated_at_utc": now_iso} for r in rows]
        with self.connect() as conn:
            conn.executemany(sql, prepared)
        return len(prepared)

    def log_run(
        self,
        started_at_utc: str,
        run_type: str,
        status: str,
        records_upserted: int = 0,
        details: str = "",
    ) -> None:
        finished = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO collector_runs (started_at_utc, finished_at_utc, run_type, status, records_upserted, details)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (started_at_utc, finished, run_type, status, records_upserted, details),
            )

    def load_hourly_df(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        query = "SELECT * FROM hourly_sen_data WHERE 1=1"
        params: list[Any] = []
        if start_date:
            query += " AND date_local >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date_local <= ?"
            params.append(end_date)
        query += " ORDER BY ts_utc ASC"

        with self.connect() as conn:
            df = pd.read_sql_query(query, conn, params=params)
        if not df.empty:
            df["ts_utc_dt"] = pd.to_datetime(df["ts_utc"], utc=True)
            df["ts_local_dt"] = df["ts_utc_dt"].dt.tz_convert("Europe/Bucharest")
        return df

    def load_daily_summary_df(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        query = "SELECT * FROM v_daily_summary WHERE 1=1"
        params: list[Any] = []
        if start_date:
            query += " AND date_local >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date_local <= ?"
            params.append(end_date)
        query += " ORDER BY date_local ASC"
        with self.connect() as conn:
            return pd.read_sql_query(query, conn, params=params)

    def load_recent_runs(self, limit: int = 20) -> pd.DataFrame:
        with self.connect() as conn:
            return pd.read_sql_query(
                "SELECT * FROM collector_runs ORDER BY id DESC LIMIT ?",
                conn,
                params=[limit],
            )

    def get_db_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_hours,
                    MIN(date_local) AS min_date,
                    MAX(date_local) AS max_date,
                    MAX(ts_local) AS latest_ts_local,
                    COUNT(pzu_price_eur_mwh) AS hours_with_price,
                    COUNT(productie_mw) AS hours_with_mix,
                    COUNT(co2_direct_prod_g_kwh) AS hours_with_co2
                FROM hourly_sen_data
                """
            ).fetchone()
            row_15 = conn.execute("SELECT COUNT(*) AS cnt FROM pzu_15min_data").fetchone()
        return {
            "total_hours": row["total_hours"] if row else 0,
            "min_date": row["min_date"] if row else None,
            "max_date": row["max_date"] if row else None,
            "latest_ts_local": row["latest_ts_local"] if row else None,
            "hours_with_price": row["hours_with_price"] if row else 0,
            "hours_with_mix": row["hours_with_mix"] if row else 0,
            "hours_with_co2": row["hours_with_co2"] if row else 0,
            "total_15min_rows": row_15["cnt"] if row_15 else 0,
        }

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at_utc = excluded.updated_at_utc
                """,
                (key, str(value), now_iso),
            )
