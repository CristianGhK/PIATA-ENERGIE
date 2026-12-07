#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src:${PYTHONPATH:-}"

CMD="${1:-help}"
shift || true

case "$CMD" in
  start)
    .venv/bin/sen-monitor start "$@"
    ;;
  stop)
    .venv/bin/sen-monitor stop
    ;;
  status)
    .venv/bin/sen-monitor status
    ;;
  collect)
    .venv/bin/sen-monitor collect "$@"
    ;;
  backfill)
    .venv/bin/sen-monitor backfill "$@"
    ;;
  export)
    .venv/bin/sen-monitor export "$@"
    ;;
  dashboard)
    .venv/bin/sen-monitor dashboard "$@"
    ;;
  *)
    echo "Utilizare: ./control.sh {start|stop|status|collect|backfill --days 90|export|dashboard}"
    ;;
esac
