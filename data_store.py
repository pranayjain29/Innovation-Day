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

Changes (v2)
------------
* compute_data_context() now includes a DISTRIBUTION ANALYSIS section with:
    - Distribution shape characterisation (uniform, right-skewed, bimodal, etc.)
    - IQR-based outlier thresholds (Q3+1.5×IQR and Q3+3×IQR)
    - Estimated flagged rates AT those thresholds
    - A recommended starting threshold per distribution type
  This replaces the brittle "use p90" instructions in the system prompt.
  The agent converges iteratively on a 1–5% flagged rate from here.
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
_raw_context_cache: dict | None = None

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

def get_raw_data_context() -> dict | None:
    """
    Returns the structured statistics dict populated by the most recent call
    to compute_data_context().  Returns None if not yet called.
    Keys: population, distributions, percentiles, quick_scan
    """
    return _raw_context_cache

# ---------------------------------------------------------------------------
# Distribution analysis helper
# ---------------------------------------------------------------------------

def _characterize_distribution(series: pd.Series, label: str, target_side: Literal["high", "low"] = "high") -> dict:
    """
    Characterize the distribution shape and return thresholds.
    - 'high': For identifying large amounts/outliers (T1, T2, T4, T5-Amt).
    - 'low': For identifying seldom-used entities (T3, T5-Count).
    """
    vals = series.dropna()
    n = len(vals)
    if n < 1:
        return {"label": label, "shape": "insufficient_data", "n": n}

    # Basic Stats
    q1 = float(np.percentile(vals, 25))
    q3 = float(np.percentile(vals, 75))
    p10 = float(np.percentile(vals, 10))
    p95 = float(np.percentile(vals, 95))
    p99 = float(np.percentile(vals, 99))
    data_min = float(vals.min())
    data_max = float(vals.max())
    iqr = q3 - q1
    median = float(np.median(vals))
    mean = float(vals.mean())
    std = float(vals.std())
    skew = float(vals.skew()) if hasattr(vals, "skew") else 0.0
    cv = std / mean if mean > 0 else 0.0

    if target_side == "high":
        # Standard Tukey Outliers for High Amounts
        mild_thr = q3 + 1.5 * iqr
        extreme_thr = q3 + 3.0 * iqr
        recommendation = mild_thr
        
        if abs(skew) < 0.4 and 0.40 <= cv <= 0.75:
            shape = "approximately_uniform"
            recommendation = extreme_thr
            rationale = "Uniform distribution detected; using extreme threshold to avoid over-flagging."
        elif skew > 0.8:
            shape = "right_skewed"
            rationale = f"Right-skewed (skew={skew:.2f}); mild outlier is appropriate."
        else:
            shape = "symmetric_or_other"
            rationale = "Standard high-side outlier detection applied."

        # Safety: ensure recommendation isn't off the charts
        if recommendation >= data_max:
            recommendation = p95
            rationale += " (Safety fallback to p95 applied)."

        rate_mild = round(float((vals > mild_thr).sum()) / n * 100, 1)
        rate_extreme = round(float((vals > extreme_thr).sum()) / n * 100, 1)

    else:
        # Lower-tail logic for Seldom-Used (T3, T5-Count)
        shape = "lower_tail_analysis"
        mild_thr = q1 - 1.5 * iqr
        extreme_thr = q1 - 3.0 * iqr
        
        # For "seldom used", we often care about the bottom 10th percentile or 
        # specific low frequencies (like 1 or 2 entries).
        recommendation = p10
        
        # Audit common sense: If the 10th percentile is the same as the median, 
        # the data is too dense; recommend the minimum.
        if recommendation >= median:
            recommendation = data_min

        if abs(skew) < 0.4 and 0.40 <= cv <= 0.75:
            shape = "approximately_uniform"
            recommendation = extreme_thr
            rationale = "Uniform distribution detected; use minimum extreme threshold to avoid over-flagging."
        elif skew > 0.8:
            shape = "right_skewed"
            rationale = f"Right-skewed (skew={skew:.2f}); use minimum extreme threshold to avoid over-flagging."
        else:
            shape = "symmetric_or_other"
            rationale = "Standard low-side outlier detection applied."

        rate_mild = round(float((vals <= mild_thr).sum()) / n * 100, 1)
        rate_extreme = round(float((vals <= extreme_thr).sum()) / n * 100, 1)
        rationale = f"Identifying 'seldom used' activity (bottom 10% <= {recommendation})."

    return {
        "label": label,
        "n": n,
        "shape": shape,
        "skewness": round(skew, 3),
        "cv": round(cv, 3),
        "mean": round(mean, 2),
        "median": round(median, 2),
        "q1": round(q1, 2),
        "q3": round(q3, 2),
        "iqr": round(iqr, 2),
        "mild_outlier_threshold": round(mild_thr, 2),
        "extreme_outlier_threshold": round(extreme_thr, 2),
        "flagged_rate_at_mild_pct": rate_mild,
        "flagged_rate_at_extreme_pct": rate_extreme,
        "recommended_starting_threshold": round(recommendation, 2),
        "threshold_rationale": rationale,
        "data_min": round(data_min, 2),
        "data_max": round(data_max, 2),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _pct(series: pd.Series, p: int) -> float:
    vals = series.dropna()
    return round(float(np.percentile(vals, p)), 2) if len(vals) > 0 else 0.0


def _fmt(v: float) -> str:
    """Format a number with commas, no decimals."""
    return f"{v:,.0f}"


def _fmt_dist(d: dict) -> str:
    """One-line summary of a distribution dict for the data context."""
    if d.get("shape") == "insufficient_data":
        return f"Insufficient data to characterize (n={d.get('n', 0)})"
    
    # Determine label based on context
    is_low = "seldom" in d.get("threshold_rationale", "").lower()
    m_label = "Q1-1.5xIQR" if is_low else "Q3+1.5xIQR"
    e_label = "Q1-3.0xIQR" if is_low else "Q3+3.0xIQR"
    
    return (
        f"shape={d['shape']} | "
        f"mild({m_label})={_fmt(d['mild_outlier_threshold'])} [{d['flagged_rate_at_mild_pct']}%] | "
        f"extreme({e_label})={_fmt(d['extreme_outlier_threshold'])} [{d['flagged_rate_at_extreme_pct']}%] | "
        f"RECOMMENDED={_fmt(d['recommended_starting_threshold'])}"
    )

# ---------------------------------------------------------------------------
# Data context builder – injected directly into the agent system prompt
# ---------------------------------------------------------------------------

def compute_data_context() -> str:
    """
    Builds the complete pre-computed data context.
    
    Includes:
    - Population overview & Fiscal periods
    - Quick scan for T2 (Recurring) and T4 (Round) relevance
    - IQR-based characterization for all amount/count distributions
    - Precise aggregation logic (T1/3: Gross, T5: Max)
    """
    global _raw_context_cache
    df = get_merged()
    total = len(df)
    std_mask = df["is_standard"] == "S"
    nonstd_mask = df["is_standard"] == "N"
    std_n = int(std_mask.sum())
    nonstd_n = int(nonstd_mask.sum())
    pct_ns = round(nonstd_n / total * 100, 1) if total else 0.0
    ps = [5, 10, 25, 50, 75, 90, 95, 99]

    # --- 1. AMOUNT AGGREGATIONS ---
    abs_all = df["abs_amount"]
    # T1/T3: Gross logic (abs DR + abs CR)
    amt_je_acct = df.groupby(["journal_number", "account_number"])["net_amount_gc"].apply(lambda x: x.abs().sum())
    
    # T5: Max side logic (max(sum DR, abs(sum CR)))
    # FIX: Sum first, then call abs() on the resulting Series
    dr_user = df[df["net_amount_gc"] > 0].groupby("userid_entered")["net_amount_gc"].sum()
    cr_user = df[df["net_amount_gc"] < 0].groupby("userid_entered")["net_amount_gc"].sum().abs()
    amt_user_max = pd.concat([dr_user, cr_user], axis=1).fillna(0).max(axis=1)

    # --- 2. COUNT AGGREGATIONS (Activity) ---
    counts_acct = df.groupby("account_number")["journal_number"].count()
    # counts_user_ns = df[nonstd_mask].groupby("userid_entered")["journal_number"].nunique()
    # counts_user_std = df[std_mask].groupby("userid_entered")["journal_number"].nunique()
    count_user = df.groupby("userid_entered")["journal_number"].nunique()

    # --- 3. DISTRIBUTION ANALYSES ---
    dist_all = _characterize_distribution(abs_all, "ALL amounts")
    dist_je_acct = _characterize_distribution(amt_je_acct, "JE+Acct Gross")
    dist_user_amt = _characterize_distribution(amt_user_max, "User Max-Side")
    dist_acct_cnt = _characterize_distribution(counts_acct, "Lines per Account", "low")
    dist_user_ns_cnt = _characterize_distribution(count_user, "NS Entries per User", "low")

    # --- 4. QUICK SCANS ---
    periods = sorted(df["fiscal_period"].dropna().unique().tolist())
    
    # T4 (Round)
    div_1k = int((abs_all[abs_all >= 1_000] % 1_000 == 0).sum())
    div_10k = int((abs_all[abs_all >= 1_000] % 10_000 == 0).sum())
    div_100k = int((abs_all[abs_all >= 1_000] % 100_000 == 0).sum())
    div_1m = int((abs_all[abs_all >= 1_000] % 1_000_000 == 0).sum())

    # T2 (Recurring)
    def _has_recur(x, n):
        s = str(int(abs(x)))
        if not s or s[-1] == "0": return False
        return sum(1 for c in reversed(s) if c == s[-1]) >= n
    
    recur_3 = int(df["net_amount_gc"].apply(lambda x: _has_recur(x, 3)).sum())
    recur_4 = int(df["net_amount_gc"].apply(lambda x: _has_recur(x, 4)).sum())

    # --- 5. PERCENTILES (extended) ---
    pct_rows = {
        "percentiles":       ps,
        "line_amounts":      [_pct(abs_all,     p) for p in ps],
        "je_acct_amounts":   [_pct(amt_je_acct, p) for p in ps],
        "user_max_amounts":  [_pct(amt_user_max, p) for p in ps],
        "acct_line_counts":  [_pct(counts_acct,  p) for p in ps],
        "user_je_counts":    [_pct(count_user,   p) for p in ps],
    }

    # ── Populate raw cache for Excel statistics sheet ─────────────────────
    _raw_context_cache = {
        "population": {
            "total_lines":        total,
            "unique_journals":    int(df["journal_number"].nunique()),
            "unique_accounts":    int(df["account_number"].nunique()),
            "unique_users":       int(df["userid_entered"].nunique()),
            "fiscal_periods":     periods,
            "standard_lines":     std_n,
            "standard_pct":       round(100 - pct_ns, 1),
            "nonstandard_lines":  nonstd_n,
            "nonstandard_pct":    pct_ns,
            "total_abs_amount":   float(abs_all.sum()),
            "mean_line_amount":   round(float(abs_all.mean()), 2),
            "median_line_amount": round(float(abs_all.median()), 2),
        },
        "distributions": [dist_all, dist_je_acct, dist_user_amt, dist_acct_cnt, dist_user_ns_cnt],
        "percentiles":   pct_rows,
        "quick_scan": {
            "t2_recur_gte3":     recur_3,
            "t2_recur_gte3_pct": round(recur_3 / total * 100, 1) if total else 0.0,
            "t2_recur_gte4":     recur_4,
            "t2_recur_gte4_pct": round(recur_4 / total * 100, 1) if total else 0.0,
            "t4_div_1k":         div_1k,
            "t4_div_1k_pct":     round(div_1k   / total * 100, 1) if total else 0.0,
            "t4_div_10k":        div_10k,
            "t4_div_10k_pct":    round(div_10k  / total * 100, 1) if total else 0.0,
            "t4_div_100k":       div_100k,
            "t4_div_100k_pct":   round(div_100k / total * 100, 1) if total else 0.0,
            "t4_div_1m":         div_1m,
            "t4_div_1m_pct":     round(div_1m   / total * 100, 1) if total else 0.0,
            "t5_total_users":    int(df["userid_entered"].nunique()),
            "t3_total_accounts": int(df["account_number"].nunique()),
        },
    }

    # --- 5. FORMATTING ---
    def _row_amt(p):
        return f"  p{p:<4}  {_fmt(_pct(abs_all, p)):>14}  {_fmt(_pct(amt_je_acct, p)):>14}  {_fmt(_pct(amt_user_max, p)):>14}"

    lines = [
        "╔══════════════════════════════════════════════════════════════════╗",
        "║   PRE-COMPUTED DATA CONTEXT (Thresholds & Hypotheses)            ║",
        "╚══════════════════════════════════════════════════════════════════╝",
        "",
        "POPULATION OVERVIEW",
        f"  Lines           : {total:,}",
        f"  Unique Journals : {df['journal_number'].nunique():,}",
        f"  Unique Accounts : {df['account_number'].nunique():,}",
        f"  Unique Users    : {df['userid_entered'].nunique():,}",
        f"  Fiscal Periods  : {periods}",
        f"  Standard Lines  : {std_n:,} ({100 - pct_ns:.1f}%)",
        f"  Nonstandard     : {nonstd_n:,} ({pct_ns}%)",
        f"  Total Abs Amount: {_fmt(float(abs_all.sum()))}",
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "DISTRIBUTION ANALYSIS (IQR Guidance)",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"  [T2/4] Line Amount    : {_fmt_dist(dist_all)}",
        f"  [T1/3] JE+Acct Gross  : {_fmt_dist(dist_je_acct)}",
        f"  [T5]   User Max-Side  : {_fmt_dist(dist_user_amt)}",
        f"  [T3]   Lines/Account  : {_fmt_dist(dist_acct_cnt)}",
        f"  [T5]   NS Entries/User: {_fmt_dist(dist_user_ns_cnt)}",
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "PERCENTILE REFERENCE TABLE",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"  {'':6}  {'Line (T2/4)':>14}  {'JE+Acct (T1/3)':>14}  {'User Max (T5)':>14}",
    ]
    for p in ps: lines.append(_row_amt(p))
    
    lines.extend([
        "",
        "QUICK SCAN - Test Relevance Signals",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"  T2 (Recurring)  - Recur >= 3: {recur_3:,} ({round(recur_3/total*100,1)}%) | Recur >= 4: {recur_4:,}",
        f"  T4 (Round)      - Div 1k: {div_1k:,} | 10k: {div_10k:,} | 100k: {div_100k:,} | 1m: {div_1m:,}",
        f"  T5 (User Rarity)- Total Users: {df['userid_entered'].nunique()}",
        f"  T3 (Seldom)     - Total Accounts: {df['account_number'].nunique()}",
        "══════════════════════════════════════════════════════════════════"
    ])

    return "\n".join(lines)