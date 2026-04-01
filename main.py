"""
main.py
-------
CLI entry point for the Journal Entry Audit Agent.

Usage
-----
    python main.py \\
        --je   data/journal_entries.csv \\
        --coa  data/chart_of_accounts.csv \\
        --out  results/audit_report

Output files are stamped with the run datetime (to seconds), e.g.:
    results/audit_report_20240315_143022.xlsx
    results/audit_report_20240315_143022.json

Optional environment variables (or .env file):
    VERTEX_PROJECT   – GCP project ID              (required)
    VERTEX_LOCATION  – GCP region                  (default: us-central1)
    VERTEX_MODEL     – Gemini model name            (default: gemini-2.5-flash)
    GOOGLE_APPLICATION_CREDENTIALS – service-account JSON path
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from agents import Runner

import data_store
from agent import build_je_audit_agent
from excel_output import write_audit_report_excel
from tools.notes import reset_notes, save_notes_to_file

from story_output import write_fraud_story_docx

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Agentic Journal Entry Audit – 5 risk-based JE tests."
    )
    p.add_argument("--je",  required=True, metavar="PATH",
                   help="Path to the journal entry CSV file.")
    p.add_argument("--coa", required=True, metavar="PATH",
                   help="Path to the chart of accounts CSV file.")
    p.add_argument("--out", default="results/audit_report", metavar="PATH",
                   help="Output base path (no extension). A datetime stamp is "
                        "appended automatically, e.g. audit_report_20240315_143022 "
                        "(default: results/audit_report).")
    return p.parse_args()


def _banner() -> None:
    print(
        "\n"
        "╔══════════════════════════════════════════════════════════════╗\n"
        "║        JOURNAL ENTRY AUDIT AGENT  –  Powered by Gemini      ║\n"
        "╚══════════════════════════════════════════════════════════════╝\n"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = _parse_args()
    _banner()

    je_path  = Path(args.je)
    coa_path = Path(args.coa)

    # Append run datetime (seconds precision) to the base output path
    run_ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_base = Path(args.out).parent / f"{Path(args.out).name}_{run_ts}"

    for path in (je_path, coa_path):
        if not path.exists():
            print(f"[ERROR] File not found: {path}", file=sys.stderr)
            sys.exit(1)

    out_base.parent.mkdir(parents=True, exist_ok=True)

    # ── 1. Load data ─────────────────────────────────────────────────────
    print("[1/4] Loading data…")
    print(f"      JE  : {je_path}")
    print(f"      COA : {coa_path}")
    data_store.load_data(je_path, coa_path)
    reset_notes()
    print("      Data loaded successfully.\n")

    # ── 2. Pre-compute data context ───────────────────────────────────────
    print("[2/4] Computing population statistics…")
    data_context = data_store.compute_data_context()
    print(data_context)
    print()

    # ── 3. Build and run the agent ────────────────────────────────────────
    print("[3/4] Initialising Audit Agent (Vertex AI / Gemini)…\n")
    agent = build_je_audit_agent(data_context=data_context)

    user_message = (
        "Perform a complete Journal Entry audit on the loaded dataset. "
        "Run all five standard JE tests (T1–T5) and produce a structured "
        "AuditReport with risk-ranked samples and your professional assessment."
    )

    print("[4/4] Running audit – this may take a few minutes…\n")
    result = Runner.run_sync(agent, user_message, max_turns=30)
    report: dict = result.final_output.model_dump()

    # ── 4. Write outputs ──────────────────────────────────────────────────

    notes_path = save_notes_to_file()
    print(f"✅ Audit reasoning saved to: {notes_path}")

    xl_path = write_audit_report_excel(report, out_base)
    print(f"✅ Excel report : {xl_path}")

    story_path = write_fraud_story_docx(report, out_base)
    print(f"✅ Fraud story  : {story_path}")

    json_path = out_base.with_suffix(".json")
    json_path.write_text(
        json.dumps(report, indent=4, default=str, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"✅ JSON backup  : {json_path}\n")

    # ── 5. Console summary ────────────────────────────────────────────────
    print("═" * 65)
    print("AUDIT COMPLETE")
    print("═" * 65)
    print(f"\nPopulation Summary:\n{report['population_summary']}\n")

    print("Test Results:")
    for t in report["tests"]:
        icon = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}.get(t["risk_level"], "⚪")
        print(
            f"  {icon} {t['test_id']} – {t['test_name']}"
            f"  |  {t['flagged_total']:,} flagged  |  Risk: {t['risk_level']}"
        )

    print(f"\nOverall Risk Assessment:\n{report['overall_risk_assessment']}\n")
    print("Recommended Follow-Up:")
    for i, step in enumerate(report["recommended_follow_up"], 1):
        print(f"  {i}. {step}")

    print(f"\n📊 Full report saved to: {xl_path}\n")


if __name__ == "__main__":
    main()