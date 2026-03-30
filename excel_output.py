"""
excel_output.py
---------------
Converts the AuditReport dict into a polished, multi-sheet Excel workbook
that is easy for the engagement team to navigate and action.

Sheet layout
------------
  Summary      – population stats, test overview table, overall assessment,
                 recommended follow-up actions
  Cross-Test   – cross-test observations + journal numbers flagged by 2+ tests
  T1 … T5      – per-test: parameters, rationale, key findings, risk stats,
                complete "All Flagged Lines" table
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# ---------------------------------------------------------------------------
# Colour / style constants
# ---------------------------------------------------------------------------
_BLUE_DARK   = "1F4E79"
_BLUE_MID    = "2E75B6"
_BLUE_PALE   = "DEEAF1"
_ORANGE_DARK = "833C00"   # header for "All Flagged Lines" table
_ORANGE_PALE = "FCE4D6"   # alternating row in flagged table
_WHITE       = "FFFFFF"
_ROW_ALT     = "F2F7FB"
_RISK_HIGH   = "FFCCCC"
_RISK_MED    = "FFE8CC"
_RISK_LOW    = "CCFFCC"
_RISK_COLORS = {"High": _RISK_HIGH, "Medium": _RISK_MED, "Low": _RISK_LOW}

_PRIORITY_COLS = [
    "journal_number", "is_standard", "account_number", "account_description",
    "net_amount_gc", "abs_amount", "userid_entered", "fiscal_period",
    "date_effective", "date_posted", "financial_statement_category",
    "financial_statement_line",
]


# ---------------------------------------------------------------------------
# Style helpers
# ---------------------------------------------------------------------------

def _font(bold: bool = False, size: int = 10, color: str = "000000") -> Font:
    return Font(name="Calibri", bold=bold, size=size, color=color)


def _fill(hex_color: str) -> PatternFill:
    return PatternFill("solid", fgColor=hex_color)


def _thin_border() -> Border:
    s = Side(style="thin", color="CCCCCC")
    return Border(left=s, right=s, top=s, bottom=s)


def _align(wrap: bool = True, h: str = "left", v: str = "top") -> Alignment:
    return Alignment(horizontal=h, vertical=v, wrap_text=wrap)


def _set_merged(ws, row: int, start_col: int, end_col: int, value,
                font: Font, fill: PatternFill | None = None,
                alignment: Alignment | None = None) -> None:
    c = ws.cell(row=row, column=start_col, value=value)
    c.font = font
    if fill:
        c.fill = fill
    if alignment:
        c.alignment = alignment
    if end_col > start_col:
        ws.merge_cells(
            start_row=row, start_column=start_col,
            end_row=row, end_column=end_col,
        )


def _auto_col_widths(ws, max_width: int = 55, min_width: int = 10) -> None:
    for col_cells in ws.columns:
        max_len = max(
            (len(str(c.value or "")) for c in col_cells),
            default=min_width,
        )
        ws.column_dimensions[
            get_column_letter(col_cells[0].column)
        ].width = min(max(max_len + 3, min_width), max_width)


# ---------------------------------------------------------------------------
# Reusable row writers
# ---------------------------------------------------------------------------

class _Sheet:
    NCOLS = 10

    def __init__(self, ws, title: str) -> None:
        ws.title = title
        ws.sheet_view.showGridLines = False
        self.ws = ws
        self.row = 1

    def blank(self, n: int = 1) -> None:
        self.row += n

    def section_header(self, text: str, size: int = 12,
                       bg: str = _BLUE_DARK) -> None:
        _set_merged(
            self.ws, self.row, 1, self.NCOLS, text,
            font=_font(bold=True, size=size, color=_WHITE),
            fill=_fill(bg),
            alignment=_align(h="left", v="center"),
        )
        self.ws.row_dimensions[self.row].height = 22
        self.row += 1

    def text_block(self, text: str | None, height: int = 60) -> None:
        _set_merged(
            self.ws, self.row, 1, self.NCOLS, text or "",
            font=_font(size=10),
            alignment=_align(h="left", v="top"),
        )
        self.ws.row_dimensions[self.row].height = height
        self.row += 1

    def kv_row(self, key: str, value) -> None:
        ws = self.ws
        kc = ws.cell(self.row, 1, key)
        kc.font      = _font(bold=True, size=10)
        kc.fill      = _fill(_BLUE_PALE)
        kc.alignment = _align()

        vc = ws.cell(self.row, 2, str(value) if value is not None else "")
        vc.font      = _font(size=10)
        vc.alignment = _align()
        if self.NCOLS > 2:
            ws.merge_cells(
                start_row=self.row, start_column=2,
                end_row=self.row, end_column=self.NCOLS,
            )
        self.row += 1

    def table(self, records: list[dict],
              freeze: bool = False,
              header_bg: str = _BLUE_DARK,
              even_bg: str = _ROW_ALT) -> None:
        """Write a list-of-dicts as a formatted table."""
        if not records:
            self.text_block("(no records)", height=18)
            return

        df = pd.DataFrame(records)
        ordered = [c for c in _PRIORITY_COLS if c in df.columns]
        rest    = [c for c in df.columns if c not in ordered]
        df = df[ordered + rest]

        ws = self.ws

        for ci, col in enumerate(df.columns, 1):
            c = ws.cell(self.row, ci, col)
            c.font      = _font(bold=True, size=9, color=_WHITE)
            c.fill      = _fill(header_bg)
            c.alignment = _align(h="center", v="center")
            c.border    = _thin_border()
        self.row += 1

        if freeze:
            ws.freeze_panes = ws.cell(self.row, 1)

        for i, (_, row_data) in enumerate(df.iterrows()):
            bg = _fill(even_bg if i % 2 == 0 else _WHITE)
            for ci, val in enumerate(row_data, 1):
                c = ws.cell(self.row, ci, val)
                c.font      = _font(size=9)
                c.fill      = bg
                c.alignment = _align()
                c.border    = _thin_border()
            ws.row_dimensions[self.row].height = 32
            self.row += 1


# ---------------------------------------------------------------------------
# Per-sheet builders
# ---------------------------------------------------------------------------

def _build_summary_sheet(ws, report: dict) -> None:
    sh = _Sheet(ws, "Summary")
    sh.NCOLS = 8

    _set_merged(
        ws, sh.row, 1, 8, "JOURNAL ENTRY AUDIT REPORT",
        font=_font(bold=True, size=16, color=_WHITE),
        fill=_fill(_BLUE_DARK),
        alignment=_align(h="center", v="center"),
    )
    ws.row_dimensions[sh.row].height = 35
    sh.row += 1
    sh.blank()

    sh.section_header("Population Summary")
    sh.text_block(report.get("population_summary"), height=80)
    sh.blank()

    sh.section_header("Data Insights & Threshold Rationale")
    sh.text_block(report.get("data_insights"), height=80)
    sh.blank()

    sh.section_header("Test Results Overview")
    hdrs = ["Test", "Name", "Flagged Lines", "Nonstandard in Sample",
            "Risk Level", "Key Findings (excerpt)"]
    for ci, h in enumerate(hdrs, 1):
        c = ws.cell(sh.row, ci, h)
        c.font      = _font(bold=True, size=10, color=_WHITE)
        c.fill      = _fill(_BLUE_MID)
        c.alignment = _align(h="center", v="center")
        c.border    = _thin_border()
    ws.row_dimensions[sh.row].height = 22
    sh.row += 1

    for t in report.get("tests", []):
        risk   = t.get("risk_level", "Low")
        bg     = _fill(_RISK_COLORS.get(risk, _WHITE))
        values = [
            t.get("test_id"),
            t.get("test_name"),
            t.get("flagged_total"),
            t.get("nonstandard_in_sample"),
            risk,
            (t.get("key_findings") or "")[:200],
        ]
        for ci, v in enumerate(values, 1):
            c = ws.cell(sh.row, ci, v)
            c.font      = _font(size=10)
            c.fill      = bg
            c.alignment = _align()
            c.border    = _thin_border()
        ws.row_dimensions[sh.row].height = 45
        sh.row += 1
    sh.blank()

    sh.section_header("Overall Risk Assessment")
    sh.text_block(report.get("overall_risk_assessment"), height=80)
    sh.blank()

    sh.section_header("Recommended Follow-Up Actions")
    for i, step in enumerate(report.get("recommended_follow_up", []), 1):
        sh.text_block(f"{i}.  {step}", height=35)

    for col, w in zip("ABCDEFGH", [8, 28, 14, 22, 12, 14, 14, 40]):
        ws.column_dimensions[col].width = w


def _build_cross_test_sheet(ws, report: dict) -> None:
    sh = _Sheet(ws, "Cross-Test")
    sh.NCOLS = 6

    sh.section_header("Cross-Test Observations", size=13)
    sh.blank()
    sh.text_block(report.get("cross_test_observations"), height=120)
    sh.blank()

    j2tests: dict[str, list[str]] = {}
    for t in report.get("tests", []):
        tid = t.get("test_id", "")
        for rec in t.get("sample_records", []):
            jn = str(rec.get("journal_number", ""))
            if jn:
                j2tests.setdefault(jn, []).append(tid)

    multi = {jn: ts for jn, ts in j2tests.items() if len(ts) > 1}

    if multi:
        sh.section_header(f"Journal Entries in Multiple Test Samples  ({len(multi)} found)")
        hdrs = ["Journal Number", "Tests Flagged In", "Flag Count"]
        for ci, h in enumerate(hdrs, 1):
            c = ws.cell(sh.row, ci, h)
            c.font      = _font(bold=True, size=10, color=_WHITE)
            c.fill      = _fill(_BLUE_DARK)
            c.alignment = _align(h="center", v="center")
            c.border    = _thin_border()
        sh.row += 1

        for jn, tests in sorted(multi.items(), key=lambda x: -len(x[1])):
            bg_hex = "FFDD99" if len(tests) >= 3 else "FFF5CC"
            bg = _fill(bg_hex)
            for ci, v in enumerate([jn, ", ".join(tests), len(tests)], 1):
                c = ws.cell(sh.row, ci, v)
                c.font      = _font(size=10)
                c.fill      = bg
                c.alignment = _align()
                c.border    = _thin_border()
            sh.row += 1
    else:
        sh.text_block("No journal entries appeared in multiple test samples.", height=22)

    for col, w in zip("ABCDEF", [20, 30, 12, 12, 12, 12]):
        ws.column_dimensions[col].width = w


def _build_test_sheet(ws, test: dict, all_flagged: list[dict] | None) -> None:
    tid  = test.get("test_id", "T?")
    risk = test.get("risk_level", "Low")

    sh = _Sheet(ws, tid)
    sh.NCOLS = 12

    # Title bar
    title = f"{tid} – {test.get('test_name', '')}   │   Risk: {risk}"
    _set_merged(
        ws, sh.row, 1, 12, title,
        font=_font(bold=True, size=13, color=_WHITE),
        fill=_fill(_BLUE_DARK),
        alignment=_align(h="left", v="center"),
    )
    ws.row_dimensions[sh.row].height = 30
    sh.row += 1
    sh.blank()

    # Parameters
    sh.section_header("Parameters", size=11)
    for k, v in test.get("parameters_chosen", {}).items():
        sh.kv_row(k, v)
    sh.blank()

    # Rationale
    sh.section_header("Parameter Rationale", size=11)
    sh.text_block(test.get("parameter_rationale"), height=65)
    sh.blank()

    # Key findings + headline stats
    sh.section_header("Key Findings", size=11)
    sh.text_block(test.get("key_findings"), height=70)

    stats_text = (
        f"Total Flagged Lines: {test.get('flagged_total', 'N/A')}   │   "
        f"Nonstandard in Sample: {test.get('nonstandard_in_sample', 'N/A')}   │   "
        f"Risk Level: {risk}"
    )
    _set_merged(
        ws, sh.row, 1, 12, stats_text,
        font=_font(bold=True, size=10),
        fill=_fill(_RISK_COLORS.get(risk, _WHITE)),
        alignment=_align(h="left", v="center"),
    )
    ws.row_dimensions[sh.row].height = 22
    sh.row += 1
    sh.blank()

    # ── All Flagged Lines (full population from cache) ────────────────────
    total_flagged = len(all_flagged) if all_flagged else 0
    sh.section_header(
        f"All Flagged Lines  ({total_flagged} total lines)",
        size=11,
        bg=_ORANGE_DARK,
    )
    if all_flagged:
        sh.table(
            all_flagged,
            freeze=False,
            header_bg=_ORANGE_DARK,
            even_bg=_ORANGE_PALE,
        )
    else:
        sh.text_block("(full flagged population not available)", height=22)

    _auto_col_widths(ws)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def write_audit_report_excel(report: dict, out_path: str | Path) -> Path:
    """
    Convert an AuditReport dict into a formatted, multi-sheet Excel workbook.

    Reads tools.tests._flagged_cache to populate the "All Flagged Lines"
    section on each test tab.  Must be called after the agent has run so the
    cache is populated.

    Args:
        report   : AuditReport.model_dump() output
        out_path : destination file path (.xlsx extension added if missing)

    Returns:
        Path of the saved workbook.
    """
    # Import here to avoid circular imports at module load; cache is populated
    # by the tool functions during the agent run.
    from tools.tests import _flagged_cache

    out_path = Path(out_path)
    if out_path.suffix.lower() != ".xlsx":
        out_path = out_path.with_suffix(".xlsx")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    wb.remove(wb.active)

    _build_summary_sheet(wb.create_sheet("Summary"), report)
    _build_cross_test_sheet(wb.create_sheet("Cross-Test"), report)

    for test in report.get("tests", []):
        tid          = test.get("test_id", "T?")
        all_flagged  = _flagged_cache.get(tid)          # full population or None
        _build_test_sheet(wb.create_sheet(tid), test, all_flagged)

    wb.save(out_path)
    return out_path