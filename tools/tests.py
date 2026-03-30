"""
tools/tests.py
--------------
The five Journal Entry audit test functions, implemented as agent tools.

Each function mirrors the exact logic described in the Omnia|Cortex JE
specification and returns a sample of flagged records sized for auditor
review (not the full population – we are building a RISK SAMPLE).

Design principles
-----------------
* No threshold is hard-coded.  The agent decides every parameter after
  exploring the data with the summary tools.
* Each function returns the flagged total AND a capped sample so the agent
  can reason about the results and the auditor can action them.
* The sample includes BOTH nonstandard and standard entries; nonstandard
  entries are ranked first (higher inherent risk), then by descending amount.
* The full flagged population (all lines, not just the sample) is stored in
  _flagged_cache so excel_output.py can write every flagged line to the
  workbook without ballooning the agent's context window.
* Helper columns explaining WHY a line was flagged are always included.
"""

from __future__ import annotations

import re
from typing import Literal

import numpy as np
import pandas as pd
from agents import function_tool

import data_store

# ---------------------------------------------------------------------------
# Module-level cache: full flagged DataFrames, written here, read by
# excel_output.py to populate the "All Flagged Lines" table on each test tab.
# Keys are test IDs: "T1" … "T5".
# ---------------------------------------------------------------------------
_flagged_cache: dict[str, list[dict]] = {}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_AUDIT_COLS = [
    "journal_number", "transaction_type", "is_standard", "account_number",
    "account_description", "financial_statement_category",
    "financial_statement_line", "net_amount_gc", "userid_entered",
    "fiscal_period", "date_effective", "date_posted",
]


def _safe_cols(df: pd.DataFrame, extra: list[str] | None = None) -> pd.DataFrame:
    """Return only audit-standard columns plus any test-specific extras."""
    cols = [c for c in _AUDIT_COLS if c in df.columns]
    if extra:
        cols += [c for c in extra if c in df.columns and c not in cols]
    return df[cols]


def _top_sample(df: pd.DataFrame, sample_size: int) -> pd.DataFrame:
    """
    Risk-ranked sample that includes BOTH nonstandard and standard entries.

    Ranking order:
      1. Nonstandard entries first  (higher inherent risk)
      2. Within each tier, descending absolute amount

    The sample is capped at sample_size rows.  Nonstandard entries fill the
    front of the sample; standard entries backfill remaining slots –
    ensuring auditors always see high-risk nonstandard lines while still
    retaining standard-entry coverage.
    """
    ns = (
        df[df["is_standard"] != "S"]
        .sort_values("abs_amount", ascending=False)
    )
    st = (
        df[df["is_standard"] == "S"]
        .sort_values("abs_amount", ascending=False)
    )
    return pd.concat([ns, st], ignore_index=True).head(sample_size)


def _to_records(df: pd.DataFrame) -> list[dict]:
    """Serialise a DataFrame to a JSON-safe list of dicts."""
    out = df.copy()
    for col in out.select_dtypes(include=["datetime64[ns]", "datetime64[ns, UTC]"]):
        out[col] = out[col].dt.strftime("%Y-%m-%d")
    return out.where(out.notna(), None).to_dict(orient="records")


# ---------------------------------------------------------------------------
# Test 1 – Entries Made to Unusual Accounts
# ---------------------------------------------------------------------------

@function_tool
def run_test1_unusual_accounts(
    keywords: list[str],
    min_amount: float,
    sample_size: int,
    account_numbers: list[str] | None = None,
    entry_type: Literal["all", "standard", "nonstandard"] = "all",
) -> dict:
    """
    TEST 1 – Entries Made to Unusual Accounts.

    Flags journal entries posted to accounts whose descriptions contain the
    specified keywords OR whose account numbers appear in the explicit list.
    Within each journal entry + account combination, the net debit or credit
    amount must exceed min_amount to be flagged.

    Args:
        keywords        : list of keywords to search in account_description
                          (use get_account_description_survey to find which
                           keywords are present in this dataset)
        min_amount      : absolute amount threshold; choose based on
                          get_amount_statistics() – e.g. p75 or p90
        sample_size     : max records returned in sample (recommend 20–30)
        account_numbers : optional explicit list of account numbers to flag
        entry_type      : filter to "standard", "nonstandard", or "all"

    Returns dict with flagged_count, sample, and risk_summary.
    """
    df = data_store.get_merged()

    if entry_type == "standard":
        df = df[df["is_standard"] == "S"]
    elif entry_type == "nonstandard":
        df = df[df["is_standard"] == "N"]

    desc_lower = df["account_description"].str.lower().fillna("")

    kw_pattern = "|".join(re.escape(kw.lower()) for kw in keywords) if keywords else None
    kw_mask    = desc_lower.str.contains(kw_pattern, regex=True) if kw_pattern else pd.Series(False, index=df.index)
    acct_mask  = df["account_number"].isin(account_numbers) if account_numbers else pd.Series(False, index=df.index)

    df_unusual = df[kw_mask | acct_mask].copy()

    grp        = df_unusual.groupby(["journal_number", "account_number"])
    debit_sum  = grp.apply(lambda g: g[g["net_amount_gc"] > 0]["net_amount_gc"].sum())
    credit_sum = grp.apply(lambda g: g[g["net_amount_gc"] < 0]["net_amount_gc"].abs().sum())
    max_side   = pd.concat([debit_sum, credit_sum], axis=1).max(axis=1)

    flagged_je_acct = max_side[max_side >= min_amount].reset_index()[["journal_number", "account_number"]]
    flagged = df_unusual.merge(flagged_je_acct, on=["journal_number", "account_number"], how="inner").copy()
    flagged["abs_amount"] = flagged["net_amount_gc"].abs()

    def _matched_kws(desc: str) -> str:
        d    = desc.lower()
        hits = [kw for kw in keywords if kw.lower() in d]
        return ", ".join(hits) if hits else "account_number_match"

    flagged["flag_reason"] = flagged["account_description"].apply(_matched_kws)

    # Cache full flagged population for Excel output
    _flagged_cache["T1"] = _to_records(_safe_cols(flagged, extra=["abs_amount", "flag_reason"]))

    sample     = _top_sample(flagged, sample_size)
    sample_out = _safe_cols(sample, extra=["abs_amount", "flag_reason"])

    return {
        "test": "T1 – Entries Made to Unusual Accounts",
        "parameters": {
            "keywords": keywords,
            "account_numbers": account_numbers or [],
            "min_amount": min_amount,
            "entry_type": entry_type,
        },
        "flagged_total_lines":      int(len(flagged)),
        "flagged_unique_journals":  int(flagged["journal_number"].nunique()),
        "flagged_unique_accounts":  int(flagged["account_number"].nunique()),
        "flagged_total_abs_amount": round(float(flagged["abs_amount"].sum()), 2),
        "sample_size_returned":     int(len(sample_out)),
        "sample":                   _to_records(sample_out),
    }


# ---------------------------------------------------------------------------
# Test 2 – Entries with Recurring Ending Digits
# ---------------------------------------------------------------------------

def _count_recurring_end_digits(amount: float) -> tuple[int, str]:
    """
    Count how many times the last non-zero digit repeats consecutively at
    the END of the integer part of the amount (decimal places excluded).

    Examples:
        8888.76  → integer "8888"  → (4, '8')
        88.88    → integer "88"    → (2, '8')
        1234.00  → integer "1234"  → (1, '4')
    """
    integer_str = str(int(abs(amount)))
    if not integer_str or integer_str == "0":
        return 0, "0"
    last_digit = integer_str[-1]
    if last_digit == "0":
        return 0, "0"
    count = 0
    for ch in reversed(integer_str):
        if ch == last_digit:
            count += 1
        else:
            break
    return count, last_digit


@function_tool
def run_test2_recurring_ending_digits(
    min_recurrence: int,
    min_amount: float,
    sample_size: int,
) -> dict:
    """
    TEST 2 – Entries with Recurring Ending Digits.

    Flags journal entry lines whose INTEGER portion (decimal places excluded)
    ends in the same digit repeated at least min_recurrence times, AND whose
    absolute amount exceeds min_amount.

    Example: min_recurrence=3 flags 888.xx, 5555.xx, 77777.xx etc.
    Note: trailing zeros are excluded (covered by Test 4 – Round Amounts).

    Args:
        min_recurrence : minimum consecutive repetitions required (3 or 4)
        min_amount     : absolute amount threshold (e.g. p50 or p75)
        sample_size    : max records returned in sample (recommend 20–30)
    """
    df = data_store.get_merged().copy()

    results = df["net_amount_gc"].apply(
        lambda x: pd.Series(_count_recurring_end_digits(x),
                             index=["recurrence_count", "recurring_digit"])
    )
    df["recurrence_count"] = results["recurrence_count"].astype(int)
    df["recurring_digit"]  = results["recurring_digit"]

    flagged = df[
        (df["recurrence_count"] >= min_recurrence) &
        (df["abs_amount"] >= min_amount)
    ].copy()

    digit_breakdown = (
        flagged.groupby("recurring_digit")
        .agg(line_count=("journal_number", "count"),
             total_abs_amount=("abs_amount", "sum"))
        .round(2)
        .to_dict(orient="index")
    )

    # Cache full flagged population for Excel output
    _flagged_cache["T2"] = _to_records(
        _safe_cols(flagged, extra=["abs_amount", "recurrence_count", "recurring_digit"])
    )

    sample     = _top_sample(flagged, sample_size)
    sample_out = _safe_cols(sample, extra=["abs_amount", "recurrence_count", "recurring_digit"])

    return {
        "test": "T2 – Entries with Recurring Ending Digits",
        "parameters": {
            "min_recurrence": min_recurrence,
            "min_amount": min_amount,
        },
        "flagged_total_lines":      int(len(flagged)),
        "flagged_unique_journals":  int(flagged["journal_number"].nunique()),
        "flagged_total_abs_amount": round(float(flagged["abs_amount"].sum()), 2),
        "breakdown_by_recurring_digit": digit_breakdown,
        "sample_size_returned":    int(len(sample_out)),
        "sample":                  _to_records(sample_out),
    }


# ---------------------------------------------------------------------------
# Test 3 – Entries Made to Seldom-Used Accounts
# ---------------------------------------------------------------------------

@function_tool
def run_test3_seldom_used_accounts(
    max_line_count: int,
    min_amount: float,
    sample_size: int,
) -> dict:
    """
    TEST 3 – Entries Made to Seldom-Used Accounts.

    Identifies accounts with fewer than max_line_count total journal lines
    across the ENTIRE period (including all entry types).  Within each
    journal entry, the larger of total debits or total credits posted to the
    seldom-used account must exceed min_amount.

    Args:
        max_line_count : accounts with strictly fewer lines than this are
                         'seldom used'; set near p10 of account line counts
        min_amount     : JE+account debit or credit threshold (p75)
        sample_size    : max records returned in sample (recommend 20–30)
    """
    df = data_store.get_merged()

    account_line_counts = (
        df.groupby("account_number")["journal_number"]
        .count()
        .rename("total_lines_in_period")
        .reset_index()
    )

    seldom_accounts = account_line_counts[
        account_line_counts["total_lines_in_period"] < max_line_count
    ]["account_number"].tolist()

    df_seldom = df[df["account_number"].isin(seldom_accounts)].copy()

    def _max_side(g: pd.DataFrame) -> float:
        debit  = g[g["net_amount_gc"] > 0]["net_amount_gc"].sum()
        credit = g[g["net_amount_gc"] < 0]["net_amount_gc"].abs().sum()
        return max(debit, credit)

    je_acct_max = (
        df_seldom.groupby(["journal_number", "account_number"])
        .apply(_max_side)
        .rename("max_side_amount")
        .reset_index()
    )

    flagged_je_acct = je_acct_max[je_acct_max["max_side_amount"] >= min_amount][
        ["journal_number", "account_number"]
    ]

    flagged = df_seldom.merge(flagged_je_acct, on=["journal_number", "account_number"], how="inner").copy()
    flagged = flagged.merge(account_line_counts, on="account_number", how="left")
    flagged["abs_amount"] = flagged["net_amount_gc"].abs()

    acct_summary = (
        flagged.groupby(["account_number", "account_description",
                         "financial_statement_category", "total_lines_in_period"])
        .agg(flagged_lines=("journal_number", "count"),
             total_abs_amount=("abs_amount", "sum"))
        .reset_index()
        .sort_values("total_abs_amount", ascending=False)
        .head(10)
        .round(2)
        .to_dict(orient="records")
    )

    # Cache full flagged population for Excel output
    _flagged_cache["T3"] = _to_records(
        _safe_cols(flagged, extra=["abs_amount", "total_lines_in_period"])
    )

    sample     = _top_sample(flagged, sample_size)
    sample_out = _safe_cols(sample, extra=["abs_amount", "total_lines_in_period"])

    return {
        "test": "T3 – Entries Made to Seldom-Used Accounts",
        "parameters": {
            "max_line_count": max_line_count,
            "min_amount": min_amount,
        },
        "seldom_used_account_count":  len(seldom_accounts),
        "flagged_total_lines":        int(len(flagged)),
        "flagged_unique_journals":    int(flagged["journal_number"].nunique()),
        "flagged_total_abs_amount":   round(float(flagged["abs_amount"].sum()), 2),
        "top_flagged_accounts":       acct_summary,
        "sample_size_returned":       int(len(sample_out)),
        "sample":                     _to_records(sample_out),
    }


# ---------------------------------------------------------------------------
# Test 4 – Entries with Round Amounts
# ---------------------------------------------------------------------------

_ROUND_LEVELS: list[tuple[str, float]] = [
    ("1,000,000", 1_000_000.0),
    ("100,000",   100_000.0),
    ("10,000",    10_000.0),
    ("1,000",     1_000.0),
]


@function_tool
def run_test4_round_amounts(
    min_divisor: float,
    min_amount: float,
    sample_size: int,
) -> dict:
    """
    TEST 4 – Entries with Round Dollar Amounts.

    Flags journal entry lines whose absolute amount is evenly divisible by
    min_divisor (or a higher power of 10) AND exceeds min_amount.

    Hierarchical flagging: a line divisible by 1,000,000 is flagged only as
    '1,000,000' – NOT also as '100,000', '10,000', etc.

    Args:
        min_divisor : smallest round level – one of 1000, 10000, 100000, 1000000.
                      Start with 1000; step up to 10000 if results > 200.
        min_amount  : absolute amount threshold (p90)
        sample_size : max records returned in sample (recommend 20–30)
    """
    active_levels = [(label, div) for label, div in _ROUND_LEVELS if div >= min_divisor]
    if not active_levels:
        return {
            "error": f"min_divisor {min_divisor} is not a valid round level. "
                     "Choose one of: 1000, 10000, 100000, 1000000."
        }

    df = data_store.get_merged().copy()
    df = df[df["abs_amount"] >= min_amount]

    df["round_level"] = None
    for label, div in active_levels:
        unassigned = df["round_level"].isna()
        divisible  = (df["abs_amount"] % div == 0)
        df.loc[unassigned & divisible, "round_level"] = label

    flagged = df[df["round_level"].notna()].copy()

    level_breakdown = (
        flagged.groupby("round_level")
        .agg(
            line_count=("journal_number", "count"),
            total_abs_amount=("abs_amount", "sum"),
            nonstandard_count=("is_standard", lambda x: int((x != "S").sum()))
        )
        .round(2)
        .to_dict(orient="index")
    )

    # Cache full flagged population for Excel output
    _flagged_cache["T4"] = _to_records(
        _safe_cols(flagged, extra=["abs_amount", "round_level"])
    )

    sample     = _top_sample(flagged, sample_size)
    sample_out = _safe_cols(sample, extra=["abs_amount", "round_level"])

    return {
        "test": "T4 – Entries with Round Amounts",
        "parameters": {
            "min_divisor": min_divisor,
            "min_amount": min_amount,
            "levels_applied": [lbl for lbl, _ in active_levels],
        },
        "flagged_total_lines":      int(len(flagged)),
        "flagged_unique_journals":  int(flagged["journal_number"].nunique()),
        "flagged_total_abs_amount": round(float(flagged["abs_amount"].sum()), 2),
        "breakdown_by_round_level": level_breakdown,
        "sample_size_returned":     int(len(sample_out)),
        "sample":                   _to_records(sample_out),
    }


# ---------------------------------------------------------------------------
# Test 5 – Users with Few Postings or Users of Interest
# ---------------------------------------------------------------------------

@function_tool
def run_test5_few_postings_users(
    max_nonstandard_entries: int,
    max_standard_entries: int,
    min_amount: float,
    sample_size: int,
    users_of_interest: list[str] | None = None,
) -> dict:
    """
    TEST 5 – Users with Few Postings or Users of Interest.

    Flags entries by users who:
      (a) Posted fewer than max_nonstandard_entries nonstandard entries, OR
      (b) Posted fewer than max_standard_entries standard entries, AND
          the greater of their total debit or credit postings exceeds min_amount.
    PLUS all entries by any user explicitly listed in users_of_interest
    (regardless of volume or amount).

    Per spec, case-variant user IDs are treated as DISTINCT users.

    Args:
        max_nonstandard_entries : flag users below this nonstandard count (p10)
        max_standard_entries    : flag users below this standard count (p10)
        min_amount              : user's max(total debits, total credits) threshold (p90)
        sample_size             : max records returned in sample (recommend 20–30)
        users_of_interest       : optional explicit user IDs to always flag
    """
    df = data_store.get_merged()

    nonstandard_counts = (
        df[df["is_standard"] == "N"]
        .groupby("userid_entered")["journal_number"]
        .nunique()
        .rename("nonstandard_entry_count")
    )
    standard_counts = (
        df[df["is_standard"] == "S"]
        .groupby("userid_entered")["journal_number"]
        .nunique()
        .rename("standard_entry_count")
    )

    user_summary = pd.concat([nonstandard_counts, standard_counts], axis=1).fillna(0)
    user_summary["nonstandard_entry_count"] = user_summary["nonstandard_entry_count"].astype(int)
    user_summary["standard_entry_count"]    = user_summary["standard_entry_count"].astype(int)
    user_summary = user_summary.reset_index()

    few_posting_users = user_summary[
        (user_summary["nonstandard_entry_count"] < max_nonstandard_entries) |
        (user_summary["standard_entry_count"]    < max_standard_entries)
    ]["userid_entered"].tolist()

    fp_entries     = df[df["userid_entered"].isin(few_posting_users)].copy()
    debit_by_user  = fp_entries[fp_entries["net_amount_gc"] > 0].groupby("userid_entered")["net_amount_gc"].sum()
    credit_by_user = (
        fp_entries[fp_entries["net_amount_gc"] < 0]["net_amount_gc"]
        .abs()
        .groupby(fp_entries[fp_entries["net_amount_gc"] < 0]["userid_entered"])
        .sum()
    )
    max_by_user = pd.concat([debit_by_user, credit_by_user], axis=1).max(axis=1).rename("max_side")
    qualifying_fp_users = max_by_user[max_by_user >= min_amount].index.tolist()

    uoi_users: list[str] = []
    if users_of_interest:
        all_users = df["userid_entered"].unique()
        for uoi in users_of_interest:
            matches = [u for u in all_users if u.lower() == uoi.lower()]
            uoi_users.extend(matches)
        uoi_users = list(set(uoi_users))

    all_flagged_users = list(set(qualifying_fp_users) | set(uoi_users))
    flagged = df[df["userid_entered"].isin(all_flagged_users)].copy()
    flagged["abs_amount"] = flagged["net_amount_gc"].abs()

    uoi_set = set(uoi_users)
    fp_set  = set(qualifying_fp_users)

    def _flag_reason(uid: str) -> str:
        reasons = []
        if uid in fp_set:  reasons.append("few_postings")
        if uid in uoi_set: reasons.append("user_of_interest")
        return " + ".join(reasons) if reasons else "unknown"

    flagged["flag_reason"] = flagged["userid_entered"].apply(_flag_reason)

    user_level = (
        flagged.groupby(["userid_entered", "flag_reason"])
        .agg(
            lines=("journal_number", "count"),
            unique_entries=("journal_number", "nunique"),
            nonstandard_lines=("is_standard", lambda x: int((x != "S").sum())),
            total_abs_amount=("abs_amount", "sum"),
        )
        .reset_index()
        .sort_values("total_abs_amount", ascending=False)
        .round(2)
        .to_dict(orient="records")
    )
    for row in user_level:
        uid = row["userid_entered"]
        match = user_summary[user_summary["userid_entered"] == uid]
        row["nonstandard_entry_count"] = int(match["nonstandard_entry_count"].values[0]) if len(match) else 0
        row["standard_entry_count"]    = int(match["standard_entry_count"].values[0])    if len(match) else 0

    # Cache full flagged population for Excel output
    _flagged_cache["T5"] = _to_records(
        _safe_cols(flagged, extra=["abs_amount", "flag_reason"])
    )

    sample     = _top_sample(flagged, sample_size)
    sample_out = _safe_cols(sample, extra=["abs_amount", "flag_reason"])

    return {
        "test": "T5 – Users with Few Postings or Users of Interest",
        "parameters": {
            "max_nonstandard_entries": max_nonstandard_entries,
            "max_standard_entries":    max_standard_entries,
            "min_amount":              min_amount,
            "users_of_interest":       users_of_interest or [],
        },
        "flagged_user_count":         len(all_flagged_users),
        "few_posting_users":          len(qualifying_fp_users),
        "users_of_interest_matched":  len(uoi_users),
        "flagged_total_lines":        int(len(flagged)),
        "flagged_unique_journals":    int(flagged["journal_number"].nunique()),
        "flagged_total_abs_amount":   round(float(flagged["abs_amount"].sum()), 2),
        "user_level_summary":         user_level,
        "sample_size_returned":       int(len(sample_out)),
        "sample":                     _to_records(sample_out),
    }