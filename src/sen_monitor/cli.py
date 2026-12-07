"""Interfata CLI pentru SEN Monitor."""

from __future__ import annotations

import argparse
import subprocess
import sys

from .collectors.orchestrator import recalculate_all_emissions, run_backfill, run_live_collection
from .config import PROJECT_ROOT
from .database import EnergyDatabase
from .exporters import export_to_files
from .scheduler import read_scheduler_status, start_daemon, stop_daemon


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="sen-monitor",
        description="Automatizare & analiza piata energie electrica Romania (OPCOM PZU + Transelectrica SEN + CO2e)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="Ruleaza o colectare live imediata (OPCOM + Transelectrica + Regional)")
    p_collect.add_argument("--lookback", type=int, default=2, help="Zile in urma de sincronizat (default: 2)")
    p_collect.add_argument("--no-regional", action="store_true", help="Sari peste preturile HU/BG/DE")
    p_collect.add_argument("--checkpoint", action="store_true", help="Consolideaza SQLite WAL in fisierul .db (pentru Git/Cloud)")

    p_backfill = sub.add_parser("backfill", help="Descarca istoricul pe ultimele N zile")
    p_backfill.add_argument("--days", type=int, default=90, help="Numar de zile istorice (default: 90)")
    p_backfill.add_argument("--no-regional", action="store_true", help="Fara preturi regionale")
    p_backfill.add_argument("--checkpoint", action="store_true", help="Consolideaza SQLite WAL in fisierul .db (pentru Git/Cloud)")

    p_start = sub.add_parser("start", help="Porneste automatizarea orara in fundal")
    p_start.add_argument("--minute", type=int, default=5, help="Minutul din fiecare ora la care ruleaza (default: 5)")

    sub.add_parser("stop", help="Opreste automatizarea orara din fundal")
    sub.add_parser("status", help="Afiseaza starea automatizarii si statisticile bazei de date")

    p_recalc = sub.add_parser("recalculate", help="Recalculeaza emisiile CO2e & EU ETS pe toata baza de date")
    p_recalc.add_argument("--eua", type=float, default=None, help="Pret EUA (EUR/tCO2)")

    p_export = sub.add_parser("export", help="Exporta datele in Excel (.xlsx) sau CSV")
    p_export.add_argument("--format", choices=["xlsx", "csv"], default="xlsx")
    p_export.add_argument("--start", type=str, default=None, help="Data start YYYY-MM-DD")
    p_export.add_argument("--end", type=str, default=None, help="Data sfarsit YYYY-MM-DD")

    p_dash = sub.add_parser("dashboard", help="Porneste dashboard-ul web interactiv Streamlit")
    p_dash.add_argument("--port", type=int, default=8501)

    args = parser.parse_args()

    if args.command == "collect":
        db = EnergyDatabase()
        res = run_live_collection(
            db=db,
            run_type="manual",
            include_regional=not args.no_regional,
            lookback_days=args.lookback,
        )
        if args.checkpoint:
            db.checkpoint_for_git()
        print(f"[{res['status'].upper()}] {res['details']} (upsertate: {res['records_upserted']} ore)")

    elif args.command == "backfill":
        db = EnergyDatabase()

        def _cb(msg: str, frac: float) -> None:
            print(f"[{int(frac * 100):3d}%] {msg}")

        res = run_backfill(
            days=args.days,
            db=db,
            include_regional=not args.no_regional,
            progress_cb=_cb,
        )
        if args.checkpoint:
            db.checkpoint_for_git()
        print(f"[{res['status'].upper()}] {res['details']}")

    elif args.command == "start":
        res = start_daemon(minute=args.minute)
        print(res["message"])

    elif args.command == "stop":
        res = stop_daemon()
        print(res["message"])

    elif args.command == "status":
        st = read_scheduler_status()
        db = EnergyDatabase()
        stats = db.get_db_stats()
        print("=== AUTOMATIZARE ORARA ===")
        print(f"Stare:        {'PORNITA (PID ' + str(st['pid']) + ')' if st['running'] else 'OPRITA'}")
        if st.get("last_run_local"):
            print(f"Ultima rulare: {st['last_run_local']} ({st.get('last_status')})")
        if st.get("next_run_local") and st["running"]:
            print(f"Urmatoarea:    {st['next_run_local']}")
        print(f"Log file:      {st['log_file']}")
        print("\n=== BAZA DE DATE SQLITE ===")
        print(f"Fisier DB:     {db.db_path}")
        print(f"Ore stocate:   {stats['total_hours']} (cu pret: {stats['hours_with_price']}, cu mix: {stats['hours_with_mix']}, cu CO2: {stats['hours_with_co2']})")
        print(f"Intervale 15m: {stats['total_15min_rows']}")
        print(f"Perioada:      {stats['min_date']} -> {stats['max_date']} (ultima ora: {stats['latest_ts_local']})")

    elif args.command == "recalculate":
        n = recalculate_all_emissions(eua_price_eur_t=args.eua)
        print(f"Recalculate {n} inregistrari orare cu factorii de emisie curenti.")

    elif args.command == "export":
        path = export_to_files(start_date=args.start, end_date=args.end, fmt=args.format)
        print(f"Export salvat la: {path}")

    elif args.command == "dashboard":
        app_path = PROJECT_ROOT / "streamlit_app.py"
        subprocess.run(
            [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(args.port)],
            cwd=str(PROJECT_ROOT),
            check=False,
        )


if __name__ == "__main__":
    main()
