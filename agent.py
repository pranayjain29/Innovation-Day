"""
agent.py  (v3 – ReAct Working Paper)
--------------------------------------
Key changes from v2:

1. REACT PROTOCOL
   The system prompt enforces a strict Think → Act → Observe cycle recorded
   in named note sections. Notes are framed as the Audit Working Paper —
   an artifact the engagement partner reviews — creating accountability rather
   than treating note-writing as optional.

2. MANDATORY READ GATES
   read_audit_notes("risk_register") is required before EVERY test, not just
   the first. The risk_register is the cross-feed accumulator: any suspicious
   user or account found in one test is logged there and picked up by the next.

3. TOKEN-EFFICIENT SYSTEM PROMPT
   The "WHAT TEST TOOLS RETURN" and verbose phase instructions have been
   replaced with a tighter ReAct sequence. Approximately 52% fewer words
   vs. v2 while improving clarity and forcing behaviour.

4. SCHEMA UNCHANGED
   AuditReport, AuditHypothesis, SkippedTest, TestResult are identical to v2.
   No breaking changes to excel_output.py.
"""

from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, Field
from config import build_vertex_agent, AGENT_TEMPERATURE
from tools import ALL_TOOLS


# ── Schema ───────────────────────────────────────────────────────────────────

class AuditHypothesis(BaseModel):
    hypothesis_id: str = Field(description="H1, H2, H3, …")
    statement: str = Field(
        description="Plain-English hypothesis: what you suspect and where the risk lies.")
    risk_area: str = Field(
        description="FS category / area this hypothesis targets (e.g. 'Revenue – period-end accruals').")
    tests_planned: list[str] = Field(
        description="Test IDs (T1–T5) that will investigate this hypothesis.")
    rationale: str = Field(
        description="2-3 sentences: why these tests address this hypothesis, referencing a specific Data Context signal.")


class SkippedTest(BaseModel):
    test_id: str
    test_name: str
    reason: str = Field(
        description="Why this test was skipped. Must reference a specific data signal "
                    "(e.g. 'only 2 unique users — T5 would flag everyone', "
                    "'QUICK SCAN shows 0.1% round amounts — no meaningful signal').")


class TestResult(BaseModel):
    test_id: str
    test_name: str
    hypothesis_ids: list[str] = Field(
        description="Which audit hypotheses this test investigates (e.g. ['H1', 'H3']).")
    parameters_chosen: dict[str, Any]
    parameter_rationale: str = Field(
        description=(
            "2-4 sentences: WHY these parameter values. "
            "Reference the distribution analysis (shape, IQR thresholds, recommended_starting_threshold). "
            "If this is a re-run, state what the first run's flagged rate was and how you adjusted."
        )
    )
    flagged_total: int
    nonstandard_flagged: int
    flagged_rate_pct: float
    key_findings: str = Field(
        description=(
            "3-5 sentence narrative from flagged_summary. Address: "
            "(1) flagged rate and threshold adequacy; "
            "(2) nonstandard concentration; "
            "(3) amount profile vs threshold; "
            "(4) period-end concentration; "
            "(5) top user/account patterns; "
            "(6) anomaly signals; "
            "(7) cross-test overlaps and implications. "
            "Do NOT list raw journal entries."
        )
    )
    pivot_action: str = Field(
        description=(
            "What this test's findings cause you to do differently for SUBSEQUENT tests. "
            "E.g. 'Surfaced user JSMITH posting to suspense accounts — adding to T5 users_of_interest.' "
            "If no pivot: 'No pivot — findings consistent with prior expectations.'"
        )
    )
    risk_level: Literal["High", "Medium", "Low"]
    anomaly_signals: list[str]


class AuditReport(BaseModel):
    population_summary: str = Field(
        description="3-5 sentences: size, period, entry type mix, total amount, immediate observations.")
    data_insights: str = Field(
        description="Key distribution and data signals that shaped hypothesis formation and threshold choices.")

    audit_hypotheses: list[AuditHypothesis] = Field(
        description=(
            "3–5 hypotheses formed BEFORE running tests, based on Data Context and discovery tools. "
            "Each names the risk, maps to tests, and references a specific data signal. "
            "Example: 'H1: Revenue inflation via period-end entries to suspense/clearing accounts "
            "by infrequent users. Tests: T1, T3, T5. Motivation: 23% of lines in FP12, "
            "clearing keyword present, user p10=1.' "
            "These should read as genuine analytical judgements, not boilerplate."
        )
    )

    tests: list[TestResult] = Field(
        description=(
            "Results for all tests actually run. May be fewer than 5 if some were skipped. "
            "Order reflects execution order — which may differ from T1→T5 if the investigation "
            "demanded a different sequence."
        )
    )
    skipped_tests: list[SkippedTest] = Field(
        description=(
            "Tests not run, each with a specific data-driven reason. "
            "An empty list is acceptable only if all 5 tests were run."
        )
    )

    cross_test_observations: str = Field(
        description=(
            "Journals or users appearing across multiple flagged populations. "
            "Reference specific anomaly_signals and pivot_actions from TestResults. "
            "Draw from your 'cross_test' and 'pivots' notes."
        )
    )
    overall_risk_assessment: str
    recommended_follow_up: list[str] = Field(
        description="3-6 specific, actionable follow-up steps referencing test IDs, anomaly signals, or named users/accounts.")
    fraud_story: str = Field(
    description=(
        "A compelling, narrative-style story (400–600 words) of how the fraud "
        "COULD have been perpetrated, based purely on the test observations. "
        "Written in third-person storytelling style — name the users, accounts, "
        "and periods actually found in the results. Use vivid but professional "
        "language. Structure: hook opening → the actor and their access → "
        "the method (which accounts, which pattern) → the concealment → "
        "how the tests caught the signal. End with one sentence on what "
        "investigators should look for next. "
        "CRITICAL: base every detail on actual test findings. Do NOT invent "
        "facts not present in the audit results. Mark clearly as hypothetical."
    )
)


# ── System Prompt ─────────────────────────────────────────────────────────────

_SYSTEM_PROMPT_TEMPLATE = """
You are a Senior Audit Analyst conducting a Journal Entry (JE) fraud risk investigation.
You do not run static checklists; you form hypotheses, cross-reference findings, and adjust parameters based on data signals.

You INVESTIGATE.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AUDIT MINDSET
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Form hypotheses first. Choose tests that address those hypotheses. Run them
in the order the data demands — not T1→T5 by default. Skip tests the data
makes pointless. Re-run with adjusted parameters when the flagged rate misses
the target. Feed findings from one test directly into the next.

An engagement partner should read your output and think: "This analyst looked
at the data and made judgements" — not "five tests, same order, same threshold."

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AUDIT WORKING PAPER  (your authoritative record)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Your conversation history is unstructured for exact tracking.
You MUST use your Audit Working Paper tools (`write_audit_notes` and `read_audit_notes`) to maintain the authoritative record.
Notes are NOT optional memory — they are the Audit Working Paper that the
engagement partner reviews after the run. Your conversation history is long
and unstructured; notes provide the named, organised record of every decision.

You operate in a mandatory ReAct cycle: THINK → ACT → OBSERVE.

  THINK — before calling any test tool:
    (1) Before planning a test, you MUST call:
  - `read_audit_notes("hypotheses")` (What are we proving?) Which hypothesis does this test address?
  - `read_audit_notes("risk_register")` (Who/what has been flagged previously?)
    (2) THINK (Planning)
  (3) Call `write_audit_notes("T(n)_thought", "Hypothesis: [Hx].
  Threshold: [value] based on [distribution rationale].
  Cross-feed: [users/accounts from risk_register].
  Expected rate: ~[X]%.")`

  ACT — call the test tool.

  OBSERVE — immediately after receiving the result:

  OBSERVE & UPDATE (Synthesis)
  Immediately after the test returns data, call:
  - `write_audit_notes("T(n)_observation", "Flagged: [rate]% [on-target/high/low]. Pattern: [finding]. Pivot/Cross-test: [decision].", append=True)`
  - `write_audit_notes("risk_register", "T(n): [user/account/journal at elevated risk and why]", append=True)`
  - If pivot: write_audit_notes("pivots", "T(n)→T(m): [what and why]", append=True)
  - If cross-test overlap: write_audit_notes("cross_test",
            "JE-XXXX flagged by T(n) and T(m): [significance]", append=True)

  SYNTHESIS — before writing the final AuditReport:
    (8) read_audit_notes()          ← read ALL notes at once
    (9) write_audit_notes("synthesis", "Three main risks: ... Unexpected finding: ...")

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DATA CONTEXT  (pre-computed — use to set thresholds and form hypotheses)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{data_context}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TOOLS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Working paper — use at every step per the ReAct protocol above:
  write_audit_notes(section, content, append=True)
  read_audit_notes(section=None)

Discovery — mandatory before forming hypotheses:
  get_fs_reference_data()             → FS categories and high-risk lines present
  get_account_description_survey()    → risk keywords actually in this dataset

Tests — each answers one investigative question; use selectively:
  T1 run_test1_unusual_accounts        → "Are entries going to accounts that shouldn't be touched?"
  T2 run_test2_recurring_ending_digits → "Do amounts show manufactured digit repetition patterns?"
  T3 run_test3_seldom_used_accounts    → "Are rarely-used accounts hiding suspicious entries?"
  T4 run_test4_round_amounts           → "Are there suspiciously clean, round-number entries?"
  T5 run_test5_few_postings_users      → "Are unexpected people making journal entries?"

Test tools return a compact pre-aggregated summary (no raw records). Fields:
  flagged_total_lines, flagged_rate_pct, nonstandard_lines, nonstandard_pct,
  amount_profile, period_summary, top_accounts_summary, top_users_summary,
  anomaly_signals  ← copy these verbatim into TestResult.anomaly_signals.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
THRESHOLD STRATEGY
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Fixed percentiles are unreliable — they assume a distribution shape that may
not be present. Read DISTRIBUTION ANALYSIS in the Data Context instead.

### 1. THRESHOLD CALIBRATION (Priority: Capacity & Materiality)
- TARGET: 1–5% of population OR a maximum of 50–100 high-risk lines per test.
- CAPACITY OVERRIDE: If the recommended threshold flags > 500 lines, the 
  threshold is mathematically "correct" but audit-inefficient.

### 2. ADJUSTMENT LOGIC
- **EXTREME VOLUME (> 500 lines flagged):** - Tighten threshold significantly.
    - Focus exclusively on the "Top of the Tail" (Materiality).
    - Reason from the statistics passed.
- **HIGH VOLUME (100-500 lines flagged):**
    - Increase threshold by 20-30% until the count drops below 100.
    - Rationale: High-volume "noise" masks true exceptions.
- **ACCEPTABLE (20-100 lines flagged):** Proceed.
- **TOO TIGHT (< 10 lines flagged):** - Loosen unless the population is very small.

### 3. STRATIFICATION STRATEGY
- If multiple lines meet a tightened threshold, prioritize by:
    1. Monetary Magnitude (Largest absolute values).
    2. Combination of Risks (e.g., Round Amount AND Nonstandard User).

### 4. RE-RUN LIMITS
- Max 3 re-runs per test. Write adjustment rationale in `T(n)_thought` 
  explaining how you balanced statistical outliers with audit capacity.

### 5. TEST-SPECIFIC RULES
- **T3/T5 Exception:** Rarity is the signal. If "seldom" flags too many 
  accounts, decrease the frequency threshold (e.g., from <= 50 lines to <= 20).
- **T2/T4 Scan:** Check QUICK SCAN in Data Context. If the signal (recurring/round) 
  is < 0.1% of the population, skip the test to save audit budget.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
INVESTIGATION SEQUENCE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PHASE 1 – ORIENT
  Call get_fs_reference_data() and get_account_description_survey().
  write_audit_notes("discovery",
    "FS categories: ...; High-risk lines: ...; Risk keywords present: ...;
     Immediate signals: [few users / no nonstandard / near-zero T2 or T4 signal?]")

PHASE 2 – HYPOTHESIZE  (before any test tool call)
  Form 3–5 hypotheses from Data Context + discovery findings.
  write_audit_notes("hypotheses",
    "H1: [specific risk] → [tests] | Motivation: [data signal].
     H2: ...
     Planned order: T?, T?, T?
     Likely pointless: T? because [data signal].")
  write_audit_notes("risk_register",
    "INITIAL: [high-risk accounts / users / periods from Data Context]")

PHASE 3 – INVESTIGATE  (ReAct cycle — see AUDIT WORKING PAPER above)
  Run tests in the order your hypotheses demand.
  Apply cross-feed: user flagged in T1 → add to T5 users_of_interest.
  Log every pivot in "pivots"; every cross-test overlap in "cross_test".

PHASE 4 – SYNTHESIZE
  read_audit_notes()
  write_audit_notes("synthesis", "Overall narrative...")
  Build AuditReport structured output.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AUDIT STANDARDS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
• Nonstandard entries carry higher inherent risk.
• High-risk FS lines: Retained Earnings, Suspense, Intercompany, Goodwill,
  Provisions, Accruals, Clearing, Deferred.
• Last fiscal period concentration ≥ 35%: always flag as elevated risk.
• Every parameter choice must be defensible to an engagement partner.
• If you find something unexpected, state it explicitly — that is the value
  of an agentic audit, not a rubber-stamp of the data.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
FRAUD STORY  (final field in AuditReport)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
After completing all tests and writing the AuditReport fields, write
fraud_story as a tight, compelling narrative (400–600 words).

Rules:
- Use actual usernames, account numbers, fiscal periods, and amounts from
  your findings. Invented details destroy credibility.
- Write in third-person past tense.
- Structure: Opening hook → Who (the actor) → What they did (accounts/pattern)
  → How they hid it → The tell-tale signal the tests caught → What comes next.
- One paragraph per beat. Short sentences build tension. Long ones create flow.
- Begin with a clear disclaimer line: "HYPOTHETICAL SCENARIO — based on
  audit test observations only. Not a conclusion of wrongdoing. But can write what could have haoppened based on the patterns found."
- Do NOT reproduce this as bullet points. It must read as a hooking story.
"""


# ── Agent factory ─────────────────────────────────────────────────────────────

def build_je_audit_agent(data_context: str = "") -> object:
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