"""
tools/summary.py
----------------
Two lean discovery tools the agent calls BEFORE running any test.

The four statistical summary tools (population overview, amount stats,
account line count distribution, user posting distribution) have been
removed as agent tools.  Their output is now pre-computed and injected
directly into the system prompt via data_store.compute_data_context(),
saving 4 tool-call round-trips and keeping the tool surface small.

What remains here:
  1. get_fs_reference_data        – which FS categories/lines exist
  2. get_account_description_survey – which risk keywords are in THIS dataset
"""

from __future__ import annotations

import re

import pandas as pd
from agents import function_tool

import data_store

# ---------------------------------------------------------------------------
# Risk keyword master list (audit-standard)
# ---------------------------------------------------------------------------
_RISK_KEYWORDS = [
    "suspense", "clearing", "intercompany", "inter-company", "holding",
    "wash", "miscellaneous", "misc", "other", "adjustment", "rounding",
    "error", "correction", "dummy", "temp", "temporary", "contra",
    "offset", "write-off", "writeoff", "write off", "reserve",
    "provision", "accrual", "deferred", "prepaid", "retained earnings",
    "accumulated deficit", "goodwill", "intangible",
]

# ---------------------------------------------------------------------------
# Tool 1 – Financial statement reference data  (trimmed)
# ---------------------------------------------------------------------------

@function_tool
def get_fs_reference_data() -> dict:
    """
    Returns the FS categories present in the chart of accounts (with account
    counts) and any FS lines that match high-risk keywords.

    Use this to confirm which FS areas exist before filtering tests by
    FS category or line.

    High-risk FS lines to watch: Retained Earnings, Suspense, Intercompany,
    Goodwill, Provisions, Accruals, Deferred items.
    """
    coa = data_store.get_coa()

    # Category-level counts only (no per-line explosion)
    by_category = (
        coa.groupby("financial_statement_category")["account_number"]
        .count()
        .sort_values(ascending=False)
        .to_dict()
    )

    # High-risk FS lines – filter by keywords
    _hr_pattern = (
        "retained earnings|suspense|intercompany|goodwill|"
        "provision|accrual|deferred|clearing|reserve|intangible"
    )
    coa_copy = coa.copy()
    coa_copy["_line_lower"] = coa["financial_statement_line"].str.lower().fillna("")
    hr_mask = coa_copy["_line_lower"].str.contains(_hr_pattern, regex=True)

    high_risk_lines = (
        coa[hr_mask][
            ["financial_statement_category", "financial_statement_line",
             "account_number"]
        ]
        .drop_duplicates(subset=["financial_statement_category", "financial_statement_line"])
        .sort_values(["financial_statement_category", "financial_statement_line"])
        .head(30)
        .to_dict(orient="records")
    )

    return {
        "fs_categories": by_category,
        "high_risk_fs_lines": high_risk_lines,
    }


# ---------------------------------------------------------------------------
# Tool 2 – Account description keyword survey  (trimmed)
# ---------------------------------------------------------------------------

@function_tool
def get_account_description_survey() -> dict:
    """
    Scans account descriptions in the chart of accounts to identify:
      1. Which audit-risk keywords are ACTUALLY present in this client's data.
      2. Accounts whose descriptions match multiple risk keywords (highest priority).

    Pass ONLY the keywords from 'risk_keywords_present_in_this_dataset'
    to run_test1_unusual_accounts – this prevents empty result sets.
    """
    coa = data_store.get_coa()
    desc_lower = coa["account_description"].str.lower().fillna("")

    # Which keywords appear at least once?
    present_keywords = [
        kw for kw in _RISK_KEYWORDS
        if desc_lower.str.contains(re.escape(kw), regex=True).any()
    ]

    # Accounts matching 2+ keywords (strongest signal)
    def _kw_hits(desc: str) -> int:
        d = desc.lower()
        return sum(1 for kw in _RISK_KEYWORDS if kw in d)

    coa = coa.copy()
    coa["_kw_hits"] = coa["account_description"].apply(_kw_hits)

    multi_match = (
        coa[coa["_kw_hits"] >= 2]
        .sort_values("_kw_hits", ascending=False)
        [["account_number", "account_description",
          "financial_statement_category", "financial_statement_line", "_kw_hits"]]
        .rename(columns={"_kw_hits": "keyword_hit_count"})
        .head(20)
        .to_dict(orient="records")
    )

    return {
        "risk_keywords_present_in_this_dataset": present_keywords,
        "accounts_with_multiple_risk_keywords": multi_match,
        "guidance": (
            "Use only 'risk_keywords_present_in_this_dataset' as the keywords "
            "argument for run_test1_unusual_accounts.  Accounts in "
            "'accounts_with_multiple_risk_keywords' carry the highest risk signal."
        ),
    }