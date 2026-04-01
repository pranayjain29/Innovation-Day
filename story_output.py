"""
story_output.py
---------------
Generates a styled Word document (.docx) from the fraud_story field of the
AuditReport.  Clearly framed as a hypothetical scenario, not a finding.
Includes a test result quick-reference on page 2.

Requires: python-docx  (pip install python-docx)
"""

from __future__ import annotations
from datetime import datetime
from pathlib import Path


def write_fraud_story_docx(report: dict, out_path: str | Path) -> Path:
    try:
        from docx import Document
        from docx.shared import Pt, RGBColor, Cm
        from docx.oxml.ns import qn
        from docx.oxml import OxmlElement
    except ImportError as e:
        raise ImportError("Install python-docx: pip install python-docx") from e

    out_path = Path(out_path)
    if out_path.suffix.lower() != ".docx":
        out_path = out_path.with_suffix(".docx")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    story_text = report.get("fraud_story", "").strip() or "(No story generated.)"

    # ── Helpers ─────────────────────────────────────────────────────────────

    def _shade(para, hex_fill: str) -> None:
        pPr = para._p.get_or_add_pPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hex_fill)
        pPr.append(shd)

    def _hrule(doc) -> None:
        p = doc.add_paragraph()
        pPr = p._p.get_or_add_pPr()
        pb = OxmlElement("w:pBdr")
        bot = OxmlElement("w:bottom")
        bot.set(qn("w:val"), "single")
        bot.set(qn("w:sz"), "6")
        bot.set(qn("w:space"), "1")
        bot.set(qn("w:color"), "4472C4")
        pb.append(bot)
        pPr.append(pb)

    # ── Document ─────────────────────────────────────────────────────────────

    doc = Document()
    for section in doc.sections:
        section.top_margin    = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin   = Cm(3.2)
        section.right_margin  = Cm(3.2)

    # — Dark banner —
    banner = doc.add_paragraph()
    _shade(banner, "1F4E79")
    r = banner.add_run("  JOURNAL ENTRY AUDIT  ·  INVESTIGATIVE NARRATIVE")
    r.font.name = "Calibri"
    r.font.size = Pt(11)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    doc.add_paragraph()

    # — Title —
    tp = doc.add_paragraph()
    tr = tp.add_run("The Anatomy of a Potential Fraud")
    tr.font.name = "Calibri Light"
    tr.font.size = Pt(28)
    tr.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    tp.paragraph_format.space_after = Pt(4)

    sp = doc.add_paragraph()
    sr = sp.add_run("A hypothetical scenario reconstructed from Journal Entry audit test findings")
    sr.font.name = "Calibri"
    sr.font.size = Pt(11)
    sr.font.italic = True
    sr.font.color.rgb = RGBColor(0x70, 0x70, 0x70)
    sp.paragraph_format.space_after = Pt(2)

    dp = doc.add_paragraph()
    dr = dp.add_run(f"Generated: {datetime.now().strftime('%d %B %Y  ·  %H:%M')}")
    dr.font.name = "Calibri"
    dr.font.size = Pt(9)
    dr.font.color.rgb = RGBColor(0xA0, 0xA0, 0xA0)
    dp.paragraph_format.space_after = Pt(14)

    _hrule(doc)
    doc.add_paragraph()

    # — Disclaimer box —
    disc = doc.add_paragraph()
    _shade(disc, "FFF3CD")
    dr2 = disc.add_run(
        "⚠  HYPOTHETICAL SCENARIO — NOT A CONCLUSION\n"
        "The narrative below is a creative reconstruction of how audit test patterns "
        "could represent fraudulent activity. This is not a finding of wrongdoing. "
        "All observations require independent verification and professional judgement."
    )
    dr2.font.name = "Calibri"
    dr2.font.size = Pt(9.5)
    dr2.font.color.rgb = RGBColor(0x85, 0x60, 0x04)
    disc.paragraph_format.left_indent  = Cm(0.4)
    disc.paragraph_format.right_indent = Cm(0.4)
    disc.paragraph_format.space_before = Pt(6)
    disc.paragraph_format.space_after  = Pt(12)

    # — Story body —
    blocks = [b.strip() for b in story_text.split("\n\n") if b.strip()]
    first_block = True

    for block in blocks:
        lines = block.split("\n")
        first_line = lines[0].strip()
        is_heading = (
            len(first_line) < 80
            and (first_line.endswith(":") or first_line.isupper() or first_line.startswith("#"))
        )

        if is_heading:
            heading_text = first_line.lstrip("#").rstrip(":").strip()
            h = doc.add_heading(heading_text, level=2)
            h.runs[0].font.name = "Calibri"
            h.runs[0].font.color.rgb = RGBColor(0x2E, 0x75, 0xB6)
            h.paragraph_format.space_before = Pt(14)
            h.paragraph_format.space_after  = Pt(4)
            body_lines = lines[1:]
            if body_lines:
                body_text = " ".join(l.strip() for l in body_lines if l.strip())
                p = doc.add_paragraph(body_text)
                p.runs[0].font.name = "Calibri"
                p.runs[0].font.size = Pt(11)
                p.paragraph_format.space_after = Pt(8)
        else:
            if first_block and len(block) > 20:
                # Stylised first letter (drop-cap feel)
                p = doc.add_paragraph()
                drop = p.add_run(block[0])
                drop.font.name = "Calibri Light"
                drop.font.size = Pt(26)
                drop.font.bold = True
                drop.font.color.rgb = RGBColor(0x2E, 0x75, 0xB6)
                rest = p.add_run(block[1:])
                rest.font.name = "Calibri"
                rest.font.size = Pt(11.5)
                p.paragraph_format.space_after  = Pt(8)
                p.paragraph_format.space_before = Pt(4)
                first_block = False
            else:
                p = doc.add_paragraph(block)
                p.runs[0].font.name = "Calibri"
                p.runs[0].font.size = Pt(11.5)
                p.paragraph_format.space_after = Pt(8)
                first_block = False

    # — Closing footer —
    _hrule(doc)
    doc.add_paragraph()
    foot = doc.add_paragraph()
    _shade(foot, "DEEAF1")
    fr = foot.add_run(
        "Auto-generated by the JE Audit Agent · Hypothetical scenario only · "
        "Retain as audit working paper · Review before distribution."
    )
    fr.font.name = "Calibri"
    fr.font.size = Pt(8.5)
    fr.font.italic = True
    fr.font.color.rgb = RGBColor(0x2E, 0x75, 0xB6)
    foot.paragraph_format.left_indent = Cm(0.4)
    foot.paragraph_format.space_before = Pt(6)
    foot.paragraph_format.space_after  = Pt(6)

    # ── Page 2: Test Results Quick Reference ──────────────────────────────

    doc.add_page_break()
    h1 = doc.add_heading("Audit Test Results — Quick Reference", level=1)
    h1.runs[0].font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    h1.runs[0].font.name = "Calibri"
    _hrule(doc)
    doc.add_paragraph()

    risk_fills = {"High": "FFCCCC", "Medium": "FFE8CC", "Low": "CCFFCC"}
    risk_icons = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}

    for test in report.get("tests", []):
        risk = test.get("risk_level", "Low")
        tp2  = doc.add_paragraph()
        _shade(tp2, risk_fills.get(risk, "FFFFFF"))
        hr = tp2.add_run(
            f"{risk_icons.get(risk, '⚪')}  "
            f"{test.get('test_id','')} – {test.get('test_name','')}   "
            f"[{risk} Risk]   ·   "
            f"{test.get('flagged_total', 0):,} lines flagged "
            f"({test.get('flagged_rate_pct', 0):.2f}%)\n"
        )
        hr.font.name = "Calibri"
        hr.font.size = Pt(10)
        hr.font.bold = True
        fr2 = tp2.add_run((test.get("key_findings") or "")[:600])
        fr2.font.name = "Calibri"
        fr2.font.size = Pt(9.5)
        tp2.paragraph_format.left_indent  = Cm(0.4)
        tp2.paragraph_format.right_indent = Cm(0.4)
        tp2.paragraph_format.space_before = Pt(4)
        tp2.paragraph_format.space_after  = Pt(8)

    skipped = report.get("skipped_tests", [])
    if skipped:
        sh = doc.add_heading("Tests Not Run", level=2)
        sh.runs[0].font.color.rgb = RGBColor(0x70, 0x70, 0x70)
        for sk in skipped:
            sp2 = doc.add_paragraph(
                f"  {sk.get('test_id','')} – {sk.get('test_name','')}: {sk.get('reason','')}"
            )
            sp2.runs[0].font.name = "Calibri"
            sp2.runs[0].font.size = Pt(9.5)
            sp2.runs[0].font.italic = True
            sp2.runs[0].font.color.rgb = RGBColor(0x70, 0x70, 0x70)

    doc.add_paragraph()
    oah = doc.add_heading("Overall Risk Assessment", level=2)
    oah.runs[0].font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    oap = doc.add_paragraph(report.get("overall_risk_assessment", ""))
    oap.runs[0].font.name = "Calibri"
    oap.runs[0].font.size = Pt(10.5)

    fu = report.get("recommended_follow_up", [])
    if fu:
        doc.add_paragraph()
        fuh = doc.add_heading("Recommended Follow-Up Actions", level=2)
        fuh.runs[0].font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        for i, step in enumerate(fu, 1):
            b = doc.add_paragraph(style="List Number")
            br = b.add_run(step)
            br.font.name = "Calibri"
            br.font.size = Pt(10)

    doc.save(out_path)
    return out_path