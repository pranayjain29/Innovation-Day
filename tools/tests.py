"""
tools/tests.py
--------------
The five Journal Entry audit test functions, implemented as agent tools.

Design principles
-----------------
* No threshold is hard-coded. The agent decides every parameter after
  reading the pre-computed Data Context in its system prompt.

* TWO-TIER RETURN:
    - LLM tier  : compact pre-aggregated summary — pipe-delimited text strings
                  instead of nested dicts. The LLM gets patterns, not tables.
                  Estimated 60-70% token reduction vs. the previous version.
    - Excel tier: full flagged population (all lines, risk-scored and ordered)
                  stored in _flagged_cache, written to the workbook by
                  excel_output.py. The LLM never sees raw rows.

* INTELLIGENT SAMPLING:
    - Every flagged line is scored across four risk dimensions (amount
      percentile, entry type, fiscal-period proximity, user rarity) plus a
      cross-test corroboration bonus.
    - Audit sample drawn with diversity-aware greedy algorithm.
    - Adaptive sizing: warns if flagged rate > 20%.
"""

from __future__ import annotations

import re
from typing import Literal

import numpy as np
import pandas as pd
from agents import function_tool

import data_store

# ---------------------------------------------------------------------------
# Module-level cache
# Keys: "T1" … "T5"
# Values: list[dict] – ALL flagged lines, sorted by composite risk score desc.
#         Read by excel_output.py; never passed back to the LLM.
# ---------------------------------------------------------------------------
_flagged_cache: dict[str, list[dict]] = {}


# ---------------------------------------------------------------------------
# Audit-standard column set
# ---------------------------------------------------------------------------
_AUDIT_COLS = [
    "journal_number", "transaction_type", "is_standard", "account_number",
    "account_description", "financial_statement_category",
    "financial_statement_line", "net_amount_gc", "userid_entered",
    "fiscal_period", "date_effective", "date_posted",
]


def _safe_cols(df: pd.DataFrame, extra: list[str] | None = None) -> pd.DataFrame:
    cols = [c for c in _AUDIT_COLS if c in df.columns]
    if extra:
        cols += [c for c in extra if c in df.columns and c not in cols]
    return df[cols]


def _to_records(df: pd.DataFrame) -> list[dict]:
    out = df.copy()
    for col in out.select_dtypes(include=["datetime64[ns]", "datetime64[ns, UTC]"]):
        out[col] = out[col].dt.strftime("%Y-%m-%d")
    return out.where(out.notna(), None).to_dict(orient="records")


# ===========================================================================
# ── Intelligent sampling helpers ────────────────────────────────────────────
# ===========================================================================

def _compute_risk_scores(
    flagged: pd.DataFrame,
    population: pd.DataFrame,
    test_id: str,
) -> pd.Series:
    """
    Composite risk score per flagged line (0–1+).

    Components
    ----------
    amount_pct   35%  Percentile rank of abs_amount within the flagged set.
    entry_type   30%  1.0 = nonstandard, 0.5 = standard.
    period_risk  20%  1.0 for the latest fiscal period; linear decay earlier.
    user_rarity  15%  Inverse of the user's journal count in full population.

    Cross-test bonus: +0.10 per other test that already flagged the same journal
    (capped at +0.20).
    """
    idx    = flagged.index
    scores = pd.DataFrame(0.0, index=idx,
                          columns=["amount_pct", "entry_type",
                                   "period_risk", "user_rarity"])

    abs_vals = flagged["abs_amount"]
    if abs_vals.nunique() > 1:
        scores["amount_pct"] = abs_vals.rank(pct=True, method="average").values
    else:
        scores["amount_pct"] = 0.5

    scores["entry_type"] = (flagged["is_standard"] != "S").astype(float).values

    if "fiscal_period" in flagged.columns:
        fp = pd.to_numeric(flagged["fiscal_period"], errors="coerce")
        fp_min, fp_max = fp.min(), fp.max()
        if pd.notna(fp_min) and pd.notna(fp_max) and fp_max > fp_min:
            scores["period_risk"] = ((fp - fp_min) / (fp_max - fp_min)).values
        else:
            scores["period_risk"] = 0.5

    user_counts = population.groupby("userid_entered")["journal_number"].nunique()
    uc_min, uc_max = user_counts.min(), user_counts.max()
    if uc_max > uc_min:
        user_rarity = 1.0 - (user_counts - uc_min) / (uc_max - uc_min)
    else:
        user_rarity = pd.Series(0.5, index=user_counts.index)
    scores["user_rarity"] = (
        flagged["userid_entered"].map(user_rarity).fillna(0.5).values
    )

    W = {"amount_pct": 0.35, "entry_type": 0.30, "period_risk": 0.20, "user_rarity": 0.15}
    composite = pd.Series(
        sum(scores[k].values * w for k, w in W.items()),
        index=idx,
    )

    bonus = pd.Series(0.0, index=idx)
    for other_tid, other_records in _flagged_cache.items():
        if other_tid == test_id or not other_records:
            continue
        other_jns = {r.get("journal_number") for r in other_records if r.get("journal_number")}
        overlap   = flagged["journal_number"].isin(other_jns)
        bonus[overlap] += 0.10

    return composite + bonus.clip(upper=0.20)


def _diverse_sample(
    flagged: pd.DataFrame,
    scores: pd.Series,
    n: int,
) -> pd.DataFrame:
    """
    Greedy diversity-aware selection of n lines.
    Penalises repeated journal/user/account after each pick to ensure
    breadth over depth.
    """
    if n <= 0 or len(flagged) == 0:
        return flagged.head(0)

    n       = min(n, len(flagged))
    working = flagged.copy()
    working["_score"]   = scores.reindex(working.index).fillna(0.0)
    working["_penalty"] = 0.0
    selected: list = []

    for _ in range(n):
        if working.empty:
            break
        eff      = working["_score"] - working["_penalty"]
        best_idx = eff.idxmax()
        selected.append(best_idx)
        best     = working.loc[best_idx]

        jn   = best.get("journal_number")
        uid  = best.get("userid_entered")
        acct = best.get("account_number")

        working = working.drop(index=best_idx)

        if jn   is not None: working.loc[working["journal_number"]  == jn,   "_penalty"] += 0.40
        if uid  is not None: working.loc[working["userid_entered"]  == uid,  "_penalty"] += 0.25
        if acct is not None: working.loc[working["account_number"]  == acct, "_penalty"] += 0.20

    return flagged.loc[selected]


def _adaptive_sample_size(
    flagged_count: int,
    total_population: int,
    base_size: int = 25,
) -> tuple[int, str | None]:
    if total_population == 0 or flagged_count == 0:
        return 0, None

    rate = flagged_count / total_population

    if rate > 0.20:
        warning = (
            f"HIGH FLAGGED RATE: {rate:.1%} of population flagged "
            f"({flagged_count:,}/{total_population:,} lines). "
            "Thresholds may be too broad — consider tightening before relying on this sample."
        )
        return min(base_size, flagged_count), warning

    if rate < 0.01:
        note = (
            f"Low flagged rate ({rate:.2%}, {flagged_count:,} lines). "
            "Conservative thresholds — sample captures full flagged set."
        )
        return min(flagged_count, base_size), note

    return min(base_size, flagged_count), None


# ===========================================================================
# ── Compact summary builder (token-efficient) ────────────────────────────────
# ===========================================================================

def _build_flagged_summary(
    flagged: pd.DataFrame,
    total_population_size: int,
    test_id: str,
    extra_signals: list[str] | None = None,
) -> dict:
    if len(flagged) == 0:
        return {
            "flagged_total_lines": 0,
            "flagged_rate_pct":    0.0,
            "nonstandard_lines":   0,
            "nonstandard_pct":     0.0,
            "message":             "No lines met the flagging criteria for this test.",
            "anomaly_signals":     [],
        }

    total     = len(flagged)
    abs_amts  = flagged["abs_amount"]
    total_amt = float(abs_amts.sum())
    ns_mask   = flagged["is_standard"] != "S"
    ns_count  = int(ns_mask.sum())
    ns_pct    = round(ns_count / total * 100, 1)
    flagged_rate = round(total / total_population_size * 100, 2) if total_population_size else 0.0

    # ── NS amount split (folded into amount_profile) ──────────────────────
    ns_amt     = float(flagged.loc[ns_mask, "abs_amount"].sum()) if ns_count > 0 else 0.0
    ns_amt_pct = round(ns_amt / total_amt * 100, 1) if total_amt > 0 else 0.0

    amount_profile = (
        f"min={abs_amts.min():,.0f} | "
        f"median={abs_amts.median():,.0f} | "
        f"p90={float(abs_amts.quantile(0.9)):,.0f} | "
        f"max={abs_amts.max():,.0f} | "
        f"total={total_amt:,.0f} | "
        f"NS_amt={ns_amt_pct}%"
    )

    # ── Top journal concentration ─────────────────────────────────────────
    je_amts          = flagged.groupby("journal_number")["abs_amount"].sum()
    top_je_pct       = round(float(je_amts.max() / total_amt * 100), 1) if total_amt > 0 else 0.0
    top_je_id        = je_amts.idxmax() if len(je_amts) > 0 else None

    # ── FS category mix ───────────────────────────────────────────────────
    fs_category_summary = "n/a"
    if "financial_statement_category" in flagged.columns:
        fs_mix = (
            flagged.groupby("financial_statement_category")
            .size()
            .sort_values(ascending=False)
            .head(5)
        )
        fs_category_summary = " | ".join(
            f"{cat}:{n}({round(n / total * 100, 0):.0f}%)" for cat, n in fs_mix.items()
        )

    # ── Period summary ────────────────────────────────────────────────────
    last_fp         = None
    last_period_pct = 0.0
    period_summary  = "no fiscal_period data"

    if "fiscal_period" in flagged.columns:
        fp_numeric = pd.to_numeric(flagged["fiscal_period"], errors="coerce")
        last_fp    = fp_numeric.max()
        if pd.notna(last_fp):
            last_period_n   = int((fp_numeric == last_fp).sum())
            last_period_pct = round(last_period_n / total * 100, 1)
        fp_counts = flagged.groupby("fiscal_period").size().sort_values(ascending=False)
        parts = [
            f"FP{fp}:{n}lines({round(n / total * 100, 1)}%)"
            for fp, n in fp_counts.head(4).items()
        ]
        period_summary = " | ".join(parts)
        if pd.notna(last_fp):
            period_summary += f"  ← last_period=FP{int(last_fp)},{last_period_pct}%"

    # ── Account summary ───────────────────────────────────────────────────
    acct_summary   = "n/a"
    acct_grp_cols  = [c for c in ["account_number", "account_description"] if c in flagged.columns]
    if acct_grp_cols:
        ag = (
            flagged.groupby(acct_grp_cols)
            .agg(lines=("journal_number", "count"), amt=("abs_amount", "sum"))
            .sort_values("amt", ascending=False)
            .head(5)
            .reset_index()
        )
        parts = []
        for _, row in ag.iterrows():
            acct = row.get("account_number", "")
            desc = str(row.get("account_description", ""))[:18]
            parts.append(f"{acct}/{desc}:{row['lines']}lines/${row['amt']:,.0f}")
        acct_summary = " | ".join(parts)

    # ── User summary ──────────────────────────────────────────────────────
    user_grp = (
        flagged.groupby("userid_entered")
        .agg(
            lines=("journal_number", "count"),
            ns=("is_standard", lambda x: int((x != "S").sum())),
            amt=("abs_amount", "sum"),
        )
        .sort_values("amt", ascending=False)
        .head(5)
    )
    top_users_summary = " | ".join(
        f"{uid}:{row['lines']}lines,{round(row['ns'] / row['lines'] * 100):.0f}%NS,${row['amt']:,.0f}"
        for uid, row in user_grp.iterrows()
    )
    top_user_uid   = user_grp.index[0] if len(user_grp) > 0 else None
    top_user_lines = int(user_grp.iloc[0]["lines"]) if len(user_grp) > 0 else 0
    top_user_pct   = round(top_user_lines / total * 100, 1) if total > 0 else 0.0

    # ── Anomaly signals ───────────────────────────────────────────────────
    signals: list[str] = list(extra_signals or [])

    if last_period_pct >= 35:
        fp_label = f"FP{int(last_fp)}" if last_fp is not None and pd.notna(last_fp) else "last period"
        signals.append(
            f"{last_period_pct}% of flagged lines in {fp_label} "
            "(period-end concentration — elevated fraud risk)."
        )
    if top_user_uid and top_user_pct >= 30:
        signals.append(
            f"User '{top_user_uid}' accounts for {top_user_pct}% of flagged lines "
            f"({top_user_lines} lines). Cross-feed candidate for T5."
        )
    if ns_pct >= 60:
        signals.append(f"{ns_pct}% of flagged lines are nonstandard — elevated inherent risk.")
    elif ns_pct <= 10 and ns_count > 0:
        signals.append(f"Only {ns_pct}% nonstandard — predominantly standard entries flagged.")

    # NEW: top-journal concentration signal
    if top_je_pct >= 30 and len(je_amts) > 1:
        signals.append(
            f"Journal '{top_je_id}' represents {top_je_pct}% of total flagged amount "
            "— single-journal concentration risk."
        )

    for other_tid, other_records in _flagged_cache.items():
        if other_tid == test_id or not other_records:
            continue
        other_jns     = {r.get("journal_number") for r in other_records if r.get("journal_number")}
        current_jns   = set(flagged["journal_number"].unique())
        overlap_count = len(current_jns & other_jns)
        if overlap_count:
            signals.append(
                f"{overlap_count} journal(s) also flagged by {other_tid} "
                "— cross-test corroboration, elevate priority."
            )

    return {
        # ── Numerics the AuditReport schema needs ─────────────────────────
        "flagged_total_lines":       total,
        "flagged_unique_journals":   int(flagged["journal_number"].nunique()),
        "flagged_rate_pct":          flagged_rate,
        "nonstandard_lines":         ns_count,
        "standard_lines":            total - ns_count,
        "nonstandard_pct":           ns_pct,
        "top_je_concentration_pct":  top_je_pct,
        # ── Compact text strings ───────────────────────────────────────────
        "amount_profile":            amount_profile,
        "period_summary":            period_summary,
        "fs_category_summary":       fs_category_summary,
        "top_accounts_summary":      acct_summary,
        "top_users_summary":         top_users_summary,
        # ── Pre-labelled signals ───────────────────────────────────────────
        "anomaly_signals":           signals,
    }


# ===========================================================================
# ── Test 1 – Entries Made to Unusual Accounts ───────────────────────────────
# ===========================================================================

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
        keywords        : List of keywords to search in account_description.
                          Use ONLY keywords from get_account_description_survey()
                          'risk_keywords_present_in_this_dataset'.
        min_amount      : Absolute amount threshold. Use mild_outlier_threshold
                          from Distribution Analysis as starting point.
        sample_size     : Target audit sample size (recommend 20–30).
        account_numbers : Optional explicit list of account numbers to always flag.
        entry_type      : Filter to "standard", "nonstandard", or "all".

    Returns compact statistical summary (no raw records) for LLM reasoning.
    Full risk-ordered flagged population is cached for Excel output.
    """
    population = data_store.get_merged()
    df         = population.copy()

    if entry_type == "standard":
        df = df[df["is_standard"] == "S"]
    elif entry_type == "nonstandard":
        df = df[df["is_standard"] == "N"]

    desc_lower = df["account_description"].str.lower().fillna("")
    kw_pattern = "|".join(re.escape(kw.lower()) for kw in keywords) if keywords else None
    kw_mask    = desc_lower.str.contains(kw_pattern, regex=True) if kw_pattern else pd.Series(False, index=df.index)
    acct_mask  = df["account_number"].isin(account_numbers) if account_numbers else pd.Series(False, index=df.index)

    df_unusual = df[kw_mask | acct_mask].copy()

    grp       = df_unusual.groupby(["journal_number", "account_number"])
    debit_sum = grp.apply(lambda g: g[g["net_amount_gc"] > 0]["net_amount_gc"].sum())
    cred_sum  = grp.apply(lambda g: g[g["net_amount_gc"] < 0]["net_amount_gc"].abs().sum())
    max_side  = pd.concat([debit_sum, cred_sum], axis=1).max(axis=1)

    flagged_je_acct = max_side[max_side >= min_amount].reset_index()[["journal_number", "account_number"]]
    flagged = df_unusual.merge(flagged_je_acct, on=["journal_number", "account_number"], how="inner").copy()
    flagged["abs_amount"] = flagged["net_amount_gc"].abs()

    def _matched_kws(desc: str) -> str:
        d    = desc.lower()
        hits = [kw for kw in keywords if kw.lower() in d]
        return ", ".join(hits) if hits else "account_number_match"

    flagged["flag_reason"] = flagged["account_description"].apply(_matched_kws)

    if len(flagged) > 0:
        scores               = _compute_risk_scores(flagged, population, "T1")  # change ID per test
        sort_idx             = scores.sort_values(ascending=False).index
        flagged_risk_ordered = flagged.loc[sort_idx].copy()
        flagged_risk_ordered["risk_score"] = scores.reindex(sort_idx).round(4).values
        sample_n, warn       = _adaptive_sample_size(len(flagged), len(population), sample_size)
        _diverse_sample(flagged, scores, sample_n)
    else:
        flagged_risk_ordered = flagged.copy()
        warn                 = None

    _flagged_cache["T1"] = _to_records(
        _safe_cols(flagged_risk_ordered, extra=["abs_amount", "flag_reason", "risk_score"])
    )

    extra   = [warn] if warn else []
    summary = _build_flagged_summary(flagged, len(population), "T1", extra_signals=extra)

    return {
        "test":       "T1 – Entries Made to Unusual Accounts",
        "parameters": {
            "keywords":        keywords,
            "account_numbers": account_numbers or [],
            "min_amount":      min_amount,
            "entry_type":      entry_type,
        },
        "flagged_summary": summary,
    }


# ===========================================================================
# ── Test 2 – Entries with Recurring Ending Digits ───────────────────────────
# ===========================================================================

def _count_recurring_end_digits(amount: float) -> tuple[int, str]:
    """
    Count consecutive repetitions of the last non-zero digit in the integer
    part of the amount (decimal places excluded).

    8888.76 → (4, '8')  |  88.88 → (2, '8')  |  1234.00 → (1, '4')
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

    Flags journal entry lines whose INTEGER portion ends in the same digit
    repeated at least min_recurrence times AND whose absolute amount exceeds
    min_amount. Trailing zeros are excluded (covered by Test 4).

    Args:
        min_recurrence : Minimum consecutive digit repetitions.
                         Start with 3; step to 4 if flagged lines exceed 200.
                         Check QUICK SCAN in Data Context before running.
        min_amount     : Absolute amount threshold (p50 or p75).
        sample_size    : Target audit sample size (20–30).

    Returns compact statistical summary for LLM reasoning.
    """
    population = data_store.get_merged()
    df         = population.copy()

    results = df["net_amount_gc"].apply(
        lambda x: pd.Series(
            _count_recurring_end_digits(x),
            index=["recurrence_count", "recurring_digit"],
        )
    )
    df["recurrence_count"] = results["recurrence_count"].astype(int)
    df["recurring_digit"]  = results["recurring_digit"]

    flagged = df[
        (df["recurrence_count"] >= min_recurrence) &
        (df["abs_amount"]       >= min_amount)
    ].copy()

    # Compact digit breakdown string
    digit_grp = (
        flagged.groupby("recurring_digit")
        .agg(n=("journal_number", "count"), amt=("abs_amount", "sum"))
        .sort_values("amt", ascending=False)
    )
    digit_summary = " | ".join(
        f"digit {d}: {row['n']} lines/${row['amt']:,.0f}"
        for d, row in digit_grp.iterrows()
    ) or "none"

    if len(flagged) > 0:
        scores               = _compute_risk_scores(flagged, population, "T2")  # change ID per test
        sort_idx             = scores.sort_values(ascending=False).index
        flagged_risk_ordered = flagged.loc[sort_idx].copy()
        flagged_risk_ordered["risk_score"] = scores.reindex(sort_idx).round(4).values
        sample_n, warn       = _adaptive_sample_size(len(flagged), len(population), sample_size)
        _diverse_sample(flagged, scores, sample_n)
    else:
        flagged_risk_ordered = flagged.copy()
        warn                 = None

    _flagged_cache["T2"] = _to_records(
        _safe_cols(flagged_risk_ordered,
                   extra=["abs_amount", "recurrence_count", "recurring_digit", "risk_score"])
    )

    extra   = [warn] if warn else []
    summary = _build_flagged_summary(flagged, len(population), "T2", extra_signals=extra)
    summary["digit_summary"] = digit_summary

    return {
        "test":       "T2 – Entries with Recurring Ending Digits",
        "parameters": {
            "min_recurrence": min_recurrence,
            "min_amount":     min_amount,
        },
        "flagged_summary": summary,
    }


# ===========================================================================
# ── Test 3 – Entries Made to Seldom-Used Accounts ───────────────────────────
# ===========================================================================

@function_tool
def run_test3_seldom_used_accounts(
    max_line_count: int,
    min_amount: float,
    sample_size: int,
) -> dict:
    """
    TEST 3 – Entries Made to Seldom-Used Accounts.

    Identifies accounts with fewer than max_line_count total journal lines
    across the ENTIRE period. Within each journal entry, the larger of total
    debits or credits posted to the seldom-used account must exceed min_amount.

    Args:
        max_line_count : Accounts strictly below this line count are
                         'seldom used'. Set near p10 of account line counts
                         from the Data Context. Cast a wider net here —
                         rarity itself is the signal.
        min_amount     : JE+account debit or credit threshold.
                         Use mild_outlier_threshold as starting point.
        sample_size    : Target audit sample size (20–30).

    Returns compact statistical summary for LLM reasoning.
    """
    population = data_store.get_merged()
    df         = population.copy()

    acct_line_counts = (
        df.groupby("account_number")["journal_number"]
        .count()
        .rename("total_lines_in_period")
        .reset_index()
    )
    seldom_accounts = acct_line_counts[
        acct_line_counts["total_lines_in_period"] < max_line_count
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

    flagged = df_seldom.merge(
        flagged_je_acct, on=["journal_number", "account_number"], how="inner"
    ).copy()
    flagged = flagged.merge(acct_line_counts, on="account_number", how="left")
    flagged["abs_amount"] = flagged["net_amount_gc"].abs()

    # Compact seldom-account summary (top 5 by amount)
    acct_grp = (
        flagged.groupby(["account_number", "account_description", "total_lines_in_period"])
        .agg(flagged_lines=("journal_number", "count"), amt=("abs_amount", "sum"))
        .reset_index()
        .sort_values("amt", ascending=False)
        .head(5)
    )
    seldom_acct_summary = " | ".join(
        f"{row['account_number']}/{str(row.get('account_description',''))[:15]}:"
        f"{int(row['total_lines_in_period'])}totallines,"
        f"{row['flagged_lines']}flagged,${row['amt']:,.0f}"
        for _, row in acct_grp.iterrows()
    ) or "none"

    if len(flagged) > 0:
        scores               = _compute_risk_scores(flagged, population, "T3")  # change ID per test
        sort_idx             = scores.sort_values(ascending=False).index
        flagged_risk_ordered = flagged.loc[sort_idx].copy()
        flagged_risk_ordered["risk_score"] = scores.reindex(sort_idx).round(4).values
        sample_n, warn       = _adaptive_sample_size(len(flagged), len(population), sample_size)
        _diverse_sample(flagged, scores, sample_n)
    else:
        flagged_risk_ordered = flagged.copy()
        warn                 = None

    _flagged_cache["T3"] = _to_records(
        _safe_cols(flagged_risk_ordered, extra=["abs_amount", "total_lines_in_period", "risk_score"])
    )

    extra   = [warn] if warn else []
    summary = _build_flagged_summary(flagged, len(population), "T3", extra_signals=extra)
    summary["seldom_used_account_count"] = len(seldom_accounts)
    summary["seldom_acct_summary"]       = seldom_acct_summary

    return {
        "test":       "T3 – Entries Made to Seldom-Used Accounts",
        "parameters": {
            "max_line_count": max_line_count,
            "min_amount":     min_amount,
        },
        "flagged_summary": summary,
    }


# ===========================================================================
# ── Test 4 – Entries with Round Amounts ─────────────────────────────────────
# ===========================================================================

_ROUND_LEVELS: list[tuple[str, float]] = [
    ("1,000,000", 1_000_000.0),
    ("100,000",     100_000.0),
    ("10,000",       10_000.0),
    ("1,000",         1_000.0),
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
    Hierarchical: a line divisible by 1,000,000 is only flagged at that level.

    Args:
        min_divisor : Smallest round level to apply — one of:
                      1000, 10000, 100000, 1000000.
                      Check QUICK SCAN in Data Context first. If near-zero
                      signal, skip this test and document why.
                      Start with 1000; step up to 10000 if results > 200.
        min_amount  : Absolute amount threshold (p90 or extreme_outlier_threshold).
        sample_size : Target audit sample size (20–30).

    Returns compact statistical summary for LLM reasoning.
    """
    active_levels = [(lbl, div) for lbl, div in _ROUND_LEVELS if div >= min_divisor]
    if not active_levels:
        return {
            "error": (
                f"min_divisor {min_divisor} is not a valid round level. "
                "Choose one of: 1000, 10000, 100000, 1000000."
            )
        }

    population = data_store.get_merged()
    df         = population.copy()
    df         = df[df["abs_amount"] >= min_amount].copy()

    df["round_level"] = None
    for label, div in active_levels:
        unassigned = df["round_level"].isna()
        divisible  = (df["abs_amount"] % div == 0)
        df.loc[unassigned & divisible, "round_level"] = label

    flagged = df[df["round_level"].notna()].copy()

    # Compact round-level breakdown string
    level_grp = (
        flagged.groupby("round_level")
        .agg(n=("journal_number", "count"),
             ns=("is_standard", lambda x: int((x != "S").sum())),
             amt=("abs_amount", "sum"))
        .reindex([lbl for lbl, _ in active_levels])
        .dropna(how="all")
    )
    level_summary = " | ".join(
        f"{lvl}: {int(row['n'])} lines ({int(row['ns'])} NS)"
        for lvl, row in level_grp.iterrows()
        if pd.notna(row.get("n"))
    ) or "none"

    if len(flagged) > 0:
        scores               = _compute_risk_scores(flagged, population, "T4")  # change ID per test
        sort_idx             = scores.sort_values(ascending=False).index
        flagged_risk_ordered = flagged.loc[sort_idx].copy()
        flagged_risk_ordered["risk_score"] = scores.reindex(sort_idx).round(4).values
        sample_n, warn       = _adaptive_sample_size(len(flagged), len(population), sample_size)
        _diverse_sample(flagged, scores, sample_n)
    else:
        flagged_risk_ordered = flagged.copy()
        warn                 = None

    _flagged_cache["T4"] = _to_records(
        _safe_cols(flagged_risk_ordered, extra=["abs_amount", "round_level", "risk_score"])
    )

    extra   = [warn] if warn else []
    summary = _build_flagged_summary(flagged, len(population), "T4", extra_signals=extra)
    summary["round_level_summary"] = level_summary

    return {
        "test":       "T4 – Entries with Round Amounts",
        "parameters": {
            "min_divisor":    min_divisor,
            "min_amount":     min_amount,
            "levels_applied": [lbl for lbl, _ in active_levels],
        },
        "flagged_summary": summary,
    }


# ===========================================================================
# ── Test 5 – Users with Few Postings or Users of Interest ───────────────────
# ===========================================================================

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
      (a) Posted < max_nonstandard_entries nonstandard entries, OR
      (b) Posted < max_standard_entries standard entries,
      AND whose max(total debits, total credits) exceeds min_amount.
    PLUS all entries by any user in users_of_interest, regardless of volume.

    Args:
        max_nonstandard_entries : Flag users below this nonstandard count.
                                
        max_standard_entries    : Flag users below this standard count.
                                 
        min_amount              : User-level max(debits, credits) threshold.
        sample_size             : Target audit sample size (20–30).
        users_of_interest       : Explicit user IDs to always flag — include
                                  any users surfaced by T1/T3 as suspicious.

    Returns compact statistical summary for LLM reasoning.
    """
    population = data_store.get_merged()
    df         = population.copy()

    ns_counts = (
        df[df["is_standard"] == "N"]
        .groupby("userid_entered")["journal_number"]
        .nunique()
        .rename("nonstandard_entry_count")
    )
    std_counts = (
        df[df["is_standard"] == "S"]
        .groupby("userid_entered")["journal_number"]
        .nunique()
        .rename("standard_entry_count")
    )
    user_summary = pd.concat([ns_counts, std_counts], axis=1).fillna(0)
    user_summary["nonstandard_entry_count"] = user_summary["nonstandard_entry_count"].astype(int)
    user_summary["standard_entry_count"]    = user_summary["standard_entry_count"].astype(int)
    user_summary = user_summary.reset_index()

    few_posting_users = user_summary[
        (user_summary["nonstandard_entry_count"] < max_nonstandard_entries) |
        (user_summary["standard_entry_count"]    < max_standard_entries)
    ]["userid_entered"].tolist()

    fp_entries    = df[df["userid_entered"].isin(few_posting_users)].copy()
    debit_by_user = fp_entries[fp_entries["net_amount_gc"] > 0].groupby("userid_entered")["net_amount_gc"].sum()
    cred_by_user  = (
        fp_entries[fp_entries["net_amount_gc"] < 0]["net_amount_gc"]
        .abs()
        .groupby(fp_entries[fp_entries["net_amount_gc"] < 0]["userid_entered"])
        .sum()
    )
    max_by_user         = pd.concat([debit_by_user, cred_by_user], axis=1).max(axis=1)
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

    # Compact per-user summary (top 8 by amount) — replaces verbose user_level_summary
    usr_grp = (
        flagged.groupby(["userid_entered", "flag_reason"])
        .agg(lines=("journal_number", "count"),
             ns_lines=("is_standard", lambda x: int((x != "S").sum())),
             unique_je=("journal_number", "nunique"),
             amt=("abs_amount", "sum"))
        .reset_index()
        .sort_values("amt", ascending=False)
        .head(8)
    )
    # Enrich with ns/std entry counts from user_summary
    user_counts_map = user_summary.set_index("userid_entered")[
        ["nonstandard_entry_count", "standard_entry_count"]
    ].to_dict(orient="index")

    user_detail_summary = " | ".join(
        f"{row['userid_entered']}[{row['flag_reason']}]:"
        f"{row['unique_je']}JEs,"
        f"NS_entries={user_counts_map.get(row['userid_entered'], {}).get('nonstandard_entry_count', 0)},"
        f"${row['amt']:,.0f}"
        for _, row in usr_grp.iterrows()
    )

    if len(flagged) > 0:
        scores               = _compute_risk_scores(flagged, population, "T5")  # change ID per test
        sort_idx             = scores.sort_values(ascending=False).index
        flagged_risk_ordered = flagged.loc[sort_idx].copy()
        flagged_risk_ordered["risk_score"] = scores.reindex(sort_idx).round(4).values
        sample_n, warn       = _adaptive_sample_size(len(flagged), len(population), sample_size)
        _diverse_sample(flagged, scores, sample_n)
    else:
        flagged_risk_ordered = flagged.copy()
        warn                 = None

    _flagged_cache["T5"] = _to_records(
        _safe_cols(flagged_risk_ordered, extra=["abs_amount", "flag_reason", "risk_score"])
    )

    extra   = [warn] if warn else []
    summary = _build_flagged_summary(flagged, len(population), "T5", extra_signals=extra)
    summary["flagged_user_count"]        = len(all_flagged_users)
    summary["few_posting_user_count"]    = len(qualifying_fp_users)
    summary["users_of_interest_matched"] = len(uoi_users)
    summary["user_detail_summary"]       = user_detail_summary   # compact vs. verbose list

    return {
        "test":       "T5 – Users with Few Postings or Users of Interest",
        "parameters": {
            "max_nonstandard_entries": max_nonstandard_entries,
            "max_standard_entries":    max_standard_entries,
            "min_amount":              min_amount,
            "users_of_interest":       users_of_interest or [],
        },
        "flagged_summary": summary,
    }