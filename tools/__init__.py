"""
tools/__init__.py
-----------------
Exports all agent-callable tools in a single flat list.

Summary tools (7 total):
  * get_fs_reference_data        – FS categories / high-risk lines
  * get_account_description_survey – which risk keywords exist in THIS data

  NOTE: The four statistical-orientation tools (population overview, amount
  stats, account line counts, user posting distribution) are intentionally
  NOT in this list.  Their output is pre-computed by data_store.compute_data_context()
  and injected directly into the system prompt, saving 4 tool-call round-trips.

Test tools (5 total):
  * run_test1_unusual_accounts
  * run_test2_recurring_ending_digits
  * run_test3_seldom_used_accounts
  * run_test4_round_amounts
  * run_test5_few_postings_users
"""

from tools.summary import (
    get_fs_reference_data,
    get_account_description_survey,
)
from tools.tests import (
    run_test1_unusual_accounts,
    run_test2_recurring_ending_digits,
    run_test3_seldom_used_accounts,
    run_test4_round_amounts,
    run_test5_few_postings_users,
)

ALL_TOOLS = [
    # ── Discovery (call these before running tests) ──────────────────────
    get_fs_reference_data,
    get_account_description_survey,
    # ── Audit test execution ─────────────────────────────────────────────
    run_test1_unusual_accounts,
    run_test2_recurring_ending_digits,
    run_test3_seldom_used_accounts,
    run_test4_round_amounts,
    run_test5_few_postings_users,
]