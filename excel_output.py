"""
excel_output.py
---------------
Converts the AuditReport dict into a polished, multi-sheet Excel workbook.

Sheet layout
------------
  Summary              – population stats, test overview, overall assessment,
                         recommended follow-up actions
  Population Statistics– all pre-computed statistics injected into the agent
                         (population overview, distribution analysis, percentile
                         reference table, quick-scan signals)
  Cross-Test           – cross-test observations + multi-test journal matrix
  T1 … T5              – per-test: parameters, rationale, key findings, risk stats,
                         complete "All Flagged Lines" table (risk-score ordered)

Changes from v2
---------------
* risk_score column added to every "All Flagged Lines" table; high scores are
  highlighted with a gradient (green → yellow → red).
* New "Population Statistics" sheet renders the structured data from
  data_store.get_raw_data_context() for full transparency and reproducibility.
* nonstandard_in_sample → nonstandard_flagged (schema rename).
* Cross-test journal detection reads _flagged_cache (full populations).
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
_ORANGE_DARK = "833C00"
_ORANGE_PALE = "FCE4D6"
_GREEN_DARK  = "375623"
_GREEN_PALE  = "E2EFDA"
_WHITE       = "FFFFFF"
_ROW_ALT     = "F2F7FB"
_RISK_HIGH   = "FFCCCC"
_RISK_MED    = "FFE8CC"
_RISK_LOW    = "CCFFCC"
_RISK_COLORS = {"High": _RISK_HIGH, "Medium": _RISK_MED, "Low": _RISK_LOW}

# Risk-score heat colours (low → high)
_SCORE_BINS = [
    (0.80, "FF4444"),   # ≥ 0.80  deep red
    (0.65, "FF8C00"),   # ≥ 0.65  orange
    (0.50, "FFD700"),   # ≥ 0.50  amber
    (0.35, "ADFF2F"),   # ≥ 0.35  yellow-green
    (0.00, "C6EFCE"),   # < 0.35  pale green
]

_PRIORITY_COLS = [
    "risk_score",                          # ← NEW: show first after journal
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


def _score_fill(score) -> PatternFill:
    """Return a fill colour based on a numeric risk score (0–1+)."""
    try:
        v = float(score)
    except (TypeError, ValueError):
        return _fill(_WHITE)
    for threshold, hex_col in _SCORE_BINS:
        if v >= threshold:
            return _fill(hex_col)
    return _fill(_SCORE_BINS[-1][1])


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

    def kv_row(self, key: str, value, highlight: bool = False) -> None:
        ws = self.ws
        kc = ws.cell(self.row, 1, key)
        kc.font      = _font(bold=True, size=10)
        kc.fill      = _fill(_BLUE_PALE)
        kc.alignment = _align()
        kc.border    = _thin_border()

        vc = ws.cell(self.row, 2, str(value) if value is not None else "")
        vc.font      = _font(size=10)
        vc.fill      = _fill(_GREEN_PALE) if highlight else _fill(_WHITE)
        vc.alignment = _align()
        vc.border    = _thin_border()
        if self.NCOLS > 2:
            ws.merge_cells(
                start_row=self.row, start_column=2,
                end_row=self.row, end_column=self.NCOLS,
            )
        self.row += 1

    def table(self, records: list[dict],
              freeze: bool = False,
              header_bg: str = _BLUE_DARK,
              even_bg: str = _ROW_ALT,
              score_col: str | None = None) -> None:
        """Write a list-of-dicts as a formatted table.

        score_col: if given, cells in that column receive heat-map fills.
        """
        if not records:
            self.text_block("(no records)", height=18)
            return

        df = pd.DataFrame(records)
        ordered = [c for c in _PRIORITY_COLS if c in df.columns]
        rest    = [c for c in df.columns if c not in ordered]
        df = df[ordered + rest]

        ws = self.ws

        col_index = {col: ci + 1 for ci, col in enumerate(df.columns)}

        for ci, col in enumerate(df.columns, 1):
            c = ws.cell(self.row, ci, col)
            c.font      = _font(bold=True, size=9, color=_WHITE)
            c.fill      = _fill(header_bg)
            c.alignment = _align(h="center", v="center")
            c.border    = _thin_border()
        self.row += 1

        if freeze:
            ws.freeze_panes = ws.cell(self.row, 1)

        score_ci = col_index.get(score_col) if score_col else None

        for i, (_, row_data) in enumerate(df.iterrows()):
            default_bg = _fill(even_bg if i % 2 == 0 else _WHITE)
            for ci, (col, val) in enumerate(zip(df.columns, row_data), 1):
                c = ws.cell(self.row, ci, val)
                c.font      = _font(size=9)
                c.alignment = _align()
                c.border    = _thin_border()
                # Heat-map fill for score column; default fill otherwise
                if score_col and col == score_col:
                    c.fill = _score_fill(val)
                    c.font = _font(size=9, bold=True)
                else:
                    c.fill = default_bg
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
    hdrs = ["Test", "Name", "Flagged Lines", "Nonstandard Flagged",
            "Flagged Rate %", "Risk Level", "Key Findings (excerpt)"]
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
            t.get("nonstandard_flagged"),
            f"{t.get('flagged_rate_pct', 0):.2f}%",
            risk,
            (t.get("key_findings") or "")[:1000],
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

    for col, w in zip("ABCDEFGH", [8, 30, 14, 22, 14, 12, 14, 44]):
        ws.column_dimensions[col].width = w


def _build_population_statistics_sheet(ws, raw_ctx: dict) -> None:
    """
    Renders the full pre-computed statistics that were injected into the
    agent system prompt — giving auditors complete transparency into how
    thresholds were derived.
    """
    sh = _Sheet(ws, "Population Statistics")
    sh.NCOLS = 12

    # ── Title ─────────────────────────────────────────────────────────────
    _set_merged(
        ws, sh.row, 1, 12,
        "PRE-COMPUTED POPULATION STATISTICS  (injected into agent system prompt)",
        font=_font(bold=True, size=13, color=_WHITE),
        fill=_fill(_GREEN_DARK),
        alignment=_align(h="left", v="center"),
    )
    ws.row_dimensions[sh.row].height = 28
    sh.row += 1
    sh.blank()

    # ── Section 1: Population Overview ────────────────────────────────────
    sh.section_header("1 — Population Overview", size=11, bg=_BLUE_DARK)
    pop = raw_ctx.get("population", {})
    kv_pairs = [
        ("Total Journal Lines",          f"{pop.get('total_lines', 0):,}"),
        ("Unique Journal Numbers",        f"{pop.get('unique_journals', 0):,}"),
        ("Unique Account Numbers",        f"{pop.get('unique_accounts', 0):,}"),
        ("Unique Users",                  f"{pop.get('unique_users', 0):,}"),
        ("Fiscal Periods",                str(pop.get("fiscal_periods", []))),
        ("Standard Lines",
         f"{pop.get('standard_lines', 0):,}  ({pop.get('standard_pct', 0)}%)"),
        ("Nonstandard Lines",
         f"{pop.get('nonstandard_lines', 0):,}  ({pop.get('nonstandard_pct', 0)}%)"),
        ("Total Absolute Amount",         f"{pop.get('total_abs_amount', 0):>,.2f}"),
        ("Mean Line Amount",              f"{pop.get('mean_line_amount', 0):>,.2f}"),
        ("Median Line Amount",            f"{pop.get('median_line_amount', 0):>,.2f}"),
    ]
    for k, v in kv_pairs:
        sh.kv_row(k, v)
    sh.blank()

    # ── Section 2: Distribution Analysis ──────────────────────────────────
    sh.section_header("2 — Distribution Analysis (IQR-Based Threshold Guidance)", size=11, bg=_BLUE_DARK)

    dist_hdrs = [
        "Series (Audit Use)", "N", "Shape", "Skewness", "CV",
        "Mean", "Median", "Q1", "Q3", "IQR",
        "Data Min", "Data Max",
        "Mild Threshold", "Mild Flag %",
        "Extreme Threshold", "Extreme Flag %",
        "RECOMMENDED START", "Rationale",
    ]
    for ci, h in enumerate(dist_hdrs, 1):
        c = ws.cell(sh.row, ci, h)
        c.font      = _font(bold=True, size=9, color=_WHITE)
        c.fill      = _fill(_BLUE_MID)
        c.alignment = _align(h="center", v="center")
        c.border    = _thin_border()
    ws.row_dimensions[sh.row].height = 30
    sh.row += 1

    def _fmt_n(v):
        try:
            return f"{v:,.2f}"
        except Exception:
            return str(v)

    for i, d in enumerate(raw_ctx.get("distributions", [])):
        bg = _fill(_ROW_ALT if i % 2 == 0 else _WHITE)
        is_recommended_col = 16  # 1-indexed position of "RECOMMENDED START"
        row_vals = [
            d.get("label", ""),
            d.get("n", ""),
            d.get("shape", ""),
            _fmt_n(d.get("skewness", "")),
            _fmt_n(d.get("cv", "")),
            _fmt_n(d.get("mean", "")),
            _fmt_n(d.get("median", "")),
            _fmt_n(d.get("q1", "")),
            _fmt_n(d.get("q3", "")),
            _fmt_n(d.get("iqr", "")),
            _fmt_n(d.get("data_min", "")),
            _fmt_n(d.get("data_max", "")),
            _fmt_n(d.get("mild_outlier_threshold", "")),
            f"{d.get('flagged_rate_at_mild_pct', '')}%",
            _fmt_n(d.get("extreme_outlier_threshold", "")),
            f"{d.get('flagged_rate_at_extreme_pct', '')}%",
            _fmt_n(d.get("recommended_starting_threshold", "")),
            d.get("threshold_rationale", ""),
        ]
        for ci, val in enumerate(row_vals, 1):
            c = ws.cell(sh.row, ci, val)
            c.font      = _font(size=9)
            c.alignment = _align()
            c.border    = _thin_border()
            # Highlight the recommended column
            if ci == 17:
                c.fill = _fill(_GREEN_PALE)
                c.font = _font(size=9, bold=True, color=_GREEN_DARK)
            else:
                c.fill = bg
        ws.row_dimensions[sh.row].height = 32
        sh.row += 1

    sh.blank()

    # ── Section 3: Percentile Reference Table ─────────────────────────────
    sh.section_header("3 — Percentile Reference Table", size=11, bg=_BLUE_DARK)

    pct = raw_ctx.get("percentiles", {})
    ps  = pct.get("percentiles", [])

    pct_hdrs = [
        "Percentile",
        "Line Amount  [T2/T4]",
        "JE+Acct Gross  [T1/T3]",
        "User Max-Side  [T5]",
        "Lines per Account  [T3]",
        "Unique JEs per User  [T5]",
    ]
    for ci, h in enumerate(pct_hdrs, 1):
        c = ws.cell(sh.row, ci, h)
        c.font      = _font(bold=True, size=9, color=_WHITE)
        c.fill      = _fill(_BLUE_MID)
        c.alignment = _align(h="center", v="center")
        c.border    = _thin_border()
    ws.row_dimensions[sh.row].height = 28
    sh.row += 1

    # Highlight p90 and p95 rows (common threshold anchors)
    highlight_ps = {90, 95, 99}

    for idx, p in enumerate(ps):
        bg_hex = _ORANGE_PALE if p in highlight_ps else (_ROW_ALT if idx % 2 == 0 else _WHITE)
        row_vals = [
            f"p{p}",
            f"{pct.get('line_amounts',     [0]*len(ps))[idx]:>,.2f}",
            f"{pct.get('je_acct_amounts',  [0]*len(ps))[idx]:>,.2f}",
            f"{pct.get('user_max_amounts', [0]*len(ps))[idx]:>,.2f}",
            f"{pct.get('acct_line_counts', [0]*len(ps))[idx]:>,.2f}",
            f"{pct.get('user_je_counts',   [0]*len(ps))[idx]:>,.2f}",
        ]
        for ci, val in enumerate(row_vals, 1):
            c = ws.cell(sh.row, ci, val)
            c.font      = _font(size=9, bold=(p in highlight_ps))
            c.fill      = _fill(bg_hex)
            c.alignment = _align(h="right" if ci > 1 else "left")
            c.border    = _thin_border()
        ws.row_dimensions[sh.row].height = 20
        sh.row += 1

    sh.blank()

    # ── Section 4: Quick Scan ─────────────────────────────────────────────
    sh.section_header("4 — Quick Scan: Test Relevance Signals", size=11, bg=_BLUE_DARK)

    qs = raw_ctx.get("quick_scan", {})
    quick_rows = [
        ("Test", "Signal", "Count", "% of Population", "Audit Implication"),
        ("T2 – Recurring Digits",
         "Lines with ≥ 3 identical trailing digits",
         f"{qs.get('t2_recur_gte3', 0):,}",
         f"{qs.get('t2_recur_gte3_pct', 0):.1f}%",
         "< 0.5%: low signal, consider skipping"),
        ("T2 – Recurring Digits",
         "Lines with ≥ 4 identical trailing digits",
         f"{qs.get('t2_recur_gte4', 0):,}",
         f"{qs.get('t2_recur_gte4_pct', 0):.1f}%",
         "Use recurrence=4 if ≥3 flags > 200 lines"),
        ("T4 – Round Amounts",
         "Lines divisible by 1,000",
         f"{qs.get('t4_div_1k', 0):,}",
         f"{qs.get('t4_div_1k_pct', 0):.1f}%",
         "0 lines: skip T4 entirely"),
        ("T4 – Round Amounts",
         "Lines divisible by 10,000",
         f"{qs.get('t4_div_10k', 0):,}",
         f"{qs.get('t4_div_10k_pct', 0):.1f}%",
         "Tighten to 10k+ if 1k flags > 500 lines"),
        ("T4 – Round Amounts",
         "Lines divisible by 100,000",
         f"{qs.get('t4_div_100k', 0):,}",
         f"{qs.get('t4_div_100k_pct', 0):.1f}%",
         ""),
        ("T4 – Round Amounts",
         "Lines divisible by 1,000,000",
         f"{qs.get('t4_div_1m', 0):,}",
         f"{qs.get('t4_div_1m_pct', 0):.1f}%",
         ""),
        ("T5 – User Rarity",
         "Total unique users in population",
         f"{qs.get('t5_total_users', 0):,}",
         "—",
         "≤ 5 users: T5 may flag entire population — use users_of_interest carefully"),
        ("T3 – Seldom-Used Accounts",
         "Total unique accounts in population",
         f"{qs.get('t3_total_accounts', 0):,}",
         "—",
         "High count: expect many seldom-used accounts; calibrate max_line_count via p10"),
    ]

    for i, row_vals in enumerate(quick_rows):
        is_header = (i == 0)
        bg_hex = _BLUE_MID if is_header else (_ROW_ALT if i % 2 == 0 else _WHITE)
        for ci, val in enumerate(row_vals, 1):
            c = ws.cell(sh.row, ci, val)
            c.font      = _font(bold=is_header, size=9,
                                color=_WHITE if is_header else "000000")
            c.fill      = _fill(bg_hex)
            c.alignment = _align()
            c.border    = _thin_border()
        ws.row_dimensions[sh.row].height = 22 if is_header else 28
        sh.row += 1

    _auto_col_widths(ws, max_width=60)


def _build_cross_test_sheet(ws, report: dict, flagged_cache: dict) -> None:
    sh = _Sheet(ws, "Cross-Test")
    sh.NCOLS = 6

    sh.section_header("Cross-Test Observations", size=13)
    sh.blank()
    sh.text_block(report.get("cross_test_observations"), height=120)
    sh.blank()

    all_signals: list[str] = []
    for t in report.get("tests", []):
        sigs = t.get("anomaly_signals") or []
        for sig in sigs:
            if "also flagged by" in sig.lower() or "cross-test" in sig.lower():
                all_signals.append(f"[{t.get('test_id', '?')}] {sig}")

    if all_signals:
        sh.section_header("Cross-Test Anomaly Signals (from test summaries)", size=11, bg=_BLUE_MID)
        for sig in all_signals:
            sh.text_block(f"• {sig}", height=22)
        sh.blank()

    j2tests: dict[str, list[str]] = {}
    for tid, records in flagged_cache.items():
        for rec in records:
            jn = str(rec.get("journal_number", ""))
            if jn:
                j2tests.setdefault(jn, []).append(tid)

    j2tests = {jn: sorted(set(ts)) for jn, ts in j2tests.items()}
    multi   = {jn: ts for jn, ts in j2tests.items() if len(ts) > 1}

    if multi:
        sh.section_header(
            f"Journal Entries in Multiple Test Flagged Populations  ({len(multi)} found)",
            size=11,
        )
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
        sh.text_block(
            "No journal entries appeared in multiple test flagged populations.",
            height=22,
        )

    for col, w in zip("ABCDEF", [20, 30, 12, 12, 12, 12]):
        ws.column_dimensions[col].width = w


def _build_test_sheet(ws, test: dict, all_flagged: list[dict] | None) -> None:
    tid  = test.get("test_id", "T?")
    risk = test.get("risk_level", "Low")

    sh = _Sheet(ws, tid)
    sh.NCOLS = 14   # wider to accommodate risk_score + extra test columns

    title = f"{tid} – {test.get('test_name', '')}   │   Risk: {risk}"
    _set_merged(
        ws, sh.row, 1, 14, title,
        font=_font(bold=True, size=13, color=_WHITE),
        fill=_fill(_BLUE_DARK),
        alignment=_align(h="left", v="center"),
    )
    ws.row_dimensions[sh.row].height = 30
    sh.row += 1
    sh.blank()

    sh.section_header("Parameters", size=11)
    for k, v in test.get("parameters_chosen", {}).items():
        sh.kv_row(k, v)
    sh.blank()

    sh.section_header("Parameter Rationale", size=11)
    sh.text_block(test.get("parameter_rationale"), height=65)
    sh.blank()

    sh.section_header("Key Findings", size=11)
    sh.text_block(test.get("key_findings"), height=90)

    signals = test.get("anomaly_signals") or []
    if signals:
        sh.section_header("Anomaly Signals (pre-computed)", size=11, bg=_BLUE_MID)
        for sig in signals:
            sh.text_block(f"• {sig}", height=22)
        sh.blank()

    stats_text = (
        f"Total Flagged Lines: {test.get('flagged_total', 'N/A')}   │   "
        f"Nonstandard Flagged: {test.get('nonstandard_flagged', 'N/A')}   │   "
        f"Flagged Rate: {test.get('flagged_rate_pct', 'N/A')}%   │   "
        f"Risk Level: {risk}"
    )
    _set_merged(
        ws, sh.row, 1, 14, stats_text,
        font=_font(bold=True, size=10),
        fill=_fill(_RISK_COLORS.get(risk, _WHITE)),
        alignment=_align(h="left", v="center"),
    )
    ws.row_dimensions[sh.row].height = 22
    sh.row += 1
    sh.blank()

    # ── Risk Score Legend ─────────────────────────────────────────────────
    sh.section_header("Risk Score Legend", size=10, bg=_BLUE_MID)
    legend = [
        ("≥ 0.80", "FF4444", "Very High – immediate review priority"),
        ("≥ 0.65", "FF8C00", "High"),
        ("≥ 0.50", "FFD700", "Medium-High"),
        ("≥ 0.35", "ADFF2F", "Medium"),
        (" < 0.35", "C6EFCE", "Lower"),
    ]
    for score_label, hex_col, meaning in legend:
        c1 = ws.cell(sh.row, 1, score_label)
        c1.font      = _font(bold=True, size=9)
        c1.fill      = _fill(hex_col)
        c1.alignment = _align(h="center")
        c1.border    = _thin_border()
        c2 = ws.cell(sh.row, 2, meaning)
        c2.font      = _font(size=9)
        c2.fill      = _fill(_WHITE)
        c2.alignment = _align()
        c2.border    = _thin_border()
        ws.row_dimensions[sh.row].height = 16
        sh.row += 1
    sh.blank()

    # ── All Flagged Lines ─────────────────────────────────────────────────
    total_flagged = len(all_flagged) if all_flagged else 0
    sh.section_header(
        f"All Flagged Lines – Risk Score Ordered  ({total_flagged:,} total lines)",
        size=11,
        bg=_ORANGE_DARK,
    )
    if all_flagged:
        sh.table(
            all_flagged,
            freeze=False,
            header_bg=_ORANGE_DARK,
            even_bg=_ORANGE_PALE,
            score_col="risk_score",     # ← heat-map the risk_score column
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

    Sheets produced
    ---------------
    Summary              – overall narrative and test overview table
    Population Statistics– all pre-computed statistics (distributions,
                           percentiles, quick-scan) for full transparency
    Cross-Test           – cross-test observations and multi-flag journal matrix
    T1 … T5              – per-test details + risk-score-ordered flagged lines

    Reads tools.tests._flagged_cache for the flagged populations and
    data_store.get_raw_data_context() for the statistics sheet.
    Must be called after the agent run so both caches are populated.
    """
    from tools.tests import _flagged_cache
    import data_store as _ds

    out_path = Path(out_path)
    if out_path.suffix.lower() != ".xlsx":
        out_path = out_path.with_suffix(".xlsx")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    wb.remove(wb.active)

    _build_summary_sheet(wb.create_sheet("Summary"), report)

    raw_ctx = _ds.get_raw_data_context()
    if raw_ctx:
        _build_population_statistics_sheet(wb.create_sheet("Population Statistics"), raw_ctx)

    _build_cross_test_sheet(wb.create_sheet("Cross-Test"), report, _flagged_cache)

    for test in report.get("tests", []):
        tid         = test.get("test_id", "T?")
        all_flagged = _flagged_cache.get(tid)
        _build_test_sheet(wb.create_sheet(tid), test, all_flagged)

    wb.save(out_path)
    return out_path