"""Serviciu de automatizare orara (daemon start/stop/status cu APScheduler).

Cat timp automatizarea este pornita:
  - Ruleaza o colectare imediata la pornire (inclusiv auto-backfill pe ultimele 2 zile pentru a acoperi eventuale ore lipsa).
  - Ruleaza automat la fiecare ora (minutul :05) pentru a prelua datele oficiale Transelectrica, OPCOM PZU,
    fluxurile regionale si a calcula automat emisiile CO2e in baza de date SQLite.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from typing import Any

from .collectors.orchestrator import run_live_collection
from .config import LOGS_DIR, PID_FILE, PROJECT_ROOT, RO_TZ, SCHEDULER_STATUS_FILE

LOG_FILE = LOGS_DIR / "scheduler.log"


def _setup_logging() -> logging.Logger:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("sen_monitor.scheduler")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(fh)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(sh)
    return logger


def _write_status(data: dict[str, Any]) -> None:
    SCHEDULER_STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with SCHEDULER_STATUS_FILE.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)


def read_scheduler_status() -> dict[str, Any]:
    """Returneaza starea curenta a automatizarii (running, pid, ultima rulare, urmatoarea rulare)."""
    pid: int | None = None
    running = False
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            os.kill(pid, 0)
            running = True
        except (ValueError, ProcessLookupError, PermissionError):
            running = False

    meta: dict[str, Any] = {}
    if SCHEDULER_STATUS_FILE.exists():
        try:
            meta = json.loads(SCHEDULER_STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    return {
        "running": running,
        "pid": pid if running else None,
        "log_file": str(LOG_FILE),
        **meta,
    }


def start_daemon(minute: int = 5) -> dict[str, Any]:
    """Porneste procesul daemon de automatizare orara in fundal."""
    st = read_scheduler_status()
    if st["running"]:
        return {"started": False, "message": f"Automatizarea ruleaza deja (PID {st['pid']}).", **st}

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    python_exe = sys.executable
    cmd = [python_exe, "-m", "sen_monitor.scheduler", "--run-loop", "--minute", str(minute)]

    log_fh = open(LOG_FILE, "a", encoding="utf-8")
    env = os.environ.copy()
    src_dir = str(PROJECT_ROOT / "src")
    env["PYTHONPATH"] = f"{src_dir}:{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=log_fh,
        stderr=log_fh,
        start_new_session=True,
    )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    time.sleep(0.8)
    new_st = read_scheduler_status()
    return {
        "started": new_st["running"],
        "message": (
            f"Automatizarea orara a fost pornita (PID {proc.pid}, colectare la minutul :{minute:02d} in fiecare ora)."
            if new_st["running"]
            else "Procesul nu a ramas activ — verifica logs/scheduler.log."
        ),
        **new_st,
    }


def stop_daemon() -> dict[str, Any]:
    """Opreste procesul daemon de automatizare orara."""
    st = read_scheduler_status()
    if not st["running"] or not st["pid"]:
        if PID_FILE.exists():
            PID_FILE.unlink(missing_ok=True)
        return {"stopped": True, "message": "Automatizarea era deja oprita."}

    pid = int(st["pid"])
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            time.sleep(0.15)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
        else:
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

    PID_FILE.unlink(missing_ok=True)
    _write_status(
        {
            **st,
            "running": False,
            "stopped_at_local": datetime.now(RO_TZ).isoformat(),
        }
    )
    return {"stopped": True, "message": f"Automatizarea (PID {pid}) a fost oprita."}


def run_scheduler_loop(minute: int = 5) -> None:
    """Bucla principala blocanta a scheduler-ului (rulata in procesul daemon)."""
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    logger = _setup_logging()
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    started_local = datetime.now(RO_TZ).isoformat()

    scheduler = BlockingScheduler(timezone=RO_TZ)

    def _job() -> None:
        now_str = datetime.now(RO_TZ).isoformat()
        logger.info("Pornire colectare automata orara...")
        try:
            res = run_live_collection(run_type="hourly", include_regional=True, lookback_days=2)
            logger.info("Colectare finalizata [%s]: %s", res["status"], res["details"])
            next_run = None
            jobs = scheduler.get_jobs()
            if jobs and jobs[0].next_run_time:
                next_run = jobs[0].next_run_time.isoformat()
            _write_status(
                {
                    "started_at_local": started_local,
                    "schedule_minute": minute,
                    "last_run_local": now_str,
                    "last_status": res["status"],
                    "last_records": res["records_upserted"],
                    "last_details": res["details"],
                    "next_run_local": next_run,
                }
            )
        except Exception as exc:
            logger.exception("Eroare in colectarea automata: %s", exc)
            _write_status(
                {
                    "started_at_local": started_local,
                    "schedule_minute": minute,
                    "last_run_local": now_str,
                    "last_status": "error",
                    "last_details": str(exc),
                }
            )

    def _handle_sigterm(signum, frame):
        logger.info("Semnal oprire (%s) primit. Inchidere scheduler...", signum)
        scheduler.shutdown(wait=False)
        PID_FILE.unlink(missing_ok=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGINT, _handle_sigterm)

    scheduler.add_job(
        _job,
        trigger=CronTrigger(minute=minute, timezone=RO_TZ),
        id="hourly_sen_pzu_collect",
        replace_existing=True,
        misfire_grace_time=1800,
    )

    logger.info("Scheduler SEN Monitor pornit (PID %s) — colectare la minutul :%02d.", os.getpid(), minute)
    # Rulam o colectare imediata la pornire ca baza de date sa fie la zi instant
    _job()
    scheduler.start()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Daemon scheduler orar SEN Monitor")
    parser.add_argument("--run-loop", action="store_true")
    parser.add_argument("--minute", type=int, default=5)
    args = parser.parse_args()
    if args.run_loop:
        run_scheduler_loop(minute=args.minute)
