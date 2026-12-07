"""Export avansat in Excel (.xlsx cu foi multiple formatate) si CSV."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .analytics import compute_capture_prices, simulate_bess_arbitrage
from .config import EXPORTS_DIR, load_emission_factors
from .database import EnergyDatabase


def _style_worksheet(ws) -> None:
    header_fill = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 12
        for row_idx in range(1, min(ws.max_row + 1, 200)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, min(len(str(val)) + 3, 34))
        ws.column_dimensions[col_letter].width = max_len


def build_excel_bytes(
    hourly_df: pd.DataFrame,
    daily_df: pd.DataFrame | None = None,
) -> bytes:
    """Genereaza un raport Excel complet (.xlsx) in memorie cu foi multiple."""
    buf = BytesIO()
    export_hourly = hourly_df.drop(columns=["ts_utc_dt", "ts_local_dt"], errors="ignore").copy()
    capture_df = compute_capture_prices(hourly_df)
    bess_df, _ = simulate_bess_arbitrage(hourly_df)
    factors = load_emission_factors()

    factors_rows = []
    direct = factors["direct_scope2_g_per_kwh"]
    lca = factors["lifecycle_lca_g_per_kwh"]
    for src in direct:
        factors_rows.append(
            {
                "Sursa": src,
                "Direct Scope 2 / ANRE (g CO2e/kWh)": direct[src],
                "Lifecycle IPCC LCA (g CO2e/kWh)": lca.get(src),
            }
        )
    factors_df = pd.DataFrame(factors_rows)

    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        if daily_df is not None and not daily_df.empty:
            daily_df.to_excel(writer, sheet_name="Sumar_Zilnic", index=False)
        export_hourly.to_excel(writer, sheet_name="Date_Orare_SEN_PZU", index=False)
        if not capture_df.empty:
            capture_df.to_excel(writer, sheet_name="Capture_Price", index=False)
        if not bess_df.empty:
            bess_df.to_excel(writer, sheet_name="Arbitraj_BESS_2h", index=False)
        factors_df.to_excel(writer, sheet_name="Factori_CO2e", index=False)

        for sheet in writer.sheets.values():
            _style_worksheet(sheet)

    return buf.getvalue()


def export_to_files(
    db: EnergyDatabase | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    fmt: str = "xlsx",
    output_dir: Path | None = None,
) -> Path:
    """Exporta datele din baza de date pe disc (CSV sau Excel multi-sheet)."""
    db = db or EnergyDatabase()
    out_dir = output_dir or EXPORTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    hourly_df = db.load_hourly_df(start_date=start_date, end_date=end_date)
    daily_df = db.load_daily_summary_df(start_date=start_date, end_date=end_date)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")

    if fmt.lower() == "csv":
        out_path = out_dir / f"sen_pzu_orare_{stamp}.csv"
        hourly_df.drop(columns=["ts_utc_dt", "ts_local_dt"], errors="ignore").to_csv(
            out_path, index=False, encoding="utf-8-sig"
        )
        return out_path

    out_path = out_dir / f"raport_sen_pzu_{stamp}.xlsx"
    xlsx_bytes = build_excel_bytes(hourly_df, daily_df)
    out_path.write_bytes(xlsx_bytes)
    return out_path
