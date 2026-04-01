"""
tools/notes.py
--------------
Audit Working Paper: the agent's structured scratchpad for the ReAct cycle.

Design
------
Notes are stored as a module-level ordered dict keyed by section name.
Within each section, entries are appended in chronological order — the agent
builds a running investigation log, not a single overwritten note.

WHY NOTES MATTER (not just memory)
------------------------------------
The agent's conversation history is long and linear — it is not organised by
investigation stage. Notes provide a STRUCTURED, NAMED record that the agent
reads at specific decision checkpoints. They serve a purpose conversation
history does not: cross-test pivot decisions, running risk register, and a
final synthesis the agent can reference before writing the AuditReport.

Treat notes as the Audit Working Paper — the document an engagement partner
reviews after the run. Write every significant decision into the notes.

Mandatory sections (by convention):
  "discovery"         – findings from get_fs_reference_data / get_account_description_survey
  "hypotheses"        – pre-run hypotheses and planned test order (written once, read before every test)
  "risk_register"     – running list of elevated-risk users/accounts/journals (updated after each test)
  "T{n}_thought"      – ReAct THINK: plan, threshold rationale, which hypothesis this tests
  "T{n}_observation"  – ReAct OBSERVE: flagged rate, key patterns, pivot decisions
  "pivots"            – cross-test feed decisions (user from T1 added to T5, etc.)
  "cross_test"        – journals/users appearing in multiple test flagged sets
  "skipped_tests"     – tests not run, with specific data-driven reasons
  "synthesis"         – final narrative before writing AuditReport
"""

from __future__ import annotations
from datetime import datetime
from pathlib import Path
from agents import function_tool

# ---------------------------------------------------------------------------
# Module-level store  (lives for the duration of one agent run)
# ---------------------------------------------------------------------------
_notes: dict[str, list[str]] = {}


def reset_notes() -> None:
    """Clear all notes. Called by main.py at the start of each run."""
    _notes.clear()

def save_notes_to_file(base_dir: str = "Notes by Agent") -> str:
    """
    Physically writes the current scratchpad to a markdown file.
    Called by main.py at the end of the run.
    """
    folder = Path(base_dir)
    folder.mkdir(parents=True, exist_ok=True)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_path = folder / f"audit_notes_{timestamp}.md"
    
    lines = ["# Agentic Audit Investigation Log", f"**Generated on:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ""]
    
    if not _notes:
        lines.append("_No notes were recorded during this session._")
    else:
        for section, entries in _notes.items():
            lines.append(f"## Section: {section.upper()}")
            for entry in entries:
                lines.append(f"* {entry}")
            lines.append("")

    file_path.write_text("\n".join(lines), encoding="utf-8")
    return str(file_path)

# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@function_tool
def write_audit_notes(section: str, content: str, append: bool = True) -> dict:
    """
    Write content to a named section of your Audit Working Paper.

    This is your primary state-tracking tool. Write a note BEFORE and AFTER
    every significant action. The engagement partner reviews these notes.

    Args:
        section : Section name (e.g. "hypotheses", "T1_thought", "risk_register").
        content : Plain-English narrative. No length limit.
        append  : If True (default), content is appended — preserving the log.
                  Set False only to replace an entire section (rare).

    Returns:
        Confirmation dict with section name and current entry count.
    """
    ts    = datetime.now().strftime("%H:%M:%S")
    entry = f"[{ts}]  {content.strip()}"

    if not append or section not in _notes:
        _notes[section] = [entry]
    else:
        _notes[section].append(entry)

    return {
        "status":            "written",
        "section":           section,
        "entries_in_section": len(_notes[section]),
        "all_sections":      list(_notes.keys()),
    }


@function_tool
def read_audit_notes(section: str | None = None) -> dict:
    """
    Read your Audit Working Paper — all sections or one specific section.

    MANDATORY CALL POINTS (read before acting on prior findings):

    Before EVERY test (not just the first):
        read_audit_notes("risk_register")   ← are there users/accounts to cross-feed?
        read_audit_notes("hypotheses")      ← which hypothesis does this test address?
        Then: read_audit_notes("T{prev}_observation") to check for pivots from the last test.

    Before deciding to skip a test:
        read_audit_notes("hypotheses")      ← was this test planned? Is there now a reason to skip?

    Before writing the final AuditReport:
        read_audit_notes()                  ← read ALL notes at once for the complete narrative

    WHY READ AT EVERY TEST (not just the first)?
    The risk_register accumulates findings across tests. A user surfaced in T1
    must be cross-fed into T5. An account from T3 may need verification in T1.
    Cross-test corroboration is ONLY visible if you read the register — the
    conversation history is too unstructured to surface it reliably.

    Args:
        section : Section name to read, or None to read all sections.

    Returns:
        Dict containing the requested note content.
    """
    if section is not None:
        entries = _notes.get(section)
        if entries is None:
            return {
                "section":            section,
                "found":              False,
                "message":            f"Section '{section}' does not exist yet.",
                "available_sections": list(_notes.keys()),
            }
        return {
            "section":  section,
            "found":    True,
            "entries":  entries,
            "full_text": "\n".join(entries),
        }

    if not _notes:
        return {
            "found":              False,
            "message":            "Notes are empty. This is the first read.",
            "available_sections": [],
        }

    all_text_parts: list[str] = []
    for sec, entries in _notes.items():
        all_text_parts.append(f"=== {sec.upper()} ===")
        all_text_parts.extend(entries)
        all_text_parts.append("")

    return {
        "found":       True,
        "sections":    list(_notes.keys()),
        "full_notes":  "\n".join(all_text_parts),
        "per_section": {sec: "\n".join(ents) for sec, ents in _notes.items()},
    }