#!/usr/bin/env bash
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src:${PYTHONPATH:-}"
exec .venv/bin/sen-monitor dashboard
