"""Compatibilitate: redirectioneaza catre entrypoint-ul principal streamlit_app.py."""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), run_name="__main__")
