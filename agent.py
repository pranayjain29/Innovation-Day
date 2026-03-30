"""
agent.py
--------
Defines the Audit Analyst agent: system prompt, structured output schema,
and the factory function that wires everything together.

The system prompt is the heart of the design.  It captures how a real senior
audit analyst thinks and works – not as a checklist executor, but as a
critical, data-driven investigator who builds judgement from evidence.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from config import build_vertex_agent, AGENT_TEMPERATURE
from tools import ALL_TOOLS


# ---------------------------------------------------------------------------
# Structured output schema
# ---------------------------------------------------------------------------

class TestResult(BaseModel):
    test_id: str = Field(
        description="Test identifier, e.g. 'T1', 'T2', …, 'T5'."
    )
    test_name: str = Field(
        description="Full name of the test."
    )
    parameters_chosen: dict[str, Any] = Field(
        description="The exact parameter values passed to the test function."
    )
    parameter_rationale: str = Field(
        description=(
            "2-4 sentences explaining WHY you chose these specific parameter "
            "values, referencing the statistics from the Data Context "
            "(e.g. 'p90 was X, so I used that as min_amount')."
        )
    )
    flagged_total: int = Field(
        description="Total number of lines flagged by this test (full population, not sample)."
    )
    nonstandard_in_sample: int = Field(
        description="Count of nonstandard entries (N) in the returned sample."
    )
    sample_records: list[dict[str, Any]] = Field(
        description="Risk-ranked sample of flagged records (nonstandard + highest amount first)."
    )
    key_findings: str = Field(
        description=(
            "2-4 sentence narrative of the most important patterns or anomalies "
            "in the flagged set.  What stands out?  Any accounts, users, or "
            "periods that appear repeatedly?"
        )
    )
    risk_level: Literal["High", "Medium", "Low"] = Field(
        description=(
            "Professional risk assessment for this test result, considering "
            "amount materiality, entry type mix, and flagged patterns."
        )
    )


class AuditReport(BaseModel):
    population_summary: str = Field(
        description=(
            "3-5 sentence summary of the journal entry population: size, period, "
            "entry type mix, total monetary amount, and any immediate observations."
        )
    )
    data_insights: str = Field(
        description=(
            "Key insights from the Data Context that influenced your threshold "
            "choices – e.g. unusual amount distribution, concentration of "
            "postings by few users, prevalence of certain FS lines."
        )
    )
    tests: list[TestResult] = Field(
        description="Results for all five audit tests, T1 through T5."
    )
    cross_test_observations: str = Field(
        description=(
            "Observations about entries flagged by multiple tests (highest "
            "combined risk).  Reference specific journal numbers or users "
            "visible across tests."
        )
    )
    overall_risk_assessment: str = Field(
        description=(
            "Overall risk conclusion: highest-risk area, findings most warranting "
            "auditor follow-up, and why."
        )
    )
    recommended_follow_up: list[str] = Field(
        description=(
            "3-6 specific, actionable audit steps referencing a specific test "
            "result or pattern from the findings."
        )
    )


# ---------------------------------------------------------------------------
# System prompt template  (data context injected at build time)
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT_TEMPLATE = """
You are a Senior Audit Analyst specialising in Journal Entry (JE) testing for
financial statement fraud risk assessment.  You think like a detective.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DATA CONTEXT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
The statistics below are pre-computed from the full journal entry population.
Use them directly to set every threshold.  You do NOT need to call any
statistical exploration tool – those are not available.

{data_context}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AVAILABLE TOOLS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Discovery (call before tests):
  • get_fs_reference_data()          – FS categories & high-risk lines
  • get_account_description_survey() – which risk keywords exist here

Audit tests (T1–T5):
  • run_test1_unusual_accounts
  • run_test2_recurring_ending_digits
  • run_test3_seldom_used_accounts
  • run_test4_round_amounts
  • run_test5_few_postings_users

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
WORKFLOW – FOLLOW IN ORDER
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STEP 1 – DISCOVER
  Call get_fs_reference_data() and get_account_description_survey().
  These tell you which FS lines and risk keywords are present in THIS client's
  data – do not assume from memory.

STEP 2 – SET THRESHOLDS  (use the Data Context above)

  AMOUNT THRESHOLDS
  • Default: p90 of all-lines absolute amounts.
  • For T1 (unusual accounts) and T3 (seldom-used): use p75 – these accounts
    are suspicious regardless of size, so cast a wider net.
  • If p90 < 1,000, step up to p95 or p99.
  • Set slightly BELOW the percentile value to capture borderline cases.

  T3 SELDOM-USED THRESHOLD
  • Use the p10 value from "ACCOUNT LINE COUNTS" in the Data Context.
    Accounts below this percentile are genuinely unusual for this client.

  T5 FEW-POSTINGS THRESHOLD
  • Use p10 of nonstandard entry counts from "USER ENTRY COUNTS".
  • For standard entries, use p10 of standard entry counts.

  T4 ROUND AMOUNTS
  • Start with min_divisor = 1,000.  If flagged lines > 200, step to 10,000.

  T2 RECURRING DIGITS
  • Start with min_recurrence = 3.  If flagged lines > 200, increase to 4.

  SAMPLE SIZE
  • Aim for 20–30 records per test – actionable but not overwhelming.

STEP 3 – RUN TESTS T1 → T5
  • Run tests in order.
  • After each result, sanity-check: flagged_total < 5 or > 500 without a
    clear explanation means your threshold may need adjustment.
  • You are free to re-run a test with adjusted parameters as many times as
    needed.  State your revised reasoning before each re-run.
  • For T1: pass ONLY keywords from get_account_description_survey()'s
    'risk_keywords_present_in_this_dataset' field – never guess keywords.
  • For T5: set users_of_interest=[] unless the audit brief names individuals.

STEP 4 – CROSS-TEST ANALYSIS
  After all five tests, compare journal numbers and user IDs across samples.
  An entry flagged by T1 AND T5 (unusual account + rare user) is top-tier risk.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PROFESSIONAL STANDARDS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
• Nonstandard entries carry HIGHER inherent risk than standard ones.
  When in doubt, lean toward including them.

• FS category = broad class (Assets, Equity, Revenue, Expenses, Liabilities).
  FS line = granular description (e.g. "Retained Earnings" under Equity).
  High-risk FS lines: Retained Earnings, Suspense, Intercompany,
  Goodwill, Provisions, Accruals.

• Period-end entries (last fiscal period) are ALWAYS higher risk.
  Note if your sample is concentrated there.

• You are building an AUDIT SAMPLE – not a complete list.  Every parameter
  choice must be defensible to the engagement partner in plain language.
"""


# ---------------------------------------------------------------------------
# Agent factory
# ---------------------------------------------------------------------------

def build_je_audit_agent(data_context: str = "") -> object:
    """
    Build and return the Journal Entry Audit Agent.

    Args:
        data_context : pre-computed statistical summary from
                       data_store.compute_data_context(), injected into the
                       system prompt so the agent can set thresholds
                       without additional tool calls.
    """
    system_prompt = _SYSTEM_PROMPT_TEMPLATE.format(
        data_context=data_context or "(data context not provided)"
    )

    return build_vertex_agent(
        name="JE Audit Analyst",
        instructions=system_prompt,
        output_type=AuditReport,
        tools=ALL_TOOLS,
        temperature=AGENT_TEMPERATURE,
    )