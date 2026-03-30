"""
data_store.py
-------------
Singleton that holds the loaded, enriched DataFrames for the audit session.
All tool functions read from here – no file I/O after initial load.

Schema assumptions
------------------
journal_entry_data  columns:
    journal_number, transaction_type, is_standard, account_number,
    net_amount_gc, userid_entered, fiscal_period, date_effective, date_posted

chart_of_accounts   columns:
    account_number, financial_statement_category, financial_statement_type,
    financial_statement_line, account_description

Notes
-----
* is_standard  – boolean (True = standard, False = nonstandard)
* financial_statement_category – one of: Assets, Equity, Revenue, Expenses, Liabilities
* financial_statement_line     – more granular line (e.g. "Retained Earnings", …)
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path

# ---------------------------------------------------------------------------
# Module-level singletons
# ---------------------------------------------------------------------------
_je: pd.DataFrame | None = None
_coa: pd.DataFrame | None = None
_merged: pd.DataFrame | None = None


# ---------------------------------------------------------------------------
# Public API – load
# ---------------------------------------------------------------------------

def load_data(je_path: str | Path, coa_path: str | Path) -> None:
    """
    Load journal entry and chart-of-accounts CSVs into memory.
    Must be called once before any tool function is invoked.
    """
    global _je, _coa, _merged

    _je = pd.read_csv(je_path)
    _coa = pd.read_csv(coa_path)

    _je["is_standard"]    = _je["is_standard"].astype(str)
    _je["net_amount_gc"]  = pd.to_numeric(_je["net_amount_gc"], errors="coerce").fillna(0.0)
    _je["date_effective"] = pd.to_datetime(_je["date_effective"], format="%m/%d/%Y", errors="coerce")
    _je["date_posted"]    = pd.to_datetime(_je["date_posted"],    format="%m/%d/%Y", errors="coerce")
    _je["userid_entered"] = _je["userid_entered"].astype(str)

    _merged = _je.merge(_coa, on="account_number", how="left", suffixes=("", "_coa"))

    for col in ["financial_statement_category", "financial_statement_type",
                "financial_statement_line", "account_description"]:
        if col not in _merged.columns:
            _merged[col] = "Unknown"
        else:
            _merged[col] = _merged[col].fillna("Unknown")

    _merged["abs_amount"] = _merged["net_amount_gc"].abs()


def get_je() -> pd.DataFrame:
    if _je is None:
        raise RuntimeError("Data not loaded. Call load_data() first.")
    return _je.copy()


def get_coa() -> pd.DataFrame:
    if _coa is None:
        raise RuntimeError("Data not loaded. Call load_data() first.")
    return _coa.copy()


def get_merged() -> pd.DataFrame:
    if _merged is None:
        raise RuntimeError("Data not loaded. Call load_data() first.")
    return _merged.copy()


def is_loaded() -> bool:
    return _merged is not None


# ---------------------------------------------------------------------------
# Data context builder – injected directly into the agent system prompt
# ---------------------------------------------------------------------------

def _pct(series: pd.Series, p: int) -> float:
    vals = series.dropna()
    return round(float(np.percentile(vals, p)), 2) if len(vals) > 0 else 0.0


def _fmt(v: float) -> str:
    """Format a number with commas, no decimals."""
    return f"{v:,.0f}"


def compute_data_context() -> str:
    """
    Build a concise, pre-formatted statistical summary of the journal entry
    population.  The result is injected directly into the agent system prompt
    so the agent can set test thresholds without making extra tool calls.

    Call this after load_data().
    """
    df = get_merged()

    total      = len(df)
    std_n      = int((df["is_standard"] == "S").sum())
    nonstd_n   = int((df["is_standard"] == "N").sum())
    pct_ns     = round(nonstd_n / total * 100, 1) if total else 0.0

    abs_all    = df["abs_amount"]
    abs_std    = df[df["is_standard"] == "S"]["abs_amount"]
    abs_ns     = df[df["is_standard"] == "N"]["abs_amount"]

    ps = [5, 10, 25, 50, 75, 90, 95, 99]

    # Amount table
    amt_lines = []
    amt_lines.append(f"  {'':6}  {'ALL':>14}  {'STANDARD':>14}  {'NONSTANDARD':>14}")
    for p in ps:
        amt_lines.append(
            f"  p{p:<4}  {_fmt(_pct(abs_all, p)):>14}  "
            f"{_fmt(_pct(abs_std, p)):>14}  "
            f"{_fmt(_pct(abs_ns,  p)):>14}"
        )
    amt_lines.append(
        f"  {'max':<6}  {_fmt(float(abs_all.max()) if len(abs_all) else 0):>14}  "
        f"{_fmt(float(abs_std.max()) if len(abs_std) else 0):>14}  "
        f"{_fmt(float(abs_ns.max()) if len(abs_ns) else 0):>14}"
    )

    # Account line count percentiles (T3)
    acct_counts = df.groupby("account_number")["journal_number"].count()
    acct_pcts   = {p: int(_pct(acct_counts, p)) for p in ps}
    acct_line   = "  " + "  |  ".join(f"p{p}: {acct_pcts[p]:,}" for p in ps)

    # User entry count percentiles (T5) – separate for standard / nonstandard
    nonstd_user = (
        df[df["is_standard"] == "N"]
        .groupby("userid_entered")["journal_number"].nunique()
    )
    std_user = (
        df[df["is_standard"] == "S"]
        .groupby("userid_entered")["journal_number"].nunique()
    )

    def _user_line(s: pd.Series) -> str:
        if len(s) == 0:
            return "  (no data)"
        return "  " + "  |  ".join(f"p{p}: {int(_pct(s, p))}" for p in ps)

    # Fiscal periods
    periods = sorted(df["fiscal_period"].dropna().unique().tolist())

    lines = [
        "╔══════════════════════════════════════════════════════════════════╗",
        "║  PRE-COMPUTED DATA CONTEXT  (use these stats to set thresholds) ║",
        "╚══════════════════════════════════════════════════════════════════╝",
        "",
        "POPULATION",
        f"  Lines          : {total:,}",
        f"  Unique journals : {df['journal_number'].nunique():,}",
        f"  Unique accounts : {df['account_number'].nunique():,}",
        f"  Unique users    : {df['userid_entered'].nunique():,}",
        f"  Date range      : {df['date_effective'].min().date()} → {df['date_effective'].max().date()}",
        f"  Fiscal periods  : {periods}",
        f"  Standard lines  : {std_n:,}  ({100 - pct_ns:.1f}%)",
        f"  Nonstandard     : {nonstd_n:,}  ({pct_ns}%)",
        f"  Total abs amount: {_fmt(float(abs_all.sum()))}",
        "",
        "AMOUNT DISTRIBUTION (absolute values) – use for all min_amount thresholds",
        *amt_lines,
        "",
        "ACCOUNT LINE COUNTS – p10 is your T3 seldom-used threshold",
        acct_line,
        "",
        "USER ENTRY COUNTS (unique journal count per user) – p10 is your T5 threshold",
        "  Nonstandard entries:",
        _user_line(nonstd_user),
        "  Standard entries:",
        _user_line(std_user),
        "",
        "══════════════════════════════════════════════════════════════════",
    ]

    return "\n".join(lines)